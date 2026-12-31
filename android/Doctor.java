package net.radarvpn.tv;

import android.content.*;
import android.net.*;
import android.os.*;
import java.net.InetAddress;
import java.util.concurrent.*;
import org.json.JSONObject;

final class Doctor {
  static String check(String api) {
    try {
      JSONObject d = new JSONObject(Net.read(api + "/health", 4096));
      return health(d);
    } catch (Exception e) {
      return "нет ответа";
    }
  }

  static String result(Future<String> f) throws InterruptedException {
    try {
      return f.get(6, TimeUnit.SECONDS);
    } catch (ExecutionException | TimeoutException e) {
      return "нет ответа";
    }
  }

  // Only numeric counters and predefined statuses can enter the clipboard report.
  static String health(JSONObject data) {
    if (!data.optBoolean("core")) return "нет ядра";
    return Math.max(0, data.optInt("sources")) + " ист. · "
        + Math.max(0, data.optInt("verified")) + " узл.";
  }

  static String version(String name) {
    return name != null && name.matches("[0-9]{1,3}\\.[0-9]{1,3}\\.[0-9]{1,4}(-rc\\.[0-9]{1,8})?")
        ? name : "версия неизвестна";
  }

  static String report(Context ctx) throws Exception {
    String app = version(ctx.getPackageManager().getPackageInfo(ctx.getPackageName(), 0).versionName);
    StringBuilder s = new StringBuilder("RADAR " + app + " · Android " + Build.VERSION.SDK_INT + "\n");
    ConnectivityManager cm = ctx.getSystemService(ConnectivityManager.class);
    NetworkCapabilities cap = cm.getNetworkCapabilities(cm.getActiveNetwork());
    s.append("Сеть · ").append(Smart.network(ctx)).append("\n");
    s.append("Доступ VPN · ")
        .append(VpnService.prepare(ctx) == null ? "разрешён" : "нужно подтверждение")
        .append("\n");
    if (cap != null && cap.hasTransport(NetworkCapabilities.TRANSPORT_VPN) && !Tunnel.active)
      s.append("Другой VPN активен\n");
    s.append("Экономия энергии · ")
        .append(ctx.getSystemService(PowerManager.class).isPowerSaveMode() ? "да" : "нет")
        .append("\n");
    s.append("Туннель · ")
        .append(Tunnel.active ? "подключён" : Tunnel.busy ? "проверка" : "отключён")
        .append("\n");
    if (cap == null) return s.toString();
    ExecutorService pool = Executors.newFixedThreadPool(3);
    try {
      Future<String> primary = pool.submit(() -> check(Net.PRIMARY)),
          reserve = pool.submit(() -> check(Net.ALT));
      Future<String> dns =
          pool.submit(
              () -> {
                try {
                  InetAddress.getAllByName("www.cloudflare.com");
                  return "есть ответ";
                } catch (Exception e) {
                  return "нет ответа";
                }
              });
      boolean ok = false;
      try {
        Net.ip(Net.read(Net.TRACE, 16384));
        ok = true;
      } catch (Exception ignored) {
      }
      s.append("Доступ в интернет · ").append(ok ? "есть ответ" : "нет ответа").append("\n");
      s.append("DNS устройства · ").append(result(dns)).append("\n");
      s.append("API · ").append(result(primary)).append("\nРезерв · ").append(result(reserve));
      return s.toString();
    } finally {
      pool.shutdownNow();
    }
  }
}
