package net.radarvpn.tv;

import android.content.*;
import android.os.*;
import java.io.*;
import java.net.*;
import java.util.*;
import libv2ray.*;
import org.json.*;

final class Device implements CoreCallbackHandler {
  public long startup() {
    return 0;
  }

  public long shutdown() {
    return 0;
  }

  public long onEmitStatus(long a, String b) {
    return 0;
  }

  static final ArrayList<Double> samples = new ArrayList<>();

  static synchronized void reset() {
    samples.clear();
  }

  static synchronized void record(double value) {
    if (value > 0) {
      if (samples.size() >= 40) samples.remove(0);
      samples.add(value);
    }
  }

  static synchronized ArrayList<Double> series() {
    return new ArrayList<>(samples);
  }

  static double speed(int port, String password) throws Exception {
    return speed(port, password, 524288);
  }

  static double speed(int port, String password, int size) throws Exception {
    long start = SystemClock.elapsedRealtime();
    int bytes =
        Tunnel.request(port, password, "https://speed.cloudflare.com/__down?bytes=" + size, 200, 0)
            .length();
    if (bytes != size) throw new IOException();
    double rate = bytes * .008 / Math.max(1, SystemClock.elapsedRealtime() - start);
    record(rate);
    return rate;
  }

  static double ultra(int port, String password, double first) throws Exception {
    if (first < 30) throw new Net.Failure("Для 4K нужно от 30 Мбит/с");
    double min = first, max = first;
    for (int i = 1; i < 3; i++) {
      Thread.sleep(350);
      double v = speed(port, password);
      min = Math.min(v, min);
      max = Math.max(v, max);
    }
    if (min < 30 || min / max < .68) throw new Net.Failure("Скорость для 4K нестабильна");
    return min;
  }

  static final Object mutex = new Object();

  static List<JSONObject> rank(
      Context ctx,
      List<JSONObject> list,
      String direct,
      int mode,
      Set<String> failed,
      int limit,
      boolean connect)
      throws Exception {
    List<JSONObject> out = new ArrayList<>();
    long deadline = SystemClock.elapsedRealtime() + (connect ? 30000 : 75000);
    for (JSONObject x : list) {
      if (Thread.currentThread().isInterrupted()
          || (!connect && Tunnel.busy)
          || SystemClock.elapsedRealtime() > deadline
          || out.size() >= limit) break;
      if (!Net.valid(x) || failed.contains(x.getString("id"))) continue;
      if (connect) Tunnel.details = Net.country(x) + "  ·  " + Net.name(x);
      try {
        synchronized (mutex) {
          try (Transport link = Transport.open(ctx, x)) {
            measure(x, direct, mode, link.outbound);
          }
        }
        if (Net.valid(x)) out.add(x);
      } catch (InterruptedException e) {
        throw e;
      } catch (Exception ignored) {
      }
    }
    out.sort((a, b) -> Double.compare(Net.score(b, mode), Net.score(a, mode)));
    return out;
  }

  static void measure(JSONObject x, String direct, int mode, JSONObject outbound) throws Exception {
    int port;
    try (ServerSocket sock = new ServerSocket(0, 1, InetAddress.getByName("127.0.0.1"))) {
      port = sock.getLocalPort();
    }
    String password = UUID.randomUUID().toString();
    JSONObject cfg =
        new JSONObject()
            .put("log", new JSONObject().put("loglevel", "none"))
            .put("inbounds", new JSONArray().put(Tunnel.listener(port, password)))
            .put("outbounds", new JSONArray().put(outbound));
    CoreController core = Libv2ray.newCoreController(new Device());
    try {
      core.startLoop(cfg.toString(), 0);
      String trace = Tunnel.request(port, password, Net.TRACE, 200, 0);
      Net.confirmCountry(trace, x);
      String ip = Net.ip(trace);
      if (ip.equals(direct) || ip.contains(":") != direct.contains(":")) throw new IOException();
      JSONObject dns =
          new JSONObject(
              Tunnel.request(
                  port,
                  password,
                  "https://dns.google/resolve?name=www.youtube.com&type=A",
                  200,
                  0));
      if (dns.optInt("Status", -1) != 0 || dns.getJSONArray("Answer").length() == 0)
        throw new IOException();
      long total = 0, min = Long.MAX_VALUE, max = 1;
      for (int i = 0; i < 2; i++) {
        long start = SystemClock.elapsedRealtime();
        Tunnel.request(port, password, Net.YT, 204, 0);
        long elapsed = Math.max(1, SystemClock.elapsedRealtime() - start);
        min = Math.min(elapsed, min);
        max = Math.max(elapsed, max);
        total += elapsed;
      }
      double mbps = speed(port, password, mode == 7 ? 65536 : 524288);
      if (mode == 3) mbps = ultra(port, password, mbps);
      x.put("tested", Net.now())
          .put("probeExit", ip)
          .put("mbps", mbps)
          .put("latency", total / 2)
          .put("stability", (double) min / max);
    } finally {
      core.stopLoop();
    }
  }
}
