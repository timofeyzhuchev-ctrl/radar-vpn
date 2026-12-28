using System.Diagnostics;
using System.Drawing.Drawing2D;
using System.Globalization;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Text.RegularExpressions;
using Microsoft.Win32;

namespace Radar;
static class Program {
 [STAThread]
 static int Main(string[] args){
   ApplicationConfiguration.Initialize();
   if (args.Length==1 && args[0]=="--check")return Verify();
   using var mutex=new Mutex(true,@"Local\RadarVPN7",out bool first);
   if(!first)return 0;
   Application.Run(new Dashboard());
   return 0;
 }
 static int Verify(){
   try{
    Core.Verify();
    var entries=Core.Catalog("",CancellationToken.None).GetAwaiter().GetResult();
    int passed=0;
    foreach(var item in entries.Take(6)){
      using var child=Core.Launch(Core.Config(item,["notepad.exe"]),true);
      if(!child.WaitForExit(15000)){child.Kill();return 4;}
      if(child.ExitCode==0)passed++;
    }
    using var screen=new Dashboard();
    screen.Show();Application.DoEvents();
    using var image=new Bitmap(screen.Width,screen.Height);
    screen.DrawToBitmap(image,screen.ClientRectangle);
    image.Save(Path.Combine(Path.GetTempPath(),"radar-desktop.png"),System.Drawing.Imaging.ImageFormat.Png);
    File.WriteAllText(Path.Combine(Path.GetTempPath(),"radar-check.txt"),"Live configurations checked by sing-box: "+passed);
    return passed==0?3:0;
   }catch{return 2;}
 }
}

sealed class RadarDial:Button {
 public Color Accent=Color.FromArgb(114,207,254);
 public int Angle=-1;
 public RadarDial(){
  DoubleBuffered=true;Cursor=Cursors.Hand;FlatStyle=FlatStyle.Flat;FlatAppearance.BorderSize=0;
  Font=new Font("Segoe UI",13,FontStyle.Bold);BackColor=Color.FromArgb(8,14,24);
 }
 protected override void OnPaint(PaintEventArgs e){
   var g=e.Graphics;g.SmoothingMode=SmoothingMode.AntiAlias;g.Clear(BackColor);
   float r=Math.Min(ClientSize.Height,ClientSize.Width)*.48f,x=ClientSize.Width/2f,y=ClientSize.Height/2f;
   RectangleF Circle(float f)=>new(x-r*f,y-r*f,2*r*f,2*r*f);
   using var ring=new Pen(Color.FromArgb(68,Accent),1.2f);
   for(int i=6;i<=10;i++)g.DrawEllipse(ring,Circle(i*.1f));
   for(int i=0;i<120;i++){
     double theta=Math.PI*i/60;
     using var tick=new Pen(Color.FromArgb(i%5==0?220:110,Accent),1.5f);
     float cx=r*(float)Math.Cos(theta),cy=r*(float)Math.Sin(theta),l=i%5==0?.91f:.95f;
     g.DrawLine(tick,x+cx*l,y+cy*l,x+cx*.99f,y+cy*.99f);
   }
   if(Angle>=0){
    using var sweep=new SolidBrush(Color.FromArgb(42,Accent));
    g.FillPie(sweep,Rectangle.Round(Circle(.97f)),Angle,50);
   }
   using var fill=new LinearGradientBrush(Circle(.69f),Accent,Color.FromArgb(75,220,203),45f);
   g.FillEllipse(fill,Circle(.675f));
   if(Focused){using var focus=new Pen(Color.White,2f);g.DrawEllipse(focus,Circle(.72f));}
   TextRenderer.DrawText(g,Text,Font,ClientRectangle,BackColor,TextFormatFlags.HorizontalCenter|TextFormatFlags.VerticalCenter);
 }
}

sealed class Dashboard:Form {
 [DllImport("user32.dll")]static extern bool RegisterHotKey(IntPtr handle,int id,uint modifiers,uint key);
 [DllImport("user32.dll")]static extern bool UnregisterHotKey(IntPtr handle,int id);
 readonly RadarDial dial=new(){Text="Найти и\nподключить",Dock=DockStyle.Fill,TabIndex=0};
 readonly Label status=new(),metrics=new(),hint=new();
 readonly ComboBox countries=new(){DropDownStyle=ComboBoxStyle.DropDownList,FlatStyle=FlatStyle.Flat,BackColor=Color.FromArgb(25,39,59),ForeColor=Color.White};
 readonly TextBox exclude=new(){PlaceholderText="Вне VPN · app.exe, game.exe",BackColor=Color.FromArgb(25,39,59),ForeColor=Color.White,BorderStyle=BorderStyle.FixedSingle,MaxLength=220};
 readonly NotifyIcon tray=new(){Icon=SystemIcons.Shield,Text="RADAR VPN",Visible=true};
 readonly System.Windows.Forms.Timer animator=new(){Interval=60};
 readonly CheckBox consent=new(){Text="Разрешаю проверку публичных VPN. Владельцы серверов могут видеть адреса сайтов.",ForeColor=Color.FromArgb(173,191,210)};
 readonly List<string> codes=[""];
 CancellationTokenSource? task;
 Process? process;
 bool ending=false;
 public Dashboard(){
    Text="RADAR VPN  ·  7.0";BackColor=Color.FromArgb(8,14,24);ForeColor=Color.White;
    Font=new Font("Segoe UI",11);AutoScaleMode=AutoScaleMode.Dpi;
    ClientSize=new Size(454,704); MinimumSize=new Size(442,710);StartPosition=FormStartPosition.CenterScreen;
    var grid=new TableLayoutPanel{Dock=DockStyle.Fill,ColumnCount=1,RowCount=10,Padding=new Padding(24,12,24,12)};
    Controls.Add(grid);
    grid.ColumnStyles.Add(new ColumnStyle(SizeType.Percent,100));
    foreach(int h in new[]{50,0,42,34,44,46,64,44,39,32})
      grid.RowStyles.Add(new RowStyle(h==0?SizeType.Percent:SizeType.Absolute,h==0?100:h));
    void Add(Control control,int row){
      control.Dock=DockStyle.Fill;grid.Controls.Add(control,0,row);
      if(control is Label l)l.TextAlign=ContentAlignment.MiddleCenter;
    }
    Add(new Label{Text="R A D A R     /     V P N",Font=new Font("Segoe UI",16,FontStyle.Bold)},0);
    Add(dial,1);Add(status,2);Add(metrics,3);Add(countries,4);Add(exclude,5);Add(consent,6);
    var reload=new Button{Text="Обновить страны",FlatStyle=FlatStyle.Flat,ForeColor=Color.FromArgb(100,215,250)};
    Add(reload,7);Add(hint,8);
    var hide=new Button{Text="Свернуть в трей",FlatStyle=FlatStyle.Flat};hide.FlatAppearance.BorderSize=0;Add(hide,9);
    hide.Click+=(_,_)=>Hide();reload.Click+=async(_,_)=>await RefreshList();
    status.ForeColor=Color.FromArgb(97,226,218);metrics.ForeColor=hint.ForeColor=Color.LightSteelBlue;
    countries.Items.Add("Автоматический выбор");countries.SelectedIndex=0;
    status.Text="Готов к поиску";
    tray.ContextMenuStrip=new ContextMenuStrip();
    tray.ContextMenuStrip.Items.Add("Открыть",null,(_,_)=>Reveal());
    tray.ContextMenuStrip.Items.Add("Подключить / отключить",null,(_,_)=>Toggle());
    tray.ContextMenuStrip.Items.Add("Выход",null,(_,_)=>Close());
    tray.DoubleClick+=(_,_)=>Reveal(); dial.Click+=(_,_)=>Toggle();
    animator.Tick+=(_,_)=>{dial.Angle=(dial.Angle+7)%360;dial.Invalidate();};
    Shown+=(_,_)=>{hint.Text=RegisterHotKey(Handle,7,0x4003,(uint)Keys.R)?"Ctrl + Alt + R   ·   VPN":"Горячая клавиша занята";};
    Resize+=(_,_)=>{if(WindowState==FormWindowState.Minimized)Hide();};
    FormClosing+=(_,_)=>{ending=true;task?.Cancel();StopCore();UnregisterHotKey(Handle,7);};
 }
 void Reveal(){Show();WindowState=FormWindowState.Normal;Activate();}
 protected override void Dispose(bool disposing){
   if(disposing){animator.Dispose();tray.Visible=false;tray.Dispose();}
   base.Dispose(disposing);
 }
 protected override void WndProc(ref Message m){if(m.Msg==0x312 && m.WParam.ToInt32()==7)Toggle();base.WndProc(ref m);}
 async Task RefreshList(){
    if(task!=null)return;
    string saved=codes[countries.SelectedIndex];
    try{
     var items=await Core.Catalog("",CancellationToken.None);
     if(task!=null||ending)return;
     countries.Items.Clear();codes.Clear();codes.Add("");countries.Items.Add("Автоматический выбор");
     foreach(var g in items.GroupBy(x=>x.Country).OrderBy(x=>x.Key)){
       string name=g.Key;
       try{name=new RegionInfo(g.Key).DisplayName;}catch(ArgumentException){}
       codes.Add(g.Key);countries.Items.Add(name+" · "+g.Count());
     }
     if(!codes.Contains(saved)){codes.Add(saved);countries.Items.Add(saved+" · недоступно");}
     countries.SelectedIndex=codes.IndexOf(saved);
     status.Text="Проверено на сервере · "+items.Count;
    }catch{if(!ending&&task==null)status.Text="Не удалось обновить страны";}
 }
 void StopCore(){var old=process;process=null;Core.Stop(old);}
 void SetStage(string label,bool active=false){
    if(ending)return;
    status.Text=label;
    dial.Text=active?"Отключить":task==null?"Найти и\nподключить":"Отменить";
    dial.Accent=active?Color.FromArgb(44,246,171):Color.FromArgb(111,201,245);
    animator.Enabled=task!=null&&!active;if(!animator.Enabled)dial.Angle=-1;dial.Invalidate();
 }
 async void Toggle(){
    if(task!=null){task.Cancel();return;}
    if(!consent.Checked){Reveal();status.Text="Подтверди проверку публичных узлов";return;}
    var apps=exclude.Text.Split(',',StringSplitOptions.TrimEntries|StringSplitOptions.RemoveEmptyEntries);
    if(apps.Any(x=>!Regex.IsMatch(x,@"^[a-zA-Z0-9_. -]+\.exe$",RegexOptions.IgnoreCase)||x.Equals("radar.exe",StringComparison.OrdinalIgnoreCase))){
      status.Text="Укажи имена .exe через запятую";return;
    }
    countries.Enabled=exclude.Enabled=consent.Enabled=false;
    string wanted=codes[countries.SelectedIndex];
    using var cancel=new CancellationTokenSource();task=cancel;
    var ct=cancel.Token; string message="Нет рабочих серверов в этой сети";
    try{
      SetStage("Проверка ядра и сети");metrics.Text="";
      await Task.Run(Core.Verify,ct);
      var baseline=await Core.Exit(ct);
      for(int round=0;round<3;round++){
        ct.ThrowIfCancellationRequested();SetStage("Получаем проверенные серверы");
        var list=await Core.Catalog(wanted,ct);
        if(list.Count==0){message=wanted==""?"Нет доступных серверов":"Нет серверов выбранной страны";break;}
        foreach(var n in list.Take(6)){
          ct.ThrowIfCancellationRequested();
          if(Core.Now-n.Checked>=360||n.Expires>0&&n.Expires<=Core.Now)continue;
          try{
            SetStage("Проверяем маршрут · "+n.Country);
            process=Core.Launch(Core.Config(n,apps));
            for(int attempt=0;attempt<16;attempt++){
               await Task.Delay(350,ct);if(process.HasExited)throw new IOException();
               if(System.Net.NetworkInformation.NetworkInterface.GetAllNetworkInterfaces().Any(x=>x.Name=="RadarVPN"))break;
            }
            var measured=await Core.Check(n,baseline.Ip,true,ct);
            ct.ThrowIfCancellationRequested();
            if(process.HasExited)throw new IOException();
            SetStage("VPN активен · "+n.Country,true);
            metrics.Text=$"↓ {measured.Speed:F1} Мбит/с    ·    {measured.Ping} мс";
            tray.ShowBalloonTip(2500,"RADAR","VPN подключён · "+n.Country,ToolTipIcon.Info);
            while(true){
              await Task.Delay(18000,ct);
              if(process.HasExited||n.Expires>0&&n.Expires<=Core.Now)throw new IOException();
              var beat=await Core.Check(n,baseline.Ip,false,ct);
              metrics.Text=$"↓ {measured.Speed:F1} Мбит/с    ·    {beat.Ping} мс";
            }
          }catch(Exception)when(!ct.IsCancellationRequested){
            SetStage("Проверяем резервные подключения");metrics.Text="";
          }finally{StopCore();}
          await Task.Delay(900,ct);
        }
        await Task.Delay(1800,ct);
      }
    }catch(Exception)when(ct.IsCancellationRequested){message="VPN отключён";}
    catch(InvalidDataException){message="Проверка файлов или сети не пройдена";}
    catch{message="Сеть или API недоступны";}
    finally{
      StopCore();task=null;
      if(!ending){countries.Enabled=exclude.Enabled=consent.Enabled=true;metrics.Text="";SetStage(message);}
    }
 }
}
