package net.radarvpn.tv;

import java.io.*;
import java.util.Locale;

/** Read one bounded HTTP/1.1 response over an already verified TLS channel. */
final class Response {
  private static final int MAX = 700000;

  /** Exclude TLS, first byte and slow start. Keep only byte counts, never the video probe body. */
  static final class Windows extends ByteArrayOutputStream {
    static final int MIB = 1 << 20, WARM = MIB / 2, SIZE = WARM + 3 * MIB;
    final long[] marks = new long[4];
    final long start = System.nanoTime();
    int filled;

    @Override
    public void write(byte[] data, int off, int len) {
      count += len;
      if (filled < 4 && count >= WARM + filled * MIB) marks[filled++] = System.nanoTime();
    }

    double rate() throws IOException {
      if (count != SIZE || filled != 4) throw new EOFException();
      double slow = Double.POSITIVE_INFINITY, fast = 0;
      for (int i = 1; i <= 3; i++) {
        long nanos = marks[i] - marks[i - 1];
        if (nanos <= 0) throw new IOException("timing");
        double v = MIB * 8000.0 / nanos;
        slow = Math.min(slow, v);
        fast = Math.max(fast, v);
      }
      if (slow < 30 || slow / fast < .68) throw new IOException("unstable");
      return slow;
    }
  }

  private static int limit(ByteArrayOutputStream out) {
    return out instanceof Windows ? Windows.SIZE : MAX;
  }

  private static void check(ByteArrayOutputStream out) throws IOException {
    if (out instanceof Windows
        && (Thread.currentThread().isInterrupted()
            || System.nanoTime() - ((Windows) out).start > 12000000000L))
      throw new InterruptedIOException();
  }

  private static String line(InputStream input) throws IOException {
    StringBuilder b = new StringBuilder();
    while (b.length() <= 8192) {
      int c = input.read();
      if (c < 0) throw new EOFException();
      if (c == '\r') {
        if (input.read() != '\n') throw new IOException("line");
        return b.toString();
      }
      if (c == '\n') throw new IOException("line");
      b.append((char) c);
    }
    throw new IOException("header size");
  }

  private static void copy(InputStream in, ByteArrayOutputStream out, int amount)
      throws IOException {
    if (amount < 0 || amount > limit(out) - out.size()) throw new IOException("size");
    byte[] buf = new byte[Math.min(8192, amount)];
    while (amount > 0) {
      check(out);
      int n = in.read(buf, 0, Math.min(buf.length, amount));
      if (n < 0) throw new EOFException();
      out.write(buf, 0, n);
      amount -= n;
    }
  }

  static String read(InputStream in, int code) throws IOException {
    return read(in, code, null);
  }

  static String read(InputStream in, int code, Windows probe) throws IOException {
    in = new BufferedInputStream(in);
    String status = line(in);
    if (!status.startsWith("HTTP/1.1 " + code + " ")) throw new IOException("http status");
    boolean chunks = false;
    int length = -1, total = 0;
    for (; ; ) {
      String h = line(in).toLowerCase(Locale.ROOT);
      if (h.isEmpty()) break;
      if ((total += h.length()) > 32768) throw new IOException("headers");
      int p = h.indexOf(':');
      if (p < 1) throw new IOException("header");
      String field = h.substring(0, p), value = h.substring(p + 1).trim();
      if (field.equals("content-length")) {
        if (length != -1 || !value.matches("[0-9]{1,8}")) throw new IOException("length");
        length = Integer.parseInt(value);
      }
      if (field.equals("transfer-encoding")) {
        if (!value.equals("chunked") || chunks) throw new IOException("encoding");
        chunks = true;
      }
    }
    if (code == 204) return "";
    ByteArrayOutputStream out = probe == null ? new ByteArrayOutputStream() : probe;
    if (chunks) {
      if (length != -1) throw new IOException("ambiguous response");
      for (; ; ) {
        String n = line(in).split(";", 2)[0].trim();
        if (!n.matches("[0-9a-fA-F]{1,7}")) throw new IOException("chunk");
        int size = Integer.parseInt(n, 16);
        if (size == 0) {
          while (true) {
            String trailer = line(in);
            if (trailer.isEmpty()) break;
            if ((total += trailer.length()) > 32768) throw new IOException("trailers");
          }
          break;
        }
        copy(in, out, size);
        if (!line(in).isEmpty()) throw new IOException("delimiter");
      }
    } else if (length >= 0) {
      copy(in, out, length);
    } else {
      byte[] buf = new byte[8192];
      int count;
      while ((count = in.read(buf)) != -1) {
        check(out);
        if (count > limit(out) - out.size()) throw new IOException("size");
        out.write(buf, 0, count);
      }
    }
    if (probe != null) {
      check(out);
      return "";
    }
    return out.toString("ISO-8859-1");
  }
}
