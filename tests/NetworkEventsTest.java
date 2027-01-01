package net.radarvpn.tv;

import java.util.concurrent.*;

public final class NetworkEventsTest {
  private static int checks;
  private static void check(boolean ok) {
    if (!ok) throw new AssertionError("Network change case " + (checks + 1));
    checks++;
  }

  public static void main(String[] args) throws Exception {
    NetworkEvents<String> events = new NetworkEvents<>();
    events.available("wifi");
    long wifi = events.version();
    events.available(new String("wifi"));
    check(events.version() == wifi);

    // Both callbacks land during a slow upload, before the worker can wait.
    events.available("data");
    events.lost("wifi");
    check(events.version() == wifi + 1);
    long data = events.await(wifi, 45000, () -> {
      throw new AssertionError("an unconsumed change must preempt sleep");
    });
    check(data == wifi + 1);
    check(events.await(data, 45000, () -> true) == data);
    check(events.await(data, 0, () -> false) == data);
    events.lost("data");
    events.lost("data");
    events.available("data");
    check(events.version() == data + 2);

    // Either the worker sees the new generation or notifyAll wakes it.
    ExecutorService pool = Executors.newSingleThreadExecutor();
    try {
      long before = events.version();
      CountDownLatch inside = new CountDownLatch(1);
      Future<Long> result = pool.submit(() -> events.await(before, 45000, () -> {
        inside.countDown();
        return false;
      }));
      check(inside.await(2, TimeUnit.SECONDS));
      events.available("wifi");
      check(result.get(2, TimeUnit.SECONDS) == before + 1);
    } finally {
      pool.shutdownNow();
    }
    check(NetworkEvents.remaining(200, 250, 0) == 50);
    check(NetworkEvents.remaining(200, 250, 210) == 10);
    check(NetworkEvents.remaining(200, 250, 300) == 50);
    check(NetworkEvents.remaining(200, 250, 199) == 0);
    check(NetworkEvents.remaining(250, 250, 0) == 0);
    System.out.println("Network event assertions passed: " + checks);
  }
}
