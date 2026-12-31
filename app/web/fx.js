/* Drobne efekty Centrum: liczby, które się odliczają, konfetti, mały toast, przechył miniatur pod kursorem.
   FX.countUp(root) – elementy [data-cu] (cel w data-to albo w tekście) dobiegają do wyniku.
   FX.confetti(el)  – wybuch konfetti z elementu.  FX.toast(txt) – krótki komunikat na dole.
   Miniatury z klasą .tilt (albo [data-tilt]) lekko się przechylają pod kursorem. */
(function(){
 const RM=matchMedia('(prefers-reduced-motion: reduce)').matches;
 const fmt=(n,dec)=>n.toLocaleString('pl-PL',{minimumFractionDigits:dec,maximumFractionDigits:dec});
 function parse(t){const s=String(t).replace(/\s|\u00a0/g,'').replace(',','.');const m=s.match(/^(-?[\d.]+)(.*)$/);if(!m)return null;return{v:parseFloat(m[1]),suf:m[2],dec:(m[1].split('.')[1]||'').length}}
 function countUp(root){(root||document).querySelectorAll('[data-cu]').forEach(el=>{
  let to,suf='',dec=0;if(el.dataset.to!=null){to=+el.dataset.to}else{const p=parse(el.textContent);if(!p||isNaN(p.v))return;to=p.v;suf=p.suf;dec=Math.min(p.dec,1)}
  if(el._cu===to)return;el._cu=to;if(RM||!isFinite(to)){el.textContent=fmt(to,dec)+suf;return}
  const t0=performance.now(),D=Math.min(1400,500+Math.log10(Math.abs(to)+1)*200);
  const f=t=>{const p=Math.min(1,(t-t0)/D),e=1-Math.pow(1-p,3);el.textContent=fmt(to*e,dec)+suf;if(p<1)requestAnimationFrame(f)};requestAnimationFrame(f)})}
 function confetti(el){if(RM)return;const r=el?el.getBoundingClientRect():{left:innerWidth/2,top:innerHeight/2,width:0,height:0};
  const c=document.createElement('canvas');c.style.cssText='position:fixed;inset:0;width:100vw;height:100vh;pointer-events:none;z-index:99999';c.width=innerWidth;c.height=innerHeight;document.body.appendChild(c);
  const g=c.getContext('2d'),x0=r.left+r.width/2,y0=r.top+r.height/2;
  const P=Array.from({length:80},()=>({x:x0,y:y0,vx:(Math.random()-.5)*10,vy:-Math.random()*9-2,s:Math.random()*6+3,c:['#ffffff','#f6b48a','#5fd49a','#c99ae8','#ffe39a'][Math.random()*5|0],a:Math.random()*6}));
  let n=0;const f=()=>{g.clearRect(0,0,c.width,c.height);P.forEach(p=>{p.x+=p.vx;p.y+=p.vy;p.vy+=.28;p.vx*=.99;p.a+=.2;g.save();g.translate(p.x,p.y);g.rotate(p.a);g.fillStyle=p.c;g.fillRect(-p.s/2,-p.s/4,p.s,p.s/2);g.restore()});if(++n<100)requestAnimationFrame(f);else c.remove()};f()}
 function toast(t){if(window.ctoast)return ctoast(String(t));const d=document.createElement('div');d.textContent=t;d.style.cssText='position:fixed;left:50%;bottom:24px;transform:translate(-50%,20px);opacity:0;z-index:99998;padding:10px 16px;border-radius:14px;font:500 13.5px Geist,system-ui,sans-serif;color:#0f2a1c;background:#a6ffca;box-shadow:0 12px 30px -10px rgba(0,0,0,.5);transition:all .3s';document.body.appendChild(d);
  requestAnimationFrame(()=>{d.style.opacity=1;d.style.transform='translate(-50%,0)'});setTimeout(()=>{d.style.opacity=0;setTimeout(()=>d.remove(),300)},2200)}
 if(!RM&&matchMedia('(hover:hover)').matches){
  document.addEventListener('mousemove',e=>{const t=e.target.closest&&e.target.closest('.tilt,[data-tilt]');if(!t){if(window._tl){window._tl.style.transform='';window._tl=null}return}
   if(window._tl&&window._tl!==t)window._tl.style.transform='';window._tl=t;const r=t.getBoundingClientRect(),x=(e.clientX-r.left)/r.width-.5,y=(e.clientY-r.top)/r.height-.5;
   t.style.transition='transform .12s';t.style.transform=`perspective(500px) rotateY(${x*12}deg) rotateX(${-y*12}deg) scale(1.03)`},{passive:true})}
 window.FX={countUp,confetti,toast};
 const go=()=>countUp(document);document.readyState==='loading'?addEventListener('DOMContentLoaded',go):go();
})();
