package net.radarvpn.tv;

import android.app.AlertDialog;
import android.content.*;
import android.os.Build;
import android.text.*;
import android.view.*;
import android.widget.*;
import java.util.*;
import org.json.*;

/** Two pinned legs. Never send an imported credential to the catalogue or the trial API. */
final class Cascade {
  static final String STORE = "manualRoute";
  final Main a;
  final SharedPreferences p;
  final JSONObject[] legs = new JSONObject[2];
  final Button[] buttons = new Button[2];
  final LinearLayout body;
  final TextView hint;
  Button start, swap;
  List<JSONObject> choices;

  static JSONObject imported(String text) throws Exception {
    String uri = text.trim();
    JSONObject x = Direct.parse(uri);
    if (!x.getJSONObject("node").getString("network").matches("tcp|raw")
        || !x.getJSONObject("node").optString("flow").matches("(|xtls-rprx-vision)"))
      throw new Net.Failure("Нужен VLESS TCP с TLS или REALITY");
    return x.put("manualUri", uri);
  }

  static String address(JSONObject x) {
    return x.optJSONObject("node").optString("host");
  }

  static String label(JSONObject row) {
    String id = row.optString("id");
    return row.has("manualUri") ? "Свой VLESS · " + address(row)
        : ServerSource.kind(row) + " · " + Net.country(row) + "  ·  " + address(row) + "  ·  " + id.substring(0, Math.min(6, id.length()));
  }

  static String key(JSONObject first, JSONObject last) {
    return "hop/" + first.optString("id") + "/" + last.optString("id");
  }

  static List<JSONObject> catalog(Context ctx) throws Exception {
    SharedPreferences p = ctx.getSharedPreferences("radar", 0);
    List<JSONObject> rows = p.getBoolean("directFeed", false)
        ? Direct.load(ctx, "", true) : Net.publicList(ctx, "", true);
    Direct.supplement(ctx, rows, false);
    rows.removeIf(x -> !MultiHop.eligible(x));
    rows.sort((x, y) -> Double.compare(Net.score(y, 1), Net.score(x, 1)));
    if (rows.isEmpty()) throw new Net.Failure("Нет проверенных VLESS TCP · повтори позже");
    return rows;
  }

  static JSONObject refresh(JSONObject selected, List<JSONObject> rows) throws Net.Failure {
    for (JSONObject x : rows) {
      if (MultiHop.eligible(x) && selected.optString("id").equals(x.optString("id"))
          && address(selected).equals(address(x))
          && selected.optString("country").equals(x.optString("country"))) return x;
    }
    throw new Net.Failure("Узел выбыл из каталога · выбери другой в разделе «Каскад»");
  }

  static List<JSONObject> resolve(Context ctx, SharedPreferences p) throws Exception {
    JSONArray route;
    try {
      route = new JSONArray(Vault.open(p, STORE));
      if (route.length() != 2) throw new JSONException("route");
    } catch (Exception missing) {
      throw new Net.Failure("Выбери вход и выход в разделе «Каскад»");
    }
    JSONObject[] pair = {route.getJSONObject(0), route.getJSONObject(1)};
    List<JSONObject> pending = new ArrayList<>(), rows = null;
    for (int i = 0; i < 2; i++) {
      JSONObject leg = pair[i];
      if (leg.has("manualUri")) {
        // Reparse the URI every time. Never trust a cached test or a pasted node object.
        pair[i] = imported(leg.getString("manualUri"));
        pair[i].remove("manualUri");
        pair[i].put("manualInput", true);
        pending.add(pair[i]);
      } else if (!MultiHop.eligible(leg)) {
        if (rows == null) rows = catalog(ctx);
        pair[i] = refresh(leg, rows);
      }
    }
    if (!key(pair[0], pair[1]).equals(p.getString("hopPair", ""))
        || address(pair[0]).equals(address(pair[1])))
      throw new Net.Failure("Проверь выбор входа и выхода");
    if (!pending.isEmpty()) {
      Device.checkCancelled();
      if (!p.getBoolean("consent5", false)) throw new Net.Failure("Подтверди сетевую проверку");
      if (ctx instanceof Tunnel) Tunnel.state = "Проверка введённых серверов";
      go.Seq.setContext(ctx.getApplicationContext());
      libv2ray.Libv2ray.initCoreEnv(ctx.getFilesDir().getAbsolutePath(), "");
      String direct = Net.ip(Net.read(Net.TRACE, 16384));
      List<JSONObject> good = Device.rank(ctx, pending, direct, 1,
          Collections.emptySet(), pending.size(), ctx instanceof Tunnel);
      for (int i = 0; i < 2; i++) {
        if (!pair[i].optBoolean("localPending")) continue;
        String id = pair[i].getString("id");
        for (JSONObject tested : good) if (id.equals(tested.optString("id"))) pair[i] = tested;
        if (!MultiHop.eligible(pair[i]))
          throw new Net.Failure((i == 0 ? "Вход" : "Выход") + " не прошёл проверку");
      }
    }
    List<JSONObject> result = new ArrayList<>();
    result.add(MultiHop.fixed(pair[0], pair[1]));
    return result;
  }

  Cascade(Main main) {
    a = main;
    p = a.p;
    body = a.subpage(4, "Каскад");
    if (Tunnel.busy) {
      a.add(body, a.label("Отключи VPN перед сменой маршрута", 17, a.MUTED));
      a.add(body, a.key("К подключению", v -> a.home()));
      hint = null;
      return;
    }
    Button auto = a.key("Автоматически  ·  Россия → самый быстрый выход", v -> {
      if (Tunnel.busy) return;
      a.cancelScan();
      p.edit().putInt("cascade", MultiHop.FROM_RU).remove("hopCountry").apply();
      a.home();
      a.begin(null);
    });
    a.add(body, auto);
    a.add(body, a.label("Вручную", 19, a.WHITE));
    for (int i = 0; i < 2; i++) {
      int slot = i;
      buttons[i] = a.key("", v -> choose(slot));
      a.add(body, buttons[i]);
    }
    swap = a.key("⇅   Поменять местами", v -> {
      JSONObject saved = legs[0];
      legs[0] = legs[1];
      legs[1] = saved;
      redraw();
    });
    a.add(body, swap);
    start = a.key("Подключить каскад", v -> save());
    a.add(body, start);
    hint = a.label("", 15, a.MUTED);
    a.add(body, hint);
    a.add(body, a.key("Один сервер  ·  отключить каскад", v -> {
      if (Tunnel.busy) return;
      p.edit().remove("cascade").apply();
      a.home();
    }));
    if (p.contains("enc." + STORE)) {
      a.add(body, a.key("Удалить сохранённую пару", v -> {
        if (Tunnel.busy) return;
        SharedPreferences.Editor edit = p.edit().remove("enc." + STORE).remove("hopPair");
        if (MultiHop.direction(p) == MultiHop.MANUAL) edit.remove("cascade");
        edit.apply();
        new Cascade(a);
      }));
      task("Читаем сохранённую пару…", () -> {
        JSONArray saved = new JSONArray(Vault.open(p, STORE));
        JSONObject first = saved.getJSONObject(0), last = saved.getJSONObject(1);
        return () -> { legs[0] = first; legs[1] = last; redraw(); };
      });
    } else redraw();
    if (a.tv) auto.requestFocus();
  }

  void redraw() {
    for (int i = 0; i < 2; i++) {
      buttons[i].setText((i == 0 ? "1   Вход" : "2   Выход") + "   ·   "
          + (legs[i] == null ? "Выбрать сервер" : label(legs[i])));
      buttons[i].setEnabled(true);
    }
    boolean ready = legs[0] != null && legs[1] != null;
    boolean same = ready && address(legs[0]).equals(address(legs[1]));
    start.setEnabled(ready && !same);
    start.setAlpha(start.isEnabled() ? 1f : .45f);
    swap.setEnabled(ready);
    swap.setAlpha(ready ? 1f : .45f);
    hint.setText(same ? "Нужны два разных IP-адреса"
        : "Сайт увидит IP выхода. Вручную узлы не заменяются без твоего выбора. "
            + "Для публичных узлов особенно важно шифрование.");
  }

  interface Work { Runnable run() throws Exception; }

  void task(String message, Work work) {
    a.cancelScan();
    hint.setText(message);
    for (Button b : new Button[] {buttons[0], buttons[1], start, swap}) b.setEnabled(false);
    a.scanner = new Thread(() -> {
      Thread current = Thread.currentThread();
      Runnable done;
      try {
        done = work.run();
      } catch (Exception e) {
        String error = e instanceof Net.Failure ? e.getMessage() : "Не удалось выполнить проверку";
        done = () -> hint.setText(error);
      }
      Runnable next = done;
      a.runOnUiThread(() -> {
        if (current != a.scanner || a.isDestroyed() || a.isFinishing() || a.section != 4) return;
        a.scanner = null;
        redraw();
        if (Tunnel.busy) { a.home(); return; }
        next.run();
      });
    });
    a.scanner.start();
  }

  void save() {
    if (Tunnel.busy || !start.isEnabled()) return;
    task("Сохраняем маршрут…", () -> {
      String sealed = Vault.seal(STORE, new JSONArray().put(legs[0]).put(legs[1]).toString());
      return () -> {
        p.edit().putString("enc." + STORE, sealed).putString("hopPair", key(legs[0], legs[1]))
            .putInt("cascade", MultiHop.MANUAL).apply();
        a.home();
        a.begin(null);
      };
    });
  }

  void choose(int i) {
    new AlertDialog.Builder(a).setTitle(i == 0 ? "Вход" : "Выход")
        .setItems(new String[]{"Из проверенных серверов", "Ввести ссылку VLESS"}, (d, k) -> {
          if (k == 1) { input(i); return; }
          if (choices != null && choices.stream().anyMatch(MultiHop::eligible)) list(i);
          else task("Получаем список серверов…", () -> {
            List<JSONObject> rows = catalog(a);
            return () -> { choices = rows; list(i); };
          });
        }).show();
  }

  void list(int slot) {
    List<JSONObject> rows = new ArrayList<>();
    List<String> titles = new ArrayList<>();
    for (JSONObject x : choices) {
      if (!MultiHop.eligible(x)) continue;
      if (legs[1 - slot] != null && address(legs[1 - slot]).equals(address(x))) continue;
      rows.add(x);
      titles.add(label(x) + String.format(Locale.getDefault(), "\n%.1f Мбит/с   ·   %d мс",
          x.optDouble("mbps"), x.optInt("latency")));
    }
    if (rows.isEmpty()) {
      hint.setText("Другого адреса нет. Введи ссылку или обнови список.");
      choices = null;
      return;
    }
    new AlertDialog.Builder(a).setTitle("Серверы по скорости")
        .setItems(titles.toArray(new String[0]), (d, k) -> {
          legs[slot] = rows.get(k);
          redraw();
        }).setNeutralButton("Обновить", (d, k) -> { choices = null; choose(slot); }).show();
  }

  void input(int slot) {
    EditText field = new EditText(a);
    field.setSingleLine();
    field.setHint("vless://…");
    field.setSaveEnabled(false);
    field.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_PASSWORD
        | InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS);
    if (Build.VERSION.SDK_INT >= 26) field.setImportantForAutofill(View.IMPORTANT_FOR_AUTOFILL_NO);
    AlertDialog dialog = new AlertDialog.Builder(a).setTitle("VLESS TCP · TLS или REALITY")
        .setMessage("Только свой разрешённый доступ с публичным IPv4. Ссылка хранится на устройстве.")
        .setView(field).setNegativeButton("Отмена", null).setPositiveButton("Применить", null).create();
    dialog.getWindow().addFlags(WindowManager.LayoutParams.FLAG_SECURE);
    dialog.setOnDismissListener(d -> field.setText(""));
    dialog.show();
    dialog.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener(v -> {
      try {
        legs[slot] = imported(field.getText().toString());
        dialog.dismiss();
        redraw();
      } catch (Exception invalid) {
        field.setError("Проверь адрес и параметры VLESS TCP");
      }
    });
  }
}
