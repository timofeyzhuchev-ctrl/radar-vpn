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

  static boolean current(SharedPreferences p) {
    // An unexpired lease may have no usable routes during revalidation.
    // Keep it reserved so a retry can only ask for status.
    return (p.contains("enc." + CACHE) || p.getBoolean("profileLookup", false))
        && p.getLong("profileUntil", 0) > Net.now()
        && p.getLong("profileBytes", -1) != 0;
  }

  private static volatile String listing;
  private static volatile long nextLookup;

  static String availability() {
    long now = android.os.SystemClock.elapsedRealtime();
    if (now < nextLookup && listing != null) return listing;
    try {
      Object listed = new JSONObject(Net.read(Net.PRIMARY + "/health", 8192)).opt("offersListed");
      if (listed instanceof Boolean) {
        listing = Boolean.TRUE.equals(listed) ? "Есть партнёр · доступ проверит провайдер"
            : "Партнёров в каталоге пока нет · можно запустить поиск";
        nextLookup = now + 30000;
        return listing;
      }
    } catch (Exception ignored) {
    }
    return "Статус предложений неизвестен";
  }

  static String summary(SharedPreferences p) {
    long until = p.getLong("profileUntil", 0), left = p.getLong("profileBytes", -1);
    if (until > 0 && (until <= Net.now() || left == 0))
      return (left == 0 ? "Трафик закончился" : "Срок подписки истёк") + " · доступен новый поиск";
    if (until <= 0) return note;
    if (current(p) && !p.contains("enc." + CACHE))
      return "Подписка сохранена · нужна повторная проверка";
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
      Device.checkCancelled();
      c.setFixedLengthStreamingMode(data.length);
      try (OutputStream out = c.getOutputStream()) {
        out.write(data);
      }
      if (c.getResponseCode() != 200) throw new IOException();
      try (InputStream in = c.getInputStream()) {
        ByteArrayOutputStream buf = new ByteArrayOutputStream();
        byte[] block = new byte[8192];
        int n;
        long deadline = android.os.SystemClock.elapsedRealtime() + 6000;
        while ((n = in.read(block)) != -1) {
          Device.checkCancelled();
          if (android.os.SystemClock.elapsedRealtime() >= deadline) throw new IOException();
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
    // A cached subscription never implicitly grants permission for its replacement.
    if (claim && current(p)) claim = false;
    if (claim) {
      if (!p.edit().putBoolean("profileLookup", true).commit()) throw new IOException();
      note = "Проверяем бесплатные предложения";
    }
    JSONObject response;
    try {
      // A status check may still be probing the feed after its short HTTP
      // deadline. Only wait for it when there is no verified fallback.
      long until = android.os.SystemClock.elapsedRealtime() + (claim ? 24000 : 15000);
      response = call(key, claim, filter);
      for (int i = 0; i < 5 && "checking".equals(response.optString("phase")); i++) {
        if ((!claim && (!previous.isEmpty() || !current(p)))
            || android.os.SystemClock.elapsedRealtime() + 7500 > until) break;
        note = "Проверяем серверы подписки";
        Thread.sleep(1800);
        response = call(key, false, filter);
      }
    } catch (IOException e) {
      Device.checkCancelled();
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
    if ("unavailable".equals(phase) || ("none".equals(phase) && current(p))) {
      // A subsequent offline retry must not revive the rejected routes.
      // Commit on this worker before another request or process restart.
      if (saved != null && !p.edit().remove("enc." + CACHE).remove(CACHE)
          .putBoolean("profileLookup", true).commit()) throw new IOException();
      note = "Выдача временно недоступна · публичный поиск";
      return new ArrayList<>();
    }
    if ("expired".equals(phase) || "none".equals(phase)) {
      p.edit()
          .remove("enc." + CACHE)
          .remove("profileUntil")
          .remove("profileBytes")
          .putBoolean("profileLookup", !"none".equals(phase))
          .apply();
      note = "expired".equals(phase) ? "Подписка закончилась · публичный поиск"
          : "Пробник не выдан · ищем публичные серверы";
    }
    return new ArrayList<>();
  }
}
