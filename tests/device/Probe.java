package net.radarvpn.probe;

import android.app.Activity;
import android.net.*;
import android.os.Bundle;
import android.util.Log;
import java.io.*;
import java.net.*;
import javax.net.ssl.HttpsURLConnection;

// Runs under a separate UID to exercise Android's TUN path instead of the app's SOCKS listener.
public class Probe extends Activity {
  static String get(String address, int code) throws Exception {
    HttpsURLConnection conn = (HttpsURLConnection) new URL(address).openConnection();
    conn.setConnectTimeout(9000);
    conn.setReadTimeout(9000);
    conn.setInstanceFollowRedirects(false);
    try {
      if (conn.getResponseCode() != code) throw new IOException();
      BufferedReader r = new BufferedReader(new InputStreamReader(conn.getInputStream()));
      String line;
      while ((line = r.readLine()) != null) if (line.startsWith("ip=")) return line.substring(3);
      return "";
    } finally {
      conn.disconnect();
    }
  }

  public void onCreate(Bundle b) {
    super.onCreate(b);
    new Thread(
            () -> {
              String stage = "network";
              try {
                boolean before = getIntent().getBooleanExtra("before", false);
                ConnectivityManager cm = getSystemService(ConnectivityManager.class);
                NetworkCapabilities cap = cm.getNetworkCapabilities(cm.getActiveNetwork());
                if (cap == null || cap.hasTransport(NetworkCapabilities.TRANSPORT_VPN) == before)
                  throw new IOException();
                stage = "dns";
                InetAddress.getAllByName("www.youtube.com");
                stage = "trace";
                String ip = get("https://www.cloudflare.com/cdn-cgi/trace", 200);
                if (ip.isEmpty()) throw new IOException();
                if (before) {
                  getSharedPreferences("test", 0).edit().putString("baseline", ip).commit();
                  Log.i("RadarProbe", "baseline_ok");
                } else {
                  String orig = getSharedPreferences("test", 0).getString("baseline", "");
                  stage = "ip_change";
                  if (orig.isEmpty() || orig.equals(ip) || orig.contains(":") != ip.contains(":"))
                    throw new IOException();
                  stage = "youtube";
                  get("https://www.youtube.com/generate_204", 204);
                  Log.i("RadarProbe", "tun_dns_ip_youtube_ok");
                }
              } catch (Exception e) {
                Log.e("RadarProbe", "failed_" + stage + "_" + e.getClass().getSimpleName());
              } finally {
                finish();
              }
            })
        .start();
  }
}
