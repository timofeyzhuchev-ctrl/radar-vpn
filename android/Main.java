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
  static final int ICE = 0xff38bdf8,
      WHITE = 0xfff8fafc,
      GREEN = 0xff22f5a0,
      MUTED = 0xffa4b5ca,
      VIOLET = 0xff8b5cf6;
  int mode, sort;
  boolean tv, servers = false;
  SharedPreferences p;
  TextView status, stats;
  Button action;
  Radar radar;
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
    b.setText(name);
    b.setTextSize(tv ? 18 : 15);
    b.setAllCaps(false);
    b.setFocusable(true);
    b.setOnClickListener(listener);
    b.setMinHeight(d(tv ? 55 : 48));
    b.setPadding(d(12), d(8), d(12), d(8));
    b.setTextColor(WHITE);
    b.setBackground(card(0xeb111827, 0xff34415d, 22));
    b.setOnFocusChangeListener(
        (v, f) -> {
          b.setTextColor(f ? 0xff080b12 : WHITE);
          b.setBackground(card(f ? ICE : 0xeb111827, f ? WHITE : 0xff34415d, 22));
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
    scroll.setBackground(
        new GradientDrawable(
            GradientDrawable.Orientation.TL_BR, new int[] {0xff101d32, 0xff080b12, 0xff100e20}));
    LinearLayout body = group(false);
    body.setPadding(d(tv ? 32 : 12), d(24), d(tv ? 32 : 12), d(24));
    scroll.addView(body);
    setContentView(scroll);
    return body;
  }

  protected void onCreate(Bundle saved) {
    super.onCreate(saved);
    p = getSharedPreferences("radar", 0);
    mode = p.getInt("mode", 0);
    tv = getResources().getConfiguration().orientation == 2;
    getWindow().setStatusBarColor(0xff080b12);
    getWindow().setNavigationBarColor(0xff080b12);
    home();
    if (saved == null && p.getBoolean("auto", false) && !Tunnel.busy) begin(null);
  }

  void home() {
    servers = false;
    LinearLayout page = page(), layout = group(tv), left = group(false), right = group(false);
    page.addView(label("R A D A R    /    V P N", tv ? 21 : 17, WHITE));
    if (tv) {
      layout.addView(left, new LinearLayout.LayoutParams(0, -2, 1));
      layout.addView(right, new LinearLayout.LayoutParams(0, -2, 1));
    } else {
      layout.addView(left, -1, -2);
      layout.addView(right, -1, -2);
    }
    page.addView(layout, -1, -2);
    radar = new Radar();
    int side = Math.min(d(tv ? 316 : 310), getResources().getDisplayMetrics().widthPixels - d(38));
    left.addView(radar, side, side);
    status = label("", tv ? 21 : 18, ICE);
    add(left, status);
    stats = label("", tv ? 17 : 15, MUTED);
    stats.setMinHeight(d(62));
    stats.setBackground(card(0xb7111827, 0x4438bdf8, 22));
    add(right, stats);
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
    add(right, action);
    add(right, key("Проверенные серверы    →", v -> catalog()));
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
    right.addView(label("Публичные узлы  ·  Проверка на устройстве", 12, MUTED));
    radar.requestFocus();
    refresh();
  }

  void catalog() {
    servers = true;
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
    new Thread(
            () -> {
              try {
                List<JSONObject> all = Net.fetch(this);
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
                      info.setText("Замеры с API  ·  Повторная проверка при подключении");
                      for (JSONObject x : all) {
                        long exp = x.optLong("expires");
                        String time =
                            DateFormat.getTimeInstance()
                                .format(new Date(x.optLong("checked") * 1000));
                        Button select =
                            key(
                                String.format(
                                    Locale.US,
                                    "%s    /    %s\n"
                                        + "%.2f Мбит/с    ·    %d мс    ·    %.0f%% стаб.\n"
                                        + "YouTube ✓   ·   %s   ·   %s\n"
                                        + "Подключить   →",
                                    Net.country(x),
                                    Net.name(x),
                                    x.optDouble("mbps"),
                                    x.optInt("latency"),
                                    100 * x.optDouble("stability"),
                                    time,
                                    exp > 0
                                        ? "до "
                                            + DateFormat.getDateTimeInstance()
                                                .format(new Date(exp * 1000))
                                        : "срок неизвестен"),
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
            })
        .start();
  }

  public void onBackPressed() {
    if (servers) home();
    else super.onBackPressed();
  }

  void begin(String id) {
    if (Tunnel.busy) {
      Tunnel.state = "Готов к поиску";
      Tunnel.details = "";
      stopService(new Intent(this, Tunnel.class));
      return;
    }
    target = id;
    if (!p.getBoolean("consent5", false)) {
      new AlertDialog.Builder(this)
          .setTitle("Публичный VPN")
          .setMessage(
              "Владельцы узлов могут видеть адреса сайтов. Не используй их для чувствительных"
                  + " данных. Проверка передаёт тестовый трафик Cloudflare, Google DNS и YouTube."
                  + " При смене узла возможен перерыв в защите.")
          .setNegativeButton("Отмена", null)
          .setPositiveButton(
              "Продолжить",
              (dlg, i) -> {
                p.edit().putBoolean("consent5", true).apply();
                begin(id);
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
    if (r == 9 && result == RESULT_OK) startVPN();
  }

  void startVPN() {
    Intent intent = new Intent(this, Tunnel.class).putExtra("id", target);
    if (Build.VERSION.SDK_INT >= 26) startForegroundService(intent);
    else startService(intent);
  }

  void refresh() {
    if (servers) return;
    if (!Tunnel.state.contentEquals(status.getText())) status.setText(Tunnel.state);
    status.setTextColor(Tunnel.active ? GREEN : ICE);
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
              Tunnel.details,
              t / 3600,
              (t / 60) % 60,
              t % 60,
              Tunnel.down,
              Tunnel.up < 0 ? "—" : String.format(Locale.US, "%.2f", Tunnel.up),
              Tunnel.latency,
              Tunnel.ip,
              Tunnel.reserve);
    } else
      text = Tunnel.details.isEmpty() ? "Без регистрации  ·  Telegram не нужен" : Tunnel.details;
    if (!text.contentEquals(stats.getText())) stats.setText(text);
    radar.invalidate();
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
    h.post(tick);
  }

  public void onPause() {
    h.removeCallbacks(tick);
    super.onPause();
  }

  class Radar extends View {
    Paint paint = new Paint(3);

    Radar() {
      super(Main.this);
      setFocusable(true);
      setClickable(true);
      setOnClickListener(v -> begin(null));
    }

    protected void onDraw(Canvas c) {
      float r = getWidth() / 2f;
      c.translate(r, r);
      float t = SystemClock.elapsedRealtime() / 1000f;
      int tint = Tunnel.active ? GREEN : ICE;
      paint.setStyle(Paint.Style.FILL);
      paint.setShader(
          new RadialGradient(
              0,
              0,
              r,
              new int[] {0xff162849, 0x66244f85, 0x00080b12},
              null,
              Shader.TileMode.CLAMP));
      c.drawCircle(0, 0, r, paint);
      paint.setShader(null);
      paint.setStyle(Paint.Style.STROKE);
      paint.setStrokeWidth(d(1));
      paint.setColor(0x334995ce);
      for (int i = 1; i < 5; i++) c.drawCircle(0, 0, r * (.48f + i * .115f), paint);
      if (Tunnel.busy && !Tunnel.active) {
        c.save();
        c.rotate(t * 125);
        paint.setStyle(Paint.Style.FILL);
        paint.setShader(new SweepGradient(0, 0, 0x0038bdf8, 0x6638bdf8));
        c.drawCircle(0, 0, r * .94f, paint);
        paint.setShader(null);
        paint.setStrokeWidth(d(2));
        paint.setColor(ICE);
        c.drawLine(0, 0, .94f * r, 0, paint);
        c.restore();
      }
      paint.setStyle(Paint.Style.FILL);
      for (int i = 0; i < 132; i++) {
        double a = i * Math.PI / 66;
        for (int j = 0; j < 6; j++) {
          double w =
              .75
                  + j * .028
                  + .046 * Math.sin(4 * a + t * 1.35 + j * .4)
                  + .025 * Math.cos(7 * a - t);
          paint.setColor(j < 3 ? VIOLET : tint);
          paint.setAlpha(70 + j * 27);
          c.drawCircle(
              (float) (r * w * Math.cos(a)), (float) (r * w * Math.sin(a)), r * .006f, paint);
        }
      }
      paint.setShader(
          new LinearGradient(
              -r / 2,
              -r / 2,
              r / 2,
              r / 2,
              Tunnel.active ? GREEN : ICE,
              Tunnel.active ? 0xff16ae9d : VIOLET,
              Shader.TileMode.CLAMP));
      c.drawCircle(0, 0, r * .595f, paint);
      paint.setShader(null);
      if (isFocused()) {
        paint.setStyle(Paint.Style.STROKE);
        paint.setStrokeWidth(d(3));
        paint.setColor(WHITE);
        c.drawCircle(0, 0, r * .64f, paint);
      }
      paint.setStyle(Paint.Style.FILL);
      paint.setColor(0xff071126);
      paint.setTextAlign(Paint.Align.CENTER);
      paint.setTextSize(.14f * r);
      paint.setTypeface(Typeface.DEFAULT_BOLD);
      if (Tunnel.busy) c.drawText(Tunnel.active ? "Отключить" : "Отменить", 0, .05f * r, paint);
      else {
        c.drawText("Найти и", 0, -.035f * r, paint);
        c.drawText("подключить", 0, .14f * r, paint);
      }
      postInvalidateDelayed(Tunnel.busy ? 35 : 65);
    }
  }
}
