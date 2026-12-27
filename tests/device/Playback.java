package net.radarvpn.probe;

import android.app.Activity;
import android.content.Intent;
import android.net.*;
import android.os.*;
import android.util.Log;
import android.webkit.*;
import androidx.webkit.WebViewCompat;
import androidx.webkit.WebViewFeature;
import java.util.*;

public class Playback extends Activity {
  private WebView browser;
  private Network net;
  private boolean advanced, seek, done;
  private final Handler main = new Handler(Looper.getMainLooper());
  private final Runnable timeout = () -> end("timeout", "Таймаут · 4K не подтверждено");

  public void onCreate(Bundle saved) {
    super.onCreate(saved);
    try {
      net = getSystemService(ConnectivityManager.class).getActiveNetwork();
      Probe.routes(getSystemService(ConnectivityManager.class), net, false);
      getWindow().addFlags(android.view.WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
      browser = new WebView(this);
      setContentView(browser);
      WebSettings ws = browser.getSettings();
      ws.setJavaScriptEnabled(true);
      ws.setDomStorageEnabled(true);
      ws.setAllowContentAccess(false);
      ws.setAllowFileAccess(false);
      ws.setMediaPlaybackRequiresUserGesture(false);
      browser.setWebChromeClient(new WebChromeClient());
      browser.setWebViewClient(
          new WebViewClient() {
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest req) {
              return req.isForMainFrame();
            }
          });
      try {
        if (WebViewFeature.isFeatureSupported(WebViewFeature.DOCUMENT_START_SCRIPT))
          WebViewCompat.addDocumentStartJavaScript(
              browser,
              "setInterval(()=>{let"
                  + " v=document.querySelector('video');if(!v||v.paused||v.readyState<2)return;let"
                  + " q=v.getVideoPlaybackQuality?v.getVideoPlaybackQuality():{};parent.postMessage({radar:1,t:v.currentTime,w:v.videoWidth,h:v.videoHeight,n:q.totalVideoFrames||0,d:q.droppedVideoFrames||0},'https://net.radarvpn.probe')},1000)",
              Collections.singleton("https://www.youtube.com"));
      } catch (RuntimeException | LinkageError unsupported) {
        Log.i("RadarPlayback", "no_frame_stats");
      }
      try (Scanner input = new Scanner(getAssets().open("check.html"), "UTF-8")) {
        browser.loadDataWithBaseURL(
            "https://net.radarvpn.probe/",
            input.useDelimiter("\\A").next(),
            "text/html",
            "UTF-8",
            null);
      }
      main.postDelayed(timeout, 116000);
      main.postDelayed(this::check, 1500);
    } catch (Exception | LinkageError e) {
      end("unavailable", "Проверь VPN и доступность Android WebView");
    }
  }

  private void end(String code, String report) {
    if (done) return;
    done = true;
    Log.i("RadarPlayback", "result_" + code);
    setResult(RESULT_OK, new Intent().putExtra("report", report));
    finish();
  }

  private void check() {
    if (browser == null || done) return;
    try {
      Probe.routes(getSystemService(ConnectivityManager.class), net, false);
    } catch (Exception e) {
      end("no_vpn", "Сеть изменилась · тест прерван");
      return;
    }
    browser.evaluateJavascript(
        "window.result",
        res -> {
          if (browser == null || done) return;
          String s = String.valueOf(res).replace("\"", "");
          if (s.matches("error_[0-9]+")) {
            end(s, "Ошибка YouTube " + s.substring(6));
            return;
          }
          if (s.matches(
              "done_[0-9]+x[0-9]+_continuous4k_[0-9]+_stalls_[0-9]+_drops_[0-9]+_frames_[0-9]+")) {
            String[] a = s.split("_");
            end(
                s,
                "Перемотка прошла · пик "
                    + (a[1].equals("0x0") ? "неизвестен" : a[1])
                    + " · непрерывное 4K "
                    + a[3]
                    + " с · паузы "
                    + a[5]
                    + " · пропуски кадров "
                    + (a[9].equals("0") ? "неизвестны" : a[7] + " из " + a[9]));
            return;
          }
          if (!advanced && s.equals("playing")) {
            advanced = true;
            Log.i("RadarPlayback", "video_advanced");
          }
          if (!seek && s.equals("seek_ok")) {
            seek = true;
            Log.i("RadarPlayback", "seek_ok");
          }
          main.postDelayed(this::check, 1000);
        });
  }

  protected void onDestroy() {
    main.removeCallbacksAndMessages(null);
    if (browser != null) {
      browser.destroy();
      browser = null;
    }
    super.onDestroy();
  }
}
