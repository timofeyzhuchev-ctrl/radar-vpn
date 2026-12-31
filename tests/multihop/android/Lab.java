package net.radarvpn.tv;

import android.app.Activity;
import android.content.Intent;
import android.net.*;
import android.os.*;
import java.io.*;
import java.net.*;
import java.security.MessageDigest;
import java.util.*;
import libv2ray.*;
import org.json.*;

/**
 * Emulator-only test service. Only lab UIDs can use the test routes. No subscriptions.
 */
public final class Lab extends Tunnel {
  public static class Consent extends Activity {
    @Override
    public void onCreate(Bundle saved) {
      super.onCreate(saved);
      if (!Build.HARDWARE.matches("ranchu|goldfish")) {
        finish();
        return;
      }
      Intent consent = VpnService.prepare(this);
      if (consent == null) onActivityResult(1, RESULT_OK, null);
      else startActivityForResult(consent, 1);
    }

    @Override
    protected void onActivityResult(int request, int result, Intent data) {
      if (request == 1 && result == RESULT_OK)
        startService(
            new Intent(this, Lab.class)
                .putExtra("external", getIntent().getBooleanExtra("external", false))
                .putExtra("port", getIntent().getIntExtra("port", 0)));
    }
  }

  private boolean external;

  @Override
  Builder routes() throws Exception {
    if (external) return super.routes();
    return new Builder()
        .setSession("RADAR lab")
        .addAllowedApplication(getPackageName())
        .setMtu(1500)
        .addAddress("172.28.8.2", 30)
        .addAddress("fd52:ab01:23::2", 126)
        .addRoute("192.0.2.44", 32)
        .addRoute("2001:db8::44", 128);
  }

  @Override
  public int onStartCommand(Intent intent, int flags, int id) {
    if (worker != null || intent == null) return START_NOT_STICKY;
    prefs = getSharedPreferences("lab", 0);
    external = intent.getBooleanExtra("external", false);
    prefs.edit().putInt("cascade", 1)
        .putStringSet("allowedApps", Collections.singleton("net.radarvpn.observer")).apply();
    worker =
        new Thread(
            () -> {
              try {
                go.Seq.setContext(getApplicationContext());
                Libv2ray.initCoreEnv(getFilesDir().getAbsolutePath(), "");
                runLab(intent.getIntExtra("port", 0));
              } catch (Exception error) {
                android.util.Log.e("RadarLab", "failed " + error.getClass().getSimpleName());
              } finally {
                stopSelf();
              }
            });
    worker.start();
    return START_NOT_STICKY;
  }

  // Production parser and route selector. Loopback mapping happens after selection
  // and before any core is started. Never accept an address or outbound from the host.
  JSONObject fixture(JSONObject row, int i, boolean russian) throws Exception {
    JSONObject x = MultiHopTest.server(russian ? "RU" : "DE", i);
    JSONObject node = x.getJSONObject("node");
    for (String k : new String[] {"port", "auth", "pbk", "flow"}) node.put(k, row.get(k));
    return x;
  }

  MultiHop manualPair(JSONArray nodes) throws Exception {
    JSONArray entered = new JSONArray();
    for (int i = 0; i < 2; i++) {
      JSONObject src = nodes.getJSONObject(i);
      String uri = "vless://" + src.getString("auth") + "@11.2.3." + (i+1) + ":"
          + src.getInt("port") + "?security=reality&type=tcp&sni=radar.test&sid=aba1&pbk="
          + src.getString("pbk") + "&flow=" + src.getString("flow");
      entered.put(Cascade.imported(uri));
    }
    String pin = Cascade.key(entered.getJSONObject(0), entered.getJSONObject(1));
    prefs.edit().putString("enc." + Cascade.STORE, Vault.seal(Cascade.STORE, entered.toString()))
        .putString("hopPair", pin).apply();
    JSONArray restored = new JSONArray(Vault.open(prefs, Cascade.STORE));
    for (int i = 0; i < 2; i++) {
      JSONObject row = restored.getJSONObject(i);
      JSONObject parsed = Cascade.imported(row.getString("manualUri"));
      if (!row.getString("id").equals(parsed.getString("id")) || MultiHop.eligible(parsed))
        throw new IOException();
      // Fixture-only measurements. The host permits loopback traffic exclusively.
      parsed.remove("localPending");
      parsed.remove("manualUri");
      restored.put(i, parsed.put("country", i == 0 ? "DE" : "FR").put("directFeed", true)
          .put("checked", Net.now()).put("tested", Net.now()).put("youtube", true).put("mbps", 1));
    }
    MultiHop result = MultiHop.fixed(restored.getJSONObject(0), restored.getJSONObject(1));
    if (!MultiHop.matches(result, MultiHop.MANUAL, MultiHop.filter(prefs, MultiHop.MANUAL)))
      throw new IOException();
    return result;
  }

  void attach(MultiHop pair) throws Exception {
    JSONArray obs = MultiHop.outbounds(pair, Net.route(pair));
    for (int i = 0; i < 2; i++)
      obs.getJSONObject(i).getJSONObject("settings").put("address", "127.0.0.1");
    password = UUID.randomUUID().toString();
    try (ServerSocket local = new ServerSocket(0, 1, InetAddress.getByName("127.0.0.1"))) {
      port = local.getLocalPort();
    }
    JSONObject socks = listener(port, password);
    socks.getJSONObject("settings").put("udp", true).put("ip", "127.0.0.1");
    JSONArray ins =
        new JSONArray()
            .put(socks)
            .put(
                new JSONObject()
                    .put("protocol", "tun")
                    .put("tag", "tun-in")
                    .put("settings", new JSONObject().put("name", "radar").put("mtu", 1500)));
    JSONObject config =
        new JSONObject()
            .put("log", new JSONObject().put("loglevel", "none"))
            .put("inbounds", ins)
            .put("outbounds", obs);
    tun = routes().establish();
    if (tun == null) throw new IOException();
    releaseGuard();
    core = Libv2ray.newCoreController(this);
    core.startLoop(config.toString(), tun.getFd());
    if (!core.getIsRunning()) throw new IOException();
    if (!external) checkRoutes();
    Direct.dns(port, password);
    if (external && !TunReadiness.ready(() -> stopped, Long.MAX_VALUE))
      throw new SocketTimeoutException();
  }

  void checkRoutes() throws Exception {
    ConnectivityManager cm = getSystemService(ConnectivityManager.class);
    for (int i = 0; i < 40; i++) {
      Network net = cm.getActiveNetwork();
      NetworkCapabilities cap = cm.getNetworkCapabilities(net);
      LinkProperties props = cm.getLinkProperties(net);
      if (cap != null && cap.hasTransport(NetworkCapabilities.TRANSPORT_VPN) && props != null) {
        boolean v4 = false, v6 = false;
        for (RouteInfo r : props.getRoutes()) {
          IpPrefix dst = r.getDestination();
          v4 |= dst.equals(new IpPrefix(InetAddress.getByName("192.0.2.44"), 32));
          v6 |= dst.equals(new IpPrefix(InetAddress.getByName("2001:db8::44"), 128));
        }
        if (v4 && v6) return;
      }
      Thread.sleep(100);
    }
    throw new IOException();
  }

  boolean transfer(String address, int sink, String digest, boolean expect) throws Exception {
    checkRoutes();
    try (Socket s = new Socket()) {
      s.connect(new InetSocketAddress(address, sink), expect ? 5500 : 1500);
      s.setSoTimeout(expect ? 6500 : 1500);
      s.getOutputStream()
          .write("GET /test HTTP/1.0\r\nHost: radar.test\r\n\r\n".getBytes("US-ASCII"));
      DataInputStream in = new DataInputStream(new BufferedInputStream(s.getInputStream()));
      String status = in.readLine();
      if (status == null) throw new EOFException();
      if (!expect || !status.contains(" 200 ")) throw new IllegalStateException();
      for (int i = 0; i < 32; i++) {
        String header = in.readLine();
        if (header == null) throw new EOFException();
        if (header.isEmpty()) break;
      }
      byte[] data = new byte[524288];
      in.readFully(data);
      byte[] sha = MessageDigest.getInstance("SHA-256").digest(data);
      if (!android.util.Base64.encodeToString(sha, android.util.Base64.NO_WRAP).equals(digest))
        throw new IllegalStateException();
      return true;
    } catch (IOException e) {
      if (expect) throw e;
      return false;
    }
  }

  void runLab(int control) throws Exception {
    try (Socket ctrl = new Socket()) {
      ctrl.connect(new InetSocketAddress("127.0.0.1", control), 3000);
      ctrl.setSoTimeout(30000);
      BufferedReader in = new BufferedReader(new InputStreamReader(ctrl.getInputStream(), "UTF-8"));
      PrintWriter out = new PrintWriter(ctrl.getOutputStream(), true);
      out.println("ready");
      String message;
      MultiHop current = null;
      List<JSONObject> routes = Collections.emptyList();
      Set<String> failed = new HashSet<>();
      int sink = 0, direction = 0;
      String digest = null;
      for (int step = 0; step < 24 && (message = in.readLine()) != null; step++) {
        String stage = "read";
        try {
          JSONObject cmd = new JSONObject(message);
          String action = cmd.getString("action");
          if (action.equals("stop")) return;
          if (action.equals("start")) {
            stage = "select";
            if (tun != null) clear();
            direction = cmd.getInt("direction");
            JSONArray nodes = cmd.getJSONArray("nodes");
            List<JSONObject> fixtures = new ArrayList<>();
            for (int i = 0; i < 4; i++)
              fixtures.add(fixture(nodes.getJSONObject(i), i + 1, i % 2 == direction - 1));
            prefs.edit().putInt("cascade", direction).apply();
            if (direction == MultiHop.MANUAL) {
              stage = "manual";
              current = manualPair(nodes);
              routes = Collections.singletonList(current);
            } else {
              routes = MultiHop.select(fixtures, direction, "DE", 0, false);
              current = (MultiHop) routes.get(0);
            }
            failed.clear();
            digest = cmd.getString("sha");
            sink = cmd.getInt("sink");
          } else if (action.equals("outage")) {
            stage = "down";
            if (!external) transfer("192.0.2.44", sink, digest, false);
            stage = "guard";
            clear();
            if (guard == null) throw new IOException();
            if (!external) {
              transfer("192.0.2.44", sink, digest, false);
              transfer("2001:db8::44", sink, digest, false);
            }
            out.println("blocked");
            continue;
          } else if (action.equals("retry") && direction == MultiHop.MANUAL) {
            stage = "pinned";
            if (guard == null || !MultiHop.replacements(current, routes, direction,
                prefs.getString("hopPair", ""), failed).isEmpty()) throw new IOException();
          } else if (action.equals("replace")) {
            stage = "replace";
            failed.add(current.getString("id"));
            boolean entry = cmd.getBoolean("entry");
            List<JSONObject> available = new ArrayList<>(routes);
            String id =
                entry ? current.entry.optString("id") : current.getString("id").split("/")[2];
            available.removeIf(
                x ->
                    entry
                        ? ((MultiHop) x).entry.optString("id").equals(id)
                        : x.optString("id").endsWith("/" + id));
            // Request just the original healthy leg plus its replacement.
            if (entry) available.removeIf(x -> !x.optString("id").endsWith("/s2"));
            else available.removeIf(x -> !((MultiHop) x).entry.optString("id").equals("s3"));
            current =
                (MultiHop)
                    MultiHop.replacements(current, available, direction, "DE", failed).get(0);
          } else throw new IOException();
          stage = "attach";
          attach(current);
          if (!external) {
            stage = "v4";
            transfer("192.0.2.44", sink, digest, true);
            stage = "v6";
            transfer("2001:db8::44", sink, digest, true);
          }
          out.println("passed");
        } catch (Exception error) {
          out.println(
              "failed "
                  + stage
                  + " "
                  + error.getClass().getSimpleName()
                  + " "
                  + (error.getStackTrace().length == 0 ? -1 : error.getStackTrace()[0].getLineNumber()));
          return;
        }
      }
    }
  }
}

// VPN owner is outside the VPN. Probe only the local TUN addresses. Connecting
// a UDP socket selects a source, without sending a packet or relying on DNS.
final class TunReadiness {
  static final String V4 = "172.28.8.2";
  static final String V6 = "fd52:ab01:23::2";

  private static boolean selected(InetAddress address) throws IOException {
    try (DatagramSocket probe = new DatagramSocket()) {
      probe.connect(new InetSocketAddress(address, 53));
      return address.equals(probe.getLocalAddress());
    }
  }

  static int sample() {
    try {
      InetAddress v4 = InetAddress.getByName(V4), v6 = InetAddress.getByName(V6);
      NetworkInterface nic = NetworkInterface.getByInetAddress(v4);
      if (nic != null && nic.isUp() && Collections.list(nic.getInetAddresses()).contains(v6)
          && selected(v4) && selected(v6)) return nic.getIndex();
    } catch (IOException | RuntimeException unavailable) {
      // Android can withdraw the guard interface during enumeration.
    }
    return -1;
  }

  interface Clock {
    long now();
    void sleep(long ms) throws InterruptedException;
  }

  static boolean await(java.util.function.IntSupplier sample, java.util.function.BooleanSupplier stopped,
      Clock clock, long deadline) throws InterruptedException {
    int previous = -1;
    for (int i = 0; i < 40; i++) {
      if (stopped.getAsBoolean() || Thread.currentThread().isInterrupted())
        throw new InterruptedException();
      if (clock.now() >= deadline) return false;
      int current = sample.getAsInt();
      if (stopped.getAsBoolean() || Thread.currentThread().isInterrupted())
        throw new InterruptedException();
      long left = deadline - clock.now();
      if (left <= 0) return false;
      if (current > 0 && current == previous) return true;
      previous = current;
      if (i < 39) clock.sleep(Math.min(left, 100));
    }
    return false;
  }

  static boolean ready(java.util.function.BooleanSupplier stopped, long deadline)
      throws InterruptedException {
    return await(TunReadiness::sample, stopped, new Clock() {
      public long now() { return SystemClock.elapsedRealtime(); }
      public void sleep(long ms) throws InterruptedException { Thread.sleep(ms); }
    }, Math.min(deadline, SystemClock.elapsedRealtime() + 4000));
  }
}
