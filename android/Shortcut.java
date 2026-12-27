package net.radarvpn.tv;

import android.app.*;
import android.appwidget.*;
import android.content.*;
import android.os.Build;
import android.service.quicksettings.*;
import android.widget.*;

public final class Shortcut extends TileService {
  static PendingIntent launch(Context ctx) {
    return PendingIntent.getActivity(
        ctx,
        34,
        new Intent(ctx, Quick.class)
            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_CLEAR_TOP),
        PendingIntent.FLAG_IMMUTABLE);
  }

  public void onStartListening() {
    Tile t = getQsTile();
    if (t != null) {
      t.setState(Tunnel.active ? Tile.STATE_ACTIVE : Tile.STATE_INACTIVE);
      t.setLabel(Tunnel.busy ? "Остановить RADAR" : "RADAR VPN");
      t.updateTile();
    }
  }

  public void onClick() {
    if (isLocked()) {
      unlockAndRun(() -> open());
      return;
    }
    open();
  }

  void open() {
    if (Build.VERSION.SDK_INT >= 34) startActivityAndCollapse(launch(this));
    else
      startActivityAndCollapse(
          new Intent(this, Quick.class)
              .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_CLEAR_TOP));
  }

  public static final class Widget extends AppWidgetProvider {
    public void onUpdate(Context context, AppWidgetManager manager, int[] ids) {
      String pkg = context.getPackageName();
      RemoteViews layout =
          new RemoteViews(pkg, context.getResources().getIdentifier("widget", "layout", pkg));
      layout.setOnClickPendingIntent(android.R.id.button1, launch(context));
      manager.updateAppWidget(ids, layout);
    }
  }
}
