package net.radarvpn.tv;

import java.io.*;
import org.json.*;

/** Compose two pasted URI fixtures using real parsing and ordering. No network in this JVM. */
public final class ManualChain {
  public static void main(String[] args) throws Exception {
    JSONArray input = new JSONArray(new BufferedReader(new InputStreamReader(System.in)).readLine());
    JSONObject[] checked = new JSONObject[2];
    for (int i = 0; i < 2; i++) {
      JSONObject meta = input.getJSONObject(i);
      // Only fixture metadata and credentials created in memory by the loopback lab.
      JSONObject row = Cascade.imported("vless://" + meta.getString("auth")
          + "@11.2.3." + (i + 1) + ":" + meta.getInt("port")
          + "?security=reality&type=tcp&sni=radar.test&sid=aba1&pbk=" + meta.getString("pbk")
          + "&flow=" + meta.getString("flow"));
      row.remove("manualUri");
      row.remove("localPending");
      // Simulate only the prior individual eligibility gate. Neither test IP is ever dialled.
      checked[i] = row.put("country", i == 0 ? "DE" : "FR").put("directFeed", true)
          .put("checked", Net.now()).put("tested", Net.now()).put("youtube", true).put("mbps", 1);
    }
    MultiHop pair = MultiHop.fixed(checked[0], checked[1]);
    JSONArray config = MultiHop.outbounds(pair, Net.route(pair));
    for (int i = 0; i < 2; i++) {
      JSONObject settings = config.getJSONObject(i).getJSONObject("settings");
      if (!settings.getString("id").equals(input.getJSONObject(1 - i).getString("auth")))
        throw new AssertionError("wrong hop");
      settings.put("address", "127.0.0.1");
    }
    System.out.print(config);
  }
}
