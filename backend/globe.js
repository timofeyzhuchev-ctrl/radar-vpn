"use strict";
const $=id=>document.getElementById(id);
const read=(k,fallback)=>{try{return localStorage.getItem(k)||fallback}catch{return fallback}};
const save=(k,v)=>{try{localStorage.setItem(k,v)}catch{}};
const en=read('locale',navigator.language.slice(0,2))==='en',t=(ru,eng)=>en?eng:ru;
if(en){
 document.documentElement.lang='en';
 document.querySelectorAll('[data-en]').forEach(el=>el.textContent=el.dataset.en);
 $('lang').textContent='RU';
 $('title').innerHTML='Find.<br>Verify.<br><span>Connect.</span>';
 $('earth').setAttribute('aria-label','VPN exit countries');
}
$('lang').onclick=()=>{save('locale',en?'ru':'en');location.reload()};
const ua=navigator.userAgent,apple=/iPhone|iPad|iPod/.test(ua)||(navigator.platform==='MacIntel'&&navigator.maxTouchPoints>1);
const cta=$('primary');
if(apple){
 cta.href='/iphone';cta.textContent=t('Открыть RADAR Web','Open RADAR Web');
}else if(/Windows NT/.test(ua)){
 cta.href='#apps';cta.textContent=t('Версия для Windows ↓','Windows preview ↓');
}else{
 cta.textContent=/Android TV|GoogleTV|SMART-TV/.test(ua)?t('Скачать для ТВ','Download for TV'):t('Скачать для Android','Download for Android');
}
// Never fall back to a beta download when stable is explicitly selected.
let channel=read('androidChannel','beta')==='stable'?'stable':'beta';
let versions={beta:'7.1.21',stable:null};
const androidCta=cta.getAttribute('href')==='/download',androidTitle=cta.textContent;
function chooseChannel(name){
 channel=name;
 const version=versions[name],href='/download?channel='+name;
 for(const id of ['stable','beta'])$(id).setAttribute('aria-pressed',String(id===name));
 document.querySelectorAll('.apkLink').forEach(a=>{a.hidden=!version;a.href=href});
 document.querySelectorAll('.apkVersion').forEach(s=>s.textContent=(version||'—')+' · '+name.toUpperCase());
 if(androidCta){
  cta.href=version?href:'#apps';
  cta.textContent=version?androidTitle+' · '+name:t('Выбрать версию','Choose a release');
 }
 $('channelStatus').textContent=version?(name==='beta'?t('Тестовая сборка. Проверь совместимость подписи перед установкой.','Beta build. Check signing compatibility before installing.'):t('Стабильный выпуск Android и TV.','Stable Android and TV release.')):t('Стабильный выпуск пока недоступен.','No stable release is available yet.');
}
for(const id of ['stable','beta'])$(id).onclick=()=>{save('androidChannel',id);chooseChannel(id)};
chooseChannel(channel);
fetch('/v1/android/channels',{cache:'no-store'}).then(r=>{if(!r.ok)throw Error();return r.json()})
 .then(data=>{versions=data;chooseChannel(channel)}).catch(()=>{});
const shots={phone:'Android',find:t('Новые серверы','Find servers'),tv:'Android TV','menu-tv':t('Поиск на ТВ','TV search'),countries:t('Страны','Countries'),settings:t('Настройки','Settings'),themes:t('Темы','Themes'),stats:t('История','History'),ios:'Web',windows:'Windows'};
const guide={
 phone:t('Нажми на радар и подтверди запрос Android. Чтобы задать страну до подключения, открой «Страна».','Tap the radar and accept the Android prompt. Use Country to select an exit before connecting.'),
 find:t('«Найти новые серверы» проверит текущую подписку. При отсутствии партнёрского предложения начнётся поиск публичных серверов.','Find new servers checks existing access first. Without a partner offer, RADAR searches public servers.'),
 tv:t('Нажми OK для подключения, вправо для выбора страны. Режимы доступны в настройках.','Press OK to connect or move right to select a country. Modes are in Settings.'),
 'menu-tv':t('Выбери «Найти новые серверы» пультом. Для работы без Render открой «Настройки» → «Бесплатная подписка напрямую».','Select Find new servers with the remote. For access without Render, open Settings → Direct free subscription.'),
 countries:t('В режиме «Авто» учитываются все страны. При выборе конкретной страны RADAR не меняет её без твоего согласия.','Auto considers all countries. When you choose one, RADAR restricts the search to that country.'),
};
function option(parent,label,fn){
 const b=document.createElement('button');b.className='opt';b.textContent=label;
 b.onclick=()=>{for(const a of parent.children)a.setAttribute('aria-pressed',String(a===b));fn()};
 parent.append(b);return b;
}
const hint=document.createElement('p');
hint.id='shotGuide';hint.setAttribute('aria-live','polite');hint.textContent=guide.phone;
$('views').after(hint);
for(const [key,name] of Object.entries(shots)){
 let b=option($('views'),name,()=>{$('shot').src='/screens/'+key+'.png';$('shot').alt=name;hint.hidden=!guide[key];hint.textContent=guide[key]||''});
 b.setAttribute('aria-pressed',String(key==='phone'));
}
const canvas=$('earth'),ctx=canvas.getContext('2d'),D=Math.PI/180;
const reduced=window.matchMedia('(prefers-reduced-motion:reduce)').matches||(navigator.hardwareConcurrency||4)<4;
let animate=read('motion',reduced?'off':'on')==='on',points=[],marks=[],data=[],selected='',lon=28,lat=28,target=null,drag=null,readable=true;
let last=0,frame=0;
const ns=new Intl.DisplayNames([t('ru','en')],{type:'region'});
function label(x){return ns.of(x.code)+' · '+x.count+'  /  '+x.latency+t(' мс',' ms')+'  /  '+x.speed+t(' Мбит/с',' Mbps')}
function project(a,b){
 const l=(a-lon)*D,p=b*D,tilt=lat*D,depth=Math.cos(l)*Math.cos(p),z=depth*Math.cos(tilt)+Math.sin(p)*Math.sin(tilt);
 if(z<=0)return null;
 return [500+390*Math.sin(l)*Math.cos(p),500-390*(Math.sin(p)*Math.cos(tilt)-depth*Math.sin(tilt)),z];
}
function disk(x,y,r,color){
 ctx.fillStyle=color;ctx.beginPath();ctx.arc(x,y,r,0,Math.PI*2);ctx.fill();
}
function ring(x,y,r,color,w=1){
 ctx.strokeStyle=color;ctx.lineWidth=w;ctx.beginPath();ctx.arc(x,y,r,0,Math.PI*2);ctx.stroke();
}
function paint(ts=0){
 const glow=ctx.createRadialGradient(500,500,290,500,500,495);
 glow.addColorStop(0,'#2ad1ff35');glow.addColorStop(1,'#22d5ff00');
 ctx.clearRect(0,0,1000,1000);disk(500,500,495,glow);
 for(let i=0;i<3;i++)ring(500,500,402+31*i,'#8cdfff27',1.7);
 for(let i=0;i<120;i++){
  const a=i*Math.PI/60;
  disk(500+438*Math.sin(a),500+438*Math.cos(a),i%5===0?3:1.6,i%5===0?'#80defbaf':'#99f7ff50');
 }
 const sea=ctx.createRadialGradient(345,255,8,470,470,445);
 sea.addColorStop(0,'#205175');sea.addColorStop(.7,'#0d263d');sea.addColorStop(.94,'#071523');sea.addColorStop(1,'#1e4c68');
 disk(500,500,390,sea);ring(500,500,390,'#73dcffb0',2);
 for(let i=0;i<points.length;i+=2){
  const p=project(points[i],points[i+1]);if(!p)continue;
  disk(p[0],p[1],1.7+p[2]*3,'rgba(117,208,251,'+(.16+.6*p[2])+')');
 }
 marks=[];
 for(const item of data){
  if(!item.center)continue;
  const p=project(...item.center);if(!p)continue;
  const [x,y]=p,on=selected===item.code;
  marks.push({x,y,item});
  disk(x,y,on?32:21,'#28ffc222');ring(x,y,(on?23:14)+(animate?Math.sin(ts/390)*3:0),'#46ffd3ab',2);
  disk(x,y,on?9:7,'#62ffd4');disk(x,y,3,'white');
 }
}
function loop(ts){
 frame=0;
 if(!readable||document.hidden)return;
 if(ts-last>42){
  if(target){
   const d=(target[0]-lon+540)%360-180;
   lon=(lon+d*.16+360)%360;lat+=(target[1]-lat)*.16;
   if(Math.abs(d)<.5&&Math.abs(target[1]-lat)<.5)target=null;
  }else if(!drag&&!selected)lon=(lon+.17)%360;
  paint(ts);last=ts;
 }
 if(animate)frame=requestAnimationFrame(loop);
}
function start(){if(!frame&&animate&&readable&&!document.hidden)frame=requestAnimationFrame(loop);else if(!animate)paint()}
function motion(){$('motion').textContent=animate?t('Пауза','Pause'):t('Вращать','Rotate');start()}
$('motion').onclick=()=>{animate=!animate;save('motion',animate?'on':'off');if(!animate){cancelAnimationFrame(frame);frame=0;target=null}else{selected='';$('places').querySelectorAll('button').forEach(b=>b.setAttribute('aria-pressed','false'));caption()}motion()};
document.addEventListener('visibilitychange',start);
new IntersectionObserver(([e])=>{readable=e.isIntersecting;if(readable)start()}).observe(canvas);
canvas.onpointerdown=e=>{drag={x:e.clientX,y:e.clientY,a:lon,b:lat,moved:false};canvas.setPointerCapture(e.pointerId)};
canvas.onpointermove=e=>{
 if(!drag)return;
 const dx=e.clientX-drag.x,dy=e.clientY-drag.y;
 if(Math.abs(dx)+Math.abs(dy)<5&&!drag.moved)return;
 drag.moved=true;target=null;lon=(drag.a-dx*.46+360)%360;lat=Math.min(75,Math.max(-75,drag.b+dy*.35));paint();
};
canvas.onpointercancel=()=>drag=null;
canvas.onpointerup=e=>{
 if(!drag)return;
 if(!drag.moved){
  const rect=canvas.getBoundingClientRect(),x=(e.clientX-rect.left)*1000/rect.width,y=(e.clientY-rect.top)*1000/rect.height;
  const distance=p=>Math.hypot(x-p.x,y-p.y);
  const m=marks.filter(p=>distance(p)<43).sort((a,b)=>distance(a)-distance(b))[0];
  if(m)m.item.button.click();
 }
 drag=null;
};
function caption(){
 const x=data.find(x=>x.code===selected);
 $('location').textContent=x?label(x):data.length?t('Выбери точку или страну','Pick a marker or country'):t('Нет проверенных узлов','No verified servers');
}
async function request(url){
 const ctl=new AbortController(),timer=setTimeout(()=>ctl.abort(),16000);
 try{const r=await fetch(url,{signal:ctl.signal,cache:'no-store'});if(!r.ok)throw Error();return await r.json()}finally{clearTimeout(timer)}
}
const map=request('/earth.json').catch(()=>({land:[],centers:{}}));
async function update(){
 if(document.hidden)return;
 try{
  const [geo,rows,api]=await Promise.all([map,request('/v1/coverage'),request('/health')]);
  points=geo.land;
  data=rows.countries;
  $('count').textContent=data.reduce((s,x)=>s+x.count,0);
  $('regions').textContent=data.length;
  $('api').textContent=api.core?t('Доступен','Online'):t('Проверка недоступна','Checks offline');
  $('lamp').classList.toggle('ready',api.core&&data.length>0);
  $('offers').textContent=api.offersListed===true
    ?t('Есть партнёр по выдаче пробников. Доступ подтверждает провайдер.','Trial provider listed. Eligibility depends on the provider.')
    :api.offersListed===false?t('Сейчас в каталоге нет партнёров по выдаче пробников.','No trial providers are currently listed.'):t('Статус пробников неизвестен.','Trial status unavailable.');
  $('places').replaceChildren();
  if(!data.some(x=>x.code===selected))selected='';
  for(const x of data){
    x.center=geo.centers[x.code];
    x.button=option($('places'),ns.of(x.code)+' · '+x.count,()=>{
      selected=x.code;caption();
      if(x.center){if(animate)target=x.center;else{[lon,lat]=x.center;paint()}}
    });
    x.button.setAttribute('aria-pressed',String(selected===x.code));
  }
  caption();paint();
 }catch{
  $('offers').textContent=t('Статус пробников неизвестен.','Trial status unavailable.');
  data=[];selected='';$('places').replaceChildren();paint();$('lamp').classList.remove('ready');
  $('count').textContent=$('regions').textContent='—';
  $('location').textContent=t('Проверка временно недоступна','Temporarily unavailable');$('api').textContent=t('Нет ответа','Unavailable');
 }
}
motion();update();setInterval(update,60000);
document.addEventListener('visibilitychange',()=>{if(!document.hidden)update()});
