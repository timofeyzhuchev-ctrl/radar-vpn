package net.radarvpn.probe;

import android.app.Activity;
import android.net.*;
import android.os.Bundle;
import android.util.Log;
import android.webkit.*;

public class Playback extends Activity {
  private WebView browser;

  public void onCreate(Bundle saved) {
    super.onCreate(saved);
    ConnectivityManager cm = getSystemService(ConnectivityManager.class);
    NetworkCapabilities cap = cm.getNetworkCapabilities(cm.getActiveNetwork());
    if (cap == null || !cap.hasTransport(NetworkCapabilities.TRANSPORT_VPN)) {
      Log.e("RadarPlayback", "no_vpn");
      finish();
      return;
    }
    browser = new WebView(this);
    setContentView(browser);
    WebSettings ws = browser.getSettings();
    ws.setJavaScriptEnabled(true);
    ws.setDomStorageEnabled(true);
    ws.setAllowContentAccess(false);
    ws.setAllowFileAccess(false);
    ws.setMediaPlaybackRequiresUserGesture(false);
    browser.setWebChromeClient(new WebChromeClient());
    String html =
        "<!doctype html><html><head><meta name='viewport'"
            + " content='width=device-width'><style>body{margin:0;background:black}iframe{width:100vw;height:100vh}</style></head><body><div"
            + " id='player'></div><script>window.result='loading';var first=-1;function"
            + " onYouTubeIframeAPIReady(){var p=new"
            + " YT.Player('player',{videoId:'M7lc1UVf-VE',events:{"
            + "onReady:function(e){result='ready';p.mute();p.playVideo()},"
            + "onError:function(e){result='error_'+e.data},"
            + "onStateChange:function(e){if(e.data===1&&first<0){first=p.getCurrentTime();result='started'}}}});"
            + "setInterval(function(){if(first>=0&&p.getPlayerState()===1&&p.getCurrentTime()>first+3)result='playing'},500);}</script><script"
            + " src='https://www.youtube.com/iframe_api'></script></body></html>";
    browser.loadDataWithBaseURL("https://net.radarvpn.probe/", html, "text/html", "UTF-8", null);
    browser.postDelayed(this::check, 2000);
  }

  private void check() {
    if (browser == null) return;
    browser.evaluateJavascript(
        "window.result",
        res -> {
          if (browser == null) return;
          if (res.equals("\"playing\"")) {
            ConnectivityManager cm = getSystemService(ConnectivityManager.class);
            NetworkCapabilities cap = cm.getNetworkCapabilities(cm.getActiveNetwork());
            if (cap != null && cap.hasTransport(NetworkCapabilities.TRANSPORT_VPN))
              Log.i("RadarPlayback", "video_advanced");
            finish();
          } else if (res.matches("\"error_[0-9]+\"")) {
            Log.w("RadarPlayback", res);
            finish();
          } else browser.postDelayed(this::check, 1500);
        });
  }

  protected void onDestroy() {
    if (browser != null) {
      browser.destroy();
      browser = null;
    }
    super.onDestroy();
  }
}
