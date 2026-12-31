const CACHE="radar-ios-shell-7.2.0-rc.28-web.10";
const SHELL=["/iphone","/iphone/manifest.webmanifest","/radar.png","/favicon.png"];
self.addEventListener("install",event=>event.waitUntil(caches.open(CACHE).then(c=>c.addAll(SHELL)).then(()=>self.skipWaiting())));
self.addEventListener("activate",event=>event.waitUntil(caches.keys().then(names=>Promise.all(names.filter(n=>n.startsWith("radar-ios-shell-")&&n!==CACHE).map(n=>caches.delete(n)))).then(()=>self.clients.claim())));
self.addEventListener("fetch",event=>{
 const r=event.request,u=new URL(r.url);
 if(r.method!=="GET"||u.origin!==self.location.origin||u.search||!SHELL.includes(u.pathname))return;
 event.respondWith(fetch(r).then(async res=>{
  if(res.ok&&!res.redirected&&(u.pathname!=="/iphone"||res.headers.get("X-Radar-Shell")==="1")){
    const c=await caches.open(CACHE);await c.put(r,res.clone());
  }
  return res;
 }).catch(()=>caches.match(r)));
});
