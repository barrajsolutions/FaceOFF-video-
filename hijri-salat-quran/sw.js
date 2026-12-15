const CACHE='nour-v3';
const CORE=['./','index.html','adhan.min.js','manifest.webmanifest','icon.svg','icon-192.png','data/cities.json','data/ar.json'];
self.addEventListener('install',e=>e.waitUntil(caches.open(CACHE).then(c=>c.addAll(CORE)).then(()=>self.skipWaiting())));
self.addEventListener('activate',e=>e.waitUntil(caches.keys().then(ks=>Promise.all(ks.filter(k=>k!==CACHE).map(k=>caches.delete(k)))).then(()=>self.clients.claim())));
self.addEventListener('fetch',e=>{
  const r=e.request;if(r.method!=='GET')return;
  const u=new URL(r.url),same=u.origin===location.origin;
  const put=res=>{if(res.ok&&same){const cl=res.clone();caches.open(CACHE).then(c=>c.put(r,cl))}return res};
  if(r.mode==='navigate'||u.pathname.endsWith('.html')){e.respondWith(fetch(r).then(put).catch(()=>caches.match(r,{ignoreSearch:true}).then(x=>x||caches.match('index.html'))));return}
  e.respondWith(caches.match(r).then(x=>x||fetch(r).then(put)));
});
