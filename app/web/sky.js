// Motyw „Niebo”: tło jak niebo nad Lublinem – zmienia się z porą dnia (wschód i zachód liczone na dany dzień).
// Włączony, gdy motyw = "sky" (domyślnie). Na stronie głównej centrum rysuje chmury; zakładki w ramkach są przezroczyste.
(function () {
  var d = document.documentElement, top = window.top === window, M;
  try { if (!localStorage.getItem('niebo-v1')) { localStorage.setItem('niebo-v1', '1'); localStorage.setItem('motyw', 'sky'); } M = localStorage.getItem('motyw') || 'sky'; } catch (e) { M = 'sky'; }
  try { if (!top && parent.document.documentElement.dataset.theme) M = parent.document.documentElement.dataset.theme; } catch (e) {}
  if (M === 'sky') d.dataset.theme = 'sky';
  var css = document.createElement('link'); css.rel = 'stylesheet'; css.href = '/sky.css?v=8';
  (document.head || d).appendChild(css);
  // później dołożone style strony nie mogą przykryć nieba – przenosimy arkusz na koniec po załadowaniu
  addEventListener('DOMContentLoaded', function () { document.head.appendChild(css); });
  var sync = function () { d.classList.toggle('sky', d.dataset.theme === 'sky'); if (top) paint(); };
  new MutationObserver(sync).observe(d, {attributes: true, attributeFilter: ['data-theme']});
  addEventListener('message', function (e) { if (e.origin === location.origin && e.data && e.data.theme) { if (e.data.theme === 'sky') d.dataset.theme = 'sky'; } });
  if (top) d.classList.add('skytop');
  // klatki kluczowe nieba: [godzina „nieba”, niebo góra, środek, dół, chmura 1, chmura 2, gwiazdy]
  var KF = [[0,'#0e1338','#1a225a','#2c3878','#4a4f9a','#5b4a9a',1],[5,'#1a1840','#3d3577','#8a6aa8','#f7a58a','#c98ad0',.6],[7,'#4a63b8','#8c8fd0','#f3b89e','#ffd0a8','#f2b6d8',.15],
    [10,'#3567cf','#5b8ee6','#8fb6f3','#ffd3b3','#e8cdf5',0],[16,'#3f6ad0','#6d93e3','#a8bdf0','#ffc59a','#eec2e8',0],[18.5,'#2d2f86','#7a5cb0','#f09a78','#ffb27e','#e48fb8',.15],
    [20,'#252878','#3d43a0','#6a6fd0','#f6b48a','#c99ae8',.5],[22,'#161c52','#283282','#4250a8','#8a7ad0','#6c5bb0',.85],[24,'#0e1338','#1a225a','#2c3878','#4a4f9a','#5b4a9a',1]];
  function hx(h) { return [1, 3, 5].map(function (i) { return parseInt(h.substr(i, 2), 16); }); }
  function mix(a, b, t) { var A = hx(a), B = hx(b); return '#' + A.map(function (v, i) { return Math.round(v + (B[i] - v) * t).toString(16).padStart(2, '0'); }).join(''); }
  // wschód/zachód słońca w Lublinie (przybliżenie z dnia roku, dokładność ~10 min)
  function sun(t) { var n = (t - new Date(t.getFullYear(), 0, 0)) / 864e5, k = Math.cos((n + 10) / 365 * 2 * Math.PI); return [5.95 + 1.65 * k, 17.85 - 2.45 * k]; }
  window.skyHour = function () { var t = new Date(), h = t.getHours() + t.getMinutes() / 60, s = sun(t), r = s[0], z = s[1];
    return h < r ? h / r * 7 : h < z ? 7 + (h - r) / (z - r) * 11.5 : 18.5 + (h - z) / (24 - z) * 5.5; };
  function paint() {
    if (!d.classList.contains('sky')) return;
    var h = window.skyHour(), i = 0; while (KF[i + 1][0] < h) i++;
    var A = KF[i], B = KF[i + 1], t = (h - A[0]) / (B[0] - A[0]);
    ['--sky1', '--sky2', '--sky3', '--cl1', '--cl2'].forEach(function (k, n) { d.style.setProperty(k, mix(A[n + 1], B[n + 1], t)); });
    d.style.setProperty('--stars', (A[6] + (B[6] - A[6]) * t).toFixed(2));
    var l = document.getElementById('skyl');
    if (!l && document.body) {
      l = document.createElement('div'); l.id = 'skyl'; l.setAttribute('aria-hidden', 'true');
      l.innerHTML = '<i class="sc sC"></i><i class="sc sD"></i><i class="sc sA"></i><i class="sc sB"></i>';
      document.body.prepend(l);
    }
    if (!l) return;
    // pora dnia w skali „nieba” (0–7 noc→wschód, 7–18,5 dzień, 18,5 zachód, 24 noc) → udział każdej sceny
    var tr = function (x, a, b, c, e) { return x <= a || x >= e ? 0 : x < b ? (x - a) / (b - a) : x <= c ? 1 : (e - x) / (e - c); };
    var W = {D: tr(h, 4, 6, 8, 10), A: tr(h, 8, 10, 16, 17.5), B: tr(h, 16, 17.5, 19.5, 21), C: Math.max(tr(h, -1, 0, 4, 6), tr(h, 19.5, 21, 25, 26))};
    ['C', 'D', 'A', 'B'].forEach(function (k) { var e = l.querySelector('.s' + k); e.style.opacity = W[k].toFixed(3); e.classList.toggle('on', W[k] > 0.01); });
    d.classList.toggle('jasno', W.A + W.D > 0.5);
  }
  sync();
  if (top) { addEventListener('DOMContentLoaded', paint); setInterval(paint, 60000); }
  else { var jas = function () { try { d.classList.toggle('jasno', parent.document.documentElement.classList.contains('jasno')); } catch (e) {} }; jas(); setInterval(jas, 60000); }
})();

// Jednolite ikony: emoji w przyciskach, zakładkach i etykietach zamieniane na ikony Tabler (także w treści dodawanej później).
(function () {
  var M = {'✂':'scissors','🎙':'microphone','🎤':'microphone','🔇':'volume-off','🔊':'volume','🔈':'volume-2','⏹':'player-stop','▶':'player-play','⏸':'player-pause','🔁':'repeat','🔄':'refresh','↻':'refresh','🔃':'refresh','🎬':'movie','🎥':'video','📹':'video','🎞':'movie','✨':'sparkles','🍔':'tools-kitchen-2','🍳':'tools-kitchen-2','🍽':'tools-kitchen-2','🛡':'shield-check','⚠':'alert-triangle','🗑':'trash','🖼':'photo','📷':'camera','📸':'camera','🧾':'receipt','📝':'file-text','📄':'file-text','📅':'calendar','🗓':'calendar','📆':'calendar','📲':'device-mobile','📱':'device-mobile','🚫':'eye-off','↩':'arrow-back-up','★':'star','☆':'star','⭐':'star','➕':'plus','📋':'clipboard','🗄':'archive','✎':'pencil','✏':'pencil','🖊':'pencil','⏳':'hourglass','⌛':'hourglass','🕒':'clock','⏰':'clock','🕐':'clock','❌':'x','✅':'circle-check','✔':'check','⬆':'upload','📤':'upload','⬇':'download','📥':'download','💾':'device-floppy','📊':'chart-bar','📈':'trending-up','📉':'trending-down','🔍':'search','🔎':'search','🔗':'link','📌':'pin','📍':'map-pin','🔔':'bell','🔕':'bell-off','⚙':'settings','🔧':'tool','🛠':'tools','💡':'bulb','🚀':'rocket','🎯':'target','📧':'mail','✉':'mail','📨':'mail','💬':'message','🗨':'message','👁':'eye','🔒':'lock','🔓':'lock-open','🔑':'key','🗝':'key','📦':'package','🏷':'tag','💰':'coin','💸':'cash','🤝':'heart-handshake','👥':'users','👤':'user','🌐':'world','🧠':'brain','🤖':'robot','📁':'folder','📂':'folder-open','🗂':'folders','➡':'arrow-right','⬅':'arrow-left','⏭':'player-skip-forward','⏮':'player-skip-back','🎵':'music','🎶':'music','🔥':'flame','💪':'barbell','🏋':'barbell','👟':'shoe','🚶':'walk','⚖':'scale','🧪':'flask','🖥':'device-desktop','💻':'device-laptop','📺':'device-tv','📣':'speakerphone','📢':'speakerphone','🧹':'eraser','🧩':'puzzle','🎨':'palette','🔀':'arrows-shuffle','📎':'paperclip','🗒':'notes','📃':'file-text','🎁':'gift','🏆':'trophy','🥇':'medal','⏩':'player-track-next','⏪':'player-track-prev'};
  var RE = /(\p{Extended_Pictographic}|[★☆✎↩↻⬆⬇➡⬅✔])\uFE0F?(?:\u200D\p{Extended_Pictographic}\uFE0F?)*[ \u00A0]?/gu;
  window.EMOJI_TI = function (e) { return M[String(e).replace(/\uFE0F/g, '').trim()]; };
  var SEL = 'button,.btn,a.btn,label.btn,[role=tab],summary,.chip,.pill,.seg>*,.b1,.b2,.b3,.lk';
  function css() {
    if (!document.querySelector('link[href*="tabler-icons"]')) { var l = document.createElement('link'); l.rel = 'stylesheet'; l.href = 'https://cdn.jsdelivr.net/npm/@tabler/icons-webfont@3.19.0/dist/tabler-icons.min.css'; document.head.appendChild(l); }
    var s = document.createElement('style'); s.textContent = 'i.ti.ej{display:inline-block!important;position:static!important;width:auto!important;height:auto!important;min-width:0!important;background:none!important;border:0!important;box-shadow:none!important;padding:0!important;border-radius:0!important;font-size:1.15em!important;line-height:1!important;vertical-align:-.14em;margin:0 .35em 0 0!important;font-style:normal;transform:none!important;flex:none}i.ti.ej:last-child{margin-right:0!important}'; document.head.appendChild(s);
  }
  function fix(root) {
    var els = root.matches && root.matches(SEL) ? [root] : [];
    els = els.concat([].slice.call((root.querySelectorAll ? root.querySelectorAll(SEL) : [])));
    els.forEach(function (el) {
      if (el.closest('textarea,[contenteditable="true"],.ej-off')) return;
      var w = document.createTreeWalker(el, NodeFilter.SHOW_TEXT), n, L = [];
      while ((n = w.nextNode())) { RE.lastIndex = 0; if (RE.test(n.nodeValue)) L.push(n); }
      L.forEach(function (t) {
        var v = t.nodeValue, f = document.createDocumentFragment(), last = 0, m, hit = 0; RE.lastIndex = 0;
        while ((m = RE.exec(v))) { var nm = M[m[1]]; if (!nm) continue; hit = 1; if (m.index > last) f.appendChild(document.createTextNode(v.slice(last, m.index))); var i = document.createElement('i'); i.className = 'ti ti-' + nm + ' ej'; i.setAttribute('aria-hidden', 'true'); f.appendChild(i); last = m.index + m[0].length; }
        if (!hit) return; if (last < v.length) f.appendChild(document.createTextNode(v.slice(last))); t.parentNode.replaceChild(f, t);
      });
    });
  }
  var q = null, todo = [];
  function run() { q = null; var t = todo; todo = []; t.forEach(function (r) { if (r.isConnected) fix(r); }); }
  function start() {
    css(); fix(document.body);
    new MutationObserver(function (ms) { ms.forEach(function (m) { var r = m.type === 'characterData' ? m.target.parentElement : m.target; if (r && r.nodeType === 1) todo.push(r.closest(SEL) || r); }); if (!q) q = requestAnimationFrame(run); }).observe(document.body, { childList: true, subtree: true, characterData: true });
  }
  if (document.body) start(); else addEventListener('DOMContentLoaded', start);
})();
