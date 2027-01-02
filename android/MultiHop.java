package net.radarvpn.tv;

import android.content.*;
import java.io.IOException;
import java.util.*;
import org.json.*;

/**
 * An in-memory route, never decoded from a subscription or cached as a single server. Only a
 * locally constructed instance can add an outbound or a dialer.
 */
final class MultiHop extends JSONObject {
  static final int OFF = 0, FROM_RU = 1, TO_RU = 2, MANUAL = 3;
  static final String[] LABELS = {"Один сервер", "Россия → за рубеж", "Из-за рубежа → Россия", "Ручной каскад"};
  static final int LIMIT = 8;
  final JSONObject entry;
  String entryIP;

  private MultiHop(JSONObject first, JSONObject last) throws Exception {
    super(last.toString());
    entry = new JSONObject(first.toString());
    put("id", "hop/" + first.getString("id") + "/" + last.getString("id"));
    put("checked", Math.min(first.getLong("checked"), last.getLong("checked")));
    long a = first.optLong("expires"), b = last.optLong("expires");
    put("expires", a == 0 || b == 0 ? Math.max(a, b) : Math.min(a, b));
    // Estimates for initial ordering only. Neither leg's test proves the chain.
    put("mbps", Math.min(first.getDouble("mbps"), last.getDouble("mbps")));
    put("latency", first.optInt("latency", 5000) + last.optInt("latency", 5000));
    put("stability", first.optDouble("stability", 0) * last.optDouble("stability", 0));
    for (String field :
        new String[] {
          "tested",
          "videoMeasured",
          "probeExit",
          "directFeed",
          "localPending",
          "wanted",
          "recent",
          "experience"
        }) remove(field);
  }

  private MultiHop(MultiHop route) throws Exception {
    super(route.toString());
    entry = new JSONObject(route.entry.toString());
  }

  static JSONObject copy(JSONObject item) throws Exception {
    return item instanceof MultiHop
        ? new MultiHop((MultiHop) item)
        : new JSONObject(item.toString());
  }

  static int direction(SharedPreferences prefs) {
    int direction = prefs.getInt("cascade", OFF);
    return direction >= OFF && direction < LABELS.length ? direction : OFF;
  }

  static String pickKey(SharedPreferences prefs) {
    return direction(prefs) == OFF ? "country" : "hopCountry";
  }

  static boolean automatic(SharedPreferences p) {
    return direction(p) == FROM_RU && p.getString("hopCountry", "").isEmpty();
  }

  static int mode(SharedPreferences p) {
    return automatic(p) ? 1 : p.getInt("mode", 0);
  }

  static String filter(SharedPreferences p, int direction) {
    return p.getString(direction == MANUAL ? "hopPair" : direction == OFF ? "country" : "hopCountry", "");
  }

  // Explicit routes are not subject to the eight automatic combinations or a RU restriction.
  static MultiHop fixed(JSONObject a, JSONObject b) throws Exception {
    if (!eligible(a) || !eligible(b)) throw new Net.Failure("Выбранный узел недоступен");
    if (a.getString("id").equals(b.getString("id")) || host(a).equals(host(b)))
      throw new Net.Failure("Выбери два разных адреса");
    return new MultiHop(a, b);
  }

  static boolean eligible(JSONObject x) {
    if (x == null
        || x instanceof MultiHop
        || !Net.valid(x)
        || x.has("manualUri")
        || x.has("private")
        || x.has("trial")
        || x.has("individual")
        || x.has("lease")
        || x.has("localPending")
        || !x.optString("id").matches("[a-zA-Z0-9_-]{1,80}")) return false;
    String origin = x.optString("origin");
    if (!Net.PRIMARY.equals(origin)
        && !Net.ALT.equals(origin)
        && !(origin.isEmpty() && x.optBoolean("directFeed") && x.has("tested"))) return false;
    try {
      JSONObject n = x.getJSONObject("node");
      if (!"vless".equals(n.optString("proto"))
          || !n.optString("network").matches("tcp|raw")
          || !n.optString("security").matches("tls|reality")
          || !n.optString("sni").matches("[a-zA-Z0-9.-]{1,253}")
          || !n.optString("flow").matches("(|xtls-rprx-vision)")
          || n.optInt("port") < 1
          || n.optInt("port") > 65535
          || !UUID.fromString(n.getString("auth")).toString().equalsIgnoreCase(n.getString("auth"))
          || n.optBoolean("allowInsecure")
          || n.optBoolean("insecure")) return false;
      if ("reality".equals(n.getString("security"))
          && (!n.optString("pbk").matches("[A-Za-z0-9_-]{43}")
              || !n.getString("sid").matches("([0-9a-fA-F]{2}){0,8}"))) return false;
      Direct.publicAddress(n.getString("host"));
      return true;
    } catch (Exception invalid) {
      return false;
    }
  }

  static boolean matches(JSONObject x, int direction, String foreign) {
    if (direction == OFF)
      return !(x instanceof MultiHop)
          && (foreign.isEmpty() || foreign.equals(x.optString("country")));
    if (!(x instanceof MultiHop)) return false;
    if (direction == MANUAL)
      return !foreign.isEmpty() && foreign.equals(x.optString("id"));
    String a = ((MultiHop) x).entry.optString("country"), b = x.optString("country");
    if (direction == FROM_RU && "RU".equals(a) && !"RU".equals(b))
      return foreign.isEmpty() || foreign.equals(b);
    if (direction == TO_RU && "RU".equals(b) && !"RU".equals(a))
      return foreign.isEmpty() || foreign.equals(a);
    return false;
  }

  // Keep the best credential per address ahead of aliases. Do not remove alternative
  // credentials: two keys for the same host can have different availability.
  private static void distinctHostsFirst(List<JSONObject> ranked) {
    Set<String> seen = new HashSet<>();
    List<JSONObject> aliases = new ArrayList<>();
    int distinct = 0;
    for (JSONObject row : ranked) {
      if (seen.add(host(row))) ranked.set(distinct++, row);
      else aliases.add(row);
    }
    for (JSONObject alias : aliases) ranked.set(distinct++, alias);
  }

  // A missing API may supply the only RU leg. Preserve the original check time,
  // never supersede live rows, and never revive a row an answering source dropped.
  static void restoreMissing(Map<String, JSONObject> live, List<JSONObject> cached,
      Set<String> missing) {
    // Keep the normal validity window during a total outage. Partial catalogues
    // only borrow recently checked rows, never a replacement for a live ID.
    long maxAge = live.isEmpty() ? 360 : 120;
    for (JSONObject row : cached) {
      String origin = row.optString("origin");
      long age = Net.now() - row.optLong("checked");
      if ((Net.PRIMARY.equals(origin) || Net.ALT.equals(origin))
          && missing.contains(origin) && age >= 0 && age < maxAge
          && !row.has("manualInput") && !row.has("directFeed") && eligible(row))
        live.putIfAbsent(row.optString("id"), row);
    }
  }

  static List<JSONObject> select(
      List<JSONObject> source, int direction, String foreign, int mode, boolean countries)
      throws Exception {
    if (direction != FROM_RU && direction != TO_RU)
      throw new Net.Failure("Сначала выбери оба узла");
    List<JSONObject> ru = new ArrayList<>(), other = new ArrayList<>(), result = new ArrayList<>();
    Set<String> ids = new HashSet<>();
    for (JSONObject x : source) {
      if (!eligible(x) || !ids.add(x.getString("id"))) continue;
      if ("RU".equals(x.getString("country"))) ru.add(x);
      else if (countries || foreign.isEmpty() || foreign.equals(x.getString("country")))
        other.add(x);
    }
    if (ru.isEmpty()) throw new Net.Failure("Нет серверов для каскада в России");
    if (other.isEmpty())
      throw new Net.Failure("Нет серверов для каскада за рубежом · смени страну");
    Comparator<JSONObject> best = (a, b) -> Double.compare(Net.score(b, mode), Net.score(a, mode));
    ru.sort(best);
    other.sort(best);
    if (!countries) {
      distinctHostsFirst(ru);
      distinctHostsFirst(other);
    }
    // Visit both axes before reusing a slow first hop. Bound memory even for huge inventories.
    for (int k = 0; k < Math.min(ru.size() + other.size() - 1, 2 * LIMIT); k++) {
      for (int i = 0; i <= k; i++) {
        if (i >= ru.size() || k - i >= other.size()) continue;
        JSONObject r = ru.get(i), f = other.get(k - i);
        if (r.getJSONObject("node")
            .getString("host")
            .equals(f.getJSONObject("node").getString("host"))) continue;
        MultiHop pair = direction == FROM_RU ? new MultiHop(r, f) : new MultiHop(f, r);
        if (matches(pair, direction, countries ? "" : foreign)) result.add(pair);
        if (result.size() == LIMIT && !countries) return result;
      }
      if (!result.isEmpty() && countries) {
        other.removeIf(
            x ->
                ru.stream()
                    .noneMatch(
                        y ->
                            !y.optJSONObject("node")
                                .optString("host")
                                .equals(x.optJSONObject("node").optString("host"))));
        return other;
      }
    }
    if (result.isEmpty()) throw new Net.Failure("Нет серверов для независимого каскада");
    return result;
  }

  private static String host(JSONObject row) {
    return row.optJSONObject("node").optString("host");
  }

  // Avoid testing two routes through the same dead leg in both parallel slots.
  // Within a tier keep Smart's ordering. Credentials on the same IP are not independent.
  static void diversify(List<JSONObject> ready) {
    if (ready.size() < 3 || !(ready.get(0) instanceof MultiHop)) return;
    MultiHop first = (MultiHop) ready.get(0);
    for (int i = 1; i < ready.size(); i++) {
      MultiHop other = (MultiHop) ready.get(i);
      if (!host(first.entry).equals(host(other.entry)) && !host(first).equals(host(other))) {
        if (i > 1) ready.add(1, ready.remove(i));
        return;
      }
    }
  }

  static List<JSONObject> replacements(
      JSONObject broken, List<JSONObject> pool, int direction, String foreign, Set<String> failed) {
    List<JSONObject> alternatives = new ArrayList<>();
    if (direction == MANUAL || !(broken instanceof MultiHop)) return alternatives;
    MultiHop old = (MultiHop) broken;
    Set<String> seen = new HashSet<>(failed);
    seen.add(old.optString("id"));
    for (JSONObject item : pool) {
      if (!(item instanceof MultiHop)
          || !matches(item, direction, foreign)
          || !Net.valid(item)
          || !seen.add(item.optString("id"))) continue;
      MultiHop pair = (MultiHop) item;
      if (host(old.entry).equals(host(pair.entry)) && host(old).equals(host(pair))) continue;
      alternatives.add(pair);
    }
    // A previously measured pair is useful, but still has to pass a fresh full check.
    alternatives.sort(
        Comparator.comparingInt(
            v -> {
              MultiHop pair = (MultiHop) v;
              boolean shared =
                  host(old.entry).equals(host(pair.entry)) || host(old).equals(host(pair));
              return (shared ? 2 : 0) + (pair.has("tested") ? 0 : 1);
            }));
    diversify(alternatives);
    return alternatives;
  }

  static JSONArray outbounds(JSONObject item, JSONObject exit) throws Exception {
    if (!(item instanceof MultiHop)) return new JSONArray().put(exit);
    MultiHop pair = (MultiHop) item;
    if (!Net.valid(pair) || !eligible(pair.entry)) throw new IOException();
    JSONObject first = Net.outbound(pair.entry.getJSONObject("node")).put("tag", "radar-entry");
    // Xray dispatches to the first outbound by default, including UDP from the TUN.
    // Only the transport socket to the exit is dialled via the entry.
    exit.getJSONObject("streamSettings")
        .put("sockopt", new JSONObject().put("dialerProxy", "radar-entry"));
    return new JSONArray().put(exit).put(first);
  }

  void checkExit(String exit, String direct) throws IOException {
    if (entryIP == null
        || entryIP.equals(direct)
        || entryIP.equals(exit)
        || exit.equals(direct)
        || direct.contains(":") != exit.contains(":")
        || direct.contains(":") != entryIP.contains(":"))
      throw new Net.Failure("Не подтверждены два разных узла");
  }

  static String path(JSONObject item) {
    return item instanceof MultiHop
        ? ((MultiHop) item).entry.optString("country") + " → " + item.optString("country")
        : Net.country(item);
  }
}
