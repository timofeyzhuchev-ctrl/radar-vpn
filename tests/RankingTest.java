package net.radarvpn.tv;

public class RankingTest {
  public static void main(String[] args) {
    int best = Ranking.score(100, 10, 1, 1, 0, 2, 0, 18);
    if (best != 100 || Ranking.score(100, 10, 1, 1, .33, 80, 190, -10) >= best)
      throw new AssertionError("score");
    if (!Ranking.grade(90).equals("Отличный")
        || !Ranking.grade(75).equals("Хороший")
        || !Ranking.grade(50).equals("Средний")
        || !Ranking.grade(49).equals("Нестабильный")) throw new AssertionError("grades");
    if (Ranking.score(Double.NaN, 8000, 0, 0, 1, 500, 500, -20) != 0)
      throw new AssertionError("lower bound");
    for (int mode = 0; mode < 8; mode++) {
      double fast = Ranking.value(mode, 80, 100, .9, .8, .25, 1);
      double close = Ranking.value(mode, 15, 20, .95, .9, 0, .9);
      if ((fast > close) != (mode == 1 || mode == 3)) throw new AssertionError("mode " + mode);
    }
    if (Ranking.value(5, 8, 10, .7, .8, .3, 1) >= Ranking.value(5, 8, 55, .7, .8, 0, 1))
      throw new AssertionError("loss");
  }
}
