package net.radarvpn.tv;

public class RankingTest {
  public static void main(String[] args) {
    for (int mode = 0; mode < 8; mode++) {
      double fast = Ranking.value(mode, 80, 100, .9, .8, .25, 1);
      double close = Ranking.value(mode, 15, 20, .95, .9, 0, .9);
      if ((fast > close) != (mode == 1 || mode == 3)) throw new AssertionError("mode " + mode);
    }
    if (Ranking.value(5, 8, 10, .7, .8, .3, 1) >= Ranking.value(5, 8, 55, .7, .8, 0, 1))
      throw new AssertionError("loss");
  }
}
