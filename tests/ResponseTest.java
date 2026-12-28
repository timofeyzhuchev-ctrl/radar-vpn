package net.radarvpn.tv;

import java.io.*;

public class ResponseTest {
  static String read(String text, int status) throws Exception {
    return Response.read(new ByteArrayInputStream(text.getBytes("ISO-8859-1")), status);
  }

  public static void main(String[] args) throws Exception {
    String ok = "HTTP/1.1 200 OK\r\n";
    if (!read(ok + "Content-Length: 4\r\n\r\nbodymore", 200).equals("body"))
      throw new AssertionError();
    if (!read("HTTP/1.1 204 No Content\r\n\r\n", 204).isEmpty()) throw new AssertionError();
    if (!read(ok + "Transfer-Encoding: chunked\r\n\r\n2\r\nab\r\n2\r\ncd\r\n0\r\n\r\n", 200)
        .equals("abcd")) throw new AssertionError();
    Response.Windows win = new Response.Windows();
    byte[] header =
        (ok + "Content-Length: " + Response.Windows.SIZE + "\r\n\r\n").getBytes("US-ASCII");
    Response.read(
        new SequenceInputStream(
            new ByteArrayInputStream(header),
            new ByteArrayInputStream(new byte[Response.Windows.SIZE])),
        200,
        win);
    if (win.filled != 4 || win.size() != Response.Windows.SIZE) throw new AssertionError();
    for (int i = 0; i < 4; i++) win.marks[i] = 250000000L * i;
    if (Math.abs(win.rate() - 33.554432) > .001) throw new AssertionError();
    for (long duration : new long[] {300000000L, 100000000L}) {
      win.marks[3] = win.marks[2] + duration;
      try {
        win.rate();
        throw new AssertionError();
      } catch (IOException expected) {
      }
    }
    try {
      new Response.Windows().rate();
      throw new AssertionError();
    } catch (EOFException expected) {
    }
    for (String bad :
        new String[] {
          "Content-Length: 6\r\n\r\nshort",
          "Content-Length: 700001\r\n\r\n",
          "Transfer-Encoding: chunked\r\n\r\n1\r\na\r\n"
        }) {
      try {
        read(ok + bad, 200);
        throw new AssertionError();
      } catch (IOException expected) {
      }
    }
  }
}
