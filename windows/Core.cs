using System.Diagnostics;
using System.Net;
using System.Net.NetworkInformation;
using System.Security.Cryptography;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Text.RegularExpressions;
using Map = System.Collections.Generic.Dictionary<string,object>;

namespace Radar;

record Node(string Country,long Expires,long Checked,double Score,Map Route);

static class Core {
    static readonly string[] Apis={"https://radar-vpn-hub.onrender.com","https://radar-vpn-reserve.onrender.com"};
    public static long Now => DateTimeOffset.UtcNow.ToUnixTimeSeconds();
    static readonly string Folder=AppContext.BaseDirectory;
    const string Trace="https://www.cloudflare.com/cdn-cgi/trace";

    static bool PublicV4(string host) {
        if(!IPAddress.TryParse(host,out var addr)||addr.ToString()!=host)return false;
        var b=addr.GetAddressBytes();
        return b.Length==4 && b[0]!=0 && b[0]!=10 && b[0]!=127 && b[0]<224 &&
            !(b[0]==169&&b[1]==254) && !(b[0]==172&&b[1]>=16&&b[1]<=31) &&
            !(b[0]==192&&(b[1]==168||b[1]==0)) && !(b[0]==100&&b[1]>=64&&b[1]<=127) &&
            !(b[0]==198&&(b[1]==18||b[1]==19));
    }

    public static Node Parse(JsonNode row){
        string cc=(string)row["country"]!;
        long exp=(long?)row["expires"]??0, check=(long)row["checked"]!;
        double speed=(double)row["mbps"]!, delay=(double)row["latency"]!, stable=(double)row["stability"]!,loss=(double)row["dnsLoss"]!;
        if(row["trial"]?.GetValue<bool>()==true || row["youtube"]?.GetValue<bool>()!=true ||
            !Regex.IsMatch(cc,"^[A-Z]{2}$") || (exp!=0&&exp<=Now)|| Now-check is < -60 or >=360 ||
            speed<=0||delay<0||stable<=0||loss is <0 or >=1) throw new InvalidDataException();
        var n=row["node"]!;
        string Get(string name)=>n[name]?.GetValue<string>()??"";
        string host=Get("host"),proto=Get("proto"), secret=Get("auth");
        int port=(int)n["port"]!;
        if(!PublicV4(host)||port is <1 or >65535||secret.Length is 0 or >4096||secret.Any(char.IsControl)) throw new InvalidDataException();
        Map o=new(){["type"]=proto,["tag"]="vpn",["server"]=host,["server_port"]=port};
        switch(proto){
            case "shadowsocks":
                if(Get("method") is not ("aes-128-gcm" or "aes-256-gcm" or "chacha20-ietf-poly1305"))throw new InvalidDataException();
                o["method"]=Get("method");o["password"]=secret;break;
            case "trojan": case "hysteria2": o["password"]=secret;break;
            case "vless": case "vmess":
                o["uuid"]=Guid.Parse(secret).ToString();
                if(proto=="vmess")o["security"]="auto";
                else if(Get("flow")=="xtls-rprx-vision")o["flow"]=Get("flow");
                break;
            default:throw new InvalidDataException();
        }
        if(proto!="shadowsocks"){
            if(Get("security") is not ("tls" or "reality") || !Regex.IsMatch(Get("sni"),@"^[a-zA-Z0-9.-]{1,253}$"))throw new InvalidDataException();
            Map tls=new(){["enabled"]=true,["server_name"]=Get("sni")};
            if(Get("security")=="reality"){
                if(proto!="vless"||!Regex.IsMatch(Get("pbk"),@"^[A-Za-z0-9_-]{43}$")||!Regex.IsMatch(Get("sid"),@"^(?:[0-9a-fA-F]{2}){0,8}$"))throw new InvalidDataException();
                tls["utls"]=new {enabled=true,fingerprint="chrome"};
                tls["reality"]=new { enabled=true,public_key=Get("pbk"),short_id=Get("sid") };
            }
            o["tls"]=tls;
            switch(Get("network")){
                case "ws": o["transport"]=new {type="ws",path=Get("path"),headers=new {Host=Get("wsHost")}};break;
                case "grpc":o["transport"]=new {type="grpc",service_name=Get("service")};break;
                case "tcp":case "raw":break;
                case "hysteria" when proto=="hysteria2":break;
                default:throw new InvalidDataException();
            }
        }
        return new Node(cc,exp,check,Math.Log(1+speed)*12 + 25*stable-32*loss+1800/(delay+50),o);
    }

    public static string Config(Node n,string[] exclude) {
        var rules=new List<object>();
        if(exclude.Length>0) rules.Add(new {process_name=exclude,action="route",outbound="outside"});
        return JsonSerializer.Serialize(new {
            log=new {disabled=true},
            inbounds=new[]{new {type="tun",tag="in",interface_name="RadarVPN",address=new[]{"172.29.0.1/30","fd53:7::1/126"},auto_route=true,strict_route=true,stack="mixed",dns_mode="native",dns_address=new[]{"1.1.1.1"}}},
            outbounds=new object[]{n.Route,new {type="direct",tag="outside"}},
            route=new {auto_detect_interface=true,final="vpn",rules}
        });
    }

    static HttpClient Http()=>new(new HttpClientHandler {UseProxy=false,AllowAutoRedirect=false}){Timeout=TimeSpan.FromSeconds(9),MaxResponseContentBufferSize=2100000};

    public static async Task<List<Node>> Catalog(string country,CancellationToken ct){
        bool responded=false;
        foreach(string api in Apis){
            try{
                using var http=Http();
                var root=JsonNode.Parse(await http.GetStringAsync(api+"/v1/servers",ct));
                List<Node> list=[];
                foreach(var row in root!["servers"]!.AsArray()){
                    try{
                        var item=Parse(row!);
                        if(country==""||item.Country==country)list.Add(item);
                    }catch(Exception){}
                }
                responded=true;
                if(list.Count>0)return list.OrderByDescending(x=>x.Score).ToList();
            }catch(Exception)when(!ct.IsCancellationRequested){}
        }
        if(!responded)throw new HttpRequestException();
        return [];
    }

    public static async Task<(string Ip,string CC)> Exit(CancellationToken ct){
        using var http=Http();
        var text=await http.GetStringAsync(Trace,ct);
        string ip=Regex.Match(text,@"(?m)^ip=([^\r\n]+)").Groups[1].Value;
        string cc=Regex.Match(text,@"(?m)^loc=([A-Z]{2})").Groups[1].Value;
        if(!IPAddress.TryParse(ip,out _)||cc.Length!=2)throw new InvalidDataException();
        return (ip,cc);
    }

    public static async Task<(long Ping,double Speed)> Check(Node n,string direct,bool download,CancellationToken ct){
        if(!NetworkInterface.GetAllNetworkInterfaces().Any(x=>x.Name=="RadarVPN"&&x.OperationalStatus==OperationalStatus.Up))throw new IOException();
        var exit=await Exit(ct);
        if(exit.Ip==direct||exit.Ip.Contains(':')!=direct.Contains(':')||exit.CC!=n.Country)throw new IOException();
        using var http=Http();
        using var dns=JsonDocument.Parse(await http.GetStringAsync("https://dns.google/resolve?name=www.youtube.com&type=A",ct));
        if(dns.RootElement.GetProperty("Status").GetInt32()!=0||dns.RootElement.GetProperty("Answer").GetArrayLength()==0)throw new IOException();
        var sw=Stopwatch.StartNew();
        using var response=await http.GetAsync("https://www.youtube.com/generate_204",ct);
        if(response.StatusCode!=HttpStatusCode.NoContent)throw new IOException();
        long ping=sw.ElapsedMilliseconds;
        if(!download)return(ping,0);
        sw.Restart();
        var bytes=await http.GetByteArrayAsync("https://speed.cloudflare.com/__down?bytes=524288",ct);
        if(bytes.Length!=524288)throw new IOException();
        return(ping,bytes.Length*.008/Math.Max(1,sw.ElapsedMilliseconds));
    }

    static void Verify(string name,string expected){
        using var f=File.OpenRead(Path.Combine(Folder,name));
        if(!Convert.ToHexString(SHA256.HashData(f)).Equals(expected,StringComparison.OrdinalIgnoreCase))throw new InvalidDataException();
    }
    public static void Verify(){
        Verify("sing-box.exe","221a7ecb4e3caa723f77976ed4e085d625f54d776d1425492aeef4a90cb814d6");
        Verify("libcronet.dll","605af9efeb8daeab3926f6c3f34e0f075edf31645e2952be2e2a5dca13a97fc2");
    }
    public static Process Launch(string config,bool check=false){
        var info=new ProcessStartInfo(Path.Combine(Folder,"sing-box.exe"),(check?"check":"run")+" -c stdin"){
            WorkingDirectory=Folder,UseShellExecute=false,RedirectStandardInput=true,
            RedirectStandardOutput=true,RedirectStandardError=true,CreateNoWindow=true
        };
        var child=Process.Start(info)!;
        try{
            child.BeginErrorReadLine();child.BeginOutputReadLine();
            child.StandardInput.Write(config);child.StandardInput.Close();
            return child;
        }catch{Stop(child);throw;}
    }
    public static void Stop(Process? p){
        if(p==null)return;
        try{if(!p.HasExited)p.Kill(true);p.WaitForExit(3000);}catch(InvalidOperationException){}finally{p.Dispose();}
    }
}
