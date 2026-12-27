package net.radarvpn.probe;

import android.app.Activity;
import android.content.*;
import android.graphics.drawable.GradientDrawable;
import android.os.Bundle;
import android.widget.*;

public class Dashboard extends Activity {
  LinearLayout panel;
  TextView status;

  int dp(int n) {
    return Math.round(n * getResources().getDisplayMetrics().density);
  }

  TextView line(String s, int size, int color) {
    TextView v = new TextView(this);
    v.setText(s);
    v.setTextColor(color);
    v.setTextSize(size);
    v.setPadding(0, dp(5), 0, dp(5));
    panel.addView(v);
    return v;
  }

  void button(String title, Runnable action) {
    TextView b = line(title, 18, 0xfff8fafc);
    b.setPadding(dp(20), dp(12), dp(20), dp(12));
    b.setFocusable(true);
    b.setOnClickListener(v -> action.run());
    b.setOnFocusChangeListener(
        (v, focused) -> {
          GradientDrawable d = new GradientDrawable();
          d.setColor(focused ? 0xff174669 : 0xff111827);
          d.setCornerRadius(dp(17));
          d.setStroke(dp(2), focused ? 0xff38bdf8 : 0xff222e45);
          v.setBackground(d);
        });
    b.getOnFocusChangeListener().onFocusChange(b, false);
    ((LinearLayout.LayoutParams) b.getLayoutParams()).topMargin = dp(7);
  }

  void check(boolean before) {
    startActivityForResult(new Intent(this, Probe.class).putExtra("before", before), 1);
  }

  public void onCreate(Bundle b) {
    super.onCreate(b);
    ScrollView sc = new ScrollView(this);
    sc.setBackgroundColor(0xff080b12);
    panel = new LinearLayout(this);
    panel.setOrientation(LinearLayout.VERTICAL);
    int pad = Math.max(dp(22), (getResources().getDisplayMetrics().widthPixels - dp(660)) / 2);
    panel.setPadding(pad, dp(32), pad, dp(32));
    sc.addView(panel);
    line("RADAR   /   CHECK", 24, 0xff38bdf8);
    line(
        "Запусти первый замер без VPN. Затем подключи RADAR и вернись сюда. Тесты обращаются к"
            + " Cloudflare, ipify и YouTube. Видео расходует трафик.",
        15,
        0xffbcc7dd);
    status = line("Готов к проверке", 17, 0xff22f5a0);
    button("01    Замер без VPN", () -> check(true));
    button("02    Проверить туннель", () -> check(false));
    button(
        "03    YouTube  •  тест 4K",
        () -> startActivityForResult(new Intent(this, Playback.class), 2));
    button(
        "Стереть локальные замеры",
        () -> {
          getSharedPreferences("test", 0).edit().clear().apply();
          status.setText("Замеры удалены");
        });
    setContentView(sc);
  }

  protected void onActivityResult(int req, int code, Intent result) {
    super.onActivityResult(req, code, result);
    status.setText(
        code == RESULT_OK && result != null
            ? result.getStringExtra("report")
            : "Проверка прервана");
    status.requestRectangleOnScreen(
        new android.graphics.Rect(0, 0, status.getWidth(), status.getHeight()));
  }
}
