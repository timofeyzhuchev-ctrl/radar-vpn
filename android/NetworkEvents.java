package net.radarvpn.tv;

import java.util.function.BooleanSupplier;

// One consumer (the VPN worker). The version survives callbacks that arrive
// during a probe or upload, when there is no waiting thread to notify.
final class NetworkEvents<T> {
  private T current;
  private long generation;

  synchronized void available(T network) {
    if (network.equals(current)) return;
    current = network;
    generation++;
    notifyAll();
  }

  synchronized void lost(T network) {
    // The previous network can disappear after the replacement is available.
    if (current != null && !network.equals(current)) return;
    if (current == null && generation != 0) return;
    current = null;
    generation++;
    notifyAll();
  }

  synchronized long version() {
    return generation;
  }

  synchronized long await(long seen, long delay, BooleanSupplier skip)
      throws InterruptedException {
    if (seen == generation && delay > 0 && !skip.getAsBoolean()) wait(delay);
    return generation;
  }

  static long remaining(long now, long deadline, long disconnectAt) {
    long end = disconnectAt > 0 ? Math.min(deadline, disconnectAt) : deadline;
    return Math.max(0, end - now);
  }
}
