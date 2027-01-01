package net.radarvpn.tv;

import android.app.*;
import android.content.*;
import android.net.*;
import android.os.*;
import java.io.*;
import java.net.*;
import java.util.*;
import java.util.concurrent.*;
import javax.net.ssl.*;
import libv2ray.*;
import org.json.*;

public class Tunnel extends VpnService implements CoreCallbackHandler {
  static volatile String state = "Готов к поиску", details = "", ip = "";
  static volatile boolean busy = false, active = false;
  static volatile long since = 0;
  static volatile double down = 0, up = 0;
  static volatile int latency = 0, reserve = 0;
  static volatile int quality, jitter, directLatency = -1;
  static volatile long connectedMs;
  static volatile int activeMode;
  static volatile String activeCountry = "", source = "";
  private static volatile Tunnel instance;
  volatile boolean stopped;
  volatile boolean refreshRequested, compareRequested, claimRequested, replacing;
  final NetworkEvents<Network> wake = new NetworkEvents<>();
  private ConnectivityManager.NetworkCallback callback;
  JSONObject session;
  long started, disconnectAt;

  static boolean requestAction(boolean compare) {
    return requestAction(compare, false);
  }

  static boolean requestAction(boolean compare, boolean claim) {
    Tunnel t = instance;
    if (t == null || !active) return false;
    synchronized (t.wake) {
      if (compare) t.compareRequested = true;
      else {
        if (t.replacing || t.refreshRequested) return false;
        t.refreshRequested = true;
        t.claimRequested |= claim;
      }
      t.wake.notifyAll();
    }
    return true;
  }

  // Only coarse transport labels for the independent emulator probe.
  void recordLink(ConnectivityManager cm, Network link, long generation) {
    if (link == null || stopped) return;
    try {
      NetworkCapabilities caps = cm.getNetworkCapabilities(link);
      if (caps == null || wake.version() != generation || !link.equals(cm.getActiveNetwork())) return;
      String kind = caps.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) ? "wifi"
          : caps.hasTransport(NetworkCapabilities.TRANSPORT_CELLULAR) ? "cellular" : "other";
      android.util.Log.i("RadarTest", "link_checked " + kind);
    } catch (RuntimeException ignored) {
      // A diagnostic must never tear down a working tunnel.
    }
  }

  void watch() {
    callback =
        new ConnectivityManager.NetworkCallback() {
          public void onAvailable(Network n) {
            wake.available(n);
          }

          public void onLost(Network n) {
            wake.lost(n);
          }
        };
    try {
      getSystemService(ConnectivityManager.class).registerDefaultNetworkCallback(callback);
    } catch (RuntimeException ignored) {
      callback = null;
    }
  }

  void finishSession(boolean lost) {
    if (session == null) return;
    try {
      session
          .put("duration", Math.max(0, SystemClock.elapsedRealtime() - since) / 1000)
          .put("lost", lost);
      if (up >= 0) session.put("up", up);
      Smart.save(prefs, session, true);
    } catch (Exception ignored) {
    }
    session = null;
  }

  void announce(String message) {
    if (!prefs.getBoolean("notify", true) || stopped) return;
    try {
      Notification.Builder b =
          Build.VERSION.SDK_INT >= 26
              ? new Notification.Builder(this, "vpn")
              : new Notification.Builder(this);
      getSystemService(NotificationManager.class)
          .notify(
              42,
              b.setSmallIcon(android.R.drawable.ic_lock_lock)
                  .setContentTitle("RADAR VPN")
                  .setContentText(message)
                  .setOnlyAlertOnce(true)
                  .setOngoing(true)
                  .setContentIntent(
                      PendingIntent.getActivity(
                          this, 0, new Intent(this, Main.class), PendingIntent.FLAG_IMMUTABLE))
                  .build());
    } catch (RuntimeException ignored) {
    }
  }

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
    instance = this;
    started = SystemClock.elapsedRealtime();
    watch();
    claimRequested = intent.getBooleanExtra("claim", false);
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
            .addAddress(TunReadiness.V4, 30)
            .addAddress(TunReadiness.V6, 126)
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
    if (!stopped && tun != null && guard == null && MultiHop.direction(prefs) != MultiHop.OFF) {
      // Android declined a replacement interface. Retain the old descriptor while retrying.
      guard = tun;
      tun = null;
    }
    if (stopped) releaseGuard();
    if (!stopped || instance == null) active = false;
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

  synchronized void launch(JSONObject item, JSONObject ob, boolean device) throws Exception {
    if (stopped) throw new InterruptedException();
    try (ServerSocket free = new ServerSocket(0, 1, InetAddress.getByName("127.0.0.1"))) {
      port = free.getLocalPort();
    }
    password = UUID.randomUUID().toString();
    JSONObject socks = listener(port, password);
    if (item instanceof MultiHop)
      socks.getJSONObject("settings").put("udp", true).put("ip", "127.0.0.1");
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
            .put("outbounds", MultiHop.outbounds(item, ob));
    core = Libv2ray.newCoreController(this);
    core.startLoop(cfg.toString(), device ? tun.getFd() : 0);
    if (!core.getIsRunning()) throw new Net.Failure("Ошибка ядра VPN");
  }

  // Called on the VPN worker, outside the native start/stop monitor. A local
  // socket probe supplements the exit and DNS tests, never replaces them.
  boolean awaitCascadeRoutes(long deadline) throws InterruptedException, Net.Failure {
    boolean ready = TunReadiness.ready(() -> stopped, deadline);
    if (stopped) throw new InterruptedException();
    if (tun == null || !tun.getFileDescriptor().valid() || core == null || !core.getIsRunning())
      throw new Net.Failure("Туннель остановился при подключении");
    return ready;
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

  private static final ScheduledThreadPoolExecutor deadlines =
      new ScheduledThreadPoolExecutor(
          1,
          r -> {
            Thread t = new Thread(r, "Radar watchdog");
            t.setDaemon(true);
            return t;
          });

  static {
    deadlines.setRemoveOnCancelPolicy(true);
  }

  // SO_TIMEOUT only limits a single read. A peer sending a byte at a time must not pin a probe.
  static final class Deadline implements AutoCloseable {
    final ScheduledFuture<?> job;

    Deadline(Socket socket, int seconds) {
      Thread owner = Thread.currentThread();
      long end = System.nanoTime() + TimeUnit.SECONDS.toNanos(seconds);
      job =
          deadlines.scheduleAtFixedRate(
              () -> {
                if (owner.isInterrupted() || System.nanoTime() - end >= 0) {
                  try {
                    socket.close();
                  } catch (IOException ignored) {
                  }
                }
              },
              250,
              250,
              TimeUnit.MILLISECONDS);
    }

    public void close() {
      job.cancel(false);
    }
  }

  static String request(int port, String password, String address, int code, int upload)
      throws Exception {
    return request(port, password, address, code, upload, null);
  }

  static String request(
      int port, String password, String address, int code, int upload, Response.Windows probe)
      throws Exception {
    URL url = new URL(address);
    String host = url.getHost();
    Device.checkCancelled();
    try (Socket sock = new Socket();
        Deadline alarm = new Deadline(sock, probe == null ? 15 : 35)) {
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
        return Response.read(ssl.getInputStream(), code, probe);
      }
    }
  }

  void verify(String direct, int mode, JSONObject x) throws Exception {
    if (!direct.equals(x.optString("probeExit"))
        && (mode != 3 || x.optBoolean("videoMeasured"))
        && x.has("tested")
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
    if (x instanceof MultiHop) ((MultiHop) x).checkExit(ip, direct);
    state = "Проверка DNS";
    if (new JSONObject(test("https://dns.google/resolve?name=www.youtube.com&type=A", 200, 0))
            .getInt("Status")
        != 0) throw new Net.Failure("Ошибка DNS");
    state = "Проверка YouTube";
    long t = SystemClock.elapsedRealtime();
    test(Net.YT, 204, 0);
    long half = SystemClock.elapsedRealtime();
    test(Net.YT, 204, 0);
    x.put("jitter", Math.abs(2 * half - t - SystemClock.elapsedRealtime()));
    latency = (int) ((SystemClock.elapsedRealtime() - t) / 2);
    state = "Тестирование скорости";
    down =
        mode == 3
            ? Device.ultra(port, password)
            : Device.speed(port, password, mode == 7 ? 65536 : 524288);
    Device.record(down);
    x.put("mbps", down).put("latency", latency);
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
    session =
        new JSONObject()
            .put("session", UUID.randomUUID().toString())
            .put("at", Net.now())
            .put("id", key)
            .put("net", Smart.network(this))
            .put("slot", Smart.slot())
            .put("country", x.getString("country"))
            .put("proto", Net.name(x))
            .put("ping", latency)
            .put("down", down)
            .put("jitter", jitter)
            .put("score", quality)
            .put("connectMs", connectedMs);
    Smart.save(prefs, session, false);
    prefs
        .edit()
        .putString("last", key)
        .putLong("activeGeneration", prefs.getLong("generation", -1))
        .apply();
  }

  static JSONArray history(SharedPreferences p) {
    try {
      return new JSONArray(Vault.open(p, "history"));
    } catch (Exception e) {
      return new JSONArray();
    }
  }

  private long nextSupplement;

  // Only the session worker may start this scan. Background retries share a cooldown.
  boolean beginSupplement() {
    long now = SystemClock.elapsedRealtime();
    if (stopped || now < nextSupplement) return false;
    nextSupplement = now + 60000;
    return true;
  }

  void runVPN(String requested, boolean manual) {
    String failure = "Ошибка VPN-туннеля";
    try {
      go.Seq.setContext(getApplicationContext());
      Libv2ray.initCoreEnv(getFilesDir().getAbsolutePath(), "");
      int mode = MultiHop.mode(prefs);
      final int direction = MultiHop.direction(prefs);
      final boolean chain = direction != MultiHop.OFF;
      int timer = prefs.getInt("timer", 0);
      long waitUntil = SystemClock.elapsedRealtime() + 100000;

      Set<String> failed = new HashSet<>();
      boolean recovering = false;
      for (int cycle = 0; cycle < 3 && !stopped; cycle++) {
        state = cycle == 0 ? "Поиск источников" : "Переподключение";
        ConnectivityManager cm = (ConnectivityManager) getSystemService(CONNECTIVITY_SERVICE);
        if (cm.getActiveNetwork() == null && recovering) {
          state = "Переподключение · ожидание сети";
          android.util.Log.i("RadarTest", "waiting_network");
          long deadline = SystemClock.elapsedRealtime() + 120000;
          while (!stopped) {
            long before = wake.version();
            long left = NetworkEvents.remaining(SystemClock.elapsedRealtime(), deadline, disconnectAt);
            if (left == 0 || cm.getActiveNetwork() != null) break;
            wake.await(before, Math.min(left, 650), () -> stopped);
          }
          if (stopped) return;
          if (disconnectAt > 0 && SystemClock.elapsedRealtime() >= disconnectAt) {
            failure = "Таймер · VPN отключён";
            return;
          }
          failed.clear();
          Thread.sleep(300);
          waitUntil = SystemClock.elapsedRealtime() + 100000;
        }
        if (cm.getActiveNetwork() == null) throw new Net.Failure("Нет подключения к интернету");
        if (chain && SystemClock.elapsedRealtime() >= waitUntil)
          throw new Net.Failure("Время поиска каскада истекло");
        List<JSONObject> list;
        try {
          boolean claim =
              claimRequested && manual && requested == null && !recovering && cycle == 0;
          claimRequested = false;
          if (claim) state = "Проверяем бесплатные предложения";
          list =
              Net.fetch(
                  this, manual && requested == null && !recovering && cycle == 0, false, claim);
          if (!chain
              && cycle > 0
              && !failed.isEmpty()
              && list.stream()
                  .allMatch(
                      x -> x.optBoolean("individual") && failed.contains(x.optString("id")))) {
            list = Net.publicList(this, prefs.getString("country", ""));
          }
          if (!chain
              && requested == null
              && !failed.isEmpty()
              && list.stream()
                  .allMatch(
                      x -> x.optBoolean("directFeed") && failed.contains(x.optString("id")))) {
            // Re-read the feed before retrying. Never claim or retry a failed credential here.
            android.util.Log.i("RadarTest", "direct_refresh_after_rejection");
            list = Direct.load(this, prefs.getString("country", ""), false, failed);
          }
        } catch (Net.Failure e) {
          failure = e.getMessage();
          if (direction == MultiHop.MANUAL) throw e;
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
        long observed = wake.version();
        Network baseline = cm.getActiveNetwork();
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
        if (chain && requested != null) {
          final String target = requested;
          list.removeIf(v -> !target.equals(v.optString("id")));
          if (list.isEmpty()) throw new Net.Failure("Выбранный каскад уже недоступен");
        }
        state = (chain ? "Найдено пар · " : "Обнаружено серверов · ") + list.size();
        Smart.prepare(this, list, mode);
        if (chain
            || requested == null
                && !recovering
                && !(list.get(0).optBoolean("directFeed")
                    && Net.now() - list.get(0).optLong("tested") < 5)) {
          state = chain ? "Проверка входа и выхода" : "Проверка из этой сети";
          List<JSONObject> ranked =
              Device.rank(this, list, direct, mode, failed, mode == 7 ? 1 : 2, true);
          if (stopped) return;
          if (chain && ranked.isEmpty()) {
            if (cycle == 1 && recovering) failed.clear();
            if (direction == MultiHop.MANUAL)
              throw new Net.Failure("Ручной каскад не прошёл проверку · проверь оба узла");
            failure = "Каскад не прошёл проверку · смени страну";
            if (requested != null || SystemClock.elapsedRealtime() >= waitUntil) break;
            continue;
          }
          if (!ranked.isEmpty()) {
            Set<String> verified = new HashSet<>();
            for (JSONObject v : ranked) verified.add(v.getString("id"));
            list.removeIf(v -> verified.contains(v.optString("id")));
            list.addAll(0, ranked);
          }
        }
        JSONObject broken = null;
        for (int pos = 0; pos < list.size() || broken != null; pos++) {
          if (stopped) return;
          if (broken != null) {
            // clear() has installed the guard. Race the remaining pairs before reloading APIs.
            if (SystemClock.elapsedRealtime() >= waitUntil) break;
            String foreign = MultiHop.filter(prefs, direction);
            List<JSONObject> spares =
                MultiHop.replacements(broken, list, direction, foreign, failed);
            if (spares.isEmpty() || cm.getActiveNetwork() == null) break;
            state = "Проверяем резервные подключения";
            try {
              observed = wake.version();
              baseline = cm.getActiveNetwork();
              direct = Net.ip(Net.read(Net.TRACE, 16384));
            } catch (IOException outage) {
              break;
            }
            List<JSONObject> ready = Device.rank(this, spares, direct, mode, failed, 1, true);
            if (stopped) return;
            if (ready.isEmpty()) break;
            JSONObject winner = ready.get(0);
            list.clear();
            pos = 0;
            list.add(winner);
            for (JSONObject v : spares)
              if (!winner.optString("id").equals(v.optString("id"))) list.add(v);
            broken = null;
          }
          JSONObject x = list.get(pos);
          String wanted = MultiHop.filter(prefs, direction);
          if (!MultiHop.matches(x, direction, wanted)) continue;
          if (disconnectAt > 0 && SystemClock.elapsedRealtime() >= disconnectAt) {
            failure = "Таймер · VPN отключён";
            return;
          }
          if (stopped) return;
          String key = x.getString("id");
          if (!Net.valid(x) || failed.contains(key) || requested != null && !requested.equals(key))
            continue;
          if (SystemClock.elapsedRealtime() > waitUntil)
            throw new Net.Failure("Время поиска истекло · обнови сервер");
          state = "Проверка конфигурации";
          details = MultiHop.path(x) + "  ·  " + Net.name(x);
          // Revalidate a cold spare as a full pair, including its own entry and UDP relay.
          if (chain && (!x.has("tested") || Net.now() - x.optLong("tested") >= 25)) {
            List<JSONObject> checked =
                Device.rank(this, Collections.singletonList(x), direct, mode, failed, 1, true);
            if (checked.isEmpty()) {
              if (direction != MultiHop.MANUAL) failed.add(key);
              failure = "Резервный каскад не прошёл проверку";
              continue;
            }
            x = checked.get(0);
            list.set(pos, x);
          }
          try (Transport link = Transport.open(this, x)) {
            JSONObject ob = link.outbound;
            launch(x, ob, false);
            verify(direct, mode, x);
            clear();
            if (stopped) return;
            state = "Подключение";
            launch(x, ob, true);
            test(Net.YT, 204, 0);
            String exit = test(Net.TRACE, 200, 0);
            Net.confirmCountry(exit, x);
            if (chain) {
              ((MultiHop) x).checkExit(Net.ip(exit), direct);
              Direct.dns(port, password);
            }
            if (!Net.ip(exit).equals(ip)) throw new Net.Failure("IP изменился при запуске");
            if (chain) {
              state = "Проверка маршрутов IPv4 и IPv6";
              long deadline = disconnectAt > 0 ? Math.min(waitUntil, disconnectAt) : waitUntil;
              if (!awaitCascadeRoutes(deadline)) {
                // A local route timeout says nothing about the provider. Keep the
                // guard, do not blacklist the pair or spin through other servers.
                failure = disconnectAt > 0 && SystemClock.elapsedRealtime() >= disconnectAt
                    ? "Таймер · VPN отключён" : "Маршруты IPv4 и IPv6 не готовы";
                return;
              }
            }
            if (!Net.valid(x)) throw new Net.Failure("Срок проверки истёк");
            if (stopped) return;
            if (chain && !MultiHop.matches(x, direction, MultiHop.filter(prefs, direction)))
              throw new Net.Failure("Изменился выбор страны");
            jitter = x.optInt("jitter", 0);
            directLatency = -1;
            activeMode = mode;
            activeCountry = x.getString("country");
            source = ServerSource.label(x);
            quality = Smart.score(x);
            connectedMs = SystemClock.elapsedRealtime() - started;
            remember(key, x);
            if (disconnectAt == 0 && timer > 0)
              disconnectAt = SystemClock.elapsedRealtime() + timer * 60000L;
            announce(recovering ? "Соединение восстановлено" : "VPN подключён");
            since = SystemClock.elapsedRealtime();
            reserve = 0;
            for (JSONObject v : list)
              if (!key.equals(v.optString("id"))
                  && v.has("tested")
                  && Net.valid(v)
                  && !failed.contains(v.getString("id"))) reserve++;
            active = true;
            recovering = true;
            state = "VPN активен";
            android.util.Log.i("RadarTest", "active connect_ms=" + connectedMs);
            recordLink(cm, baseline, observed);
            if (mode != 7) upload();
            requested = null;
            cycle = 0;
            int errors = 0, beats = 0;
            boolean recheckLink = false;
            while (!stopped) {
              // Confirm a transient failure promptly, even in battery saver.
              // A healthy link keeps its normal polling schedule.
              long interval = errors > 0 || recheckLink ? 1500 : mode == 7 ? 45000 : mode == 5 ? 6000 : 15000;
              if (disconnectAt > 0)
                interval =
                    Math.min(interval, Math.max(1, disconnectAt - SystemClock.elapsedRealtime()));
              long noticed = wake.await(observed, interval,
                  () -> stopped || refreshRequested || compareRequested);
              recheckLink |= noticed != observed;
              observed = noticed;
              if (stopped) return;
              if (disconnectAt > 0 && SystemClock.elapsedRealtime() >= disconnectAt) {
                failure = "Таймер · VPN отключён";
                return;
              }
              Network linkNow = cm.getActiveNetwork();
              if (linkNow == null) throw new Net.Failure("Ожидаем восстановления интернета");
              recheckLink |= !linkNow.equals(baseline);
              if (compareRequested) {
                compareRequested = false;
                directLatency = -1;
                try {
                  long t = SystemClock.elapsedRealtime();
                  Net.read(Net.YT, 1024);
                  directLatency = (int) (SystemClock.elapsedRealtime() - t);
                } catch (Exception ignored) {
                }
              }
              if (refreshRequested) {
                boolean claim;
                synchronized (wake) {
                  replacing = true;
                  refreshRequested = false;
                  claim = claimRequested;
                  claimRequested = false;
                }
                state = "Проверяем резервные подключения";
                try {
                  int nextMode = MultiHop.mode(prefs);
                  List<JSONObject> options = Net.fetch(this, false, false, claim);
                  Set<String> skip = new HashSet<>(failed);
                  skip.add(key);
                  if (!chain
                      && options.stream()
                          .allMatch(
                              v -> v.optBoolean("directFeed") && skip.contains(v.optString("id"))))
                    options = Direct.load(this, prefs.getString("country", ""), false, skip);
                  Smart.prepare(this, options, nextMode);
                  long nextGeneration = wake.version();
                  Network nextLink = cm.getActiveNetwork();
                  String base = Net.ip(Net.read(Net.TRACE, 16384));
                  List<JSONObject> good = Device.rank(this, options, base, nextMode, skip, 1, true);
                  String chosen = MultiHop.filter(prefs, direction);
                  if (!good.isEmpty()
                      && Net.valid(good.get(0))
                      && MultiHop.matches(good.get(0), direction, chosen)) {
                    list.subList(pos + 1, list.size()).clear();
                    list.add(good.get(0));
                    if (Net.valid(x) && mode == nextMode) list.add(x);
                    if (chain) {
                      for (JSONObject spare : options)
                        if (!key.equals(spare.optString("id"))
                            && !good.get(0).optString("id").equals(spare.optString("id")))
                          list.add(spare);
                    }
                    observed = nextGeneration;
                    baseline = nextLink;
                    direct = base;
                    mode = nextMode;
                    waitUntil = SystemClock.elapsedRealtime() + 100000;
                    started = SystemClock.elapsedRealtime();
                    state = "Подключение";
                    break;
                  }
                } catch (InterruptedException stop) {
                  throw stop;
                } catch (Exception unavailable) {
                } finally {
                  replacing = false;
                }
                state = "Нет замены · VPN активен";
              }
              if (stopped) return;
              if (x.optLong("expires") > 0 && x.optLong("expires") <= Net.now())
                throw new Net.Failure("Срок подписки истёк");
              try {
                long start = SystemClock.elapsedRealtime();
                test(Net.YT, 204, 0);
                int sampled = (int) (SystemClock.elapsedRealtime() - start);
                jitter = (int) Math.round(.7 * jitter + .3 * Math.abs(sampled - latency));
                latency = sampled;
                quality = Smart.score(x.put("jitter", jitter).put("latency", latency));
                if (++beats % (mode == 7 ? 2 : 4) == 0 || recheckLink) {
                  // A working TCP connection alone does not establish that this
                  // is still the chosen exit on the new default network.
                  if (recheckLink) direct = Net.ip(Net.read(Net.TRACE, 16384));
                  String check = test(Net.TRACE, 200, 0);
                  Net.confirmCountry(check, x);
                  if (Net.ip(check).equals(direct))
                    throw new Net.Failure("Потеряно соединение VPN");
                  if (chain) {
                    ((MultiHop) x).checkExit(Net.ip(check), direct);
                    Direct.dns(port, password);
                  }
                  if (recheckLink) {
                    if (wake.version() != observed || !linkNow.equals(cm.getActiveNetwork())) continue;
                    baseline = linkNow;
                    recheckLink = false;
                    recordLink(cm, linkNow, observed);
                  }
                  ip = Net.ip(check);
                  if (x.optBoolean("individual")) {
                    try {
                      Profile.load(prefs, false, "");
                      if (prefs.getLong("profileUntil", 0) <= Net.now()
                          || prefs.getLong("profileBytes", -1) == 0)
                        throw new Net.Failure("Подписка закончилась");
                    } catch (Net.Failure fatal) {
                      throw fatal;
                    } catch (Exception outage) {
                    }
                  }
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
                    if (current.optLong("pendingPrevious", -2)
                        == prefs.getLong("activeGeneration", -1)) continue;
                    if (current.optBoolean("restored")
                        && "held".equals(current.optString("phase"))
                        && current.optLong("restoredFrom", -2)
                            == prefs.getLong("activeGeneration", -1)) {
                      prefs
                          .edit()
                          .putLong("activeGeneration", current.optLong("generation"))
                          .apply();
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
                  if (!key.equals(v.optString("id"))
                      && v.has("tested")
                      && Net.valid(v)
                      && !failed.contains(v.getString("id"))) reserve++;
              } catch (InterruptedException cancelled) {
                throw cancelled;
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
              finishSession(true);
              started = SystemClock.elapsedRealtime();
              if (chain && direction != MultiHop.MANUAL) broken = x;
              else failed.clear();
              announce(direction == MultiHop.MANUAL ? "Повторяем выбранный маршрут" : "Проверяем резервные подключения");
              android.util.Log.i("RadarTest", "lost_connection");
            }
            if (x.optBoolean("trial")
                && (failure.startsWith("Подписка")
                    || failure.startsWith("Проверь код")
                    || failure.startsWith("Срок подписки"))) throw new Net.Failure(failure);
            if (direction != MultiHop.MANUAL) failed.add(key);
            state = "Переподключение";
          } finally {
            finishSession(false);
            clear();
          }
          if (cm.getActiveNetwork() == null) break;
        }
        if (requested != null) break;
        if (cycle == 1 && recovering) failed.clear();
        if (!stopped && cm.getActiveNetwork() != null) Thread.sleep(recovering ? 500 : 2500);
      }
    } catch (Net.Failure e) {
      failure = e.getMessage();
    } catch (Throwable e) {
      android.util.Log.w("RadarTest", "unavailable: " + e.getClass().getSimpleName());
    } finally {
      // Keep the route guard on exhausted cascade retries until the user explicitly stops.
      if (!stopped
          && guard != null
          && MultiHop.direction(prefs) != MultiHop.OFF
          && !failure.startsWith("Таймер")) {
        state = "Каскад недоступен · трафик приостановлен";
        details = failure + " · нажми «Отменить» для отключения";
        announce(state);
      } else if (!stopped) {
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
    if (instance == this) instance = null;
    try {
      if (callback != null)
        getSystemService(ConnectivityManager.class).unregisterNetworkCallback(callback);
    } catch (RuntimeException ignored) {
    }
    if (worker != null) worker.interrupt();
    active = false;
    // startLoop and stopLoop are native calls. Never wait for their monitor on the UI thread.
    new Thread(
            () -> {
              try {
                clear();
              } finally {
                busy = false;
              }
            },
            "Radar cleanup")
        .start();
    stopForeground(true);
    super.onDestroy();
  }
}
