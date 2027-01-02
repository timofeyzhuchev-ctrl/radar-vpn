package net.radarvpn.tv;

import android.content.*;
import android.net.*;
import android.os.SystemClock;
import java.io.*;
import java.net.*;
import java.util.*;
import java.util.concurrent.*;
import javax.net.ssl.*;
import org.json.*;

final class Net {
  static final String PRIMARY = "https://radar-vpn-hub.onrender.com",
      ALT = "https://radar-vpn-reserve.onrender.com";
  static final String TRACE = "https://www.cloudflare.com/cdn-cgi/trace",
      YT = "https://www.youtube.com/generate_204";
  static final String[] modes = {
    "Авто",
    "Скорость",
    "Мин. пинг",
    "Видео 4K",
    "Макс. стабильность",
    "Игры",
    "Браузинг",
    "Экономия трафика"
  };

  static long now() {
    return System.currentTimeMillis() / 1000;
  }

  static class Failure extends IOException {
    Failure(String m) {
      super(m);
    }
  }

  static String read(String url, int max) throws Exception {
    HttpsURLConnection c = (HttpsURLConnection) new URL(url).openConnection();
    c.setConnectTimeout(5500);
    c.setReadTimeout(10000);
    c.setUseCaches(false);
    c.setInstanceFollowRedirects(false);
    try (InputStream in = c.getInputStream()) {
      ByteArrayOutputStream o = new ByteArrayOutputStream();
      byte[] b = new byte[8192];
      int n;
      long until = SystemClock.elapsedRealtime() + 12000;
      while ((n = in.read(b)) != -1) {
        Device.checkCancelled();
        if (SystemClock.elapsedRealtime() >= until) throw new SocketTimeoutException();
        if (o.size() + n > max) throw new IOException();
        o.write(b, 0, n);
      }
      return o.toString("UTF-8");
    } finally {
      c.disconnect();
    }
  }

  static String ip(String s) throws Failure {
    for (String l : s.split("\n"))
      if (l.startsWith("ip=") && l.substring(3).matches("[0-9a-fA-F.:]+")) return l.substring(3);
    throw new Failure("Не удалось определить IP");
  }

  static boolean valid(JSONObject x) {
    long exp = x.optLong("expires"), age = now() - x.optLong("checked");
    return age >= -90
        && age < 360
        && x.optString("country").matches("[A-Z]{2}")
        && x.optLong("remaining", -1) != 0
        && x.optBoolean("youtube")
        && x.optDouble("mbps", 0) > 0
        && (exp == 0 || exp > now())
        && x.has("node");
  }

  static void confirmCountry(String trace, JSONObject item) throws Failure {
    String expected = item.optString("country");
    for (String line : trace.split("\n"))
      if (line.trim().equals("loc=" + expected) && expected.matches("[A-Z]{2}")) return;
    throw new Failure("Страна выходного IP изменилась");
  }

  static List<JSONObject> fetch(Context ctx) throws Exception {
    return fetch(ctx, false, false);
  }

  static List<JSONObject> fetch(Context ctx, boolean request, boolean all) throws Exception {
    return fetch(ctx, request, all, false);
  }

  static List<JSONObject> fetch(Context ctx, boolean request, boolean all, boolean claim)
      throws Exception {
    SharedPreferences p = ctx.getSharedPreferences("radar", 0);
    int direction = MultiHop.direction(p);
    if (direction == MultiHop.MANUAL) return Cascade.resolve(ctx, p);
    if (direction != MultiHop.OFF) {
      // A chain never leases, claims or uses a personal credential, even on manual refresh.
      List<JSONObject> pool =
          p.getBoolean("directFeed", false)
              ? Direct.load(ctx, "", true)
              : publicList(ctx, "", true, true);
      String foreign = p.getString("hopCountry", "");
      if (p.getBoolean("consent5", false)
          && pool.stream()
              .noneMatch(x -> "RU".equals(x.optString("country")) && MultiHop.eligible(x))
          && pool.stream()
              .anyMatch(
                  x ->
                      !"RU".equals(x.optString("country"))
                          && (all || foreign.isEmpty() || foreign.equals(x.optString("country")))
                          && MultiHop.eligible(x))) {
        Direct.supplement(ctx, pool, !all && Tunnel.busy);
      }
      return MultiHop.select(pool, direction, foreign, MultiHop.mode(p), all);
    }
    String filter = all ? "" : p.getString("country", "");
    if (p.getBoolean("directFeed", false)) return Direct.load(ctx, filter, all);
    List<JSONObject> entries = new ArrayList<>();
    try {
      if (Access.paired(p)) entries.addAll(Access.privateList(p, claim));
      else entries.addAll(Profile.load(p, claim, filter));
    } catch (InterruptedException e) {
      throw e;
    } catch (Exception ex) {
      if (request) Tunnel.details = "Сервис подписок недоступен · публичный поиск";
    }
    boolean found = !entries.isEmpty();
    if (!filter.isEmpty()) entries.removeIf(x -> !filter.equals(x.optString("country")));
    if (!entries.isEmpty() && !all) return entries;
    try {
      List<JSONObject> publicEntries = publicList(ctx, filter);
      found |= !publicEntries.isEmpty();
      for (JSONObject x : publicEntries)
        if (filter.isEmpty() || filter.equals(x.optString("country"))) entries.add(x);
    } catch (Exception e) {
      if (entries.isEmpty() && !found) throw e;
    }
    if (entries.isEmpty())
      throw new Failure("Нет серверов " + filter + " · обнови список или выбери другую страну");
    return entries;
  }

  static List<JSONObject> publicList(Context ctx, String filter) throws Exception {
    return publicList(ctx, filter, false);
  }

  static List<JSONObject> publicList(Context ctx, String filter, boolean chain)
      throws Exception {
    return publicList(ctx, filter, chain, false);
  }

  private static List<JSONObject> publicList(Context ctx, String filter, boolean chain,
      boolean automaticChain) throws Exception {
    SharedPreferences p = ctx.getSharedPreferences("radar", 0);
    // Decrypt once, and only on the network worker. Never mix private
    // subscriptions with this public fallback.
    List<JSONObject> cached = new ArrayList<>();
    try {
      String data = Vault.open(p, "cache");
      if (data != null) cached = decode(data, p.getString("origin", PRIMARY));
    } catch (Exception ignored) {
    }
    boolean warm = !chain && cached.stream().anyMatch(row ->
        (filter.isEmpty() || filter.equals(row.optString("country")))
            && now() - row.optLong("checked") < 120);
    Device.checkCancelled();
    ExecutorService workers = Executors.newFixedThreadPool(2);
    CompletionService<List<JSONObject>> jobs = new ExecutorCompletionService<>(workers);
    Map<String, JSONObject> nodes = new LinkedHashMap<>();
    // On cold starts both free API workers can take tens of seconds to wake.
    // Give the public cache and direct feed a chance inside the first search.
    boolean fallback = p.getBoolean("consent5", false);
    long deadline = SystemClock.elapsedRealtime() + (warm ? 1200 : fallback ? 6000 : 16000);
    Failure error = null;
    Map<Future<List<JSONObject>>, String> pending = new HashMap<>();
    Set<String> missing = new HashSet<>();
    try {
      for (String api : new String[] {PRIMARY, ALT})
        pending.put(jobs.submit(() -> decode(read(api + "/v1/servers", 1000000), api)), api);
      for (int i = 0; i < 2; i++) {
        Future<List<JSONObject>> job =
            jobs.poll(Math.max(0, deadline - SystemClock.elapsedRealtime()), TimeUnit.MILLISECONDS);
        if (job == null) break;
        String source = pending.remove(job);
        try {
          for (JSONObject row : job.get()) {
            String id = row.getString("id");
            JSONObject old = nodes.get(id);
            if (old == null || row.optLong("checked") > old.optLong("checked")) nodes.put(id, row);
            if (!chain && (filter.isEmpty() || filter.equals(row.optString("country"))))
              deadline = Math.min(deadline, SystemClock.elapsedRealtime() + 350);
          }
        } catch (ExecutionException e) {
          Throwable cause = e.getCause();
          if (cause instanceof Failure) error = (Failure) cause;
          if (cause instanceof SocketTimeoutException || cause instanceof UnknownHostException
              || cause instanceof ConnectException || cause instanceof NoRouteToHostException)
            missing.add(source);
        }
      }
    } finally {
      workers.shutdownNow();
    }
    Device.checkCancelled();
    cached.removeIf(row -> !valid(row));
    if (automaticChain) {
      missing.addAll(pending.values());
      boolean offline = nodes.isEmpty();
      MultiHop.restoreMissing(nodes, cached, missing);
      if (offline && !nodes.isEmpty()) return new ArrayList<>(nodes.values());
    }
    if (!automaticChain && nodes.isEmpty() && !cached.isEmpty()
        && (filter.isEmpty() || cached.stream().anyMatch(row -> filter.equals(row.optString("country")))))
      return cached;
    if (!chain && !nodes.isEmpty() && !filter.isEmpty()
        && nodes.values().stream().noneMatch(row -> filter.equals(row.optString("country")))) {
      for (JSONObject row : cached)
        if (filter.equals(row.optString("country"))) nodes.putIfAbsent(row.getString("id"), row);
    }
    if (nodes.isEmpty() && error == null && !fallback) {
      try {
        for (JSONObject row : decode(read(PRIMARY + "/v1/servers", 1000000), PRIMARY))
          nodes.put(row.getString("id"), row);
      } catch (Failure e) {
        error = e;
      } catch (IOException | JSONException ignored) {
      }
    }
    if (!nodes.isEmpty()) {
      try {
        String data = new JSONObject().put("servers", new JSONArray(nodes.values())).toString();
        p.edit()
            .remove("cache")
            .putString("enc.cache", Vault.seal("cache", data))
            .putString("origin", "merged")
            .apply();
      } catch (Exception ignored) {
        p.edit().remove("cache").remove("enc.cache").apply();
      }
      return new ArrayList<>(nodes.values());
    }
    Device.checkCancelled();
    if (p.getBoolean("consent5", false)) return Direct.load(ctx, filter, chain);
    if (error != null) throw error;
    throw new Failure("Недоступны оба API · проверь сеть");
  }

  static List<JSONObject> decode(String data, String origin) throws Exception {
    JSONObject r = new JSONObject(data);
    JSONArray a = r.getJSONArray("servers");
    List<JSONObject> list = new ArrayList<>();
    for (int i = 0; i < a.length(); i++) {
      JSONObject row = a.getJSONObject(i);
      String source = "merged".equals(origin) ? row.optString("origin") : origin;
      if ((source.equals(PRIMARY) || source.equals(ALT))
          && valid(row)
          && !row.has("manualInput")
          && !row.has("manualUri")
          && !row.has("private")
          && !row.has("trial")
          && !row.has("lease")
          && !row.has("individual")
          && !row.optString("id").isEmpty()) list.add(row.put("origin", source));
    }
    if (list.isEmpty()) {
      if (a.length() > 0) throw new Failure("Срок подписки или проверки истёк");
      if (r.optString("stage").equals("sources") || r.optString("stage").equals("testing"))
        throw new Failure("Идёт проверка на сервере");
      if (r.optInt("sources") == 0) throw new Failure("Нет доступных источников");
      if (r.optString("stage").equals("error")) throw new Failure("Ошибка проверки на сервере");
      throw new Failure("Нет проверенных серверов · найдено " + r.optInt("found"));
    }
    return list;
  }

  static double score(JSONObject x, int mode) {
    double speed = x.optDouble("mbps", 0),
        lat = x.optDouble("latency", 5000),
        st = x.optDouble("stability", 0),
        h = x.optDouble("history", 0);
    double lifetime =
        x.optLong("expires") == 0 ? .5 : Math.min(1, (x.optLong("expires") - now()) / 3600.);
    double base = Ranking.value(mode, speed, lat, st, h, x.optDouble("dnsLoss", .5), lifetime);
    if (mode == 1 || mode == 2) return base;
    return base
        + x.optDouble("experience", 0)
        + (mode == 0 && x.optBoolean("recent") ? 6 : 0)
        - Math.min(250, x.optDouble("jitter", 0)) * (mode == 5 ? 1 : .04);
  }

  static JSONObject route(JSONObject x) throws Exception {
    JSONObject n = x.getJSONObject("node");
    if (!n.getString("proto").equals("wireguard")) return outbound(n);
    if (!x.has("lease") || x.optLong("expires") <= now() + 10) {
      String api = x.getString("origin"), id = x.getString("id");
      if ((!PRIMARY.equals(api) && !ALT.equals(api)) || !id.matches("[a-f0-9]{32}"))
        throw new IOException();
      com.wireguard.crypto.KeyPair pair = new com.wireguard.crypto.KeyPair();
      HttpsURLConnection c = (HttpsURLConnection) new URL(api + "/v1/lease/" + id).openConnection();
      c.setInstanceFollowRedirects(false);
      c.setConnectTimeout(7000);
      c.setReadTimeout(12000);
      c.setRequestMethod("POST");
      c.setDoOutput(true);
      c.setRequestProperty("Content-Type", "application/json");
      try {
        byte[] body =
            new JSONObject()
                .put("publicKey", pair.getPublicKey().toBase64())
                .toString()
                .getBytes("UTF-8");
        c.setFixedLengthStreamingMode(body.length);
        try (OutputStream out = c.getOutputStream()) {
          out.write(body);
        }
        try (InputStream in = c.getInputStream()) {
          ByteArrayOutputStream buf = new ByteArrayOutputStream();
          int ch;
          while ((ch = in.read()) != -1) {
            if (buf.size() >= 1024) throw new IOException();
            buf.write(ch);
          }
          JSONObject lease = new JSONObject(buf.toString("UTF-8"));
          String host = n.getString("host");
          if (!host.matches("[0-9.]{7,15}")
              || InetAddress.getByName(host).isSiteLocalAddress()
              || InetAddress.getByName(host).isLoopbackAddress()
              || InetAddress.getByName(host).isLinkLocalAddress()
              || lease.getLong("expires") <= now()) throw new IOException();
          JSONObject peer =
              new JSONObject()
                  .put("publicKey", n.getString("publicKey"))
                  .put("endpoint", host + ":" + n.getInt("port"))
                  .put("allowedIPs", new JSONArray().put("0.0.0.0/0"));
          JSONObject cfg =
              new JSONObject()
                  .put("address", new JSONArray().put(lease.getString("address")))
                  .put("secretKey", pair.getPrivateKey().toBase64())
                  .put("peers", new JSONArray().put(peer))
                  .put("mtu", 1280)
                  .put("noKernelTun", true);
          x.put("expires", lease.getLong("expires"))
              .put(
                  "lease",
                  new JSONObject()
                      .put("protocol", "wireguard")
                      .put("tag", "proxy")
                      .put("settings", cfg));
        }
      } finally {
        c.disconnect();
      }
    }
    return x.getJSONObject("lease");
  }

  static JSONObject outbound(JSONObject n) throws Exception {
    String proto = n.getString("proto"), host = n.getString("host"), secret = n.getString("auth");
    if (!host.matches("[0-9]{1,3}(\\.[0-9]{1,3}){3}")
        || !proto.matches("vless|trojan|vmess|shadowsocks|hysteria2")) throw new IOException();
    InetAddress a = InetAddress.getByName(host);
    if (a.isAnyLocalAddress()
        || a.isLoopbackAddress()
        || a.isLinkLocalAddress()
        || a.isSiteLocalAddress()
        || a.isMulticastAddress()) throw new IOException();
    JSONObject s = new JSONObject().put("address", host).put("port", n.getInt("port"));
    JSONObject ob = new JSONObject().put("protocol", proto).put("settings", s).put("tag", "proxy");
    if (proto.equals("shadowsocks")) {
      s.put("method", n.getString("method")).put("password", secret);
      return ob;
    }
    String sec = n.getString("security"), net = n.getString("network");
    if (!sec.matches("tls|reality") || !net.matches("tcp|raw|ws|grpc|hysteria"))
      throw new IOException();
    JSONObject tls = new JSONObject().put("serverName", n.getString("sni"));
    if (!net.equals("hysteria")) tls.put("fingerprint", "chrome");
    if (sec.equals("reality"))
      tls.put("publicKey", n.getString("pbk")).put("shortId", n.getString("sid"));
    JSONObject t =
        new JSONObject().put("network", net).put("security", sec).put(sec + "Settings", tls);
    if (net.equals("ws"))
      t.put(
          "wsSettings",
          new JSONObject().put("host", n.getString("wsHost")).put("path", n.getString("path")));
    if (net.equals("grpc"))
      t.put("grpcSettings", new JSONObject().put("serviceName", n.getString("service")));
    if (proto.equals("hysteria2")) {
      ob.put("protocol", "hysteria");
      s.put("version", 2);
      t.put("hysteriaSettings", new JSONObject().put("version", 2).put("auth", secret));
    } else if (proto.equals("trojan")) s.put("password", secret);
    else {
      s.put("id", secret);
      if (proto.equals("vmess")) s.put("security", "auto");
      else s.put("encryption", "none").put("flow", n.optString("flow"));
    }
    return ob.put("streamSettings", t);
  }

  static String country(JSONObject x) {
    String code = x.optString("country", "");
    if (!code.matches("[A-Z]{2}")) return "—";
    return flag(code);
  }

  static String flag(String code) {
    String f = "";
    for (char c : code.toCharArray()) f += new String(Character.toChars(127397 + c));
    return f + " " + new Locale("", code).getDisplayCountry(new Locale("ru"));
  }

  static String name(JSONObject x) {
    JSONObject n = x.optJSONObject("node");
    if (n == null) return "—";
    return n.optString("proto").toUpperCase(Locale.ROOT)
        + ("reality".equals(n.optString("security")) ? " Reality" : "");
  }
}
