package net.radarvpn.probe;

import android.app.Activity;
import android.content.*;
import android.net.*;
import android.os.Bundle;
import android.util.Log;
import android.widget.TextView;
import java.io.*;
import java.net.*;
import java.util.*;
import javax.net.ssl.HttpsURLConnection;

// A different UID exercises Android's TUN path instead of RADAR's local SOCKS listener.
public class Probe extends Activity {
  static String get(String address, int code) throws Exception {
    HttpsURLConnection c = (HttpsURLConnection) new URL(address).openConnection();
    c.setConnectTimeout(5000);
    c.setReadTimeout(5000);
    c.setUseCaches(false);
    c.setInstanceFollowRedirects(false);
    c.setRequestProperty("Connection", "close");
    try {
      if (c.getResponseCode() != code) throw new IOException();
      if (code == 204) return "";
      BufferedReader r = new BufferedReader(new InputStreamReader(c.getInputStream()));
      String line;
      while ((line = r.readLine()) != null) {
        if (line.startsWith("ip=")) line = line.substring(3);
        if (line.matches("[a-fA-F0-9.:]{3,45}"))
          return InetAddress.getByName(line).getHostAddress();
      }
      throw new IOException();
    } finally {
      c.disconnect();
    }
  }

  static String trace(boolean v6) throws Exception {
    try {
      return get(v6 ? "https://api6.ipify.org" : "https://api.ipify.org", 200);
    } catch (Exception e) {
      if (v6) return "";
      String ip = get("https://www.cloudflare.com/cdn-cgi/trace", 200);
      if (ip.contains(":")) throw new IOException();
      return ip;
    }
  }

  static void routes(ConnectivityManager cm, Network net, boolean before) throws Exception {
    NetworkCapabilities cap = cm.getNetworkCapabilities(net);
    if (net == null
        || !net.equals(cm.getActiveNetwork())
        || cap == null
        || cap.hasTransport(NetworkCapabilities.TRANSPORT_VPN) == before) throw new IOException();
    if (before) return;
    LinkProperties links = cm.getLinkProperties(net);
    boolean v4 = false, v6 = false;
    for (RouteInfo r : links.getRoutes()) {
      if (!r.isDefaultRoute()) continue;
      if (r.getDestination().getAddress() instanceof Inet6Address) v6 = true;
      else v4 = true;
    }
    if (!v4
        || !v6
        || !links
            .getDnsServers()
            .equals(Collections.singletonList(InetAddress.getByName("1.1.1.1"))))
      throw new IOException();
  }

  public void onCreate(Bundle b) {
    super.onCreate(b);
    TextView label = new TextView(this);
    label.setText("RADAR   /   Проверка сети…");
    label.setGravity(17);
    label.setTextSize(22);
    setContentView(label);
    new Thread(this::measure).start();
  }

  void measure() {
    boolean before = getIntent().getBooleanExtra("before", false);
    String stage = before ? "Сначала отключи VPN" : "Проверь VPN, маршруты IPv4, IPv6 и DNS",
        report;
    try {
      ConnectivityManager cm = getSystemService(ConnectivityManager.class);
      Network net = cm.getActiveNetwork();
      routes(cm, net, before);
      stage = "DNS";
      InetAddress.getAllByName("www.youtube.com");
      stage = "IPv4";
      String ip = trace(false);
      String six = trace(true);
      routes(cm, net, before);
      SharedPreferences prefs = getSharedPreferences("test", 0);
      if (before) {
        prefs
            .edit()
            .clear()
            .putString("baseline", ip)
            .putString("v6", six)
            .putLong("when", System.currentTimeMillis())
            .commit();
        Log.i("RadarProbe", "baseline_ok");
        report = "Замер сохранён на устройстве. Подключи VPN и вернись.";
      } else {
        stage = "Повтори замер без VPN";
        long age = System.currentTimeMillis() - prefs.getLong("when", 0);
        if (age < 0 || age > 3600000L) throw new IOException();
        stage = "IPv4 не изменился";
        if (ip.equals(prefs.getString("baseline", ""))) throw new IOException();
        String orig = prefs.getString("v6", "");
        stage = "IPv6 остался прежним — возможна утечка";
        if (!six.isEmpty() && six.equals(orig)) throw new IOException();
        boolean sixChecked = !six.isEmpty() && !orig.isEmpty();
        stage = "YouTube";
        get("https://www.youtube.com/generate_204", 204);
        routes(cm, net, false);
        Log.i(
            "RadarProbe",
            "tun_dns_ip_youtube_ok routes_v4_v6 dns_config ipv6_"
                + (sixChecked ? "changed" : "unconfirmed"));
        report =
            "IPv4 изменился · DNS работает · оба маршрута через VPN · YouTube доступен. IPv6 "
                + (sixChecked ? "изменился" : "не проверен");
      }
    } catch (Exception e) {
      Log.e("RadarProbe", "failed_" + stage.replace(' ', '_') + "_" + e.getClass().getSimpleName());
      report = "Тест не пройден. " + stage;
    }
    setResult(RESULT_OK, new Intent().putExtra("report", report));
    finish();
  }
}
