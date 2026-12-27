package net.radarvpn.tv;

import android.app.*;
import android.content.*;
import android.net.*;
import android.os.*;
import java.io.*;
import java.net.*;
import java.util.*;
import javax.net.ssl.*;
import libv2ray.*;
import org.json.*;

public class Tunnel extends VpnService implements CoreCallbackHandler {
  static volatile String state = "Готов к поиску", details = "", ip = "";
  static volatile boolean busy = false, active = false;
  static volatile long since = 0;
  static volatile double down = 0, up = 0;
  static volatile int latency = 0, reserve = 0;
  volatile boolean stopped;
  CoreController core;
  ParcelFileDescriptor tun, guard;
  Thread worker;
  int port;
  String password;
  SharedPreferences prefs;

  public long startup() {
    return 0;
  }

  public long shutdown() {
    return 0;
  }

  public long onEmitStatus(long a, String b) {
    return 0;
  }

  public int onStartCommand(Intent intent, int flags, int id) {
    if (busy || intent == null) return START_NOT_STICKY;
    busy = true;
    Device.reset();
    state = "Поиск источников";
    details = "";
    prefs = getSharedPreferences("radar", 0);
    if (!prefs.getBoolean("consent5", false)) {
      busy = false;
      stopSelf();
      return START_NOT_STICKY;
    }
    Notification.Builder b;
    if (Build.VERSION.SDK_INT >= 26) {
      NotificationManager nm = getSystemService(NotificationManager.class);
      nm.createNotificationChannel(
          new NotificationChannel("vpn", "Radar VPN", NotificationManager.IMPORTANCE_LOW));
      b = new Notification.Builder(this, "vpn");
    } else b = new Notification.Builder(this);
    b.setSmallIcon(android.R.drawable.ic_lock_lock)
        .setContentTitle("Radar VPN")
        .setContentText("Открыть управление VPN")
        .setOngoing(true)
        .setContentIntent(
            PendingIntent.getActivity(
                this, 0, new Intent(this, Main.class), PendingIntent.FLAG_IMMUTABLE));
    startForeground(42, b.build());
    worker =
        new Thread(
            () -> runVPN(intent.getStringExtra("id"), intent.getBooleanExtra("manual", false)));
    worker.start();
    return START_NOT_STICKY;
  }

  Builder routes() throws Exception {
    Builder builder =
        new Builder()
            .setSession("Radar VPN")
            .setMtu(1500)
            .addAddress("172.28.8.2", 30)
            .addAddress("fd52:ab01:23::2", 126)
            .addRoute("0.0.0.0", 0)
            .addRoute("::", 0)
            .addDnsServer("1.1.1.1");
    Set<String> apps = prefs.getStringSet("allowedApps", Collections.emptySet());
    if (apps.isEmpty()) builder.addDisallowedApplication(getPackageName());
    else
      for (String pkg : apps) {
        if (pkg.equals(getPackageName())) throw new Net.Failure("Проверь выбор приложений");
        try {
          builder.addAllowedApplication(pkg);
        } catch (android.content.pm.PackageManager.NameNotFoundException e) {
          throw new Net.Failure("Приложение удалено · обнови список в настройках");
        }
      }
    if (Build.VERSION.SDK_INT >= 29) builder.setMetered(false);

    return builder;
  }

  void releaseGuard() {
    try {
      if (guard != null) guard.close();
    } catch (Exception ignored) {
    }
    guard = null;
  }

  synchronized void clear() {
    // Keep both default routes occupied while the next endpoint is negotiated.
    if (tun != null && !stopped) {
      try {
        ParcelFileDescriptor pending = routes().establish();
        if (pending != null) {
          releaseGuard();
          guard = pending;
        }
      } catch (Exception unavailable) {
        android.util.Log.w("RadarTest", "route_guard_failed");
      }
    }
    if (stopped) releaseGuard();
    active = false;
    try {
      if (core != null) core.stopLoop();
    } catch (Exception ignored) {
    }
    core = null;
    try {
      if (tun != null) tun.close();
    } catch (Exception ignored) {
    }
    tun = null;
  }

  synchronized void launch(JSONObject ob, boolean device) throws Exception {
    if (stopped) throw new InterruptedException();
    try (ServerSocket free = new ServerSocket(0, 1, InetAddress.getByName("127.0.0.1"))) {
      port = free.getLocalPort();
    }
    password = UUID.randomUUID().toString();
    JSONObject socks = listener(port, password);
    JSONArray ins = new JSONArray().put(socks);
    if (device) {
      Builder builder = routes();
      tun = builder.establish();
      if (tun == null) throw new Net.Failure("Android не создал VPN");
      releaseGuard();
      ins.put(
          new JSONObject()
              .put("protocol", "tun")
              .put("tag", "tun-in")
              .put("settings", new JSONObject().put("name", "radar").put("mtu", 1500)));
    }
    JSONObject cfg =
        new JSONObject()
            .put("log", new JSONObject().put("loglevel", "none"))
            .put("inbounds", ins)
            .put("outbounds", new JSONArray().put(ob));
    core = Libv2ray.newCoreController(this);
    core.startLoop(cfg.toString(), device ? tun.getFd() : 0);
    if (!core.getIsRunning()) throw new Net.Failure("Ошибка ядра VPN");
  }

  static JSONObject listener(int port, String password) throws Exception {
    JSONObject user = new JSONObject().put("user", "radar").put("pass", password);
    JSONObject socks =
        new JSONObject()
            .put("protocol", "socks")
            .put("listen", "127.0.0.1")
            .put("port", port)
            .put(
                "settings",
                new JSONObject()
                    .put("auth", "password")
                    .put("accounts", new JSONArray().put(user)));
    return socks;
  }

  // Only locally generated HTTPS requests go through the loopback SOCKS listener.
  String test(String address, int code, int upload) throws Exception {
    return request(port, password, address, code, upload);
  }

  static String request(int port, String password, String address, int code, int upload)
      throws Exception {
    URL url = new URL(address);
    String host = url.getHost();
    try (Socket sock = new Socket()) {
      sock.connect(new InetSocketAddress("127.0.0.1", port), 2000);
      sock.setSoTimeout(9000);
      DataOutputStream w = new DataOutputStream(sock.getOutputStream());
      DataInputStream d = new DataInputStream(sock.getInputStream());
      w.write(new byte[] {5, 1, 2});
      if (d.readUnsignedShort() != 1282) throw new IOException();
      w.writeByte(1);
      w.writeByte(5);
      w.writeBytes("radar");
      w.writeByte(password.length());
      w.writeBytes(password);
      if (d.readUnsignedShort() != 256) throw new IOException();
      w.write(new byte[] {5, 1, 0, 3});
      w.writeByte(host.length());
      w.writeBytes(host);
      w.writeShort(443);
      if (d.readUnsignedShort() != 1280) throw new IOException();
      d.readByte();
      int type = d.readUnsignedByte();
      d.readFully(new byte[(type == 1 ? 4 : type == 4 ? 16 : d.readUnsignedByte()) + 2]);
      try (SSLSocket ssl =
          (SSLSocket)
              ((SSLSocketFactory) SSLSocketFactory.getDefault())
                  .createSocket(sock, host, 443, true)) {
        ssl.setSoTimeout(9000);
        SSLParameters params = ssl.getSSLParameters();
        params.setEndpointIdentificationAlgorithm("HTTPS");
        ssl.setSSLParameters(params);
        ssl.startHandshake();
        if (!HttpsURLConnection.getDefaultHostnameVerifier().verify(host, ssl.getSession()))
          throw new IOException();
        OutputStream o = ssl.getOutputStream();
        o.write(
            ((upload > 0 ? "POST " : "GET ")
                    + url.getFile()
                    + " HTTP/1.1\r\nHost: "
                    + host
                    + "\r\nAccept-Encoding: identity\r\nConnection: close\r\n"
                    + (upload > 0
                        ? "Content-Type: application/octet-stream\r\nContent-Length: "
                            + upload
                            + "\r\n"
                        : "")
                    + "\r\n")
                .getBytes("US-ASCII"));
        if (upload > 0) o.write(new byte[upload]);
        o.flush();
        return Response.read(ssl.getInputStream(), code);
      }
    }
  }

  void verify(String direct, int mode, JSONObject x) throws Exception {
    if (x.has("tested")
        && Net.now() >= x.optLong("tested")
        && Net.now() - x.optLong("tested") < 25
        && x.has("probeExit")) {
      ip = x.getString("probeExit");
      latency = x.getInt("latency");
      down = x.getDouble("mbps");
      up = -1;
      return;
    }
    state = "Проверка внешнего IP";
    String trace = test(Net.TRACE, 200, 0);
    Net.confirmCountry(trace, x);
    ip = Net.ip(trace);
    if (ip.equals(direct) || ip.contains(":") != direct.contains(":"))
      throw new Net.Failure("Внешний IP не подтверждён");
    state = "Проверка DNS";
    if (new JSONObject(test("https://dns.google/resolve?name=www.youtube.com&type=A", 200, 0))
            .getInt("Status")
        != 0) throw new Net.Failure("Ошибка DNS");
    state = "Проверка YouTube";
    long t = SystemClock.elapsedRealtime();
    for (int i = 0; i < 2; i++) test(Net.YT, 204, 0);
    latency = (int) ((SystemClock.elapsedRealtime() - t) / 2);
    state = "Тестирование скорости";
    t = SystemClock.elapsedRealtime();
    int size = mode == 7 ? 65536 : 524288;
    int bytes = test("https://speed.cloudflare.com/__down?bytes=" + size, 200, 0).length();
    if (bytes != size) throw new Net.Failure("Загрузка прервана");
    down = bytes * .008 / Math.max(1, SystemClock.elapsedRealtime() - t);
    Device.record(down);
    if (mode == 3) down = Device.ultra(port, password, down);
    up = -1;
  }

  void upload() {
    long t = SystemClock.elapsedRealtime();
    try {
      test("https://speed.cloudflare.com/__up", 200, 65536);
      up = 65536 * .008 / Math.max(1, SystemClock.elapsedRealtime() - t);
    } catch (Exception ignored) {
    }
  }

  void remember(String key, JSONObject x) throws Exception {
    JSONArray recent = new JSONArray();
    recent.put(
        new JSONObject()
            .put("at", Net.now())
            .put("country", x.getString("country"))
            .put("proto", Net.name(x))
            .put("ping", latency)
            .put("down", down));
    JSONArray old = prefs.contains("enc.history") ? history(prefs) : new JSONArray();
    for (int i = 0; i < Math.min(19, old.length()); i++) recent.put(old.get(i));
    SharedPreferences.Editor edit =
        prefs
            .edit()
            .putString("last", key)
            .putLong("activeGeneration", prefs.getLong("generation", -1));
    try {
      edit.putString("enc.history", Vault.seal("history", recent.toString()));
    } catch (Exception ignored) {
    }
    edit.apply();
  }

  static JSONArray history(SharedPreferences p) {
    try {
      return new JSONArray(Vault.open(p, "history"));
    } catch (Exception e) {
      return new JSONArray();
    }
  }

  void runVPN(String requested, boolean manual) {
    String failure = "Ошибка VPN-туннеля";
    try {
      go.Seq.setContext(getApplicationContext());
      Libv2ray.initCoreEnv(getFilesDir().getAbsolutePath(), "");
      int mode = prefs.getInt("mode", 0);
      long waitUntil = SystemClock.elapsedRealtime() + 100000;
      String last = prefs.getString("last", "");
      Set<String> failed = new HashSet<>();
      boolean recovering = false;
      for (int cycle = 0; cycle < 3 && !stopped; cycle++) {
        state = cycle == 0 ? "Поиск источников" : "Переподключение";
        ConnectivityManager cm = (ConnectivityManager) getSystemService(CONNECTIVITY_SERVICE);
        if (cm.getActiveNetwork() == null && recovering) {
          state = "Переподключение · ожидание сети";
          android.util.Log.i("RadarTest", "waiting_network");
          long deadline = SystemClock.elapsedRealtime() + 120000;
          while (!stopped
              && cm.getActiveNetwork() == null
              && SystemClock.elapsedRealtime() < deadline) Thread.sleep(1500);
          if (stopped) return;
          failed.clear();
          Thread.sleep(2500);
          waitUntil = SystemClock.elapsedRealtime() + 100000;
        }
        if (cm.getActiveNetwork() == null) throw new Net.Failure("Нет подключения к интернету");
        List<JSONObject> list;
        try {
          list = Net.fetch(this, manual && requested == null && !recovering && cycle == 0, false);
        } catch (Net.Failure e) {
          failure = e.getMessage();
          if (failure.equals("Идёт проверка на сервере")
              && SystemClock.elapsedRealtime() < waitUntil) {

            state = failure;
            Thread.sleep(5000);
            cycle--;
            continue;
          }
          if (cycle < 2
              && SystemClock.elapsedRealtime() < waitUntil
              && !failure.startsWith("Нет серверов ")) {
            state = failure + " · повтор";
            Thread.sleep(7000);
            continue;
          }
          throw e;
        }
        String direct;
        try {
          direct = Net.ip(Net.read(Net.TRACE, 16384));
        } catch (Exception e) {
          if (recovering && cycle < 2) {
            state = "Переподключение · проверка сети";
            Thread.sleep(4500);
            continue;
          }
          throw new Net.Failure("Недоступна проверка внешнего IP");
        }
        state = "Обнаружено серверов · " + list.size();
        final String preferred = last;
        list.sort(
            (a, b) ->
                Double.compare(
                    Net.score(b, mode) + (mode == 0 && preferred.equals(b.optString("id")) ? 3 : 0),
                    Net.score(a, mode)
                        + (mode == 0 && preferred.equals(a.optString("id")) ? 3 : 0)));
        if (requested == null && !recovering) {
          state = "Проверка из этой сети";
          List<JSONObject> ranked =
              Device.rank(this, list, direct, mode, failed, mode == 7 ? 1 : 2, true);
          if (stopped) return;
          if (!ranked.isEmpty()) {
            list.removeAll(ranked);
            list.addAll(0, ranked);
          }
        }
        for (JSONObject x : list) {
          if (stopped) return;
          String key = x.getString("id");
          if (!Net.valid(x) || failed.contains(key) || requested != null && !requested.equals(key))
            continue;
          if (SystemClock.elapsedRealtime() > waitUntil)
            throw new Net.Failure("Время поиска истекло · обнови сервер");
          state = "Проверка конфигурации";
          details = Net.country(x) + "  ·  " + Net.name(x);
          try (Transport link = Transport.open(this, x)) {
            JSONObject ob = link.outbound;
            launch(ob, false);
            verify(direct, mode, x);
            clear();
            if (stopped) return;
            state = "Подключение";
            launch(ob, true);
            test(Net.YT, 204, 0);
            String exit = test(Net.TRACE, 200, 0);
            Net.confirmCountry(exit, x);
            if (!Net.ip(exit).equals(ip)) throw new Net.Failure("IP изменился при запуске");
            if (!Net.valid(x)) throw new Net.Failure("Срок проверки истёк");
            if (stopped) return;
            remember(key, x);
            last = key;
            since = SystemClock.elapsedRealtime();
            reserve = 0;
            for (JSONObject v : list)
              if (v != x && v.has("tested") && Net.valid(v) && !failed.contains(v.getString("id")))
                reserve++;
            active = true;
            recovering = true;
            state = "VPN активен";
            android.util.Log.i("RadarTest", "active");
            if (mode != 7) upload();
            requested = null;
            cycle = 0;
            int errors = 0, beats = 0;
            while (!stopped) {
              Thread.sleep(mode == 7 ? 45000 : 15000);
              if (stopped) return;
              if (x.optLong("expires") > 0 && x.optLong("expires") <= Net.now())
                throw new Net.Failure("Срок подписки истёк");
              try {
                long start = SystemClock.elapsedRealtime();
                test(Net.YT, 204, 0);
                latency = (int) (SystemClock.elapsedRealtime() - start);
                if (++beats % (mode == 7 ? 2 : 4) == 0) {
                  String check = test(Net.TRACE, 200, 0);
                  Net.confirmCountry(check, x);
                  if (Net.ip(check).equals(direct))
                    throw new Net.Failure("Потеряно соединение VPN");
                  ip = Net.ip(check);
                  if (x.optBoolean("trial")) {
                    JSONObject current;
                    try {
                      current = Access.call(prefs, "status", "");
                    } catch (Net.Failure unavailable) {
                      if (unavailable.getMessage().startsWith("Проверь код")) throw unavailable;
                      else continue;
                    } catch (IOException outage) {
                      continue;
                    }
                    if (current.optLong("generation") != prefs.getLong("activeGeneration", -1)
                        || !"held".equals(current.optString("phase"))
                        || current.optLong("remaining", -1) == 0)
                      throw new Net.Failure("Подписка недоступна · обнови сервер");
                  }
                }
                errors = 0;
                reserve = 0;
                for (JSONObject v : list)
                  if (v != x
                      && v.has("tested")
                      && Net.valid(v)
                      && !failed.contains(v.getString("id"))) reserve++;
              } catch (Net.Failure fatal) {
                throw fatal;
              } catch (Exception ex) {
                if (++errors >= 2) throw new Net.Failure("Соединение потеряно");
              }
            }
          } catch (InterruptedException e) {
            return;
          } catch (Exception ex) {
            if (stopped) return;
            failure = ex instanceof Net.Failure ? ex.getMessage() : "Ошибка туннеля · " + state;
            String err = "rejected: " + state;
            for (Throwable cause = ex; cause != null; cause = cause.getCause()) {
              err += " " + cause.getClass().getSimpleName();
              for (StackTraceElement frame : cause.getStackTrace()) {
                if (frame.getClassName().startsWith("net.radarvpn.tv.")) {
                  err += "@" + frame.getLineNumber();
                  break;
                }
              }
            }
            android.util.Log.w("RadarTest", err);
            if (active) {
              waitUntil = SystemClock.elapsedRealtime() + 100000;
              failed.clear();
              android.util.Log.i("RadarTest", "lost_connection");
            }
            if (x.optBoolean("trial")
                && (failure.startsWith("Подписка")
                    || failure.startsWith("Проверь код")
                    || failure.startsWith("Срок подписки"))) throw new Net.Failure(failure);
            failed.add(key);
            state = "Переподключение";
          } finally {
            clear();
          }
          if (cm.getActiveNetwork() == null) break;
        }
        if (requested != null) break;
        if (cycle == 1 && recovering) failed.clear();
        if (!stopped) Thread.sleep(3500);
      }
    } catch (Net.Failure e) {
      failure = e.getMessage();
    } catch (Throwable e) {
      android.util.Log.w("RadarTest", "unavailable: " + e.getClass().getSimpleName());
    } finally {
      if (!stopped) {
        android.util.Log.i("RadarTest", "stopped: " + failure);
        state = failure;
        details = "";
        stopSelf();
      }
    }
  }

  public void onRevoke() {
    stopSelf();
  }

  public void onDestroy() {
    stopped = true;
    if (worker != null) worker.interrupt();
    clear();
    busy = false;
    stopForeground(true);
    super.onDestroy();
  }
}
