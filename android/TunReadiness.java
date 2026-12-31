package net.radarvpn.tv;

import android.os.SystemClock;
import java.io.IOException;
import java.net.DatagramSocket;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.NetworkInterface;
import java.util.Collections;

// VPN owner is outside the VPN. Probe only the local TUN addresses. Connecting
// a UDP socket selects a source, without sending a packet or relying on DNS.
final class TunReadiness {
  static final String V4 = "172.28.8.2";
  static final String V6 = "fd52:ab01:23::2";

  private static boolean selected(InetAddress address) throws IOException {
    try (DatagramSocket probe = new DatagramSocket()) {
      probe.connect(new InetSocketAddress(address, 53));
      return address.equals(probe.getLocalAddress());
    }
  }

  static int sample() {
    try {
      InetAddress v4 = InetAddress.getByName(V4), v6 = InetAddress.getByName(V6);
      NetworkInterface nic = NetworkInterface.getByInetAddress(v4);
      if (nic != null && nic.isUp() && Collections.list(nic.getInetAddresses()).contains(v6)
          && selected(v4) && selected(v6)) return nic.getIndex();
    } catch (IOException | RuntimeException unavailable) {
      // Android can withdraw the guard interface during enumeration.
    }
    return -1;
  }

  interface Clock {
    long now();
    void sleep(long ms) throws InterruptedException;
  }

  static boolean await(java.util.function.IntSupplier sample, java.util.function.BooleanSupplier stopped,
      Clock clock, long deadline) throws InterruptedException {
    int previous = -1;
    for (int i = 0; i < 40; i++) {
      if (stopped.getAsBoolean() || Thread.currentThread().isInterrupted())
        throw new InterruptedException();
      if (clock.now() >= deadline) return false;
      int current = sample.getAsInt();
      if (stopped.getAsBoolean() || Thread.currentThread().isInterrupted())
        throw new InterruptedException();
      long left = deadline - clock.now();
      if (left <= 0) return false;
      if (current > 0 && current == previous) return true;
      previous = current;
      if (i < 39) clock.sleep(Math.min(left, 100));
    }
    return false;
  }

  static boolean ready(java.util.function.BooleanSupplier stopped, long deadline)
      throws InterruptedException {
    return await(TunReadiness::sample, stopped, new Clock() {
      public long now() { return SystemClock.elapsedRealtime(); }
      public void sleep(long ms) throws InterruptedException { Thread.sleep(ms); }
    }, Math.min(deadline, SystemClock.elapsedRealtime() + 4000));
  }
}
