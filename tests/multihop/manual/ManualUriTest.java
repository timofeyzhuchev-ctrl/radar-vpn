package net.radarvpn.tv;

import java.util.*;
import org.json.*;

// Synthetic input only. No probe or connection is made by this test.
public final class ManualUriTest {
  public static void main(String[] args) throws Exception {
    String prefix = "vless://" + UUID.randomUUID() + "@11.2.3.4:443?";
    String tls = prefix + "type=tcp&security=tls&sni=unit.invalid";
    String reality = prefix + "security=reality&pbk=" + String.join("",Collections.nCopies(43,"a"))
        + "&sni=unit.invalid&sid=abcd&flow=xtls-rprx-vision";
    int checks = 0;
    for (String s : Arrays.asList(tls, reality)) {
      JSONObject x = Cascade.imported(s);
      if (!x.optBoolean("localPending") || MultiHop.eligible(x) || !x.getString("manualUri").equals(s))
        throw new AssertionError("untested URI");
      if (Cascade.label(x).contains("@") || Cascade.label(x).contains("vless://"))
        throw new AssertionError("credential in label");
      if (!x.getString("id").equals(Cascade.imported(s + "#changed").getString("id")))
        throw new AssertionError("unstable id");
      checks += 3;
    }
    for (String invalid : Arrays.asList(tls.replace("11.2.3.4", "127.0.0.1"),
        tls.replace("11.2.3.4","192.168.1.2"), tls.replace("11.2.3.4","169.254.169.254"),
        tls.replace("tls","none"), tls.replace("tcp","ws"), tls + "&insecure=true",
        tls + "&allowInsecure=1", tls + "&flow=unknown", tls.replace("vless", "ss"),
        reality.replace("sid=abcd", "sid=abc"), reality.replace("pbk=", "other="),
        tls.replace("11.2.3.4","host.invalid"))) {
      try {
        Cascade.imported(invalid);
        throw new AssertionError("invalid URI accepted at " + checks);
      } catch (Exception ok) {
        checks++;
      }
    }
    System.out.println("Manual URI checks passed: " + checks);
  }
}
