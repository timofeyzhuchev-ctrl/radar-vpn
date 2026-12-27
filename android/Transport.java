package net.radarvpn.tv;

import android.content.Context;
import android.os.SystemClock;
import java.io.*;
import java.net.*;
import java.util.*;
import org.json.*;

/** Holds a private connection for the lifetime of one test or VPN connection. */
final class Transport implements AutoCloseable {
  private Process process;
  JSONObject outbound;

  static Transport open(Context ctx, JSONObject x) throws Exception {
    Transport t = new Transport();
    JSONObject n = x.getJSONObject("node");
    if (!"openvpn".equals(n.getString("proto"))) {
      t.outbound = Net.route(x);
      return t;
    }
    if (!x.optBoolean("trial") || !Net.PRIMARY.equals(x.optString("origin")))
      throw new Net.Failure("OpenVPN требует привязанного устройства");
    String ip = n.getString("host"), profile = n.getString("profile");
    if (!ip.matches("[0-9]{1,3}(\\.[0-9]{1,3}){3}") || profile.length() > 98304)
      throw new IOException();
    InetAddress a = InetAddress.getByName(ip);
    if (a.isLoopbackAddress()
        || a.isSiteLocalAddress()
        || a.isAnyLocalAddress()
        || a.isLinkLocalAddress()
        || a.isMulticastAddress()) throw new IOException();
    String password = UUID.randomUUID().toString();
    try {
      File file = new File(ctx.getApplicationInfo().nativeLibraryDir, "libradarovpn.so");
      t.process =
          new ProcessBuilder(file.getAbsolutePath()).redirectError(new File("/dev/null")).start();
      OutputStream out = t.process.getOutputStream();
      out.write(
          (new JSONObject()
                      .put("profile", profile)
                      .put("password", password)
                      .put("address", ip)
                      .toString()
                  + "\n")
              .getBytes("UTF-8"));
      out.flush();
      InputStream in = t.process.getInputStream();
      long until = SystemClock.elapsedRealtime() + 18000;
      while (in.available() == 0) {
        if (SystemClock.elapsedRealtime() > until)
          throw new Net.Failure("OpenVPN · истекло время подключения");
        try {
          t.process.exitValue();
          throw new Net.Failure("OpenVPN · профиль отклонён");
        } catch (IllegalThreadStateException running) {
          Thread.sleep(100);
        }
      }
      int port =
          Integer.parseInt(new BufferedReader(new InputStreamReader(in, "US-ASCII")).readLine());
      if (port < 1024 || port > 65535) throw new IOException();
      JSONObject user = new JSONObject().put("user", "radar").put("pass", password);
      JSONObject server =
          new JSONObject()
              .put("address", "127.0.0.1")
              .put("port", port)
              .put("users", new JSONArray().put(user));
      t.outbound =
          new JSONObject()
              .put("protocol", "socks")
              .put("tag", "proxy")
              .put("settings", new JSONObject().put("servers", new JSONArray().put(server)));
      return t;
    } catch (Exception e) {
      t.close();
      throw e;
    }
  }

  public void close() {
    if (process != null) {
      try {
        process.getOutputStream().close();
      } catch (IOException ignored) {
      }
      process.destroy();
      process = null;
    }
  }
}
