package net.radarvpn.observer;

import android.app.Activity;
import android.net.*;
import android.os.*;
import android.util.Base64;
import java.io.*;
import java.net.*;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.*;
import java.util.concurrent.*;
import org.json.JSONObject;

/** Disposable emulator only. No shared UID, VPN permission, proxy, keys or RADAR code. */
public final class Observer extends Activity {
  private String phase = "control";
  private final ExecutorService workers = Executors.newFixedThreadPool(6);
  private static final String[] SINKS = {"192.0.2.44", "2001:db8::44"};
  private static final String[] RESOLVERS = {"192.0.2.53", "2001:db8::53"};

  @Override public void onCreate(Bundle state) {
    super.onCreate(state);
    if (!Build.HARDWARE.matches("ranchu|goldfish")) {
      finish();
      return;
    }
    int port = getIntent().getIntExtra("port", 0);
    new Thread(() -> {
      // Keep control outside the IP stack. Android can destroy existing UID
      // TCP sockets when switching this app from the base network to a VPN.
      try (LocalSocket control = new LocalSocket()) {
        control.connect(new LocalSocketAddress("radar-observer-" + port));
        control.setSoTimeout(65000);
        BufferedReader in = new BufferedReader(new InputStreamReader(control.getInputStream(), "UTF-8"));
        PrintWriter out = new PrintWriter(control.getOutputStream(), true);
        out.println("uid " + android.os.Process.myUid());
        for (int i = 0; i < 32; i++) {
          String line = in.readLine();
          if (line == null || line.length() > 256) return;
          JSONObject op = new JSONObject(line);
          String action = op.getString("action");
          phase = action;
          try {
            if ("begin".equals(action) || "end".equals(action)) {
              marker(action, op.getInt("port"));
              out.println(action);
              if ("end".equals(action)) return;
            } else if ("live".equals(action) || "blocked".equals(action)) {
              check(op.getInt("port"), op.getString("sha"), "live".equals(action));
              out.println(action);
            } else return;
          } catch (Exception e) {
            Throwable why = e.getCause() == null ? e : e.getCause();
            // Binder exceptions can have no Java frames. Never report live payloads.
            out.println("failed " + phase + " " + why.getClass().getSimpleName());
            return;
          }
        }
      } catch (Exception e) {
        android.util.Log.e("RadarLab", "observer control " + e.getClass().getSimpleName());
      } finally {
        workers.shutdownNow();
        runOnUiThread(this::finish);
      }
    }, "route-observer").start();
  }

  // Two positive controls bracket the checks on the emulator NIC. No Internet destination.
  private void marker(String action, int port) throws Exception {
    byte[] tag = ("RADAR-LAB-NIC-" + action).getBytes(StandardCharsets.US_ASCII);
    try (DatagramSocket s = new DatagramSocket()) {
      s.connect(InetAddress.getByName("10.0.2.2"), port);
      s.send(new DatagramPacket(tag, tag.length));
    }
  }

  // A connected UDP socket selects an address without sending a packet.
  // Never bind to a VPN network: the normal UID policy must choose the TUN.
  private boolean usesTun(String target, String source) throws IOException {
    try (DatagramSocket probe = new DatagramSocket()) {
      probe.connect(new InetSocketAddress(target, 53));
      return probe.getLocalAddress().equals(InetAddress.getByName(source));
    } catch (SocketException | UncheckedIOException pending) {
      return false;
    }
  }

  private void requireVpn(boolean immediate) throws Exception {
    ConnectivityManager manager = getSystemService(ConnectivityManager.class);
    for (int i = 0; i < (immediate ? 1 : 40); i++) {
      Network n = manager.getActiveNetwork();
      NetworkCapabilities cap = manager.getNetworkCapabilities(n);
      LinkProperties props = manager.getLinkProperties(n);
      if (props != null && cap != null && cap.hasTransport(NetworkCapabilities.TRANSPORT_VPN)
          && props.getDnsServers().contains(InetAddress.getByName("1.1.1.1"))) {
        boolean v4 = false, v6 = false;
        for (RouteInfo r : props.getRoutes()) {
          if (!r.isDefaultRoute()) continue;
          v4 |= r.getDestination().getAddress() instanceof Inet4Address;
          v6 |= r.getDestination().getAddress() instanceof Inet6Address;
        }
        if (v4 && v6) {
          phase = "route-ipv4";
          if (usesTun(RESOLVERS[0], "172.28.8.2")) {
            phase = "route-ipv6";
            if (usesTun(RESOLVERS[1], "fd52:ab01:23::2")) return;
          }
        }
      }
      if (!immediate) Thread.sleep(100);
    }
    throw new IllegalStateException();
  }

  private void check(int port, String sha, boolean live) throws Exception {
    phase = "routes-before";
    // On a live route the very first independent packets must succeed.
    // No route polling, source selection or retries before these requests.
    if (!live) requireVpn(false);
    phase = "requests";
    List<Callable<Boolean>> tasks = new ArrayList<>();
    for (String dst : SINKS) tasks.add(() -> http(dst, port, sha, live));
    for (String dst : RESOLVERS) {
      tasks.add(() -> dns(dst, false, live));
      tasks.add(() -> dns(dst, true, live));
    }
    String[] names = {"http4", "http6", "udp4", "tcp4", "udp6", "tcp6"};
    StringBuilder failures = new StringBuilder();
    int i = 0;
    for (Future<Boolean> f : workers.invokeAll(tasks, live ? 12 : 5, TimeUnit.SECONDS)) {
      try {
        if (!f.get()) failures.append(names[i]).append("-content ");
      } catch (ExecutionException | CancellationException e) {
        Throwable why = e.getCause() == null ? e : e.getCause();
        failures.append(names[i]).append("-").append(why.getClass().getSimpleName());
        if (why.getCause() instanceof android.system.ErrnoException)
          failures.append("-errno").append(((android.system.ErrnoException) why.getCause()).errno);
        failures.append(" ");
      }
      i++;
    }
    if (failures.length() > 0) {
      phase = failures.toString();
      throw new IOException();
    }
    phase = "routes-after";
    requireVpn(true);
  }

  private boolean http(String dst, int port, String sha, boolean live) throws Exception {
    int ms = live ? 4800 : 1300;
    try (Socket s = new Socket()) {
      s.connect(new InetSocketAddress(dst, port), ms);
      s.setSoTimeout(ms);
      s.getOutputStream().write("GET /test HTTP/1.0\r\nHost: radar.test\r\n\r\n".getBytes("US-ASCII"));
      DataInputStream in = new DataInputStream(new BufferedInputStream(s.getInputStream()));
      if (!live) return in.read() == -1;
      String status = in.readLine();
      if (status == null || !status.contains(" 200 ")) return false;
      for (int i = 0; i < 32; i++) {
        String header = in.readLine();
        if (header == null) return false;
        if (header.isEmpty()) break;
      }
      byte[] body = new byte[524288];
      in.readFully(body);
      return sha.equals(Base64.encodeToString(MessageDigest.getInstance("SHA-256").digest(body), Base64.NO_WRAP));
    } catch (IOException e) {
      if (live) throw e;
      return true;
    }
  }

  private boolean dns(String dst, boolean tcp, boolean live) throws Exception {
    int ms = live ? 4800 : 1300;
    byte[] q = {42, 0, 1, 0, 0, 1, 0, 0, 0, 0, 0, 0, 5, 'r','a','d','a','r',
                4, 't','e','s','t', 0, 0, 1, 0, 1};
    q[1] = (byte) ((tcp ? 2 : 0) + (dst.contains(":") ? 1 : 0));
    byte[] answer = new byte[q.length + 16];
    InetSocketAddress address = new InetSocketAddress(dst, 53);
    try {
      if (tcp) {
        try (Socket s = new Socket()) {
          s.connect(address, ms);
          s.setSoTimeout(ms);
          DataOutputStream out = new DataOutputStream(s.getOutputStream());
          out.writeShort(q.length);
          out.write(q);
          DataInputStream in = new DataInputStream(s.getInputStream());
          if (!live) return in.read() == -1;
          if (in.readUnsignedShort() != answer.length) return false;
          in.readFully(answer);
        }
      } else {
        try (DatagramSocket s = new DatagramSocket()) {
          s.connect(address);
          s.setSoTimeout(ms);
          s.send(new DatagramPacket(q, q.length));
          DatagramPacket packet = new DatagramPacket(answer, answer.length);
          s.receive(packet);
          if (!live || packet.getLength() != answer.length) return false;
        }
      }
    } catch (IOException e) {
      if (live) throw e;
      return true;
    }
    byte[] expected = Arrays.copyOf(q, answer.length);
    expected[2] = (byte) 0x81;
    expected[3] = (byte) 0x80;
    expected[7] = 1;
    byte[] rr = {(byte) 0xc0,12,0,1,0,1,0,0,0,30,0,4,(byte) 192,0,2,1};
    System.arraycopy(rr,0,expected,q.length,rr.length);
    return Arrays.equals(answer, expected);
  }
}
