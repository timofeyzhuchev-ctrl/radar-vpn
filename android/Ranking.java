package net.radarvpn.tv;

final class Ranking {
  static double unit(double x) {
    return Double.isFinite(x) ? Math.max(0, Math.min(1, x)) : 0;
  }

  static int score(
      double speed,
      double ping,
      double stable,
      double history,
      double loss,
      double jitter,
      long age,
      double experience) {
    return (int)
        Math.round(
            100
                * unit(
                    .23 * unit(speed / 35)
                        + .17 * unit(1 - ping / 600)
                        + .16 * unit(stable)
                        + .12 * unit(history)
                        + .14 * unit(1 - loss)
                        + .11 * unit(1 - jitter / 200)
                        + .07 * unit(1 - age / 360.)
                        + .005 * experience));
  }

  static String grade(int x) {
    return x >= 90 ? "Отличный" : x >= 75 ? "Хороший" : x >= 50 ? "Средний" : "Нестабильный";
  }

  static double value(
      int mode, double speed, double lat, double st, double h, double loss, double life) {
    double quality = Math.log1p(speed), response = 1500 / (lat + 40);
    switch (mode) {
      case 1:
        return speed;
      case 2:
        return -lat;
      case 3:
        return (speed >= 30 ? 100 : 0) + quality * 20 + st * 40 - 40 * loss + h * 8 + response * .3;
      case 4:
        return h * 26 + st * 36 - loss * 50 + life * 4;
      case 5:
        return -lat - 900 * loss + 90 * st + 30 * h;
      case 6:
        return response * 3 + Math.min(quality, 3) * 6 + 8 * st - 18 * loss;
      case 7:
        return st * 20 + 25 * h - 50 * loss + life * 6 + response * .4;
      default:
        return quality * 12 + response + 17 * st - 25 * loss + 14 * h + 3 * life;
    }
  }
}
