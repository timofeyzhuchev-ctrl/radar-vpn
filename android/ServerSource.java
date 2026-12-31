package net.radarvpn.tv;

import org.json.JSONObject;

/** Labels come from the acquisition path, never a provider-supplied display name. */
final class ServerSource {
  static final String OWN = "Свой", PARTNER = "Партнёрский", PUBLIC = "Публичный";
  static final String UNKNOWN = "Источник неизвестен";
  static final String WARNING = "Не передавай личные данные без шифрования.";

  static String kind(JSONObject row) {
    if (row.optBoolean("individual")) return PARTNER;
    if (row.optBoolean("trial")) {
      if (row.optBoolean("ownAccess")) return OWN;
      return row.optBoolean("partnerAccess") ? PARTNER : UNKNOWN;
    }
    if (row.optBoolean("manualInput") || row.has("manualUri")) return OWN;
    String origin = row.optString("origin");
    if (Net.PRIMARY.equals(origin) || Net.ALT.equals(origin) || row.optBoolean("directFeed"))
      return PUBLIC;
    return UNKNOWN;
  }

  static boolean untrusted(String kind) {
    return PUBLIC.equals(kind) || UNKNOWN.equals(kind);
  }

  static String label(JSONObject row) {
    String last = kind(row);
    boolean warn = untrusted(last);
    String text = last;
    if (row instanceof MultiHop) {
      String first = kind(((MultiHop) row).entry);
      text = first + " → " + last;
      warn |= untrusted(first);
    }
    return warn ? text + " · " + WARNING : text;
  }
}
