package net.radarvpn.tv;

import android.content.*;
import android.os.*;
import java.io.*;
import java.net.*;
import java.util.*;
import java.util.concurrent.*;
import java.util.concurrent.locks.ReentrantLock;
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

    return rate;
  }

  static double ultra(int port, String password) throws Exception {
    Response.Windows windows = new Response.Windows();
    Tunnel.request(
        port,
        password,
        "https://speed.cloudflare.com/__down?bytes=" + Response.Windows.SIZE,
        200,
        0,
        windows);
    try {
      return windows.rate();
    } catch (IOException e) {
      throw new Net.Failure("Нет устойчивых 30 Мбит/с для 4K");
    }
  }

  static final ReentrantLock mutex = new ReentrantLock();

  static List<JSONObject> rank(
      Context ctx,
      List<JSONObject> list,
      String direct,
      int mode,
      Set<String> failed,
      int limit,
      boolean connect)
      throws Exception {
    List<JSONObject> out = new ArrayList<>(), ready = new ArrayList<>();
    for (JSONObject x : list)
      if ((Net.valid(x) || x.optBoolean("localPending")) && !failed.contains(x.getString("id")))
        ready.add(x);
    if (ready.isEmpty()) return out;
    boolean race = connect && mode == 1 && ready.get(0) instanceof MultiHop && limit > 1;
    boolean allInputs = connect && ready.size() == 2 && limit == 2 && ready.get(0).optBoolean("localPending") && ready.get(0).optBoolean("manualInput");
    if (race) limit = Math.min(4, ready.size());
    int width = mode == 7 || ready.size() == 1 ? 1 : 2;
    MultiHop.diversify(ready);
    if (!mutex.tryLock(connect ? 1800 : 500, TimeUnit.MILLISECONDS)) return out;
    try {
      if (!connect && Tunnel.busy) return out;
      ExecutorService pool = Executors.newFixedThreadPool(width);
      CompletionService<JSONObject> jobs = new ExecutorCompletionService<>(pool);
      long deadline = SystemClock.elapsedRealtime() + (connect ? 25000 : 75000);
      int cursor = 0, running = 0;
      try {
        while (out.size() < limit && (running > 0 || cursor < ready.size())) {
          checkCancelled();
          if (!connect && Tunnel.busy) break;
          while (running < width && cursor < ready.size() && (!connect || race || out.isEmpty())) {
            // Independent controllers, each with a private listener and no system routes.
            JSONObject copy = MultiHop.copy(ready.get(cursor++));
            running++;
            jobs.submit(
                () -> {
                  try (Transport link = Transport.open(ctx, copy)) {
                    if (copy instanceof MultiHop) checkEntry((MultiHop) copy, direct);
                    checkCancelled();
                    measure(copy, direct, mode, link.outbound);
                    checkCancelled();
                    return Net.valid(copy) ? copy : null;
                  }
                });
          }
          long left = deadline - SystemClock.elapsedRealtime();
          if (left <= 0 || running == 0) break;
          Future<JSONObject> next =
              jobs.poll(connect ? left : Math.min(200, left), TimeUnit.MILLISECONDS);
          if (next == null) continue;
          running--;
          try {
            JSONObject result = next.get();
            if (result != null) {
              out.add(result);
              if (connect && !allInputs)
                deadline =
                    Math.min(
                        deadline,
                        SystemClock.elapsedRealtime() + (race ? 2500 : result.optBoolean("recent") ? 120 : 550));
            }
          } catch (ExecutionException ignored) {
          }
        }
      } finally {
        pool.shutdownNow();
      }
    } finally {
      mutex.unlock();
    }
    out.sort((a, b) -> Double.compare(Net.score(b, mode), Net.score(a, mode)));
    for (JSONObject item : out) record(item.optDouble("mbps", 0));
    return out;
  }

  static void checkCancelled() throws InterruptedException {
    if (Thread.currentThread().isInterrupted()) throw new InterruptedException();
  }

  // Test entry separately in a short-lived controller. Never send app traffic to it.
  static void checkEntry(MultiHop pair, String direct) throws Exception {
    checkCancelled();
    int port;
    try (ServerSocket sock = new ServerSocket(0, 1, InetAddress.getByName("127.0.0.1"))) {
      port = sock.getLocalPort();
    }
    String password = UUID.randomUUID().toString();
    JSONObject cfg =
        new JSONObject()
            .put("log", new JSONObject().put("loglevel", "none"))
            .put("inbounds", new JSONArray().put(Tunnel.listener(port, password)))
            .put("outbounds", new JSONArray().put(Net.outbound(pair.entry.getJSONObject("node"))));
    CoreController core = Libv2ray.newCoreController(new Device());
    try {
      core.startLoop(cfg.toString(), 0);
      String trace = Tunnel.request(port, password, Net.TRACE, 200, 0);
      Net.confirmCountry(trace, pair.entry);
      String ip = Net.ip(trace);
      if (ip.equals(direct) || ip.contains(":") != direct.contains(":")) throw new IOException();
      pair.entryIP = ip;
    } finally {
      core.stopLoop();
    }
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
            .put("outbounds", MultiHop.outbounds(x, outbound));
    if (x.optBoolean("localPending") || x instanceof MultiHop)
      cfg.getJSONArray("inbounds")
          .getJSONObject(0)
          .getJSONObject("settings")
          .put("udp", true)
          .put("ip", "127.0.0.1");
    CoreController core = Libv2ray.newCoreController(new Device());
    try {
      checkCancelled();
      core.startLoop(cfg.toString(), 0);
      String trace = Tunnel.request(port, password, Net.TRACE, 200, 0);
      if (x.optBoolean("localPending")) {
        String country = "";
        for (String line : trace.split("\n"))
          if (line.matches("loc=[A-Z]{2}")) country = line.substring(4);
        if (country.isEmpty()
            || !x.optString("wanted").isEmpty() && !country.equals(x.optString("wanted")))
          throw new IOException();
        x.put("country", country);
      }
      Net.confirmCountry(trace, x);
      String ip = Net.ip(trace);
      if (ip.equals(direct) || ip.contains(":") != direct.contains(":")) throw new IOException();
      checkCancelled();
      if (x instanceof MultiHop) ((MultiHop) x).checkExit(ip, direct);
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
      if (x.optBoolean("localPending") || x instanceof MultiHop) Direct.dns(port, password);
      long total = 0, min = Long.MAX_VALUE, max = 1;
      for (int i = 0; i < 2; i++) {
        checkCancelled();
        long start = SystemClock.elapsedRealtime();
        Tunnel.request(port, password, Net.YT, 204, 0);
        long elapsed = Math.max(1, SystemClock.elapsedRealtime() - start);
        min = Math.min(elapsed, min);
        max = Math.max(elapsed, max);
        total += elapsed;
      }
      checkCancelled();
      double mbps =
          mode == 3 ? ultra(port, password) : speed(port, password, mode == 7 ? 65536 : 524288);
      if (x.optBoolean("localPending")) {
        x.remove("localPending");
        x.remove("wanted");
        x.put("youtube", true).put("checked", Net.now()).put("directFeed", true);
      }
      x.put("videoMeasured", mode == 3);
      x.put("tested", Net.now())
          .put("probeExit", ip)
          .put("mbps", mbps)
          .put("latency", total / 2)
          .put("jitter", max - min)
          .put("stability", (double) min / max);
    } finally {
      core.stopLoop();
    }
  }
}
