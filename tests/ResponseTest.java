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
