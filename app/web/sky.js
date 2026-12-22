// Motyw „Niebo”: tło jak niebo nad Lublinem – zmienia się z porą dnia (wschód i zachód liczone na dany dzień).
// Włączony, gdy motyw = "sky" (domyślnie). Na stronie głównej centrum rysuje chmury; zakładki w ramkach są przezroczyste.
(function () {
  var d = document.documentElement, top = window.top === window, M;
  try { if (!localStorage.getItem('niebo-v1')) { localStorage.setItem('niebo-v1', '1'); localStorage.setItem('motyw', 'sky'); } M = localStorage.getItem('motyw') || 'sky'; } catch (e) { M = 'sky'; }
  try { if (!top && parent.document.documentElement.dataset.theme) M = parent.document.documentElement.dataset.theme; } catch (e) {}
  if (M === 'sky') d.dataset.theme = 'sky';
  var css = document.createElement('link'); css.rel = 'stylesheet'; css.href = '/sky.css?v=3';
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
      l.innerHTML = '<svg width="0" height="0" style="position:absolute"><defs>' +
        '<filter id="sk-chmura" x="-30%" y="-60%" width="160%" height="220%"><feTurbulence type="fractalNoise" baseFrequency=".012" numOctaves="4" seed="7"/><feDisplacementMap in="SourceGraphic" scale="90"/><feGaussianBlur stdDeviation="10"/></filter>' +
        '<filter id="sk-smuga" x="-20%" y="-200%" width="140%" height="500%"><feTurbulence type="fractalNoise" baseFrequency=".006 .04" numOctaves="3" seed="3"/><feDisplacementMap in="SourceGraphic" scale="60"/><feGaussianBlur stdDeviation="8"/></filter>' +
        '<filter id="sk-zorza" x="-20%" y="-80%" width="140%" height="260%"><feTurbulence type="fractalNoise" baseFrequency=".004 .03" numOctaves="2" seed="11"/><feDisplacementMap in="SourceGraphic" scale="120"/><feGaussianBlur stdDeviation="22"/></filter></defs></svg>' +
        '<i class="sc sC"><b class="gw"></b><b class="zz z1"></b><b class="zz z2"></b><b class="ks"></b></i>' +
        '<i class="sc sD"><b class="po"></b><b class="cl d4"></b><b class="cl d1"></b><b class="cl d2"></b><b class="cl d3"></b></i>' +
        '<i class="sc sA"><b class="cl a4"></b><b class="cl a3"></b><b class="cl a2"></b><b class="cl a1"></b><b class="cl a5"></b></i>' +
        '<i class="sc sB"><b class="sl"></b><b class="cl b3"></b><b class="cl b1"></b><b class="cl b2"></b><b class="cl b4"></b></i>';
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
