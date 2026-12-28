package net.radarvpn.tv;

import android.content.*;
import android.net.*;
import java.util.*;
import org.json.*;

final class Smart {
  static String network(Context ctx) {
    ConnectivityManager m = ctx.getSystemService(ConnectivityManager.class);
    NetworkCapabilities c = m.getNetworkCapabilities(m.getActiveNetwork());
    if (c == null) return "Нет сети";
    if (c.hasTransport(NetworkCapabilities.TRANSPORT_WIFI)) return "Wi-Fi";
    if (c.hasTransport(NetworkCapabilities.TRANSPORT_CELLULAR)) return "Мобильная";
    if (c.hasTransport(NetworkCapabilities.TRANSPORT_ETHERNET)) return "Ethernet";
    return "Другая";
  }

  static int slot() {
    return Calendar.getInstance().get(Calendar.HOUR_OF_DAY) / 6;
  }

  static void prepare(Context ctx, List<JSONObject> list, int mode) throws Exception {
    SharedPreferences p = ctx.getSharedPreferences("radar", 0);
    String net = network(ctx), last = p.getString("last", "");
    JSONArray log = Tunnel.history(p);
    int slot = slot();
    for (JSONObject x : list) {
      String id = x.getString("id");
      double experience = 0;
      for (int i = 0; i < log.length(); i++) {
        JSONObject row = log.optJSONObject(i);
        if (row == null || !id.equals(row.optString("id")) || !net.equals(row.optString("net")))
          continue;
        double w =
            Math.exp(-Math.max(0, Net.now() - row.optLong("at")) / 604800.)
                * (slot == row.optInt("slot", -1) ? 1 : .6);
        experience +=
            w
                * (row.optBoolean("lost")
                    ? -12
                    : 3
                        + Math.min(4, row.optLong("duration") / 300.)
                        + Math.min(3, row.optDouble("down", 0) / 10.)
                        - Math.min(4, row.optInt("ping") / 250.));
      }
      x.put("experience", Math.max(-20, Math.min(18, experience)))
          .put("recent", id.equals(last) && experience > 0);
    }
    list.sort((a, b) -> Double.compare(Net.score(b, mode), Net.score(a, mode)));
  }

  static int score(JSONObject x) {
    return Ranking.score(
        x.optDouble("mbps", 0),
        x.optDouble("latency", 5000),
        x.optDouble("stability", 0),
        x.optDouble("history", .5),
        x.optDouble("dnsLoss", .5),
        x.optDouble("jitter", 50),
        Net.now() - x.optLong("checked"),
        x.optDouble("experience", 0));
  }

  static String label(JSONObject x) {
    int s = score(x);
    return s + " / 100   ·   " + Ranking.grade(s) + "   ·   Δ " + x.optInt("jitter") + " мс";
  }

  static String video(double speed) {
    return speed >= 30
        ? "4K"
        : speed >= 16 ? "2K" : speed >= 7 ? "1080p" : speed >= 3 ? "720p" : "ниже 720p";
  }

  static synchronized void save(SharedPreferences p, JSONObject entry, boolean end) {
    try {
      JSONArray old = Tunnel.history(p), next = new JSONArray();
      if (end) {
        if (old.length() == 0
            || !entry.optString("session").equals(old.getJSONObject(0).optString("session")))
          return;
        old.put(0, entry);
        next = old;
      } else {
        next.put(entry);
        for (int i = 0; i < Math.min(99, old.length()); i++) next.put(old.get(i));
      }
      p.edit().putString("enc.history", Vault.seal("history", next.toString())).apply();
    } catch (Exception ignored) {
    }
  }

  static synchronized void erase(SharedPreferences p) {
    p.edit().remove("enc.history").remove("last").apply();
    Device.reset();
  }

  static String totals(JSONArray history, int days) {
    long sum = 0, duration = 0;
    int n = 0, lost = 0;
    double speed = 0;
    for (int i = 0; i < history.length(); i++) {
      JSONObject x = history.optJSONObject(i);
      if (x == null || Net.now() - x.optLong("at") > days * 86400L) continue;
      n++;
      if (x.optBoolean("lost")) lost++;
      duration += x.optLong("duration");
      sum += x.optLong("ping");
      speed += x.optDouble("down", 0);
    }
    return n == 0
        ? "За это время нет подключений"
        : String.format(
            Locale.US,
            "Подключений %d   ·   Обрывов %d\n"
                + "Среднее ↓ %.1f Мбит/с   ·   %d мс\n"
                + "Завершённые сеансы · %d мин %d с",
            n,
            lost,
            speed / n,
            sum / n,
            duration / 60,
            duration % 60);
  }
}
