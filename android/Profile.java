package net.radarvpn.tv;

import android.content.SharedPreferences;
import java.io.*;
import java.net.URL;
import java.util.*;
import javax.net.ssl.HttpsURLConnection;
import org.json.*;

/** Anonymous installation capability, unrelated to administrator/Telegram credentials. */
final class Profile {
  private static final String KEY = "installation", CACHE = "individual";

  static synchronized String identity(SharedPreferences p) throws Exception {
    String token = Vault.open(p, KEY);
    if (token == null) {
      token = UUID.randomUUID().toString() + UUID.randomUUID().toString();
      if (!p.edit().putString("enc." + KEY, Vault.seal(KEY, token)).commit())
        throw new IOException();
    }
    if (!token.matches("[a-f0-9-]{72}")) throw new IOException();
    return token;
  }

  static volatile String note = "";

  static String summary(SharedPreferences p) {
    long until = p.getLong("profileUntil", 0), left = p.getLong("profileBytes", -1);
    if (until > 0 && (until <= Net.now() || left == 0))
      return (left == 0 ? "Трафик закончился" : "Срок подписки истёк") + " · доступен новый поиск";
    if (until <= 0) return note;
    long m = (until - Net.now() + 59) / 60;
    return "Пробный доступ · "
        + (m >= 60 ? m / 60 + " ч " : "")
        + m % 60
        + " мин"
        + (left < 0 ? "" : String.format(Locale.US, " · %.1f МБ", left / 1048576.0));
  }

  private static JSONObject call(String key, boolean claim, String country) throws Exception {
    HttpsURLConnection c =
        (HttpsURLConnection) new URL(Net.PRIMARY + "/v2/access").openConnection();
    c.setConnectTimeout(4000);
    c.setReadTimeout(claim ? 14000 : 5500);
    c.setInstanceFollowRedirects(false);
    c.setUseCaches(false);
    c.setRequestMethod("POST");
    c.setRequestProperty("Authorization", "Bearer " + key);
    c.setRequestProperty("Content-Type", "application/json");
    c.setDoOutput(true);
    byte[] data =
        new JSONObject()
            .put("action", claim ? "claim" : "status")
            .put("country", country)
            .put("confirm", claim)
            .toString()
            .getBytes("UTF-8");
    try {
      c.setFixedLengthStreamingMode(data.length);
      try (OutputStream out = c.getOutputStream()) {
        out.write(data);
      }
      if (c.getResponseCode() != 200) throw new IOException();
      try (InputStream in = c.getInputStream()) {
        ByteArrayOutputStream buf = new ByteArrayOutputStream();
        byte[] block = new byte[8192];
        int n;
        while ((n = in.read(block)) != -1) {
          if (buf.size() + n > 1000000) throw new IOException();
          buf.write(block, 0, n);
        }
        return new JSONObject(buf.toString("UTF-8"));
      }
    } finally {
      c.disconnect();
    }
  }

  static List<JSONObject> verified(JSONObject r, String filter) throws Exception {
    List<JSONObject> list = new ArrayList<>();
    if (r == null
        || !"active".equals(r.optString("phase"))
        || r.optLong("expires") <= Net.now()
        || r.optLong("remaining", -1) == 0) return list;
    JSONArray servers = r.getJSONArray("servers");
    for (int i = 0; i < servers.length(); i++) {
      JSONObject x = servers.getJSONObject(i);
      if (!Net.valid(x)
          || x.optString("id").isEmpty()
          || x.optLong("expires") != r.optLong("expires")
          || x.optDouble("dnsLoss", 1) >= 1
          || (!filter.isEmpty() && !filter.equals(x.optString("country")))) continue;
      list.add(x.put("origin", Net.PRIMARY).put("individual", true));
    }
    return list;
  }

  static synchronized List<JSONObject> load(SharedPreferences p, boolean claim, String filter)
      throws Exception {
    String key = identity(p);
    String cache = Vault.open(p, CACHE);
    JSONObject saved = cache == null ? null : new JSONObject(cache);
    if (!claim && saved == null && !p.getBoolean("profileLookup", false)) return new ArrayList<>();
    List<JSONObject> previous = verified(saved, filter);
    if (!claim && !previous.isEmpty() && Net.now() - previous.get(0).optLong("checked") < 60)
      return previous;
    if (claim) {
      if (!p.edit().putBoolean("profileLookup", true).commit()) throw new IOException();
      note = "Проверяем бесплатные предложения";
    }
    JSONObject response;
    try {
      response = call(key, claim, filter);
      for (int i = 0; i < 5 && "checking".equals(response.optString("phase")); i++) {
        if (!claim) break;
        note = "Проверяем серверы подписки";
        Thread.sleep(1800);
        response = call(key, false, filter);
      }
    } catch (IOException e) {
      note = "Нет ответа от провайдера · открытый поиск";
      return previous;
    }
    String phase = response.getString("phase");
    if ("checking".equals(phase)) {
      note = "Подписка на проверке · пока открытый поиск";
      return previous;
    }
    if ("active".equals(phase)) {
      List<JSONObject> list = verified(response, filter);
      p.edit()
          .putString("enc." + CACHE, Vault.seal(CACHE, response.toString()))
          .putLong("profileUntil", response.getLong("expires"))
          .putLong("profileBytes", response.optLong("remaining", -1))
          .putBoolean("profileLookup", true)
          .apply();
      note = "";
      return list;
    }
    if ("expired".equals(phase) || "none".equals(phase) || "unavailable".equals(phase)) {
      p.edit()
          .remove("enc." + CACHE)
          .remove("profileUntil")
          .remove("profileBytes")
          .putBoolean("profileLookup", !"none".equals(phase))
          .apply();
      note = "Пробник недоступен · открытый поиск";
    }
    return new ArrayList<>();
  }
}
