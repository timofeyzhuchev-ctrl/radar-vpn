package net.radarvpn.tv;

import java.util.function.IntSupplier;

/** Deterministic clock and kernel observations. No sockets or waits. */
public final class TunReadinessTest {
  private static int checks;

  private static void require(boolean value) {
    if (!value) throw new AssertionError("route check " + (checks + 1));
    checks++;
  }

  private static final class Scenario implements IntSupplier, TunReadiness.Clock {
    final int[] readings;
    long time, cost;
    int count, cancelAt = Integer.MAX_VALUE;
    boolean frozen;

    Scenario(int... readings) {
      this.readings = readings;
    }

    public long now() { return time; }

    public void sleep(long ms) {
      if (!frozen) time += ms;
    }

    public int getAsInt() {
      time += cost;
      return readings[Math.min(count++, readings.length - 1)];
    }

    boolean run(long deadline) throws InterruptedException {
      return TunReadiness.await(this, () -> count >= cancelAt, this, deadline);
    }
  }

  public static void main(String[] args) throws Exception {
    Scenario fresh = new Scenario(7);
    require(fresh.run(4000) && fresh.count == 2 && fresh.time == 100);
    Scenario guard = new Scenario(7, 8, 8);
    require(guard.run(4000) && guard.count == 3);
    Scenario transientLoss = new Scenario(5, -1, 5, 5);
    require(transientLoss.run(4000) && transientLoss.count == 4);
    Scenario unavailable = new Scenario(-1);
    require(!unavailable.run(250) && unavailable.time == 250 && unavailable.count == 3);
    Scenario expired = new Scenario(2);
    require(!expired.run(0) && expired.count == 0);
    Scenario slow = new Scenario(3);
    slow.cost = 70;
    require(!slow.run(240) && slow.count == 2);
    Scenario frozen = new Scenario(0);
    frozen.frozen = true;
    require(!frozen.run(4000) && frozen.count == 40);
    for (int cancelAt = 0; cancelAt <= 2; cancelAt++) {
      Scenario cancelled = new Scenario(6);
      cancelled.cancelAt = cancelAt;
      try {
        cancelled.run(4000);
        throw new AssertionError("accepted cancellation");
      } catch (InterruptedException expected) {
        require(cancelled.count == cancelAt);
      }
    }
    Scenario interrupted = new Scenario(9);
    Thread.currentThread().interrupt();
    try {
      interrupted.run(4000);
      throw new AssertionError("ignored interrupt");
    } catch (InterruptedException expected) {
      require(interrupted.count == 0);
    } finally {
      Thread.interrupted();
    }
    System.out.println("TUN readiness assertions passed: " + checks);
  }
}
