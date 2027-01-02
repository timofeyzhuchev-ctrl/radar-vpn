package net.radarvpn.tv;

import java.io.*;
import java.util.*;
import org.json.*;

public final class MultiHopTest {
  static int count;

  static void check(boolean b) {
    if (!b) throw new AssertionError("check " + (count + 1));
    count++;
  }

  static JSONObject server(String country, int n) throws Exception {
    JSONObject node =
        new JSONObject()
            .put("host", "11.2.3." + n)
            .put("port", 443)
            .put("auth", UUID.randomUUID().toString())
            .put("network", "tcp")
            .put("proto", "vless")
            .put("security", "reality")
            .put("sni", "radar.test")
            .put("pbk", String.join("", Collections.nCopies(43, "A")))
            .put("sid", "aba1");
    return new JSONObject()
        .put("id", "s" + n)
        .put("country", country)
        .put("node", node)
        .put("origin", Net.PRIMARY)
        .put("checked", Net.now())
        .put("youtube", true)
        .put("tested", Net.now())
        .put("videoMeasured", true)
        .put("probeExit", "192.0.2.15")
        .put("mbps", 56.0)
        .put("stability", 0.8)
        .put("latency", 12);
  }

  static void refuse(List<JSONObject> input, int direction, String filter) throws Exception {
    try {
      MultiHop.select(input, direction, filter, 0, false);
      throw new AssertionError("route incorrectly accepted");
    } catch (Net.Failure ok) {
      count++;
    }
  }

  static void recovery() throws Exception {
    check(Direct.ruHint("vless://test#%F0%9F%87%B7%F0%9F%87%BA"));
    check(Direct.ruHint("vless://test#%D0%9C%D0%BE%D1%81%D0%BA%D0%B2%D0%B0"));
    check(Direct.ruHint("vless://test#RU-01"));
    check(!Direct.ruHint("vless://test.ru#Brussels"));
    check(!Direct.ruHint("vless://test#Russia%"));
    check(!Direct.ruHint("vless://test.ru"));
    check(!Direct.ruHint("https://test#RU"));
    JSONObject ru = server("RU", 1), de = server("DE", 2);
    JSONArray catalog = new JSONArray().put(de);
    for (String key : new String[] {"trial", "lease", "private", "individual"})
      catalog.put(server("RU", 9).put(key, false));
    List<JSONObject> clean =
        Net.decode(new JSONObject().put("servers", catalog).toString(), Net.PRIMARY);
    check(clean.size() == 1 && clean.get(0).getString("id").equals("s2"));
    List<JSONObject> nodes = Arrays.asList(ru, de, server("RU", 3), server("DE", 4));
    for (int direction : new int[] {1, 2}) {
      List<JSONObject> pairs = MultiHop.select(nodes, direction, "DE", 0, false);
      JSONObject failed = pairs.get(0), independent = pairs.get(3);
      MultiHop.diversify(pairs);
      check(pairs.get(0) == failed && pairs.get(1) == independent);
      pairs.add(de);
      pairs.add(MultiHop.copy(independent));
      pairs.add(
          MultiHop.select(Arrays.asList(ru, server("PL", 6)), direction, "", 0, false).get(0));
      pairs.add(MultiHop.select(nodes, 3 - direction, "", 0, false).get(0));
      pairs.add(
          MultiHop.select(Arrays.asList(ru, server("DE", 7)), direction, "", 0, false)
              .get(0)
              .put("expires", Net.now() - 1));
      JSONObject alias = server("DE", 8);
      alias.getJSONObject("node").put("host", de.getJSONObject("node").getString("host"));
      pairs.add(MultiHop.select(Arrays.asList(ru, alias), direction, "", 0, false).get(0));
      List<JSONObject> next =
          MultiHop.replacements(failed, pairs, direction, "DE", Collections.emptySet());
      check(next.size() == 3 && next.get(0) == independent);
      check(
          next.stream().allMatch(row -> MultiHop.matches(row, direction, "DE") && Net.valid(row)));
      Set<String> skipped = new HashSet<>();
      for (JSONObject row : next) skipped.add(row.getString("id"));
      check(MultiHop.replacements(failed, pairs, direction, "DE", skipped).isEmpty());
      check(
          MultiHop.replacements(failed, pairs, direction, "US", Collections.emptySet()).isEmpty());
      next.get(2).put("tested", Net.now());
      check(
          MultiHop.replacements(
                      failed,
                      next,
                      direction,
                      "DE",
                      Collections.singleton(independent.optString("id")))
                  .get(0)
              == next.get(2));
    }
  }

  static void manual() throws Exception {
    JSONObject de = server("DE", 24), fr = server("FR", 25);
    MultiHop route = MultiHop.fixed(de, fr);
    check(MultiHop.path(route).equals("DE → FR"));
    check(MultiHop.matches(route, MultiHop.MANUAL, Cascade.key(de, fr)));
    check(!MultiHop.matches(route, MultiHop.MANUAL, Cascade.key(fr, de)));
    check(!MultiHop.matches(route, MultiHop.MANUAL, ""));
    check(!MultiHop.matches(route, MultiHop.FROM_RU, ""));
    check(MultiHop.path(MultiHop.fixed(fr, de)).equals("FR → DE"));
    check(MultiHop.path(MultiHop.fixed(de, server("DE", 26))).equals("DE → DE"));
    check(MultiHop.replacements(route, Arrays.asList(MultiHop.fixed(fr, de)),
        MultiHop.MANUAL, "", Collections.emptySet()).isEmpty());
    refuse(Arrays.asList(de, server("RU", 4)), MultiHop.MANUAL, "");
    for (JSONObject invalid : Arrays.asList(de, server("US", 33).put("private", true),
        server("US", 35).put("checked", Net.now()-400),
        server("CA", 36).put("node", de.getJSONObject("node")))) {
      try {
        MultiHop.fixed(de, invalid);
        throw new AssertionError("invalid manual pair");
      } catch (Net.Failure expected) { count++; }
    }
    check(Cascade.refresh(de, Arrays.asList(fr, de)) == de);
    for (JSONObject moved : Arrays.asList(server("FR", 24), server("DE", 27).put("id", "s24"))) {
      try {
        Cascade.refresh(de, Collections.singletonList(moved));
        throw new AssertionError("unexpected replacement");
      } catch (Net.Failure expected) { count++; }
    }
    JSONObject slow = server("US", 7).put("mbps", 10);
    JSONObject fast = server("FR", 9).put("mbps", 200);
    List<JSONObject> picked = MultiHop.select(Arrays.asList(de, slow, fast, server("RU", 5)),
        MultiHop.FROM_RU, "", 1, false);
    check(MultiHop.path(picked.get(0)).equals("RU → FR"));
    refuse(Arrays.asList(de, fr), MultiHop.FROM_RU, "");
  }

  static void missingApi() throws Exception {
    for (String unavailable : new String[] {Net.PRIMARY, Net.ALT}) {
      String other = unavailable.equals(Net.PRIMARY) ? Net.ALT : Net.PRIMARY;
      JSONObject ru = server("RU", 1).put("origin", unavailable);
      JSONObject de = server("DE", 2).put("origin", other);
      long original = ru.getLong("checked");
      Set<String> missing = Collections.singleton(unavailable);
      Map<String, JSONObject> live = new LinkedHashMap<>();
      live.put("s2", de);
      List<JSONObject> cached = new ArrayList<>(Arrays.asList(
          ru, server("RU", 3).put("origin", other),
          server("RU", 4).put("origin", unavailable).put("checked", Net.now() - 125),
          server("RU", 5).put("origin", unavailable).put("expires", Net.now()),
          server("RU", 6).put("origin", unavailable).put("remaining", 0),
          server("RU", 7).put("origin", unavailable).put("id", "s2")));
      for (String marker : Arrays.asList("lease", "private", "individual", "trial",
                                        "manualInput", "directFeed", "localPending"))
        cached.add(server("RU", 8).put("origin", unavailable).put(marker, true));
      MultiHop.restoreMissing(live, cached, Collections.emptySet());
      check(live.size() == 1);
      MultiHop.restoreMissing(live, cached, missing);
      check(live.size() == 2 && live.get("s2") == de && live.get("s1") == ru);
      check(ru.getLong("checked") == original);
      for (int direction : new int[] {1, 2}) {
        List<JSONObject> pair = MultiHop.select(new ArrayList<>(live.values()), direction, "DE", 0, false);
        check(pair.size() == 1 && !pair.get(0).has("tested"));
        check(MultiHop.matches(pair.get(0), direction, "DE"));
      }
      live.clear();
      MultiHop.restoreMissing(live, cached, new HashSet<>(Arrays.asList(Net.PRIMARY, Net.ALT)));
      check(live.containsKey("s4") && !live.containsKey("s5"));
    }
  }

  static void alternateHosts() throws Exception {
    List<JSONObject> rows = new ArrayList<>();
    for (int i = 1; i <= 24; i++) {
      JSONObject row = server(i % 2 == 0 ? "DE" : "RU", i);
      row.getJSONObject("node").put("host", "11.2.3." + (1 + i % 2));
      rows.add(row);
    }
    rows.add(server("DE", 45).put("mbps", 2));
    rows.add(server("RU", 46).put("mbps", 2));
    for (int direction : new int[] {1, 2}) {
      List<JSONObject> pairs = MultiHop.select(rows, direction, "DE", 0, false);
      check(pairs.size() == MultiHop.LIMIT);
      MultiHop.diversify(pairs);
      MultiHop first = (MultiHop) pairs.get(0);
      check(first.optDouble("mbps") == 56);
      List<JSONObject> spare = MultiHop.replacements(first, pairs, direction, "DE",
                                                     Collections.emptySet());
      check(!spare.isEmpty());
      MultiHop backup = (MultiHop) spare.get(0);
      check(!Cascade.address(first).equals(Cascade.address(backup)));
      check(!Cascade.address(first.entry).equals(Cascade.address(backup.entry)));
      check(MultiHop.matches(backup, direction, "DE"));
      check(MultiHop.select(rows, direction, "", 0, true).size() == 13);
    }
    for (int i = 0; i < 24; i++) rows.get(i).getJSONObject("node").put("host", "11.2.3.1");
    check(!MultiHop.select(rows, 1, "DE", 0, false).isEmpty());
  }

  static JSONObject candidate(int n) throws Exception {
    return new JSONObject().put("node", server("RU", n).getJSONObject("node"))
        .put("localPending", true);
  }

  static void publicQueue() throws Exception {
    List<JSONObject> a = new ArrayList<>(), b = new ArrayList<>();
    for (int i = 1; i <= 24; i++) {
      a.add(candidate(i));
      b.add(candidate(i + 24));
    }
    List<JSONObject> mixed = Direct.interleave(Arrays.asList(a, b));
    check(mixed.size() == 24 && mixed.get(0) == a.get(0) && mixed.get(1) == b.get(0));
    check(mixed.stream().allMatch(x -> "RU".equals(x.optString("wanted"))
        && !x.has("country") && !MultiHop.eligible(x)));
    JSONObject ws = candidate(6), udp = candidate(7);
    ws.getJSONObject("node").put("network", "ws");
    udp.getJSONObject("node").put("flow", "xtls-rprx-vision-udp443");
    List<JSONObject> sparse = Direct.interleave(Arrays.asList(
        Collections.emptyList(), Arrays.asList(candidate(5), ws, udp, server("RU", 8)),
        Arrays.asList(candidate(5), candidate(9))));
    check(sparse.size() == 2 && Cascade.address(sparse.get(1)).equals("11.2.3.9"));
  }

  static void run() throws Exception {
    manual();
    recovery();
    missingApi();
    alternateHosts();
    publicQueue();
    JSONObject pub = server("DE", 2), own = server("RU", 1).put("manualInput", true);
    check(ServerSource.label(pub).contains("Публичный"));
    check(ServerSource.label(pub).contains(ServerSource.WARNING));
    check(ServerSource.kind(own).equals("Свой"));
    check(ServerSource.kind(new JSONObject().put("trial", true).put("ownAccess", true)).equals("Свой"));
    check(ServerSource.kind(new JSONObject().put("individual", true)).equals("Партнёрский"));
    check(ServerSource.label(new JSONObject()).contains(ServerSource.WARNING));
    check(ServerSource.label(MultiHop.fixed(own, pub)).startsWith("Свой → Публичный"));
    check(ServerSource.label(MultiHop.fixed(pub, own)).contains(ServerSource.WARNING));
    JSONArray forged = new JSONArray().put(own).put(pub);
    check(Net.decode(new JSONObject().put("servers", forged).toString(), Net.PRIMARY).size() == 1);
    check(Doctor.version("7.2.0-rc.30").equals("7.2.0-rc.30"));
    check(Doctor.version("192.0.2.42").equals("версия неизвестна"));
    String secret = "https://invalid.test/?key=secret";
    check(Doctor.version(secret).equals("версия неизвестна"));
    check(Doctor.health(new JSONObject().put("core", true).put("sources", secret)
        .put("verified", "192.0.2.42")).equals("0 ист. · 0 узл."));
    JSONObject ru = server("RU", 1).put("expires", Net.now() + 60), de = server("DE", 2);
    List<JSONObject> pool = Arrays.asList(ru, de, server("GB", 3), ru);
    check(MultiHop.select(pool, 1, "", 0, false).size() == 2);
    check(MultiHop.select(pool, 2, "DE", 0, true).size() == 2);
    MultiHop f = (MultiHop) MultiHop.select(pool, 1, "DE", 0, false).get(0);
    MultiHop r = (MultiHop) MultiHop.select(pool, 2, "DE", 0, false).get(0);
    check(MultiHop.path(f).equals("RU → DE"));
    check(MultiHop.path(r).equals("DE → RU"));
    check(!MultiHop.matches(r, 1, "DE") && !MultiHop.matches(f, 2, ""));
    check(!MultiHop.matches(r, 0, "") && !MultiHop.matches(de, 1, "DE"));
    check(MultiHop.matches(de, 0, "DE") && MultiHop.matches(ru, 0, ""));
    check(
        f.getLong("expires") == ru.getLong("expires")
            && r.getLong("expires") == f.getLong("expires"));
    check(!f.has("probeExit") && !f.has("tested") && !f.has("videoMeasured"));
    check(!f.getString("id").equals(r.getString("id")));
    check(MultiHop.copy(f) instanceof MultiHop);
    check(!MultiHop.eligible(f));
    check(!MultiHop.eligible(server("RU", 6).put("remaining", 0)));
    check(!MultiHop.eligible(server("RU", 6).put("expires", Net.now() - 1)));
    check(!MultiHop.eligible(server("DE", 6).put("checked", Net.now() - 361)));
    check(!MultiHop.eligible(server("RU", 6).put("origin", "unknown")));
    for (String field : new String[] {"private", "trial", "individual", "lease", "localPending"})
      check(!MultiHop.eligible(server("RU", 7).put(field, true)));
    JSONObject bad = server("RU", 6);
    for (String host :
        new String[] {
          "localhost", "10.0.1.1", "127.0.0.1", "169.254.169.254", "100.64.1.1", "0.0.0.0", "::1"
        }) {
      bad.getJSONObject("node").put("host", host);
      check(!MultiHop.eligible(bad));
    }
    bad.getJSONObject("node").put("host", de.getJSONObject("node").getString("host"));
    refuse(Arrays.asList(bad, de), 1, "");
    bad.getJSONObject("node").put("security", "none");
    check(!MultiHop.eligible(bad));
    bad.getJSONObject("node").put("security", "tls");
    check(MultiHop.eligible(bad));
    bad.getJSONObject("node").put("allowInsecure", true);
    check(!MultiHop.eligible(bad));
    refuse(pool, 1, "US");
    refuse(pool, 2, "RU");
    refuse(Collections.singletonList(ru), 1, "");
    refuse(Collections.singletonList(de), 2, "");
    refuse(pool, 5, "");
    List<JSONObject> many = new ArrayList<>();
    for (int i = 1; i < 50; i++) many.add(server(i % 2 == 0 ? "RU" : "DE", i));
    List<JSONObject> routes = MultiHop.select(many, 1, "", 0, false);
    check(routes.size() == MultiHop.LIMIT);
    check(routes.stream().map(x -> ((MultiHop) x).entry.optString("id")).distinct().count() >= 2);
    check(
        routes.stream().map(x -> x.optJSONObject("node").optString("host")).distinct().count()
            >= 2);
    JSONArray obs = MultiHop.outbounds(f, Net.route(f));
    check(obs.length() == 2 && "proxy".equals(obs.getJSONObject(0).getString("tag")));
    check(
        obs.getJSONObject(0)
            .getJSONObject("streamSettings")
            .getJSONObject("sockopt")
            .getString("dialerProxy")
            .equals(obs.getJSONObject(1).getString("tag")));
    check(!obs.getJSONObject(1).getJSONObject("streamSettings").has("sockopt"));
    check(!de.has("entry") && !de.has("sockopt") && de.has("tested"));
    JSONArray plain = MultiHop.outbounds(de.put("entry", ru), Net.route(de));
    check(
        plain.length() == 1
            && !plain.getJSONObject(0).getJSONObject("streamSettings").has("sockopt"));
    f.entryIP = "192.0.2.2";
    f.checkExit("192.0.2.3", "192.0.2.1");
    for (String exit : new String[] {"192.0.2.2", "192.0.2.1", "::1"}) {
      try {
        f.checkExit(exit, "192.0.2.1");
        throw new AssertionError();
      } catch (IOException expected) {
        count++;
      }
    }
    System.out.println("MultiHop assertions passed: " + count);
  }

  public static void main(String[] args) throws Exception {
    if (args.length == 0) {
      run();
      return;
    }
    if (args[0].equals("udp")) {
      Direct.dns(Integer.parseInt(args[1]), System.getenv("RADAR_LAB_AUTH"));
      return;
    }
    // Fixtures for the isolated loopback test, never deployed to an APK.
    JSONArray nodes =
        new JSONArray(new BufferedReader(new InputStreamReader(System.in)).readLine());
    JSONObject a = server("RU", 1), b = server("DE", 2);
    for (int i = 0; i < 2; i++) {
      JSONObject n = (i == 0 ? a : b).getJSONObject("node"), src = nodes.getJSONObject(i);
      for (String k : new String[] {"auth", "pbk", "port", "flow"}) n.put(k, src.get(k));
    }
    MultiHop pair = (MultiHop) MultiHop.select(Arrays.asList(a, b), 1, "", 0, false).get(0);
    if (nodes.length() == 3) {
      // Third element designates the failed leg, not a third hop. Selection runs
      // before loopback substitution, with distinct synthetic public fixture IPs.
      boolean entry = nodes.getString(2).equals("entry");
      JSONObject old = server(entry ? "RU" : "DE", 3);
      JSONObject broken =
          MultiHop.select(Arrays.asList(old, entry ? b : a), 1, "DE", 0, false).get(0);
      pair =
          (MultiHop)
              MultiHop.replacements(
                      broken, Arrays.asList(broken, pair), 1, "DE", Collections.emptySet())
                  .get(0);
    }
    JSONArray obs = MultiHop.outbounds(pair, Net.route(pair));
    for (int i = 0; i < 2; i++)
      obs.getJSONObject(i).getJSONObject("settings").put("address", "127.0.0.1");
    System.out.print(obs);
  }
}
