// Motyw „Niebo”: tło jak niebo nad Lublinem – zmienia się z porą dnia (wschód i zachód liczone na dany dzień).
// Włączony, gdy motyw = "sky" (domyślnie). Na stronie głównej centrum rysuje chmury; zakładki w ramkach są przezroczyste.
(function () {
  var d = document.documentElement, top = window.top === window, M;
  try { if (!localStorage.getItem('niebo-v1')) { localStorage.setItem('niebo-v1', '1'); localStorage.setItem('motyw', 'sky'); } M = localStorage.getItem('motyw') || 'sky'; } catch (e) { M = 'sky'; }
  try { if (!top && parent.document.documentElement.dataset.theme) M = parent.document.documentElement.dataset.theme; } catch (e) {}
  if (M === 'sky') d.dataset.theme = 'sky';
  var css = document.createElement('link'); css.rel = 'stylesheet'; css.href = '/sky.css?v=1';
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
    if (!document.getElementById('skyl') && document.body) {
      var l = document.createElement('div'); l.id = 'skyl'; l.setAttribute('aria-hidden', 'true');
      l.innerHTML = '<i class="st"></i><i class="cl c"></i><i class="cl d"></i><i class="cl b"></i><i class="cl a"></i>';
      document.body.prepend(l);
    }
  }
  sync();
  if (top) { addEventListener('DOMContentLoaded', paint); setInterval(paint, 60000); }
})();
