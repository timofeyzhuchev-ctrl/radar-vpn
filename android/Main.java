package net.radarvpn.tv;

import android.app.*;
import android.content.*;
import android.graphics.*;
import android.graphics.drawable.*;
import android.net.VpnService;
import android.os.*;
import android.view.*;
import android.widget.*;
import java.text.DateFormat;
import java.util.*;
import org.json.*;

public class Main extends Activity {
  int ICE = 0xff38bdf8,
      WHITE = 0xfff8fafc,
      GREEN = 0xff22f5a0,
      MUTED = 0xffa4b5ca,
      VIOLET = 0xff31e6d4;
  int mode, sort, section;
  boolean light, effects;
  int theme, background, periodIndex;
  final String[] designs = {
    "Midnight", "Arctic", "Cyber", "Emerald", "AMOLED", "Light", "Sunset", "Titanium"
  };
  final int[] colors = {
    0xff46caff, 0xff76eaff, 0xffbf9dff, 0xff45f5bc, 0xff68d4ff, 0xff006d87, 0xffffac81, 0xffc2cfde
  };
  final int[] bases = {
    0xff070c14, 0xff10263a, 0xff17112d, 0xff07201e, 0xff000000, 0xffedf7ff, 0xff27141f, 0xff18202b
  };
  final int[] accents = {
    0xff31e6d4, 0xff8db1ff, 0xff8898ff, 0xff30c5ad, 0xff57f8d3, 0xff007a86, 0xffff7a9e, 0xff839db6
  };

  int tint() {
    if (Tunnel.active) return GREEN;
    if (!Tunnel.busy)
      return Tunnel.state.startsWith("Готов") || Tunnel.state.startsWith("Таймер")
          ? 0xff9fb7c9
          : 0xffff807c;
    if (Tunnel.state.contains("Переподключение") || Tunnel.state.contains("ожидание"))
      return 0xffffaa60;
    if (Tunnel.state.contains("Провер") || Tunnel.state.contains("Тест")) return 0xffb99cff;
    return ICE;
  }

  boolean tv, servers = false;
  SharedPreferences p;
  TextView status, stats;
  Button action, chooseCountry, recheck;
  Radar radar;
  Trace graph;
  Thread scanner;
  boolean autoLaunch, claimOnStart;
  TextView trialLine;
  boolean sending, polling;
  long nextPoll, stopPoll;

  boolean pending() {
    String phase = p.getString("phase", "");
    return "seeking".equals(phase) || "checking".equals(phase);
  }

  void pollTrial() {
    long now = SystemClock.elapsedRealtime();
    if (MultiHop.direction(p) != MultiHop.OFF
        || p.getBoolean("directFeed", false)
        || !Access.paired(p)
        || sending
        || polling
        || !pending()
        || now < nextPoll
        || now >= stopPoll) return;
    nextPoll = now + 8000;
    polling = true;
    new Thread(
            () -> {
              boolean ok = false;
              try {
                Access.call(p, "status", "");
                ok = true;
              } catch (Exception ignored) {
              }
              final boolean success = ok;
              runOnUiThread(
                  () -> {
                    polling = false;
                    if (isDestroyed() || isFinishing()) return;
                    if (success && !pending()) {
                      notice(Access.summary(p));
                      if (Tunnel.active
                          && "held".equals(p.getString("phase", ""))
                          && !p.getBoolean("restored", false)) Tunnel.requestAction(false);
                      refresh();
                    }
                  });
            })
        .start();
  }

  void cancelScan() {
    if (scanner != null) scanner.interrupt();
    scanner = null;
  }

  protected void onDestroy() {
    cancelScan();
    super.onDestroy();
  }

  String target;
  Handler h = new Handler(Looper.getMainLooper());

  int d(int n) {
    return Math.round(n * getResources().getDisplayMetrics().density);
  }

  LinearLayout group(boolean horizontal) {
    LinearLayout v = new LinearLayout(this);
    v.setOrientation(horizontal ? 0 : 1);
    v.setGravity(Gravity.CENTER);
    return v;
  }

  GradientDrawable card(int color, int edge, int radius) {
    GradientDrawable g = new GradientDrawable();
    g.setColor(color);
    g.setCornerRadius(d(radius));
    g.setStroke(d(1), edge);
    return g;
  }

  TextView label(String t, int size, int color) {
    TextView v = new TextView(this);
    v.setTextColor(color);
    v.setText(t);
    v.setTextSize(size);
    v.setGravity(17);
    v.setPadding(d(5), d(5), d(5), d(5));
    return v;
  }

  Button key(String name, View.OnClickListener listener) {
    Button b = new Button(this);
    b.setStateListAnimator(null);
    b.setElevation(0);
    if (Build.VERSION.SDK_INT >= 26) b.setDefaultFocusHighlightEnabled(false);
    b.setText(name);
    b.setTextSize(tv ? 18 : 15);
    b.setAllCaps(false);
    b.setFocusable(true);
    b.setOnClickListener(listener);
    b.setMinHeight(d(tv ? 55 : 48));
    b.setPadding(d(12), d(8), d(12), d(8));
    b.setTextColor(WHITE);
    b.setBackground(card((light ? 0xeef9fdff : 0xeb111827), 0xff34415d, 22));
    b.setOnFocusChangeListener(
        (v, f) -> {
          b.setTextColor(f ? (light ? Color.WHITE : 0xff080b12) : WHITE);
          b.setBackground(
              card(f ? ICE : (light ? 0xeef9fdff : 0xeb111827), f ? WHITE : 0xff34415d, 22));
          if (effects)
            b.animate().scaleX(f ? 1.035f : 1).scaleY(f ? 1.035f : 1).setDuration(130).start();
        });
    return b;
  }

  void add(LinearLayout g, View v) {
    LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(-1, -2);
    lp.setMargins(d(10), d(5), d(10), d(5));
    g.addView(v, lp);
  }

  LinearLayout page() {
    ScrollView scroll = new ScrollView(this);
    scroll.setFillViewport(true);
    scroll.setVerticalScrollBarEnabled(false);
    scroll.setHorizontalScrollBarEnabled(false);
    scroll.setOverScrollMode(View.OVER_SCROLL_NEVER);
    scroll.setVerticalFadingEdgeEnabled(false);
    scroll.setBackground(
        new GradientDrawable(
            GradientDrawable.Orientation.TL_BR,
            light
                ? new int[] {0xffe4f5fc, 0xfff5f9ff, 0xffdcf5f4}
                : theme == 4
                    ? new int[] {Color.BLACK, Color.BLACK}
                    : new int[] {
                      Color.rgb(
                          (int) (Color.red(ICE) * .16),
                          (int) (Color.green(ICE) * .16),
                          (int) (Color.blue(ICE) * .16)),
                      background,
                      background
                    }));
    LinearLayout body = group(false);
    if (!tv || section != 0) body.setGravity(Gravity.TOP | Gravity.CENTER_HORIZONTAL);
    body.setPadding(d(tv ? 32 : 12), d(tv ? 8 : 16), d(tv ? 32 : 12), d(tv ? 8 : 16));
    scroll.addView(body);
    LinearLayout screen = group(false);
    screen.setBackgroundColor(background);
    screen.addView(scroll, new LinearLayout.LayoutParams(-1, 0, 1));
    LinearLayout bar = group(true);
    bar.setPadding(d(8), d(5), d(8), d(6));
    bar.setBackgroundColor(light ? 0xffe4f5fc : 0xff09121e);
    String[] names = {"Главная", "Серверы", "Статистика", "Настройки", "Каскад"};
    for (int position : new int[] {0, 1, 4, 2, 3}) {
      Button nav =
          key(
              names[position],
              v -> {
                if (position == section) {
                  scroll.smoothScrollTo(0, 0);
                  return;
                }
                if (position == 0) home();
                if (position == 1) catalog();
                if (position == 2) history();
                if (position == 3) settings();
                if (position == 4) new Cascade(this);
              });
      nav.setPadding(0, d(5), 0, d(5));
      nav.setTextSize(tv ? 15 : 11);
      if (Build.VERSION.SDK_INT >= 26) nav.setAutoSizeTextTypeUniformWithConfiguration(8, tv ? 15 : 11, 1, android.util.TypedValue.COMPLEX_UNIT_SP);
      nav.setSingleLine();
      nav.setMinWidth(0);
      nav.setLetterSpacing(0);
      nav.setIncludeFontPadding(false);
      nav.setGravity(Gravity.CENTER);
      nav.setSelected(position == section);
      nav.setCompoundDrawablePadding(d(4));
      nav.setOnFocusChangeListener(
          (v, f) -> {
            int color = f ? (light ? Color.WHITE : 0xff06151e) : position == section ? ICE : MUTED;
            nav.setTextColor(color);
            nav.setCompoundDrawables(null, new Glyph(position, color), null, null);
            nav.setBackground(
                card(f ? ICE : position == section ? (light ? 0x14006d87 : 0x1638bdf8) : 0, 0, 17));
          });
      nav.getOnFocusChangeListener().onFocusChange(nav, false);
      bar.addView(nav, new LinearLayout.LayoutParams(0, d(tv ? 63 : 54), 1));
    }
    screen.addView(bar, -1, -2);
    if (Build.VERSION.SDK_INT >= 30)
      screen.setOnApplyWindowInsetsListener(
          (v, insets) -> {
            android.graphics.Insets bars =
                insets.getInsets(
                    android.view.WindowInsets.Type.systemBars()
                        | android.view.WindowInsets.Type.displayCutout());
            v.setPadding(bars.left, bars.top, bars.right, bars.bottom);
            return insets;
          });
    setContentView(screen);
    if (effects) {
      body.setAlpha(.7f);
      body.setTranslationY(d(4));
      body.animate().translationY(0).alpha(1).setDuration(150).start();
    }
    return body;
  }

  protected void onCreate(Bundle saved) {
    super.onCreate(saved);
    p = getSharedPreferences("radar", 0);
    mode = p.getInt("mode", 0);
    theme = p.getInt("theme", p.getBoolean("light", false) ? 5 : 0);
    if (theme < 0 || theme >= designs.length) theme = 0;
    effects = p.getBoolean("effects", true);
    light = theme == 5;
    ICE = colors[theme];
    VIOLET = accents[theme];
    background = bases[theme];
    if (light) {
      ICE = 0xff006d87;
      MUTED = 0xff405775;
      WHITE = 0xff0a2233;
      GREEN = 0xff00714f;
    }
    if (p.contains("device") || p.contains("cache"))
      new Thread(
              () -> {
                for (String name : new String[] {"cache", "device"})
                  try {
                    Vault.open(p, name);
                  } catch (Exception ignored) {
                  }
              })
          .start();
    tv = getResources().getConfiguration().orientation == 2;
    getWindow().setStatusBarColor(0xff080b12);
    getWindow().setNavigationBarColor(light ? 0xffe4f5fc : 0xff09121e);
    if (Build.VERSION.SDK_INT >= 29) getWindow().setNavigationBarContrastEnforced(false);
    new Thread(
            () -> {
              try {
                Profile.identity(p);
              } catch (Exception unavailable) {
                Profile.note = "Хранилище недоступно · только публичные серверы";
              }
            })
        .start();
    home();
    if (saved == null && this instanceof Quick) {
      begin(null);
    } else if (saved == null && !Tunnel.busy && !getIntent().getBooleanExtra("noAuto", false)) {
      if (p.getBoolean("auto", false)) {
        autoLaunch = true;
        begin(null);
      } else if (effects) splash();
    }
  }

  void splash() {
    FrameLayout root = findViewById(android.R.id.content);
    View layer =
        new View(this) {
          Paint brush = new Paint(3);
          long start = SystemClock.elapsedRealtime();
          Drawable mark =
              getDrawable(
                  getResources().getIdentifier("radar_front", "drawable", getPackageName()));

          protected void onDraw(Canvas c) {
            float t = Math.min(1, (SystemClock.elapsedRealtime() - start) / 930f);
            c.drawColor(0xff050912);
            int r = Math.min(d(210), Math.min(getWidth(), getHeight()) / 2);
            c.translate(getWidth() / 2, getHeight() / 2);
            mark.setBounds(-r, -r, r, r);
            mark.draw(c);
            c.rotate(360 * t - 30);
            brush.setShader(
                new SweepGradient(
                    0, 0, new int[] {0, 0x0038bdf8, 0xaa38bdf8}, new float[] {0, .78f, 1}));
            c.drawCircle(0, 0, r * .56f, brush);
            if (t < 1) postInvalidateOnAnimation();
          }
        };
    root.addView(layer, -1, -1);
    layer.postDelayed(
        () ->
            layer
                .animate()
                .alpha(0)
                .setDuration(140)
                .withEndAction(() -> root.removeView(layer))
                .start(),
        930);
  }

  public boolean dispatchKeyEvent(KeyEvent event) {
    if (tv
        && section == 0
        && event.getAction() == KeyEvent.ACTION_DOWN
        && event.getRepeatCount() == 0) {
      View here = getCurrentFocus();
      // Android may consume the first arrow just to leave touch mode.
      // Left from the first column must stay there, never jump down to a tab.
      if (event.getKeyCode() == KeyEvent.KEYCODE_DPAD_LEFT && here == radar) return true;
      if (here == null && event.getKeyCode() == KeyEvent.KEYCODE_DPAD_CENTER) {
        radar.requestFocus();
        return radar.performClick();
      }
      if (event.getKeyCode() == KeyEvent.KEYCODE_DPAD_RIGHT && (here == null || here == radar)) {
        return chooseCountry.requestFocus();
      }
      if (event.getKeyCode() == KeyEvent.KEYCODE_DPAD_LEFT
          && (here == chooseCountry || here == action || here == recheck)) {
        return radar.requestFocus();
      }
    }
    return super.dispatchKeyEvent(event);
  }

  void notice(String msg) {
    Toast.makeText(this, msg, Toast.LENGTH_LONG).show();
  }

  void countries() {
    if (Tunnel.busy && !Tunnel.active) {
      notice("Дождись завершения проверки");
      return;
    }
    cancelScan();
    final String[] current = {p.getString(MultiHop.pickKey(p), "")};
    AlertDialog dlg =
        new AlertDialog.Builder(this)
            .setTitle(MultiHop.direction(p) == MultiHop.TO_RU ? "Страна входа" : "Страна выхода")
            .setMessage("Загрузка проверенных стран…")
            .setNeutralButton(
                "Авто",
                (d, i) -> {
                  p.edit().remove(MultiHop.pickKey(p)).apply();
                  home();
                })
            .setNegativeButton("Закрыть", null)
            .show();
    scanner =
        new Thread(
            () -> {
              try {
                List<JSONObject> entries = Net.fetch(this, false, true);
                TreeMap<String, List<JSONObject>> groups = new TreeMap<>();
                for (JSONObject x : entries)
                  groups.computeIfAbsent(x.optString("country"), k -> new ArrayList<>()).add(x);
                List<String> codes = new ArrayList<>(groups.keySet()), labels = new ArrayList<>();
                labels.add("Автоматически");
                int active = 0;
                for (String code : codes) {
                  List<JSONObject> group = groups.get(code);
                  double latency = 0, speed = 0;
                  for (JSONObject x : group) {
                    latency += x.optDouble("latency");
                    speed += x.optDouble("mbps");
                  }
                  if (code.equals(current[0])) active = labels.size();
                  labels.add(
                      String.format(
                          Locale.US,
                          "%s  (%s)  ·  %d\n≈ %.0f мс    ↓ %.1f Мбит/с",
                          Net.country(group.get(0)),
                          code,
                          group.size(),
                          latency / group.size(),
                          speed / group.size()));
                }
                int selected = active;
                runOnUiThread(
                    () -> {
                      if (isDestroyed() || !dlg.isShowing()) return;
                      dlg.dismiss();
                      countryPicker(codes, labels, selected, "");
                    });
              } catch (Exception e) {
                runOnUiThread(
                    () -> {
                      if (dlg.isShowing())
                        dlg.setMessage(
                            e instanceof Net.Failure
                                ? e.getMessage()
                                : "Страны недоступны. Повтори запрос или выбери авто.");
                    });
              }
            });
    scanner.start();
  }

  void countryPicker(List<String> codes, List<String> labels, int selected, String filter) {
    List<String> names = new ArrayList<>();
    List<Integer> indices = new ArrayList<>();
    Set<String> stars = p.getStringSet("stars", Collections.emptySet());
    names.add(labels.get(0));
    indices.add(0);
    for (boolean favorite : new boolean[] {true, false})
      for (int i = 0; i < codes.size(); i++) {
        if (stars.contains(codes.get(i)) != favorite
            || !labels
                .get(i + 1)
                .toLowerCase(Locale.ROOT)
                .contains(filter.toLowerCase(Locale.ROOT))) continue;
        names.add((favorite ? "★  " : "") + labels.get(i + 1));
        indices.add(i + 1);
      }
    new AlertDialog.Builder(this)
        .setTitle(
            names.size() == 1
                ? "Страна не найдена"
                : MultiHop.direction(p) == MultiHop.TO_RU
                    ? "Вход · замеры узла"
                    : MultiHop.direction(p) == MultiHop.FROM_RU
                        ? "Выход · замеры узла"
                        : "Страна · замеры сервера")
        .setSingleChoiceItems(
            names.toArray(new String[0]),
            indices.indexOf(selected),
            (dialog, i) -> {
              p.edit()
                  .putString(MultiHop.pickKey(p), i == 0 ? "" : codes.get(indices.get(i) - 1))
                  .apply();
              dialog.dismiss();
              home();
              if (Tunnel.active) update();
            })
        .setNegativeButton("Назад", null)
        .setNeutralButton(
            "Поиск",
            (dialog, i) -> {
              EditText input = new EditText(this);
              input.setHint("Название или код страны");
              new AlertDialog.Builder(this)
                  .setTitle("Поиск страны")
                  .setView(input)
                  .setPositiveButton(
                      "Найти",
                      (d, j) ->
                          countryPicker(codes, labels, selected, input.getText().toString().trim()))
                  .setNegativeButton("Все", (d, j) -> countryPicker(codes, labels, selected, ""))
                  .show();
            })
        .setPositiveButton(
            "Избранное",
            (dialog, i) -> {
              boolean[] marked = new boolean[codes.size()];
              for (int n = 0; n < codes.size(); n++) marked[n] = stars.contains(codes.get(n));
              new AlertDialog.Builder(this)
                  .setTitle("Избранные страны")
                  .setMultiChoiceItems(
                      labels.subList(1, labels.size()).toArray(new String[0]),
                      marked,
                      (d, j, on) -> marked[j] = on)
                  .setPositiveButton(
                      "Сохранить",
                      (d, j) -> {
                        Set<String> next = new HashSet<>(stars);
                        for (int k = 0; k < codes.size(); k++)
                          if (marked[k]) next.add(codes.get(k));
                          else next.remove(codes.get(k));
                        p.edit().putStringSet("stars", next).apply();
                        countryPicker(codes, labels, selected, filter);
                      })
                  .show();
            })
        .show();
  }

  void account(String action, String code) {
    if (sending) return;
    if (Tunnel.busy && action.equals("pair")) {
      notice("Для привязки отключи VPN");
      return;
    }
    sending = true;
    refresh();
    new Thread(
            () -> {
              String message;
              try {
                JSONObject reply = Access.call(p, action.equals("saved") ? "status" : action, code);
                if (action.equals("saved")) {
                  runOnUiThread(
                      () -> {
                        sending = false;
                        if (!isDestroyed() && !isFinishing()) {
                          refresh();
                          subscriptions(reply);
                        }
                      });
                  return;
                }
                message = Access.summary(p);
              } catch (Exception e) {
                message =
                    e instanceof Net.Failure
                        ? e.getMessage()
                        : "Нет ответа. Проверь статус перед повторным запросом.";
                if ("extra".equals(action))
                  try {
                    Access.call(p, "status", "");
                  } catch (Exception ignored) {
                  }
              }
              final String result = message;
              runOnUiThread(
                  () -> {
                    sending = false;
                    if (isDestroyed() || isFinishing()) return;
                    stopPoll = SystemClock.elapsedRealtime() + 300000;
                    nextPoll = SystemClock.elapsedRealtime() + 5000;
                    if (action.equals("pair") && Access.paired(p)) home();
                    else refresh();
                    notice(result);
                  });
            })
        .start();
  }

  void subscriptions(JSONObject reply) {
    JSONArray options = reply.optJSONArray("subscriptions");
    if (options == null || options.length() == 0) {
      notice("Других сохранённых подписок пока нет");
      return;
    }
    String[] names = new String[options.length()];
    for (int i = 0; i < names.length; i++) {
      JSONObject row = options.optJSONObject(i);
      long end = row.optLong("expires"), left = row.optLong("remaining", -1);
      String date =
          DateFormat.getDateTimeInstance(DateFormat.SHORT, DateFormat.SHORT)
              .format(new Date(1000L * row.optLong("since")));
      names[i] =
          "От "
              + date
              + " · конфигураций "
              + row.optInt("count")
              + "\n"
              + (end > 0
                  ? "Осталось " + Math.max(0, (end - Net.now() + 59) / 60) + " мин"
                  : "Срок неизвестен")
              + (left >= 0 ? String.format(Locale.US, " · %.1f МБ", left / 1048576.0) : "");
    }
    new AlertDialog.Builder(this)
        .setTitle("Проверить и выбрать подписку")
        .setItems(
            names, (dialog, i) -> account("switch", options.optJSONObject(i).optString("slot")))
        .setNegativeButton("Назад", null)
        .show();
  }

  void pairing() {
    EditText pin = new EditText(this);
    pin.setInputType(18);
    pin.setHint("Одноразовый код");
    new AlertDialog.Builder(this)
        .setTitle("Привязка устройства")
        .setMessage("Получи код в панели Radar → Telegram. Это не код входа в Telegram.")
        .setView(pin)
        .setPositiveButton("Привязать", (d, i) -> account("pair", pin.getText().toString().trim()))
        .setNegativeButton("Отмена", null)
        .show();
  }

  void update() {
    if (sending) return;
    boolean paired = Access.paired(p);
    boolean direct = p.getBoolean("directFeed", false);
    String first =
        Tunnel.active ? "Сменить сервер без нового пробника" : "Проверить доступные серверы";
    String second =
        !paired
            ? "Привязать подписку"
            : pending() || p.getBoolean("personal", false)
                ? "Статус подписки"
                : "Получить ещё один пробник";
    String source = direct ? "Вернуться в каталог RADAR" : "Бесплатная подписка напрямую";
    String[] choices =
        direct
            ? new String[] {first, source}
            : paired && !pending() && !p.getBoolean("personal", false)
                ? new String[] {first, source, "Сохранённые подписки", "Статус подписки", second}
                : new String[] {first, source, second};
    TextView heading = label("Найти новые серверы", tv ? 22 : 19, WHITE);
    heading.setTypeface(Typeface.DEFAULT_BOLD);
    heading.setPadding(d(18), d(24), d(18), d(16));
    Dialog dialog = new Dialog(this);
    dialog.requestWindowFeature(Window.FEATURE_NO_TITLE);
    ScrollView scroller = new ScrollView(this);
    scroller.setVerticalScrollBarEnabled(false);
    scroller.setOverScrollMode(View.OVER_SCROLL_NEVER);
    LinearLayout menu = group(false);
    menu.setPadding(d(8), d(4), d(8), d(8));
    scroller.addView(menu);
    menu.addView(heading, -1, -2);
    Button initial = null;
    for (int pos = 0; pos < choices.length; pos++) {
      final int i = pos;
      Button row =
          key(
              choices[i],
              v -> {
                dialog.dismiss();
                if (i == 0) {
                  if (Tunnel.active) Tunnel.requestAction(false);
                  else catalog();
                } else if (i == 1) {
                  p.edit().putBoolean("directFeed", !direct).remove("enc.direct").apply();
                  home();
                  if (Tunnel.active) Tunnel.requestAction(false);
                  else if (!direct) begin(null);
                } else if (!paired) pairing();
                else if (i == 3 || pending() || p.getBoolean("personal", false))
                  account("status", "");
                else if (i == 2) account("saved", "");
                else confirmExtra();
              });
      row.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_YES);
      row.setId(View.generateViewId());
      row.setGravity(Gravity.START | Gravity.CENTER_VERTICAL);
      row.setPadding(d(18), d(12), d(18), d(12));
      row.setOnFocusChangeListener(
          (v, f) -> {
            row.setTextColor(f ? (light ? Color.WHITE : 0xff06151e) : i == 1 ? ICE : WHITE);
            row.setBackground(
                card(f ? ICE : i == 1 ? (light ? 0x17006d87 : 0x1738bdf8) : 0, f ? WHITE : 0, 16));
          });
      row.getOnFocusChangeListener().onFocusChange(row, false);
      if (i == 0) initial = row;
      add(menu, row);
    }
    Button back = key("Назад", v -> dialog.dismiss());
    add(menu, back);
    dialog.setContentView(scroller);
    Window win = dialog.getWindow();
    win.setBackgroundDrawable(
        card(light ? 0xfff6fbff : 0xff0e1725, light ? 0xffc0d6df : 0xff283d52, 26));
    dialog.setCanceledOnTouchOutside(true);
    dialog.show();
    win.setLayout(
        Math.min(d(tv ? 470 : 398), getResources().getDisplayMetrics().widthPixels - d(36)),
        WindowManager.LayoutParams.WRAP_CONTENT);
    if (tv && initial != null) initial.requestFocus();
  }

  void searchNow(boolean claim) {
    if (sending || (Tunnel.busy && !Tunnel.active)) return;
    if (claim && (MultiHop.direction(p) != MultiHop.OFF || p.getBoolean("directFeed", false)))
      return;
    if (Tunnel.active) {
      if (Tunnel.requestAction(false, claim))
        notice("Проверяем замену · текущее соединение сохранено");
      else notice("Поиск уже идёт");
    } else {
      autoLaunch = false;
      begin(null, claim);
    }
  }

  // Opening the sheet does not touch the installation token, /v2/access or Telegram.
  void offerPicker() {
    final Dialog dialog = new Dialog(this);
    dialog.requestWindowFeature(Window.FEATURE_NO_TITLE);
    ScrollView scroll = new ScrollView(this);
    LinearLayout body = group(false);
    body.setPadding(d(12), d(14), d(12), d(12));
    scroll.addView(body);
    TextView title = label("Поиск бесплатного доступа", tv ? 22 : 19, WHITE);
    title.setTypeface(Typeface.DEFAULT_BOLD);
    body.addView(title);
    boolean paired = Access.paired(p);
    String saved = paired ? Access.summary(p) : Profile.summary(p);
    boolean valid = paired
        ? "held".equals(p.getString("phase", "")) && p.getLong("expires", 0) > Net.now()
        : Profile.current(p);
    TextView availability = label(valid ? saved : paired ? "Личная подписка" :
        "Проверяем каталог предложений…", tv ? 17 : 14, ICE);
    availability.setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_POLITE);
    body.addView(availability);
    body.addView(label(
        valid ? "Сначала проверим серверы действующей подписки."
            : "Сначала проверим подписку. Новый пробник может начать действовать сразу. Если его нет, поищем публичный VPN.",
        tv ? 16 : 14, MUTED));
    Button normal = key(valid ? "Использовать подписку" : "Искать без активации", v -> {
      dialog.dismiss();
      searchNow(false);
    });
    add(body, normal);
    if (!valid) {
      Button claim = key("Запросить один пробник", v -> {
        dialog.dismiss();
        searchNow(true);
      });
      claim.setTextColor(ICE);
      add(body, claim);
    }
    add(body, key("Отмена", v -> dialog.dismiss()));
    dialog.setContentView(scroll);
    Window w = dialog.getWindow();
    w.setBackgroundDrawable(card(light ? 0xfff6fbff : 0xff0e1725,
        light ? 0xffc0d6df : 0xff283d52, 26));
    dialog.show();
    w.setLayout(Math.min(d(tv ? 508 : 410),
        getResources().getDisplayMetrics().widthPixels - d(28)), -2);
    if (tv) normal.requestFocus();
    if (!valid && !paired) {
      Thread lookup = new Thread(() -> {
        String result = Profile.availability();
        if (!Thread.currentThread().isInterrupted()) runOnUiThread(() -> {
          if (dialog.isShowing() && !isFinishing() && !isDestroyed())
            availability.setText(result);
        });
      }, "radar-offers");
      dialog.setOnDismissListener(d -> lookup.interrupt());
      lookup.start();
    }
  }

  void confirmExtra() {
    new AlertDialog.Builder(this)
        .setTitle("Активировать один пробник?")
        .setMessage(
            "RADAR запросит один бесплатный пробный период у другого доступного провайдера. Срок"
                + " может начаться сразу. После проверки прежняя останется в сохранённых, пока"
                + " действует. Доступно до четырёх подписок.")
        .setNegativeButton("Отмена", null)
        .setPositiveButton("Активировать", (d, i) -> account("extra", ""))
        .show();
  }

  void home() {
    cancelScan();
    servers = false;
    section = 0;
    LinearLayout page = page(), layout = group(tv), left = group(false), right = group(false);
    TextView logo = label("R A D A R", tv ? 23 : 19, WHITE);
    logo.setTypeface(Typeface.DEFAULT_BOLD);
    page.addView(logo);
    if (getResources().getDisplayMetrics().heightPixels > d(tv ? 540 : 850))
      page.addView(label("Найдёт. Проверит. Подключит.", tv ? 15 : 13, MUTED));
    if (tv) {
      layout.addView(left, new LinearLayout.LayoutParams(0, -2, 1));
      layout.addView(right, new LinearLayout.LayoutParams(0, -2, 1));
    } else {
      layout.addView(left, -1, -2);
      layout.addView(right, -1, -2);
    }
    page.addView(layout, -1, -2);
    radar = new Radar();
    int side = Math.min(d(tv ? 306 : 304), getResources().getDisplayMetrics().widthPixels - d(38));
    if (!tv)
      side =
          Math.min(
              side, Math.max(d(188), getResources().getDisplayMetrics().heightPixels - d(430)));
    if (tv)
      side =
          Math.min(
              side, Math.max(d(170), getResources().getDisplayMetrics().heightPixels - d(218)));
    left.setGravity(Gravity.TOP | Gravity.CENTER_HORIZONTAL);
    left.addView(radar, side, side);
    status = label("", tv ? 21 : 18, ICE);
    status.setMinHeight(d(tv ? 48 : 42));
    add(left, status);
    stats = label("", tv ? 17 : 15, MUTED);
    stats.setMinHeight(d(62));
    stats.setBackground(card(light ? 0xddffffff : 0xb7111827, 0x4438bdf8, 22));
    add(right, stats);
    graph = new Trace();
    LinearLayout.LayoutParams glp = new LinearLayout.LayoutParams(-1, d(tv ? 100 : 94));
    glp.setMargins(d(10), d(4), d(10), d(6));
    right.addView(graph, glp);
    graph.setVisibility(View.GONE);
    String[] modes = Net.modes;
    action =
        key(
            "Режим   ·   " + modes[mode] + "    ⌄",
            v ->
                new AlertDialog.Builder(this)
                    .setTitle("Выбор сервера")
                    .setSingleChoiceItems(
                        modes,
                        mode,
                        (dialog, i) -> {
                          mode = i;
                          p.edit().putInt("mode", i).apply();
                          dialog.dismiss();
                          home();
                        })
                    .show());
    int direction = MultiHop.direction(p);
    String country = p.getString(MultiHop.pickKey(p), "");
    String place = country.isEmpty() ? "Авто" : Net.flag(country) + " " + country;
    boolean pinned = direction == MultiHop.MANUAL;
    chooseCountry =
        key(
            (direction == MultiHop.OFF
                    ? "Страна   ·   " + place
                    : pinned ? "Ручной каскад" : direction == MultiHop.FROM_RU ? "RU → " + place : place + " → RU")
                + "   ⌄",
            v -> { if (pinned) new Cascade(this); else countries(); });
    add(right, chooseCountry);
    if (mode != 0 || p.getBoolean("expert", false)) add(right, action);

    recheck =
        key(
            direction == MultiHop.OFF ? "Найти новые серверы" : pinned ? "Изменить маршрут" : "Найти другой каскад",
            v -> {
              if (sending || (Tunnel.busy && !Tunnel.active)) return;
              if (pinned) { new Cascade(this); return; }
              if (MultiHop.direction(p) != MultiHop.OFF || p.getBoolean("directFeed", false))
                searchNow(false);
              else offerPicker();
            });
    recheck.setTextColor(ICE);
    recheck.setBackground(card(light ? 0xffe0f6fa : 0xff102936, ICE, 22));
    recheck.setOnFocusChangeListener(
        (v, f) -> {
          recheck.setBackground(
              card(f ? ICE : light ? 0xffe0f6fa : 0xff102936, f ? WHITE : ICE, 22));
          recheck.setTextColor(f ? (light ? Color.WHITE : 0xff07121c) : ICE);
        });
    add(right, recheck);
    trialLine = label("", tv ? 16 : 14, ICE);
    trialLine.setTextSize(tv ? 14 : 13);
    trialLine.setTextColor(MUTED);
    right.addView(trialLine);
    if (p.getBoolean("expert", false)) {
      if (!Tunnel.busy && mode != 3)
        add(
            right,
            key(
                "Оптимизировать для видео",
                v -> {
                  mode = 3;
                  p.edit().putInt("mode", mode).apply();
                  home();
                  notice("Три замера от 30 Мбит/с · 3,5 МБ на проверяемый сервер");
                }));
    }
    if (tv) {
      radar.setId(View.generateViewId());
      chooseCountry.setId(View.generateViewId());
      radar.setNextFocusRightId(chooseCountry.getId());
      for (View b : new View[] {chooseCountry, action, recheck})
        b.setNextFocusLeftId(radar.getId());
    }
    if (Build.VERSION.SDK_INT >= 26) radar.setFocusedByDefault(true);

    if (tv) radar.setFocusableInTouchMode(true);
    radar.requestFocus();
    radar.post(
        () -> {
          if (section == 0 && !isFinishing() && !isDestroyed()) radar.requestFocus();
        });
    refresh();
  }

  LinearLayout subpage(int number, String name) {
    cancelScan();
    servers = true;
    section = number;
    LinearLayout layout = page();
    add(layout, label(name, 23, WHITE));
    return layout;
  }

  void history() {
    LinearLayout body = subpage(2, "Последние подключения");
    String[] periods = {"День", "Неделя", "Месяц"};
    add(
        body,
        key(
            periods[periodIndex] + "   ⌄",
            v ->
                new AlertDialog.Builder(this)
                    .setItems(
                        periods,
                        (d, i) -> {
                          periodIndex = i;
                          history();
                        })
                    .show()));
    int days = new int[] {1, 7, 30}[periodIndex];
    add(body, label("До 100 сеансов · только на устройстве", 14, MUTED));
    graph = new Trace();
    if (!Device.series().isEmpty()) body.addView(graph, -1, d(112));
    TextView statusLine = label("Загрузка…", 16, ICE);
    add(body, statusLine);
    scanner =
        new Thread(
            () -> {
              JSONArray history = Tunnel.history(p);
              runOnUiThread(
                  () -> {
                    if (!body.isAttachedToWindow()) return;
                    statusLine.setText(Smart.totals(history, days));
                    if (history.length() > 0)
                      add(
                          body,
                          key(
                              "Очистить историю",
                              v -> {
                                Smart.erase(p);
                                history();
                              }));
                    for (int i = 0; i < history.length(); i++) {
                      JSONObject x = history.optJSONObject(i);
                      if (x == null || Net.now() - x.optLong("at") > days * 86400L) continue;
                      TextView row =
                          label(
                              Net.country(x)
                                  + "  ·  "
                                  + x.optString("proto")
                                  + "\n"
                                  + DateFormat.getDateTimeInstance()
                                      .format(new Date(x.optLong("at") * 1000))
                                  + "\n"
                                  + String.format(
                                      Locale.US,
                                      "↓ %.2f Мбит/с   ·   %d мс",
                                      x.optDouble("down"),
                                      x.optInt("ping"))
                                  + (x.has("score")
                                      ? "\n"
                                          + x.optString("net")
                                          + "   ·   "
                                          + x.optInt("score")
                                          + "/100   ·   "
                                          + (x.optBoolean("lost")
                                              ? "обрыв"
                                              : "вход " + x.optLong("connectMs") + " мс")
                                      : ""),
                              16,
                              WHITE);
                      row.setBackground(card(0x1538bdf8, 0x5538bdf8, 18));
                      add(body, row);
                    }
                  });
            });
    scanner.start();
  }

  void apps() {
    if (Tunnel.busy) {
      notice("Сначала отключи VPN");
      return;
    }
    new Thread(
            () -> {
              android.content.pm.PackageManager pm = getPackageManager();
              TreeMap<String, String> apps = new TreeMap<>();
              for (String category :
                  new String[] {Intent.CATEGORY_LAUNCHER, Intent.CATEGORY_LEANBACK_LAUNCHER}) {
                for (android.content.pm.ResolveInfo info :
                    pm.queryIntentActivities(
                        new Intent(Intent.ACTION_MAIN).addCategory(category), 0)) {
                  String name = info.activityInfo.packageName;
                  if (!name.equals(getPackageName())) apps.put(name, info.loadLabel(pm).toString());
                }
              }
              runOnUiThread(
                  () -> {
                    if (isDestroyed() || section != 3) return;
                    List<String> ids = new ArrayList<>(apps.keySet());
                    ids.sort((a, b) -> apps.get(a).compareToIgnoreCase(apps.get(b)));
                    boolean[] checked = new boolean[ids.size()];
                    String[] names = new String[ids.size()];
                    for (int i = 0; i < ids.size(); i++) {
                      String id = ids.get(i);
                      checked[i] =
                          p.getStringSet("allowedApps", Collections.emptySet()).contains(id);
                      names[i] = apps.get(id) + "\n" + id;
                    }
                    new AlertDialog.Builder(this)
                        .setTitle("Только выбранные через VPN")
                        .setMultiChoiceItems(names, checked, (d, i, on) -> checked[i] = on)
                        .setNegativeButton("Отмена", null)
                        .setNeutralButton(
                            "Все через VPN",
                            (d, i) -> {
                              if (!Tunnel.busy) {
                                p.edit().remove("allowedApps").apply();
                                settings();
                              }
                            })
                        .setPositiveButton(
                            "Применить",
                            (d, i) -> {
                              Set<String> selected = new HashSet<>();
                              for (int n = 0; n < checked.length; n++)
                                if (checked[n]) selected.add(ids.get(n));
                              if (selected.isEmpty() || Tunnel.busy) {
                                notice("Выбор не изменён");
                                return;
                              }
                              p.edit().putStringSet("allowedApps", selected).apply();
                              settings();
                            })
                        .show();
                  });
            })
        .start();
  }

  void toggle(LinearLayout body, String name, String pref, boolean initial, boolean restart) {
    Switch sw = new Switch(this);
    sw.setText(name + "    ");
    sw.setTextColor(WHITE);
    sw.setTextSize(tv ? 17 : 15);
    sw.setGravity(Gravity.CENTER);
    sw.setMinHeight(d(50));
    sw.setChecked(p.getBoolean(pref, initial));
    sw.setOnCheckedChangeListener(
        (v, checked) -> {
          p.edit().putBoolean(pref, checked).apply();
          if (pref.equals("effects")) effects = checked;
          if (restart) settings();
        });
    sw.setOnFocusChangeListener((v, f) -> v.setBackground(f ? card(0x2238bdf8, ICE, 18) : null));
    add(body, sw);
  }

  void doctor() {
    cancelScan();
    AlertDialog dlg =
        new AlertDialog.Builder(this)
            .setTitle("Диагностика")
            .setMessage("Проверяем сеть и оба API…")
            .setNegativeButton("Назад", null)
            .show();
    scanner =
        new Thread(
            () -> {
              try {
                String text = Doctor.report(this);
                runOnUiThread(
                    () -> {
                      if (!dlg.isShowing() || isDestroyed()) return;
                      dlg.dismiss();
                      new AlertDialog.Builder(this)
                          .setTitle("RADAR Doctor")
                          .setMessage(text)
                          .setNegativeButton("Закрыть", null)
                          .setNeutralButton(
                              "Скопировать",
                              (d, i) ->
                                  getSystemService(ClipboardManager.class)
                                      .setPrimaryClip(ClipData.newPlainText("RADAR", text)))
                          .setPositiveButton(
                              "Исправить автоматически",
                              (d, i) -> {
                                if (Tunnel.active) {
                                  Tunnel.requestAction(false);
                                  home();
                                } else if (!Tunnel.busy) {
                                  home();
                                  autoLaunch = true;
                                  begin(null);
                                } else notice("Уже подбираем соединение");
                              })
                          .show();
                    });
              } catch (Exception e) {
                runOnUiThread(
                    () -> {
                      if (dlg.isShowing()) dlg.setMessage("Диагностика прервана");
                    });
              }
            });
    scanner.start();
  }

  void settings() {
    LinearLayout right = subpage(3, "Настройки");
    add(right, key("Диагностика сети", v -> doctor()));
    add(right, key("Режим   ·   " + Net.modes[mode] + "    ⌄", v -> action.performClick()));
    add(
        right,
        key(
            "Multi-Hop   ·   " + MultiHop.LABELS[MultiHop.direction(p)],
            v -> {
              if (Tunnel.busy) {
                notice("Отключи VPN перед сменой маршрута");
                return;
              }
              new AlertDialog.Builder(this)
                  .setTitle("Маршрут VPN")
                  .setSingleChoiceItems(
                      MultiHop.LABELS,
                      MultiHop.direction(p),
                      (dialog, i) -> {
                        dialog.dismiss();
                        if (Tunnel.busy) return;
                        if (i == MultiHop.MANUAL) { new Cascade(this); return; }
                        if (i == MultiHop.OFF) {
                          p.edit().remove("cascade").apply();
                          home();
                          return;
                        }
                        new AlertDialog.Builder(this)
                            .setTitle(MultiHop.LABELS[i])
                            .setMessage(
                                "Экспериментальный режим. Проверим два публичных узла VLESS. Страну"
                                    + " за пределами России можно выбрать на главном экране. Если"
                                    + " пары нет, подключение не начнётся. Для постоянной защиты"
                                    + " при сбоях включи блокировку трафика без VPN в настройках"
                                    + " Android.")
                            .setNegativeButton("Отмена", null)
                            .setPositiveButton(
                                "Выбрать",
                                (d, button) -> {
                                  if (!Tunnel.busy) {
                                    p.edit().putInt("cascade", i).apply();
                                    home();
                                  }
                                })
                            .show();
                      })
                  .setNegativeButton("Закрыть", null)
                  .show();
            }));
    toggle(right, "Бесплатная подписка напрямую", "directFeed", false, false);
    add(
        right,
        key(
            "Тема   ·   " + designs[theme],
            v ->
                new AlertDialog.Builder(this)
                    .setTitle("Оформление")
                    .setSingleChoiceItems(
                        designs,
                        theme,
                        (d, i) -> {
                          p.edit().putInt("theme", i).apply();
                          d.dismiss();
                          recreate();
                        })
                    .show()));
    add(
        right,
        key(
            "Таймер   ·   " + (p.getInt("timer", 0) == 0 ? "Выкл." : p.getInt("timer", 0) + " мин"),
            v ->
                new AlertDialog.Builder(this)
                    .setTitle("Со следующего подключения")
                    .setItems(
                        new String[] {"Выкл.", "15 минут", "30 минут", "1 час", "2 часа", "4 часа"},
                        (d, i) -> {
                          p.edit().putInt("timer", new int[] {0, 15, 30, 60, 120, 240}[i]).apply();
                          settings();
                        })
                    .show()));
    toggle(right, "Расширенные настройки", "expert", false, true);
    if (p.getBoolean("expert", false)) {
      toggle(right, "Сообщения о состоянии VPN", "notify", true, false);
      toggle(right, "Анимации", "effects", true, false);
      add(
          right,
          key(
              "Сравнить задержку до YouTube",
              v -> {
                if (!Tunnel.active) {
                  notice("Сначала подключись");
                  return;
                }
                new AlertDialog.Builder(this)
                    .setTitle("Сравнение задержки")
                    .setMessage(
                        "Для сравнения один запрос к YouTube пойдёт напрямую, вне VPN. Результат"
                            + " появится на главном экране.")
                    .setNegativeButton("Отмена", null)
                    .setPositiveButton(
                        "Сравнить",
                        (d, i) -> {
                          Tunnel.requestAction(true);
                          home();
                        })
                    .show();
              }));
      int count = p.getStringSet("allowedApps", Collections.emptySet()).size();
      add(
          right,
          key(
              count == 0 ? "VPN для всех приложений" : "Через VPN только выбранные · " + count,
              v -> apps()));
      add(
          right,
          label(
              "При выборе приложений остальные выходят в сеть напрямую. Системная блокировка может"
                  + " закрыть им доступ.",
              14,
              MUTED));
      add(
          right,
          key(
              "Системные настройки VPN",
              v -> {
                try {
                  startActivity(new Intent("android.settings.VPN_SETTINGS"));
                } catch (Exception e) {
                  notice("Открой настройки сети на устройстве");
                }
              }));
      add(
          right,
          label(
              "Для автозапуска и блокировки трафика без VPN открой параметры RADAR в Android, если"
                  + " устройство их поддерживает.",
              14,
              MUTED));
    }
    add(
        right,
        key(
            "Проверить обновление",
            v -> {
              try {
                startActivity(
                    new Intent(Intent.ACTION_VIEW, android.net.Uri.parse(Net.PRIMARY + "/")));
              } catch (Exception e) {
                notice("Сайт · radar-vpn-hub.onrender.com");
              }
            }));
    if (p.getBoolean("expert", false)) {
      add(right, key("Источники и подписки", v -> update()));
      add(
          right,
          key(
              !Access.paired(p) ? "Привязать подписку" : "Управление подпиской",
              v -> {
                if (!Access.paired(p)) pairing();
                else
                  new AlertDialog.Builder(this)
                      .setTitle("Моя подписка")
                      .setMessage(Access.summary(p))
                      .setPositiveButton("Подписки", (d, i) -> account("saved", ""))
                      .setNeutralButton("Привязать заново", (d, i) -> pairing())
                      .setNegativeButton("Назад", null)
                      .show();
              }));
    }
    Switch sw = new Switch(this);
    sw.setText("Подключать при запуске    ");
    sw.setTextColor(WHITE);
    sw.setTextSize(tv ? 16 : 14);
    sw.setChecked(p.getBoolean("auto", false));
    sw.setOnCheckedChangeListener((v, c) -> p.edit().putBoolean("auto", c).apply());
    sw.setGravity(17);
    sw.setPadding(d(16), d(9), d(16), d(9));
    sw.setOnFocusChangeListener((v, f) -> v.setBackground(f ? card(0xff24374d, ICE, 16) : null));
    add(right, sw);
  }

  void catalog() {
    if (Tunnel.busy) {
      if (Tunnel.active) update();
      else notice("Уже подбираем соединение");
      return;
    }
    if (!p.getBoolean("consent5", false)) {
      new AlertDialog.Builder(this)
          .setTitle("Проверка публичных VPN")
          .setMessage(
              "Проверка передаст тестовый трафик через публичные узлы. Их владельцы видят адреса"
                  + " сайтов. Не используй VPN для чувствительных данных. При переключении доступ в"
                  + " сеть может быть прямым.")
          .setNegativeButton("Отмена", null)
          .setPositiveButton(
              "Продолжить",
              (dlg, i) -> {
                p.edit().putBoolean("consent5", true).apply();
                catalog();
              })
          .show();
      return;
    }
    cancelScan();
    servers = true;
    section = 1;
    LinearLayout body = page();
    Button back = key("←   Главный экран", v -> home());
    add(body, back);
    back.requestFocus();
    body.addView(label("Проверенные серверы", 23, WHITE));
    String[] order = {"Скорость", "Пинг", "Страна", "Стабильность"};
    add(
        body,
        key(
            "Сортировка  ·  " + order[sort],
            v ->
                new AlertDialog.Builder(this)
                    .setItems(
                        order,
                        (dlg, i) -> {
                          sort = i;
                          catalog();
                        })
                    .show()));
    TextView info = label("Обновление…", 15, MUTED);
    body.addView(info);
    scanner =
        new Thread(
            () -> {
              try {
                List<JSONObject> available = Net.fetch(this);
                Smart.prepare(this, available, mode);
                runOnUiThread(() -> info.setText("Проверка в твоей сети · " + available.size()));
                go.Seq.setContext(getApplicationContext());
                libv2ray.Libv2ray.initCoreEnv(getFilesDir().getAbsolutePath(), "");
                String direct = Net.ip(Net.read(Net.TRACE, 16384));
                List<JSONObject> all =
                    Device.rank(this, available, direct, mode, new HashSet<>(), 12, false);
                all.sort(
                    (a, b) ->
                        sort == 2
                            ? Net.country(a).compareTo(Net.country(b))
                            : Double.compare(
                                Net.score(b, sort == 3 ? 4 : sort + 1),
                                Net.score(a, sort == 3 ? 4 : sort + 1)));
                runOnUiThread(
                    () -> {
                      if (!servers || !body.isAttachedToWindow()) return;
                      info.setText(
                          all.isEmpty()
                              ? (mode == 3
                                  ? "Нет узлов с устойчивыми 30 Мбит/с"
                                  : "В этой сети проверку не прошёл ни один узел")
                              : "Проверено на устройстве  ·  " + all.size());
                      for (JSONObject x : all) {
                        long exp = x.optLong("expires");
                        String time =
                            DateFormat.getTimeInstance()
                                .format(new Date(x.optLong("tested") * 1000));
                        Button select =
                            key(
                                String.format(
                                    Locale.US,
                                    "%s    /    %s\n"
                                        + "%.2f Мбит/с    ·    %d мс    ·    %.0f%% стаб.\n"
                                        + "YouTube ✓   ·   %s   ·   %s\n"
                                        + "%s\nПодключить   →",
                                    MultiHop.path(x),
                                    Net.name(x),
                                    x.optDouble("mbps"),
                                    x.optInt("latency"),
                                    100 * x.optDouble("stability"),
                                    time,
                                    exp > 0
                                        ? "до "
                                            + DateFormat.getDateTimeInstance()
                                                .format(new Date(exp * 1000))
                                        : "срок неизвестен",
                                    ServerSource.label(x) + "\n" + Smart.label(x)),
                                v -> {
                                  if (!Net.valid(x)) {
                                    catalog();
                                    return;
                                  }
                                  if (Tunnel.busy) {
                                    Toast.makeText(
                                            this, "Сначала отключи текущий VPN", Toast.LENGTH_LONG)
                                        .show();
                                    return;
                                  }
                                  home();
                                  begin(x.optString("id"));
                                });
                        add(body, select);
                        h.postDelayed(
                            () -> body.removeView(select),
                            Math.max(
                                    1,
                                    Math.min(
                                            exp > 0 ? exp : Long.MAX_VALUE,
                                            x.optLong("checked") + 360)
                                        - Net.now())
                                * 1000);
                      }
                    });
              } catch (Exception e) {
                runOnUiThread(
                    () ->
                        info.setText(
                            e instanceof Net.Failure
                                ? e.getMessage()
                                : "Не удалось получить список"));
              }
            });
    scanner.start();
  }

  public void onBackPressed() {
    if (servers) home();
    else super.onBackPressed();
  }

  void begin(String id) {
    begin(id, false);
  }

  void begin(String id, boolean claim) {
    if (sending && !Tunnel.busy) {
      notice("Дождись ответа на запрос");
      return;
    }
    if (Tunnel.busy) {
      Tunnel.state = "Готов к поиску";
      Tunnel.details = "";
      stopService(new Intent(this, Tunnel.class));
      return;
    }
    target = id;
    claimOnStart = claim;
    if (!p.getBoolean("consent5", false)) {
      new AlertDialog.Builder(this)
          .setTitle(claim ? "Поиск бесплатного доступа" : "Публичный VPN")
          .setMessage(
              (claim
                      ? "Проверим действующую подписку. Если её нет, запросим один бесплатный"
                          + " пробник без оплаты. Если предложений нет, подключим публичный"
                          + " VPN.\n\n"
                      : "")
                  + "Владельцы узлов могут видеть адреса сайтов. Не используй их для чувствительных"
                  + " данных. Проверка передаёт тестовый трафик Cloudflare, Google DNS и YouTube."
                  + " При смене узла возможен перерыв в защите.")
          .setNegativeButton("Отмена", null)
          .setPositiveButton(
              "Продолжить",
              (dlg, i) -> {
                p.edit().putBoolean("consent5", true).apply();
                begin(id, claim);
              })
          .show();
      return;
    }
    Intent intent = VpnService.prepare(this);
    if (intent == null) startVPN();
    else startActivityForResult(intent, 9);
  }

  protected void onActivityResult(int r, int result, Intent data) {
    super.onActivityResult(r, result, data);
    if (r == 9) {
      if (result == RESULT_OK) startVPN();
      else claimOnStart = false;
    }
  }

  void startVPN() {
    Intent intent =
        new Intent(this, Tunnel.class)
            .putExtra("id", target)
            .putExtra("manual", !autoLaunch)
            .putExtra("claim", claimOnStart);
    claimOnStart = false;
    autoLaunch = false;
    if (Build.VERSION.SDK_INT >= 26) startForegroundService(intent);
    else startService(intent);
  }

  void refresh() {
    if (servers) return;
    pollTrial();
    stats.setVisibility(
        Tunnel.busy
                || !Tunnel.details.isEmpty()
                || !p.getStringSet("allowedApps", Collections.emptySet()).isEmpty()
            ? View.VISIBLE
            : View.GONE);
    String sub = sending ? "Отправляем запрос…" : Access.summary(p);
    if (!sending && pending() && SystemClock.elapsedRealtime() >= stopPoll)
      sub = "Проверка затянулась · открой статус подписки";
    if (!sending && !Access.paired(p)) sub = Profile.summary(p);
    if (sub.isEmpty() && !Tunnel.busy) sub = "Пробный доступ — только по запросу";
    if (!sending && p.getBoolean("directFeed", false)) sub = "Напрямую · FreeProxyList";
    if (MultiHop.direction(p) != MultiHop.OFF)
      sub = MultiHop.direction(p) == MultiHop.MANUAL ? "Два выбранных узла · без автозамены" : "Multi-Hop · два публичных узла · без пробников";
    if (Tunnel.active && !Tunnel.source.isEmpty()) sub = Tunnel.source + "\n" + sub;
    recheck.setEnabled(!sending && (!Tunnel.busy || Tunnel.active));
    if (!sub.contentEquals(trialLine.getText())) trialLine.setText(sub);
    trialLine.setVisibility(sub.isEmpty() ? View.GONE : View.VISIBLE);
    if (!Tunnel.state.contentEquals(status.getText())) status.setText(Tunnel.state);
    status.setTextColor(Tunnel.active ? GREEN : Tunnel.busy ? ICE : WHITE);
    String actionName =
        Tunnel.busy ? (Tunnel.active ? "Отключить" : "Отменить") : "Найти и подключить";
    if (!actionName.equals(radar.getContentDescription())) radar.setContentDescription(actionName);
    String text;
    if (Tunnel.active) {
      long t = (SystemClock.elapsedRealtime() - Tunnel.since) / 1000;
      text =
          String.format(
                  Locale.US,
                  "%s  ·  %02d:%02d:%02d\n"
                      + "↓ %.2f    ↑ %s  Мбит/с    ·    %d мс\n"
                      + "IP %s\n"
                      + "YouTube ✓    ·    Резерв %d",
                  Tunnel.details
                      + (p.getStringSet("allowedApps", Collections.emptySet()).isEmpty()
                          ? ""
                          : " · выборочно"),
                  t / 3600,
                  (t / 60) % 60,
                  t % 60,
                  Tunnel.down,
                  Tunnel.up < 0 ? "—" : String.format(Locale.US, "%.2f", Tunnel.up),
                  Tunnel.latency,
                  Tunnel.ip,
                  Tunnel.reserve)
              + "\n"
              + Tunnel.quality
              + "/100   ·   Δ "
              + Tunnel.jitter
              + " мс   ·   "
              + String.format(Locale.US, "%.1f с", Tunnel.connectedMs / 1000.)
              + (Tunnel.activeMode == 3 ? "\nОценка по скорости · " + Smart.video(Tunnel.down) : "")
              + (Tunnel.directLatency >= 0 ? "\nНапрямую · " + Tunnel.directLatency + " мс" : "");
    } else
      text =
          Tunnel.details.isEmpty()
              ? (p.getStringSet("allowedApps", Collections.emptySet()).isEmpty()
                      ? "Все приложения"
                      : "Через VPN только выбранные · "
                          + p.getStringSet("allowedApps", Collections.emptySet()).size())
                  + "  ·  "
                  + (Access.paired(p) ? "Устройство связано" : "Без регистрации")
              : Tunnel.details;
    if (Tunnel.active && !p.getBoolean("expert", false)) {
      long elapsed = (SystemClock.elapsedRealtime() - Tunnel.since) / 1000;
      text =
          String.format(
              Locale.US,
              "%s %s   ·   %d мс   ·   %02d:%02d:%02d\n↓ %.2f    ↑ %s  Мбит/с",
              MultiHop.direction(p) == MultiHop.OFF
                  ? Net.flag(Tunnel.activeCountry)
                  : Tunnel.details,
              MultiHop.direction(p) == MultiHop.OFF ? Tunnel.activeCountry : "",
              Tunnel.latency,
              elapsed / 3600,
              (elapsed / 60) % 60,
              elapsed % 60,
              Tunnel.down,
              Tunnel.up < 0 ? "—" : String.format(Locale.US, "%.2f", Tunnel.up));
    }
    if (!text.contentEquals(stats.getText())) stats.setText(text);
    if (graph != null) {
      graph.setVisibility(
          !p.getBoolean("expert", false) || Device.series().isEmpty() ? View.GONE : View.VISIBLE);
      if (graph.getVisibility() == View.VISIBLE) graph.invalidate();
    }
    radar.sync();
  }

  Runnable tick =
      new Runnable() {
        public void run() {
          refresh();
          h.postDelayed(this, 400);
        }
      };

  public void onResume() {
    super.onResume();
    stopPoll = SystemClock.elapsedRealtime() + 300000;
    h.post(tick);
  }

  public void onPause() {
    h.removeCallbacks(tick);
    super.onPause();
  }

  class Trace extends View {
    Paint ink = new Paint(Paint.ANTI_ALIAS_FLAG);
    int selected = -1;

    Trace() {
      super(Main.this);
      setFocusable(true);
      setContentDescription("Замеры загрузки. Кнопки влево и вправо для выбора замера.");
      setBackground(card(0xc0111827, 0x4847799d, 22));
      setOnFocusChangeListener((v, f) -> setBackground(card(0xd0111827, f ? ICE : 0x4847799d, 22)));
    }

    public boolean onTouchEvent(MotionEvent e) {
      int n = Device.series().size();
      if (n == 0) return false;
      selected =
          Math.max(
              0,
              Math.min(
                  n - 1,
                  Math.round((e.getX() - d(16)) * (n - 1) / Math.max(1, getWidth() - d(32)))));
      invalidate();
      return true;
    }

    public boolean onKeyDown(int key, KeyEvent event) {
      int n = Device.series().size();
      int index = selected < 0 ? n - 1 : selected;
      if (key == KeyEvent.KEYCODE_DPAD_LEFT && index > 0) {
        selected = index - 1;
        invalidate();
        return true;
      }
      if (key == KeyEvent.KEYCODE_DPAD_RIGHT && index < n - 1) {
        selected = index + 1;
        invalidate();
        return true;
      }
      return super.onKeyDown(key, event);
    }

    protected void onDraw(Canvas canvas) {
      List<Double> values = Device.series();
      int n = values.size();
      if (n == 0) return;
      int chosen = selected < 0 ? n - 1 : Math.min(selected, n - 1);
      float max = Collections.max(values).floatValue(),
          w = getWidth() - d(36),
          bottom = getHeight() - d(15);
      ink.setTextSize(d(tv ? 15 : 13));
      ink.setColor(MUTED);
      canvas.drawText("Загрузка   /   " + (chosen + 1) + " из " + n, d(17), d(24), ink);
      ink.setTextAlign(Paint.Align.RIGHT);
      ink.setColor(Tunnel.active ? GREEN : ICE);
      canvas.drawText(
          String.format(Locale.US, "%.2f Мбит/с", values.get(chosen)),
          getWidth() - d(17),
          d(24),
          ink);
      ink.setTextAlign(Paint.Align.LEFT);
      float px = 0, py = 0;
      for (int i = 0; i < n; i++) {
        float x = d(18) + w * i / Math.max(1, n - 1),
            y = bottom - values.get(i).floatValue() / max * (bottom - d(40));
        ink.setColor(0x33417bb4);
        ink.setStrokeWidth(d(1));
        canvas.drawLine(x, y, x, bottom, ink);
        ink.setColor(Tunnel.active ? GREEN : ICE);
        ink.setStrokeWidth(d(2));
        if (i > 0) canvas.drawLine(px, py, x, y, ink);
        if (i == chosen) {
          ink.setColor(0x668b5cf6);
          canvas.drawCircle(x, y, d(9), ink);
          ink.setColor(WHITE);
        }
        canvas.drawCircle(x, y, d(i == chosen ? 4 : 2), ink);
        px = x;
        py = y;
      }
    }
  }

  class Glyph extends Drawable {
    final Paint ink = new Paint(Paint.ANTI_ALIAS_FLAG);
    final Path path = new Path();

    Glyph(int index, int color) {
      setBounds(0, 0, d(tv ? 23 : 20), d(tv ? 23 : 20));
      ink.setColor(color);
      ink.setStyle(Paint.Style.STROKE);
      ink.setStrokeWidth(1.8f);
      ink.setStrokeCap(Paint.Cap.ROUND);
      ink.setStrokeJoin(Paint.Join.ROUND);
      switch (index) {
        case 0:
          path.moveTo(3, 10);
          path.lineTo(12, 3);
          path.lineTo(21, 10);
          path.lineTo(21, 20);
          path.lineTo(15, 20);
          path.lineTo(15, 14);
          path.lineTo(9, 14);
          path.lineTo(9, 20);
          path.lineTo(3, 20);
          path.close();
          break;
        case 1:
          path.addCircle(12, 12, 9, Path.Direction.CW);
          path.addOval(8, 3, 16, 21, Path.Direction.CW);
          path.moveTo(3, 12);
          path.lineTo(21, 12);
          break;
        case 2:
          for (int i = 0; i < 4; i++) {
            path.moveTo(4 + 5 * i, 20);
            path.lineTo(4 + 5 * i, new int[] {15, 8, 12, 4}[i]);
          }
          break;
        case 4:
          path.addCircle(5, 6, 3, Path.Direction.CW);
          path.addCircle(19, 18, 3, Path.Direction.CW);
          path.moveTo(8, 6);
          path.lineTo(16, 6);
          path.cubicTo(20, 6, 20, 12, 16, 12);
          path.lineTo(8, 12);
          path.cubicTo(4, 12, 4, 18, 8, 18);
          path.lineTo(16, 18);
          break;
        case 3:
          for (int i = 0; i < 3; i++) {
            float y = 5 + 7 * i, x = i == 1 ? 8 : 16;
            path.moveTo(3, y);
            path.lineTo(x - 2.4f, y);
            path.addCircle(x, y, 2.4f, Path.Direction.CW);
            path.moveTo(x + 2.4f, y);
            path.lineTo(21, y);
          }
          break;
      }
    }

    public void draw(Canvas c) {
      c.save();
      c.translate(getBounds().left, getBounds().top);
      float k = getBounds().width() / 24f;
      c.scale(k, k);
      c.drawPath(path, ink);
      c.restore();
    }

    public void setAlpha(int a) {
      ink.setAlpha(a);
    }

    public void setColorFilter(ColorFilter filter) {
      ink.setColorFilter(filter);
    }

    public int getOpacity() {
      return PixelFormat.TRANSLUCENT;
    }
  }

  class Radar extends FrameLayout {
    final Typeface face = Typeface.create("sans-serif-medium", Typeface.NORMAL);
    final Paint paint = new Paint(Paint.ANTI_ALIAS_FLAG);
    final Path waves = new Path();
    final RectF power = new RectF();
    Shader aura, core, sweep;
    int color;
    private final View rings, beam, center;
    private final android.view.animation.LinearInterpolator linear =
        new android.view.animation.LinearInterpolator();

    // Keep each texture still. Only the transform changes, not the button's text or gradients.
    private View layer(int index) {
      View v =
          new View(Main.this) {
            protected void onDraw(Canvas c) {
              if (r <= 0 || aura == null) return;
              c.translate(getWidth() * .5f, getHeight() * .5f);
              paint.reset();
              paint.setAntiAlias(true);
              if (index == 0) drawRings(c);
              else if (index == 1) drawBeam(c);
              else drawCore(c);
            }
          };
      v.setImportantForAccessibility(IMPORTANT_FOR_ACCESSIBILITY_NO);
      addView(v, -1, -1);
      return v;
    }

    private void spin(View v, long period) {
      if (!effects
          || !isAttachedToWindow()
          || !hasWindowFocus()
          || !isShown()
          || getWindowVisibility() != VISIBLE
          || v.getVisibility() != VISIBLE
          || (Build.VERSION.SDK_INT >= 26
              && !android.animation.ValueAnimator.areAnimatorsEnabled())) return;
      if (v.isHardwareAccelerated()) v.setLayerType(LAYER_TYPE_HARDWARE, null);
      v.setRotation(v.getRotation() % 360f);
      v.animate()
          .rotationBy(360f)
          .setDuration(period)
          .setInterpolator(linear)
          .withEndAction(() -> spin(v, period))
          .start();
    }

    private void pauseMotion() {
      for (View v : new View[] {rings, beam}) {
        v.animate().cancel();
        v.setLayerType(LAYER_TYPE_NONE, null);
      }
    }

    private void motion() {
      if (rings == null || beam == null) return;
      pauseMotion();
      spin(rings, 24000L);
      if (scanning) spin(beam, 2400L);
    }

    protected void onDetachedFromWindow() {
      pauseMotion();
      super.onDetachedFromWindow();
    }

    protected void onWindowVisibilityChanged(int state) {
      super.onWindowVisibilityChanged(state);
      motion();
    }

    boolean scanning;
    float r;

    Radar() {
      super(Main.this);
      setDescendantFocusability(FOCUS_BLOCK_DESCENDANTS);
      rings = layer(0);
      beam = layer(1);
      beam.setVisibility(INVISIBLE);
      center = layer(2);
      setFocusable(true);
      setClickable(true);
      if (Build.VERSION.SDK_INT >= 26) setDefaultFocusHighlightEnabled(false);
      setOnTouchListener(
          (v, e) -> {
            if (e.getActionMasked() == MotionEvent.ACTION_DOWN && isFocusableInTouchMode())
              setFocusableInTouchMode(false);
            return false;
          });
      setOnClickListener(
          v -> {
            autoLaunch = false;
            begin(null);
          });
    }

    protected void drawableStateChanged() {
      super.drawableStateChanged();
      if (effects && isAttachedToWindow()) {
        float scale = isPressed() ? .96f : 1;
        animate().scaleX(scale).scaleY(scale).setDuration(isPressed() ? 75 : 160).start();
      }
      if (center != null) center.invalidate();
    }

    protected void onSizeChanged(int w, int h, int a, int b) {
      r = Math.min(w, h) * .5f;
      if (r <= 0) return;
      waves.reset();
      for (int j = 0; j < 4; j++)
        for (int i = 0; i <= 180; i++) {
          double angle = i * Math.PI / 90;
          double radius =
              r
                  * (.75
                      + j * .046
                      + .039 * Math.sin(4 * angle + j * .7)
                      + .014 * Math.cos(7 * angle));
          float x = (float) (radius * Math.cos(angle)), y = (float) (radius * Math.sin(angle));
          if (i == 0) waves.moveTo(x, y);
          else waves.lineTo(x, y);
        }
      power.set(-.11f * r, -.26f * r, .11f * r, -.04f * r);
      aura = null;
      sync();
    }

    void sync() {
      boolean search = Tunnel.busy && !Tunnel.active;
      int next = tint();
      if (r <= 0 || aura != null && next == color && scanning == search) return;
      color = next;
      boolean changed = scanning != search;
      scanning = search;
      int accent = !Tunnel.busy && color == 0xff9fb7c9 ? ICE : color;
      int rgb = accent & 0xffffff;
      aura =
          new RadialGradient(
              0,
              0,
              r,
              new int[] {0x55000000 | rgb, 0x41000000 | rgb, rgb},
              new float[] {0, .58f, 1},
              Shader.TileMode.CLAMP);
      core =
          new LinearGradient(
              -r * .49f,
              -r * .55f,
              r * .49f,
              r * .55f,
              new int[] {
                !Tunnel.busy && color == 0xff9fb7c9 ? (light ? 0xff006d87 : 0xffa1f2ff) : accent,
                accent,
                Tunnel.active ? 0xff10c79c : VIOLET
              },
              null,
              Shader.TileMode.CLAMP);
      sweep =
          new SweepGradient(0, 0, new int[] {rgb, rgb, 0x60000000 | rgb}, new float[] {0, .72f, 1});
      rings.invalidate();
      center.invalidate();
      beam.invalidate();
      if (changed) {
        beam.setVisibility(scanning ? VISIBLE : INVISIBLE);
        motion();
      }
    }

    private void drawRings(Canvas c) {
      paint.setAlpha(255);
      paint.setStyle(Paint.Style.FILL);
      paint.setShader(aura);
      c.drawCircle(0, 0, r, paint);
      paint.setShader(null);
      paint.setStyle(Paint.Style.STROKE);
      paint.setStrokeWidth(Math.max(1, r * .004f));
      paint.setColor(0x394e95ba);
      for (int i = 0; i < 4; i++) c.drawCircle(0, 0, r * (.65f + i * .098f), paint);
      c.save();

      paint.setColor(Tunnel.active ? GREEN : ICE);
      paint.setAlpha(light ? 94 : 116);
      c.drawPath(waves, paint);
      paint.setColor(VIOLET);
      paint.setAlpha(67);
      c.rotate(20);
      c.drawPath(waves, paint);
      c.restore();
    }

    private void drawBeam(Canvas c) {
      paint.setStyle(Paint.Style.FILL);
      paint.setAlpha(255);
      paint.setShader(sweep);
      c.drawCircle(0, 0, r * .95f, paint);
      paint.setShader(null);
      paint.setColor(color);
      paint.setStrokeWidth(r * .011f);
      c.drawLine(0, 0, .95f * r, 0, paint);
    }

    private void drawCore(Canvas c) {
      paint.setStyle(Paint.Style.FILL);
      paint.setAlpha(255);
      paint.setShader(core);
      c.drawCircle(0, 0, r * .59f, paint);
      paint.setShader(null);
      paint.setStyle(Paint.Style.STROKE);
      paint.setStrokeWidth(r * (isFocused() && tv ? .023f : .007f));
      paint.setColor(isFocused() && tv ? WHITE : 0x95d6f9ff);
      c.drawCircle(0, 0, r * (isFocused() && tv ? .646f : .589f), paint);
      paint.setColor(light ? Color.WHITE : 0xff051724);
      paint.setStrokeWidth(r * .022f);
      paint.setStrokeCap(Paint.Cap.ROUND);
      c.drawArc(power, -55, 290, false, paint);
      c.drawLine(0, -.28f * r, 0, -.17f * r, paint);
      paint.setStyle(Paint.Style.FILL);
      paint.setTextAlign(Paint.Align.CENTER);
      paint.setTextSize(.129f * r);
      paint.setTypeface(face);
      if (Tunnel.busy) c.drawText(Tunnel.active ? "Отключить" : "Отменить", 0, .15f * r, paint);
      else {
        c.drawText("Найти и", 0, .127f * r, paint);
        c.drawText("подключить", 0, .28f * r, paint);
      }
    }

    public void onWindowFocusChanged(boolean focused) {
      super.onWindowFocusChanged(focused);
      motion();
    }
  }
}
