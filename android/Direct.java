package net.radarvpn.tv;

import android.content.*;
import android.net.Uri;
import java.io.*;
import java.net.*;
import java.security.MessageDigest;
import java.util.*;
import java.util.concurrent.*;
import javax.net.ssl.HttpsURLConnection;
import org.json.*;

/** Device-only public subscription. Unchecked rows never leave this class or enter the UI. */
final class Direct {
  static final String ROOT =
      "https://raw.githubusercontent.com/nikita29a/FreeProxyList/main/mirror/";

  static String param(Uri u, String key, String fallback) throws IOException {
    String s = u.getQueryParameter(key);
    if (s == null || s.isEmpty()) return fallback;
    if (s.length() > 256 || s.matches("(?s).*\\p{Cntrl}.*")) throw new IOException();
    return s;
  }

  static void publicAddress(String host) throws IOException {
    if (!host.matches("[0-9]{1,3}(\\.[0-9]{1,3}){3}")) throw new IOException();
    InetAddress addr = InetAddress.getByName(host);
    int a = addr.getAddress()[0] & 255, b = addr.getAddress()[1] & 255;
    if (!addr.getHostAddress().equals(host)
        || a == 0
        || a >= 224
        || a == 100 && b >= 64 && b <= 127
        || a == 198 && (b == 18 || b == 19 || b == 51)
        || a == 192 && (b == 0 || b == 88)
        || a == 203 && b == 0
        || addr.isSiteLocalAddress()
        || addr.isLinkLocalAddress()
        || addr.isLoopbackAddress()) throw new IOException();
  }

  static JSONObject parse(String line) throws Exception {
    if (line.length() > 4096 || !line.startsWith("vless://")) throw new IOException();
    Uri u = Uri.parse(line);
    String host = u.getHost(), id = u.getUserInfo();
    if (host == null
        || !host.matches("[0-9]{1,3}(\\.[0-9]{1,3}){3}")
        || id == null
        || !UUID.fromString(id).toString().equalsIgnoreCase(id)
        || u.getPort() < 1
        || u.getPort() > 65535) throw new IOException();
    publicAddress(host);
    String security = param(u, "security", ""),
        type = param(u, "type", "tcp"),
        sni = param(u, "sni", "");
    if (!sni.matches("[a-zA-Z0-9.-]{1,253}")
        || !type.matches("tcp|raw|ws|grpc")
        || !security.matches("reality|tls")
        || !param(u, "encryption", "none").equals("none")
        || !param(u, "allowInsecure", "0").matches("0|false")
        || !param(u, "insecure", "0").matches("0|false")) throw new IOException();
    JSONObject n =
        new JSONObject()
            .put("proto", "vless")
            .put("auth", id)
            .put("host", host)
            .put("port", u.getPort())
            .put("security", security)
            .put("network", type)
            .put("sni", sni);
    if (security.equals("reality")) {
      String pk = param(u, "pbk", ""), sid = param(u, "sid", "");
      if (!pk.matches("[A-Za-z0-9_-]{43}") || !sid.matches("([a-fA-F0-9]{2}){0,8}"))
        throw new IOException();
      n.put("pbk", pk).put("sid", sid);
    }
    String flow = param(u, "flow", "");
    if (!flow.isEmpty()) {
      if (!flow.matches("xtls-rprx-vision(-udp443)?") || !type.matches("tcp|raw"))
        throw new IOException();
      n.put("flow", flow);
    }
    if (type.equals("ws")) {
      String domain = param(u, "host", sni), path = param(u, "path", "/");
      if (!domain.matches("[a-zA-Z0-9.-]{1,253}") || !path.startsWith("/")) throw new IOException();
      n.put("wsHost", domain).put("path", path);
    }
    if (type.equals("grpc")) n.put("service", param(u, "serviceName", ""));
    byte[] hash = MessageDigest.getInstance("SHA-256").digest(n.toString().getBytes("UTF-8"));
    return new JSONObject()
        .put("node", n)
        .put("id", UUID.nameUUIDFromBytes(hash).toString())
        .put("localPending", true);
  }

  // Require an answer from 1.1.1.1 via Xray's authenticated local SOCKS UDP relay.
  static void dns(int port, String password) throws Exception {
    InetAddress loop = InetAddress.getByName("127.0.0.1");
    try (Socket control = new Socket()) {
      control.connect(new InetSocketAddress(loop, port), 1500);
      control.setSoTimeout(2000);
      DataInputStream in = new DataInputStream(control.getInputStream());
      DataOutputStream out = new DataOutputStream(control.getOutputStream());
      out.write(new byte[] {5, 1, 2});
      if (in.readUnsignedShort() != 1282) throw new IOException();
      out.writeByte(1);
      out.writeByte(5);
      out.writeBytes("radar");
      out.writeByte(password.length());
      out.writeBytes(password);
      if (in.readUnsignedShort() != 256) throw new IOException();
      out.write(new byte[] {5, 3, 0, 1, 0, 0, 0, 0, 0, 0});
      if (in.readInt() != 0x05000001) throw new IOException();
      int bound = in.readInt(), relay = in.readUnsignedShort();
      if ((bound != 0 && bound != 0x7f000001) || relay < 1024) throw new IOException();
      try (DatagramSocket s = new DatagramSocket(0, loop)) {
        s.connect(loop, relay);
        s.setSoTimeout(1600);
        byte[] query = {
          0, 0, 0, 1, 1, 1, 1, 1, 0, 53, 0, 0, 1, 0, 0, 1, 0, 0, 0, 0, 0, 0, 3, 119, 119, 119, 7,
          121, 111, 117, 116, 117, 98, 101, 3, 99, 111, 109, 0, 0, 1, 0, 1
        };
        byte[] id = new byte[2];
        new java.security.SecureRandom().nextBytes(id);
        query[10] = id[0];
        query[11] = id[1];
        s.send(new DatagramPacket(query, query.length));
        byte[] answer = new byte[2048];
        DatagramPacket packet = new DatagramPacket(answer, answer.length);
        s.receive(packet);
        if (packet.getLength() < query.length
            || (answer[12] & 128) == 0
            || (answer[13] & 15) != 0
            || (answer[16] == 0 && answer[17] == 0)) throw new IOException();
        for (int i = 0; i < 12; i++) if (query[i] != answer[i]) throw new IOException();
      }
    }
  }

  private static final java.util.regex.Pattern RU_LABEL =
      java.util.regex.Pattern.compile(
          "🇷🇺|(?:^|[^\\p{L}\\p{N}])(?:ru|rus|russia|russian"
              + " federation|россия|москва|moscow)(?:$|[^\\p{L}\\p{N}])",
          java.util.regex.Pattern.CASE_INSENSITIVE | java.util.regex.Pattern.UNICODE_CASE);

  // The fragment can only change the probe queue. Device.measure must observe loc=RU.
  static boolean ruHint(String line) {
    int start = line.indexOf('#') + 1;
    if (start == 0 || line.length() > 4096 || !line.startsWith("vless://")) return false;
    try {
      String label = line.substring(start, Math.min(line.length(), start + 512));
      return RU_LABEL.matcher(URLDecoder.decode(label, "UTF-8")).find();
    } catch (IllegalArgumentException | UnsupportedEncodingException invalid) {
      return false;
    }
  }

  // Same fixed public sources as backend.discovery.RU_FEEDS. A filename is not
  // evidence of country. Every candidate must pass Device.measure with wanted=RU.
  private static final String[] RU_FEEDS = {
    "https://raw.githubusercontent.com/0xRadikal/Free-v2ray-Configs/main/Countries/Russia.txt",
    "https://raw.githubusercontent.com/megaworld12345/cxua-proxy/main/Russia.txt"
  };

  static List<JSONObject> read(int index) throws Exception {
    return read(ROOT + index + ".txt", false, false);
  }

  private static List<JSONObject> read(String url, boolean russian, boolean dedicated)
      throws Exception {
    Device.checkCancelled();
    HttpsURLConnection conn = (HttpsURLConnection) new URL(url).openConnection();
    conn.setInstanceFollowRedirects(false);
    conn.setUseCaches(false);
    conn.setConnectTimeout(5000);
    conn.setReadTimeout(7000);
    LinkedHashMap<String, JSONObject> pool = new LinkedHashMap<>();
    long until = android.os.SystemClock.elapsedRealtime() + 12000;
    try {
      if (conn.getResponseCode() != 200) throw new IOException();
      // Static lists only. Do not ingest metered or expiring offers in this path.
      if (dedicated && conn.getHeaderField("Subscription-Userinfo") != null)
        throw new IOException();
      int byteLimit = dedicated ? 131072 : 2800000;
      try (BufferedInputStream in = new BufferedInputStream(conn.getInputStream())) {
        ByteArrayOutputStream line = new ByteArrayOutputStream();
        for (int i = 0; i < byteLimit && pool.size() < (russian ? 24 : 320); i++) {
          if ((i & 8191) == 0) {
            Device.checkCancelled();
            if (android.os.SystemClock.elapsedRealtime() > until) break;
          }
          int c = in.read();
          if (c < 0 || c == 10) {
            if (line.size() <= 4096)
              try {
                String row = line.toString("UTF-8").trim();
                if (!russian || dedicated || ruHint(row)) {
                  JSONObject n = parse(row);
                  if (!russian || cascadeTransport(n))
                    pool.putIfAbsent(russian ? n.getJSONObject("node").getString("host")
                        : n.getString("id"), n);
                }
              } catch (Exception ignored) {
              }
            line.reset();
            if (c < 0) break;
          } else if (line.size() <= 4096) line.write(c);
        }
      }
    } finally {
      conn.disconnect();
    }
    List<JSONObject> list = new ArrayList<>(pool.values());
    Collections.shuffle(list);
    list.sort(
        (x, y) ->
            Boolean.compare(
                !x.optJSONObject("node").optString("security").equals("reality"),
                !y.optJSONObject("node").optString("security").equals("reality")));
    return list;
  }

  private static boolean cascadeTransport(JSONObject row) {
    JSONObject node = row.optJSONObject("node");
    return node != null && node.optString("network").matches("tcp|raw")
        && node.optString("flow").matches("(|xtls-rprx-vision)");
  }

  // Keep the existing 24-host probe budget. Alternate sources before reusing one.
  static List<JSONObject> interleave(List<List<JSONObject>> sources) throws JSONException {
    Map<String, JSONObject> chosen = new LinkedHashMap<>();
    for (int i = 0; i < 24; i++) {
      for (List<JSONObject> source : sources) {
        if (i >= source.size()) continue;
        JSONObject row = source.get(i);
        if (!row.optBoolean("localPending") || !cascadeTransport(row)) continue;
        String host = row.getJSONObject("node").getString("host");
        chosen.putIfAbsent(host, row.put("wanted", "RU"));
        if (chosen.size() == 24) return new ArrayList<>(chosen.values());
      }
    }
    return new ArrayList<>(chosen.values());
  }

  private static List<JSONObject> russianCandidates() throws Exception {
    long until = android.os.SystemClock.elapsedRealtime() + 12000;
    ExecutorService workers = Executors.newFixedThreadPool(3);
    CompletionService<List<JSONObject>> jobs = new ExecutorCompletionService<>(workers);
    List<List<JSONObject>> sources = new ArrayList<>();
    try {
      for (String url : RU_FEEDS) jobs.submit(() -> read(url, true, true));
      jobs.submit(() -> {
        for (int i = 1; i <= 2; i++) {
          Device.checkCancelled();
          try {
            List<JSONObject> rows = read(ROOT + i + ".txt", true, false);
            if (!rows.isEmpty()) return rows;
          } catch (IOException unavailable) {
            // Try the other mirror within the same time budget.
          }
        }
        return Collections.emptyList();
      });
      for (int i = 0; i <= RU_FEEDS.length; i++) {
        Device.checkCancelled();
        long left = until - android.os.SystemClock.elapsedRealtime();
        Future<List<JSONObject>> job = jobs.poll(Math.max(0, left), TimeUnit.MILLISECONDS);
        if (job == null) break;
        try {
          List<JSONObject> rows = job.get();
          if (!rows.isEmpty()) {
            sources.add(rows);
            until = Math.min(until, android.os.SystemClock.elapsedRealtime() + 1800);
          }
        } catch (ExecutionException unavailable) {
          // Independent sources, no credentials or URLs in diagnostics.
        }
      }
    } finally {
      workers.shutdownNow();
    }
    Device.checkCancelled();
    return interleave(sources);
  }

  private static final String RU_CACHE = "cascade.ru";

  static void supplement(Context ctx, List<JSONObject> pool, boolean allowProbe) throws Exception {
    SharedPreferences p = ctx.getSharedPreferences("radar", 0);
    if (!p.getBoolean("consent5", false)) return;
    int before = pool.size();
    try {
      String sealed = Vault.open(p, RU_CACHE);
      if (sealed != null) {
        JSONArray saved = new JSONArray(sealed);
        for (int i = 0; i < saved.length(); i++) {
          JSONObject row = saved.getJSONObject(i);
          if (row.optBoolean("directFeed")
              && "RU".equals(row.optString("country"))
              && MultiHop.eligible(row)) pool.add(row);
        }
        if (pool.size() == before) p.edit().remove("enc." + RU_CACHE).apply();
      }
    } catch (Exception invalid) {
      p.edit().remove("enc." + RU_CACHE).apply();
    }
    if (!allowProbe || pool.size() != before || !(ctx instanceof Tunnel)) return;
    Tunnel service = (Tunnel) ctx;
    if (!service.beginSupplement()) return;
    if (!Tunnel.active) Tunnel.state = "Поиск российских узлов";
    List<JSONObject> pending = russianCandidates();
    android.util.Log.i("RadarTest", "cascade_candidates=" + pending.size());
    if (pending.isEmpty()) return;
    Device.checkCancelled();
    if (!Tunnel.active) Tunnel.state = "Проверка российского узла";
    List<JSONObject> verified;
    try {
      String ip = Net.ip(Net.read(Net.TRACE, 16384));
      verified =
          Device.rank(ctx, pending, ip, p.getInt("mode", 0), Collections.emptySet(), 2, true);
    } catch (IOException unavailable) {
      return;
    }
    verified.removeIf(row -> !MultiHop.eligible(row) || !"RU".equals(row.optString("country")));
    android.util.Log.i("RadarTest", "cascade_ru_verified=" + verified.size());
    if (verified.isEmpty()) return;
    pool.addAll(verified);
    try {
      p.edit()
          .putString("enc." + RU_CACHE, Vault.seal(RU_CACHE, new JSONArray(verified).toString()))
          .apply();
    } catch (Exception ignored) {
    }
  }

  static List<JSONObject> load(Context ctx, String filter, boolean all) throws Exception {
    return load(ctx, filter, all, Collections.emptySet());
  }

  static List<JSONObject> load(Context ctx, String filter, boolean all, Set<String> skip)
      throws Exception {
    SharedPreferences p = ctx.getSharedPreferences("radar", 0);
    int mode = p.getInt("mode", 0);
    List<JSONObject> list = new ArrayList<>();
    try {
      String cache = Vault.open(p, "direct");
      if (cache != null) {
        JSONArray saved = new JSONArray(cache);
        for (int i = 0; i < saved.length(); i++) {
          JSONObject x = saved.getJSONObject(i);
          if (Net.valid(x)
              && !skip.contains(x.optString("id"))
              && (filter.isEmpty() || filter.equals(x.optString("country")))) list.add(x);
        }
      }
    } catch (Exception ignored) {
    }
    if (!list.isEmpty() && !all) {
      android.util.Log.i("RadarTest", "direct_cache_candidates=" + list.size());
      return list;
    }
    if (!p.getBoolean("consent5", false))
      throw new Net.Failure("Сначала подтверди проверку публичных VPN");
    if (Tunnel.busy && !Tunnel.active) Tunnel.state = "Получение бесплатной подписки";
    List<JSONObject> raw = new ArrayList<>();
    for (int i = 1; i <= 2 && raw.isEmpty(); i++) {
      try {
        raw = read(i);
        raw.removeIf(x -> skip.contains(x.optString("id")));
      } catch (IOException unavailable) {
      }
    }
    if (raw.isEmpty() && list.isEmpty()) throw new Net.Failure("Публичная подписка недоступна");
    go.Seq.setContext(ctx.getApplicationContext());
    libv2ray.Libv2ray.initCoreEnv(ctx.getFilesDir().getAbsolutePath(), "");
    String ip = Net.ip(Net.read(Net.TRACE, 16384));
    for (JSONObject x : raw) x.put("wanted", filter);
    if (Tunnel.busy && !Tunnel.active) Tunnel.state = "Проверка серверов на устройстве";
    List<JSONObject> good = Device.rank(ctx, raw, ip, mode, skip, all ? 6 : 2, Tunnel.busy);
    if (!good.isEmpty()) {
      try {
        p.edit()
            .putString("enc.direct", Vault.seal("direct", new JSONArray(good).toString()))
            .apply();
      } catch (Exception ignored) {
      }
      android.util.Log.i("RadarTest", "direct_verified=" + good.size());
      return good;
    }
    if (!list.isEmpty()) return list;
    throw new Net.Failure(
        filter.isEmpty()
            ? "В подписке нет доступных серверов"
            : "Нет серверов " + filter + " · выбери другую страну");
  }
}
