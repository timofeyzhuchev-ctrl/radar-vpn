using System.Net;
using System.Net.Sockets;
using System.Text.Json;
using System.Diagnostics;
using Radar;

// Only the test process uses the candidate. Never change the runner's default route.
Core.Verify();
using var budget=new CancellationTokenSource(TimeSpan.FromSeconds(130));
var cancel=budget.Token;
var direct=await Core.Exit(cancel);
var items=await Core.Catalog("",cancel);
Console.WriteLine("Live public candidates: "+items.Count);
foreach(var item in items.Take(8)){
  if(Core.Now-item.Checked>=360||item.Expires>0&&item.Expires<=Core.Now)continue;
  string key=Guid.NewGuid().ToString("N");
  int port;
  using(var local=new TcpListener(IPAddress.Loopback,0)){
    local.Start();port=((IPEndPoint)local.LocalEndpoint).Port;
  }
  var cfg=new {
    log=new {disabled=true},
    inbounds=new[]{new { type="socks",listen="127.0.0.1",listen_port=port,users=new[]{new{username="radar",password=key}}}},
    outbounds=new[]{item.Route},route=new {final="vpn"}
  };
  Process? p=null;
  try{
    p=Core.Launch(JsonSerializer.Serialize(cfg));
    await Task.Delay(1100,cancel);
    if(p.HasExited)continue;
    var proxy=new WebProxy($"socks5://127.0.0.1:{port}"){Credentials=new NetworkCredential("radar",key)};
    using var http=new HttpClient(new HttpClientHandler{AllowAutoRedirect=false,UseProxy=true,Proxy=proxy}){Timeout=TimeSpan.FromSeconds(8)};
    var trace=await http.GetStringAsync("https://www.cloudflare.com/cdn-cgi/trace",cancel);
    var lines=trace.Split('\n',StringSplitOptions.TrimEntries);
    var address=lines.First(x=>x.StartsWith("ip="))[3..];
    if(!IPAddress.TryParse(address,out _)||address==direct.Ip||address.Contains(':')!=direct.Ip.Contains(':')||!lines.Contains("loc="+item.Country))continue;
    var dns=JsonDocument.Parse(await http.GetStringAsync("https://dns.google/resolve?name=www.youtube.com&type=A",cancel));
    if(dns.RootElement.GetProperty("Status").GetInt32()!=0||dns.RootElement.GetProperty("Answer").GetArrayLength()==0)continue;
    var clock=Stopwatch.StartNew();
    using var youtube=await http.GetAsync("https://www.youtube.com/generate_204",cancel);
    if(youtube.StatusCode!=HttpStatusCode.NoContent)continue;
    long delay=clock.ElapsedMilliseconds;
    clock.Restart();
    var bytes=await http.GetByteArrayAsync("https://speed.cloudflare.com/__down?bytes=524288",cancel);
    if(bytes.Length!=524288)continue;
    Console.WriteLine($"Confirmed public outbound {item.Route["type"]} · IP changed · exit country matched · DoH · YouTube 204 {delay}ms · {bytes.Length} bytes · {bytes.Length*.008/Math.Max(1,clock.ElapsedMilliseconds):F2} Mbps");
    return 0;
  }catch(Exception e){Console.WriteLine("Candidate rejected: "+e.GetType().Name);}
  finally{Core.Stop(p);}
}
Console.Error.WriteLine("No verified desktop outbound during this run.");
return 1;
