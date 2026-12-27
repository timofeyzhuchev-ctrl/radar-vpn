package net.radarvpn.tv;

import android.content.*;
import android.net.*;
import java.io.*;
import java.net.*;
import java.util.*;
import javax.net.ssl.*;
import org.json.*;

final class Net {
  static final String PRIMARY = "https://radar-vpn-hub.onrender.com", ALT = "";
  static final String TRACE = "https://www.cloudflare.com/cdn-cgi/trace",
      YT = "https://www.youtube.com/generate_204";
  static final String[] modes = {"Авто", "Скорость", "Мин. пинг", "YouTube 4K", "Стабильность"};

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
    c.setConnectTimeout(8000);
    c.setReadTimeout(17000);
    c.setUseCaches(false);
    c.setInstanceFollowRedirects(false);
    try (InputStream in = c.getInputStream()) {
      ByteArrayOutputStream o = new ByteArrayOutputStream();
      byte[] b = new byte[8192];
      int n;
      while ((n = in.read(b)) != -1) {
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
        && x.optBoolean("youtube")
        && x.optDouble("mbps", 0) > 0
        && (exp == 0 || exp > now())
        && x.has("node");
  }

  static List<JSONObject> fetch(Context ctx) throws Exception {
    SharedPreferences p = ctx.getSharedPreferences("radar", 0);
    String data = null;
    for (String url : new String[] {PRIMARY, ALT, PRIMARY}) {
      if (url.isEmpty()) continue;
      try {
        data = read(url + "/v1/servers", 1000000);
        new JSONObject(data).getJSONArray("servers");
        break;
      } catch (Exception ignored) {
        data = null;
      }
    }
    if (data == null) {
      data = p.getString("cache", null);
      if (data == null) throw new Failure("API недоступен. Повтори через минуту");
    } else p.edit().putString("cache", data).apply();
    JSONObject r = new JSONObject(data);
    JSONArray a = r.getJSONArray("servers");
    List<JSONObject> list = new ArrayList<>();
    for (int i = 0; i < a.length(); i++)
      if (valid(a.getJSONObject(i))) list.add(a.getJSONObject(i));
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
    if (mode == 1) return speed;
    if (mode == 2) return -lat;
    double loss = x.optDouble("dnsLoss", 0.5);
    if (mode == 4) return h + st - loss;
    double lifetime =
        x.optLong("expires") == 0 ? .5 : Math.min(1, (x.optLong("expires") - now()) / 3600.);
    return Math.log1p(speed) * 12
        + 1500 / (lat + 40)
        + 17 * st
        - 25 * loss
        + 14 * h
        + 3 * lifetime
        + (mode == 3 && speed >= 25 ? 100 : 0);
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
