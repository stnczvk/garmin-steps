/* Ikony platform (te same co przy postach w Gotowych filmach). PLAT.ico('instagram') → <span class="pi">svg</span>.
   PLAT.zamien(root) podmienia w podanym elemencie skróty IG/YT/TT/FB (w elementach z data-plat albo znanych klasach) na ikony. */
(function(){
 const S='<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">';
 const I={
  instagram:S+'<rect x="3" y="3" width="18" height="18" rx="5"/><circle cx="12" cy="12" r="4"/><circle cx="17.5" cy="6.5" r="1" fill="currentColor"/></svg>',
  youtube:S+'<rect x="2" y="5" width="20" height="14" rx="4"/><path d="M10 9l5 3-5 3z" fill="currentColor"/></svg>',
  tiktok:S+'<path d="M9 12a4 4 0 104 4V4c.5 2.5 2.5 4.5 5 5"/></svg>',
  facebook:S+'<path d="M14 8h3V4h-3a4 4 0 00-4 4v3H7v4h3v6h4v-6h3l1-4h-4V8z"/></svg>'};
 const AL={ig:'instagram',insta:'instagram',instagram:'instagram',yt:'youtube',youtube:'youtube',tt:'tiktok',tiktok:'tiktok',tik:'tiktok',fb:'facebook',facebook:'facebook'};
 const N={instagram:'Instagram',youtube:'YouTube',tiktok:'TikTok',facebook:'Facebook'};
 const norm=p=>AL[String(p||'').toLowerCase().replace(/[^a-z]/g,'')]||null;
 function ico(p,cls){const k=norm(p);if(!k)return '';return `<span class="pic pic-${k}${cls?' '+cls:''}" title="${N[k]}">${I[k]}</span>`}
 if(!document.getElementById('plat-css')){const st=document.createElement('style');st.id='plat-css';st.textContent=
  '.pic{width:20px!important;height:20px!important;padding:0!important;border:0!important;border-radius:6px!important;display:inline-grid!important;place-items:center;vertical-align:middle;color:#fff!important;flex:none;gap:0!important;opacity:1!important}'+
  '.pic svg{width:12px;height:12px}.pic.s{width:16px!important;height:16px!important;border-radius:5px!important}.pic.s svg{width:10px;height:10px}.pic.l{width:28px!important;height:28px!important;border-radius:9px!important}.pic.l svg{width:16px;height:16px}'+
  '.pic-instagram{background:linear-gradient(135deg,#f58529,#dd2a7b,#8134af)!important}.pic-youtube{background:#e62117!important}.pic-tiktok{background:#111!important;box-shadow:inset 0 0 0 1px #25f4ee!important}.pic-facebook{background:#1877f2!important}.pic svg{display:block;stroke:#fff}'+
  '.pis{display:inline-flex!important;gap:3px!important;align-items:center;vertical-align:middle;padding:0!important;border:0!important;background:none!important}';
  (document.head||document.documentElement).appendChild(st)}
 window.PLAT={ico,norm,lista:(arr,cls)=>'<span class="pis">'+[...new Set((arr||[]).map(norm).filter(Boolean))].map(p=>ico(p,cls)).join('')+'</span>',N};
})();
