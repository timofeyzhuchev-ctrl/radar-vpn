package net.radarvpn.tv;

import android.content.*;
import java.io.*;
import java.net.URL;
import java.util.*;
import javax.net.ssl.HttpsURLConnection;
import org.json.*;

final class Access {
  static boolean paired(SharedPreferences p) {
    return p.contains("enc.device") || p.contains("device");
  }

  static synchronized JSONObject call(SharedPreferences p, String action, String code)
      throws Exception {
    String key = "";
    if ("pair".equals(action)) key = UUID.randomUUID().toString() + UUID.randomUUID().toString();
    else if (paired(p)) key = Vault.open(p, "device");
    if (key == null || key.isEmpty()) throw new Net.Failure("Сначала свяжи устройство с панелью");
    String encrypted = action.equals("pair") ? Vault.seal("device", key) : null;
    HttpsURLConnection c = (HttpsURLConnection) new URL(Net.PRIMARY + "/v1/trial").openConnection();
    c.setInstanceFollowRedirects(false);
    c.setUseCaches(false);
    c.setConnectTimeout(6500);
    c.setReadTimeout(9000);
    c.setDoOutput(true);
    c.setRequestMethod("POST");
    c.setRequestProperty("Authorization", "Bearer " + key);
    c.setRequestProperty("Content-Type", "application/json");
    try {
      byte[] data =
          new JSONObject()
              .put("action", action)
              .put("confirmExtra", action.equals("extra"))
              .put("code", code)
              .put("generation", p.getLong("generation", 0))
              .put("country", p.getString("country", ""))
              .toString()
              .getBytes("UTF-8");
      c.setFixedLengthStreamingMode(data.length);
      try (OutputStream os = c.getOutputStream()) {
        os.write(data);
      }
      int rc = c.getResponseCode();
      if (rc == 401) throw new Net.Failure("Проверь код привязки или доступ устройства");
      if (rc == 429) throw new Net.Failure("Слишком часто. Подожди минуту и повтори.");
      if (rc == 409 && action.equals("switch"))
        throw new Net.Failure("Подписка недоступна. Обнови список сохранённых.");
      if (rc == 409 && action.equals("extra"))
        throw new Net.Failure("Запрос не принят. Проверь лимит в 4 подписки и доступ Telegram.");
      if (rc == 409) throw new Net.Failure("Подписка уже есть, идёт проверка или поиск отключён");
      if (rc != 200) throw new Net.Failure("Сервис подписок временно недоступен");
      try (InputStream in = c.getInputStream()) {
        ByteArrayOutputStream buf = new ByteArrayOutputStream();
        byte[] block = new byte[8192];
        int len;
        while ((len = in.read(block)) != -1) {
          if (buf.size() + len > 1000000) throw new IOException();
          buf.write(block, 0, len);
        }
        JSONObject result = new JSONObject(buf.toString("UTF-8"));
        SharedPreferences.Editor edit =
            p.edit()
                .putLong("generation", result.getLong("generation"))
                .putString("phase", result.getString("phase"))
                .putBoolean("restored", result.optBoolean("restored"))
                .putBoolean("personal", "personal".equals(result.optString("source")))
                .putInt(
                    "available",
                    result.optJSONArray("servers") == null
                        ? 0
                        : result.getJSONArray("servers").length())
                .putLong("expires", result.optLong("expires"))
                .putLong("remaining", result.optLong("remaining", -1));
        if (action.equals("pair")) {
          if (!edit.putString("enc.device", encrypted).remove("device").commit())
            throw new Net.Failure("Ошибка сохранения привязки");
        } else edit.apply();
        return result;
      }
    } finally {
      c.disconnect();
    }
  }

  static String summary(SharedPreferences p) {
    if (!paired(p)) return "";
    long ttl = p.getLong("expires", 0), left = p.getLong("remaining", -1);
    String phase = p.getString("phase", "");
    if ((ttl > 0 && ttl <= Net.now())
        || left == 0
        || phase.equals("paused")
        || phase.equals("expired"))
      return left == 0
          ? "Трафик закончился"
          : phase.equals("expired") || ttl > 0 && ttl <= Net.now()
              ? "Срок подписки истёк"
              : "Рабочих серверов подписки пока нет";
    if (phase.equals("seeking")) return "Поиск бесплатного предложения";
    if (phase.equals("checking")) return "Проверка подписки";
    if (!phase.equals("held")) return "Устройство связано";
    return (p.getBoolean("restored", false)
            ? "Новая не подошла. Сохранена прежняя · "
            : "Подписка · ")
        + "серверов: "
        + p.getInt("available", 0)
        + " · "
        + (ttl > 0 ? (ttl - Net.now() + 59) / 60 + " мин" : "срок неизвестен")
        + (left < 0 ? "" : String.format(Locale.US, " · %.1f МБ", left / 1048576.0));
  }

  static List<JSONObject> privateList(SharedPreferences p, boolean request) throws Exception {
    List<JSONObject> list = new ArrayList<>();
    if (!paired(p)) return list;
    JSONObject r = call(p, request ? "connect" : "status", "");
    if (request
        && ("expired".equals(r.optString("phase")) || "paused".equals(r.optString("phase")))
        && !p.getBoolean("personal", false)) r = call(p, "renew", "");
    for (int i = 0;
        i < 6
            && request
            && ("checking".equals(r.optString("phase")) || "seeking".equals(r.optString("phase")));
        i++) {
      Tunnel.state = summary(p);
      Thread.sleep(3000);
      r = call(p, "status", "");
    }
    JSONArray nodes = r.optJSONArray("servers");
    if (nodes != null)
      for (int i = 0; i < nodes.length(); i++) {
        JSONObject x = nodes.getJSONObject(i);
        if (Net.valid(x)) {
          String source = r.optString("source");
          list.add(x.put("origin", Net.PRIMARY).put("trial", true)
              .put("ownAccess", "personal".equals(source))
              .put("partnerAccess", source.startsWith("bot:")));
        }
      }
    return list;
  }
}
