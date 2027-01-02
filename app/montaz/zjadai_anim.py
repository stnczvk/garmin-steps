"""Podsumowanie dnia z zrzutu głównego ekranu Zjadai: karty wyskakują ze zrzutu, liczby odliczają, koła się wypełniają."""
import base64, io, json, os, re, subprocess, urllib.request
from pathlib import Path
from PIL import Image, ImageDraw, ImageFilter, ImageFont
import numpy as np
try:
    import ai_fix  # noqa: F401  (Claude: ponów bez wyłączenia myślenia, gdy model go nie przyjmie)
except Exception:
    pass

HERE = Path(__file__).resolve().parent
FONT = HERE / "fonts" / "Poppins-Bold.ttf"
W, H, FPS = 1080, 1920, 30


def _odcinki(v, min_len):
    out, a = [], None
    for i, x in enumerate(list(v) + [False]):
        if x and a is None:
            a = i
        elif not x and a is not None:
            if i - a >= min_len:
                out.append((a, i))
            a = None
    return out


def uklad(im):
    """Ramki kart: (kcal, [białko, węgle, tłuszcze]) albo None, gdy to nie główny ekran Zjadai (jasny motyw)."""
    a = np.asarray(im.convert("RGB")).astype(int)
    h, w, _ = a.shape
    tlo = np.median(a[int(h * .3):int(h * .9), int(w * .01):int(w * .03)].reshape(-1, 3), axis=0)
    pas = a[int(h * .2):int(h * .95), int(w * .06):int(w * .07)].reshape(-1, 3)
    inne = pas[np.abs(pas - tlo).max(axis=1) > 6]
    if len(inne) < h * .05:
        return None
    kk = np.median(inne, axis=0)
    karta = np.abs(a - kk).max(axis=2) < 10
    pasy = _odcinki(karta[:, int(w * 0.07):int(w * 0.085)].mean(axis=1) > 0.9, int(w * 0.22))
    for i, (y0, y1) in enumerate(pasy[:-1]):
        kol = _odcinki(karta[y0:y1].mean(axis=0) > 0.55, int(w * 0.15))
        if len(kol) != 1 or kol[0][1] - kol[0][0] < w * 0.8:
            continue
        z0, z1 = pasy[i + 1]
        kol2 = _odcinki(karta[z0:z1].mean(axis=0) > 0.55, int(w * 0.15))
        if len(kol2) != 3:
            continue
        def pion(x0, x1, ya, yb):   # dokładna wysokość karty: pasek przy lewej krawędzi, bez tekstu
            cw = x1 - x0
            v = karta[:, x0 + int(cw * .025):x0 + int(cw * .05) + 1].mean(axis=1) > 0.9
            while ya > 0 and v[ya - 1]: ya -= 1
            while yb < h and v[yb]: yb += 1
            return ya, yb
        k = (kol[0][0], *pion(kol[0][0], kol[0][1], y0, y1))
        m = []
        for x0, x1 in kol2:
            ya, yb = pion(x0, x1, z0, z1)
            m.append((x0, ya, x1, yb))
        return (k[0], k[1], kol[0][1], k[2]), m
    return None


def czytaj(path):
    """Claude odczytuje liczby z głównego ekranu."""
    key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if not key:
        return None
    b = io.BytesIO(); im = Image.open(path).convert("RGB"); im.resize((700, int(700 * im.height / im.width))).save(b, "JPEG", quality=88)
    content = [{"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": base64.b64encode(b.getvalue()).decode()}},
               {"type": "text", "text": 'Zrzut z aplikacji do liczenia kalorii. Podaj zjedzone i docelowe wartości. Odpowiedz tylko JSON: '
                '{"kcal": 2399, "cel": 2838, "p": 140, "gp": 110, "c": 296, "gc": 402, "f": 75, "gf": 79} (p=białko, c=węgle, f=tłuszcze, g*=cel).'}]
    req = urllib.request.Request("https://api.anthropic.com/v1/messages", data=json.dumps(
        {"model": os.environ.get("MODEL_DEFAULT", "claude-sonnet-5"), "max_tokens": 3000, "thinking": {"type": "disabled"},
         "messages": [{"role": "user", "content": content}]}).encode(),
        headers={"x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"})
    with urllib.request.urlopen(req, timeout=90) as r:
        t = "".join(x.get("text", "") for x in json.loads(r.read().decode()).get("content", []))
    m = re.search(r"\{.*\}", t, re.S)
    d = json.loads(m.group(0)) if m else {}
    return {k: int(d[k]) for k in ("kcal", "cel", "p", "gp", "c", "gc", "f", "gf") if str(d.get(k, "")).isdigit()} or None


def wykryj(day, rep):
    """Szuka w folderze dnia zrzutu głównego ekranu; chowa go (kropka) i zapisuje zjadai_podsumowanie.json."""
    out = day / "zjadai_podsumowanie.json"
    ext = {".png", ".jpg", ".jpeg", ".webp", ".heic"}
    for p in sorted(day.iterdir()):
        if p.suffix.lower() not in ext or p.name.startswith("."):
            continue
        try:
            u = uklad(Image.open(p))
        except Exception:
            u = None
        if not u:
            continue
        ukryty = day / (".zjpod_" + p.name)
        p.rename(ukryty)
        try:
            d = czytaj(ukryty)
        except Exception as e:
            d = None; rep.append(f"Zjadai: podsumowanie – nie udało się odczytać liczb ({e.__class__.__name__})")
        if d and all(k in d for k in ("kcal", "cel", "p", "gp", "c", "gc", "f", "gf")):
            out.write_text(json.dumps(dict(d, plik=ukryty.name, kcal_box=u[0], mak_box=u[1]), ensure_ascii=False), encoding="utf-8")
            rep.append(f"Zjadai: podsumowanie dnia ze zrzutu {p.name} ({d['kcal']}/{d['cel']} kcal)")
        else:
            rep.append(f"Zjadai: {p.name} to główny ekran, ale bez odczytanych liczb – zwykłe podsumowanie")


# ---------- zrzut z aplikacji wagi (tygodniowy wykres) ----------
def waga_wykryj(day, rep):
    """Zrzut wykresu z aplikacji wagi → .wg_<nazwa> + wycinek z wykresem (waga_zrzut.json). Claude rozpoznaje, sygnatury w cache."""
    key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if not key:
        return
    cf = day / "waga_cache.json"
    try:
        cache = json.loads(cf.read_text(encoding="utf-8"))
    except Exception:
        cache = {}
    for p in sorted(day.iterdir()):
        if p.suffix.lower() not in (".png", ".jpg", ".jpeg", ".webp", ".heic") or p.name.startswith("."):
            continue
        sig = f"{p.name}:{p.stat().st_size}"
        if sig not in cache:
            try:
                b = io.BytesIO(); im = Image.open(p).convert("RGB"); im.thumbnail((420, 900)); im.save(b, "JPEG", quality=80)
                content = [{"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": base64.b64encode(b.getvalue()).decode()}},
                           {"type": "text", "text": 'Czy to zrzut z aplikacji do ważenia (waga ciała, wykres wagi z kilku dni, np. Xiaomi/Zepp/Zdrowie)? '
                            'Jeśli tak, podaj pionowy wycinek z samym wykresem i najważniejszymi liczbami (gora, dol jako ułamki 0–1). '
                            'Odpowiedz tylko JSON: {"waga": true, "gora": 0.2, "dol": 0.65} albo {"waga": false}'}]
                req = urllib.request.Request("https://api.anthropic.com/v1/messages", data=json.dumps(
                    {"model": os.environ.get("MODEL_DEFAULT", "claude-sonnet-5"), "max_tokens": 3000, "thinking": {"type": "disabled"},
                     "messages": [{"role": "user", "content": content}]}).encode(),
                    headers={"x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"})
                with urllib.request.urlopen(req, timeout=90) as r:
                    t = "".join(x.get("text", "") for x in json.loads(r.read().decode()).get("content", []))
                m = re.search(r"\{.*\}", t, re.S)
                cache[sig] = json.loads(m.group(0)) if m else {"waga": False}
            except Exception:
                continue
            cf.write_text(json.dumps(cache), encoding="utf-8")
        w = cache.get(sig) or {}
        if not w.get("waga"):
            continue
        im = Image.open(p).convert("RGB")
        g, d_ = float(w.get("gora") or 0), float(w.get("dol") or 1)
        if 0.05 < d_ - g < 0.98:
            im = im.crop((0, int(g * im.height), im.width, int(d_ * im.height)))
        im.save(day / ".wg_wykres.png")
        p.rename(day / (".wg_" + p.name))
        (day / "waga_zrzut.json").write_text(json.dumps({"plik": ".wg_wykres.png"}), encoding="utf-8")
        rep.append(f"Waga: wykres ze zrzutu {p.name} – na końcu filmu, przed podsumowaniem")
        break


# ---------- animacja ----------
def _ease(t): t = max(0, min(1, t)); return 1 - (1 - t) ** 3
def _back(t): t = max(0, min(1, t)); c = 1.7; return 1 + (c + 1) * (t - 1) ** 3 + c * (t - 1) ** 2


def _ink(a, box, jasny=True):
    x0, y0, x1, y1 = box
    r = a[y0:y1, x0:x1]
    m = (r.max(axis=2) < 70) if jasny else (r.min(axis=2) > 205)
    ys, xs = np.where(m)
    if not len(xs):
        return None
    return (x0 + xs.min(), y0 + ys.min(), x0 + xs.max() + 1, y0 + ys.max() + 1)


def _ring(a, box, bg):
    x0, y0, x1, y1 = box
    roznica = np.abs(a[y0:y1, x0:x1] - np.array(bg)).max(axis=2)
    for prog in (10, 25):   # niski próg łapie też ciemny tor koła, nie tylko wypełnioną część
        ys, xs = np.where(roznica > prog)
        if not len(xs):
            return None
        bx0, by0, bx1, by1 = x0 + xs.min(), y0 + ys.min(), x0 + xs.max() + 1, y0 + ys.max() + 1
        if (bx1 - bx0) < (x1 - x0) * .97 and (by1 - by0) < (y1 - y0) * .97:   # nie cały wycinek (szum) → ok
            break
    w, h = bx1 - bx0, by1 - by0
    d = max(w, h)
    if w < d * .92:    # koło wypełnione mniej niż w połowie: łuk idzie od góry w prawo → brakuje lewej części
        bx0 = bx1 - d
    if h < d * .92:
        by1 = by0 + d
    return (bx0, by0, bx1, by1)


def _kolor(a, box):
    x0, y0, x1, y1 = box
    px = a[y0:y1, x0:x1].reshape(-1, 3)
    s = px.max(axis=1) - px.min(axis=1)
    sel = px[s > 60]
    return tuple(int(v) for v in np.median(sel, axis=0)) if len(sel) > 50 else None


def _font_na_wys(txt, h):
    lo, hi = 10, 400
    while lo < hi:
        m = (lo + hi + 1) // 2
        bb = ImageFont.truetype(str(FONT), m).getbbox(txt)
        if bb[3] - bb[1] <= h:
            lo = m
        else:
            hi = m - 1
    return ImageFont.truetype(str(FONT), lo)


def przygotuj(src, info):
    a = np.asarray(src).astype(int)
    cb = tuple(int(v) for v in np.median(a[info["kcal_box"][1] + 8, info["kcal_box"][0] + 40:info["kcal_box"][2] - 40], axis=0))
    jasny = sum(cb) / 3 > 128
    tekst = (15, 15, 15) if jasny else (245, 245, 245)
    tor = tuple(int(c + (t - c) * .12) for c, t in zip(cb, tekst))
    pola = []
    K = info["kcal_box"]; kw, kh = K[2] - K[0], K[3] - K[1]
    nb = _ink(a, (K[0] + int(kw * .03), K[1] + int(kh * .12), K[0] + int(kw * .45), K[1] + int(kh * .6)), jasny)
    rb = _ring(a, (K[0] + int(kw * .6), K[1] + int(kh * .05), K[2] - int(kw * .02), K[3] - int(kh * .05)), cb)
    pola.append(dict(num=nb, ring=rb, val=info["kcal"], cel=info["cel"], kol=tekst, sz=rb and (rb[2] - rb[0]) * 30 / 296))
    for box, v, g in zip(info["mak_box"], ("p", "c", "f"), ("gp", "gc", "gf")):
        bw, bh = box[2] - box[0], box[3] - box[1]
        nb = _ink(a, (box[0] + int(bw * .05), box[1] + int(bh * .04), box[0] + int(bw * .62), box[1] + int(bh * .3)), jasny)
        rr = (box[0] + int(bw * .08), box[1] + int(bh * .38), box[2] - int(bw * .08), box[3] - int(bh * .04))
        rb = _ring(a, rr, cb)
        pola.append(dict(num=nb, ring=rb, val=info[v], cel=info[g], kol=_kolor(a, rr) or tekst, sz=rb and (rb[2] - rb[0]) * 16 / 206))
    for p in pola:
        if p["num"]:
            p["font"] = _font_na_wys(str(p["val"]), p["num"][3] - p["num"][1])
    for p in pola:
        p["tor"], p["tekst"] = tor, tekst
    return cb, pola


def ozyw(src, cb, pola, ks):
    s = src.copy(); d = ImageDraw.Draw(s)
    for p, k in zip(pola, ks):
        if p["num"]:
            x0, y0, x1, y1 = p["num"]
            d.rectangle([x0 - 4, y0 - 6, x1 + 4, y1 + 6], fill=cb)
            t = str(int(p["val"] * k)); f = p["font"]
            bb = f.getbbox(t)
            d.text((x0 - bb[0], y1 - bb[3]), t, font=f, fill=p["tekst"])
        if p["ring"]:
            r = p["ring"]; w = max(4, int(round(p["sz"])))
            inner = [r[0] + w // 2, r[1] + w // 2, r[2] - w // 2, r[3] - w // 2]
            d.arc([r[0] - 3, r[1] - 3, r[2] + 3, r[3] + 3], 0, 360, fill=cb, width=w + 8)
            d.arc([r[0], r[1], r[2], r[3]], 0, 360, fill=p["tor"], width=w)
            fr = min(1.0, p["val"] / max(1, p["cel"])) * k
            if fr > 0.005:
                d.arc([r[0], r[1], r[2], r[3]], -90, -90 + 360 * fr, fill=p["kol"], width=w)
    return s


def render(day, out, seconds, jutro=None):
    """Gotowy klip (mp4, pełny ekran) albo None."""
    try:
        info = json.loads((day / "zjadai_podsumowanie.json").read_text(encoding="utf-8"))
        src = Image.open(day / info["plik"]).convert("RGB")
    except Exception:
        return None
    dol = max(b[3] for b in info["mak_box"]) + int(src.width * .05)   # cały zrzut ekranu -> do kart makro (bez reszty strony i menu)
    if dol < src.height:
        src = src.crop((0, 0, src.width, dol))
    sw, sh = src.size
    cb, pola = przygotuj(src, info)
    sc0 = min(960 / sw, (1250 if jutro else 1500) / sh)
    up = 150 if jutro else 0   # miejsce na „jutro dzień N” pod zrzutem
    tlo = Image.new("RGB", (W, H), (11, 11, 11))   # koniec na czarnym: Zjadai u góry, „Dzień N ✓ / Jutro dzień N+1” pod spodem
    boxes = [info["kcal_box"]] + info["mak_box"]
    def maska(size, r):
        m = Image.new("L", size, 0); ImageDraw.Draw(m).rounded_rectangle([0, 0, size[0] - 1, size[1] - 1], r, fill=255); return m
    def cien(base, box, r):
        m = Image.new("L", (W // 4, H // 4), 0); ImageDraw.Draw(m).rounded_rectangle([v // 4 for v in box], max(1, r // 4), fill=120)
        base.paste((0, 0, 0), (0, 14), m.filter(ImageFilter.GaussianBlur(6)).resize((W, H), Image.BILINEAR))
    p = subprocess.Popen(["ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-",
                          "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p", str(out)], stdin=subprocess.PIPE)
    for fr in range(int(seconds * FPS)):
        t = fr / FPS
        im = tlo.copy(); a = _ease(t / 0.45)
        ks = [_ease((t - 0.8) / 1.3)] + [_ease((t - 1.15 - 0.35 * i) / 1.0) for i in range(3)]
        s2 = ozyw(src, cb, pola, ks)
        sc = sc0 * (0.9 + 0.1 * a)
        full = s2.resize((int(sw * sc), int(sh * sc)), Image.BILINEAR)
        full = Image.blend(full, Image.new("RGB", full.size, (0, 0, 0)), _ease((t - 0.6) / 0.4) * 0.55)
        x = int(W / 2 - full.size[0] / 2); y = int(H / 2 - full.size[1] / 2 - up + (1 - a) * 300)
        cien(im, [x, y, x + full.size[0], y + full.size[1]], int(60 * sc))
        im.paste(full, (x, y), maska(full.size, int(60 * sc)).point(lambda v: int(v * a)))
        for i, b in enumerate(boxes):
            pp = _back((t - 0.7 - 0.35 * i) / 0.45)
            if pp <= 0:
                continue
            crop = s2.crop(tuple(b))
            s_ = sc * (1 + 0.12 * pp)
            cw, ch = int(crop.width * s_), int(crop.height * s_)
            cx = x + (b[0] + b[2]) / 2 * sc; cy = y + (b[1] + b[3]) / 2 * sc + (-90 if i == 0 else 60) * min(pp, 1)
            bx, by = int(cx - cw / 2), int(cy - ch / 2)
            cien(im, [bx, by, bx + cw, by + ch], int(55 * s_))
            im.paste(crop.resize((cw, ch), Image.BILINEAR), (bx, by), maska((cw, ch), int(55 * s_)).point(lambda v: int(v * min(1, pp * 2))))
        if jutro:
            q = _ease((t - 1.7) / 0.5)
            if q > 0:
                ov = Image.new("RGBA", (W, H), (0, 0, 0, 0))
                yb = int(H / 2 - sh * sc0 / 2 - up + sh * sc0) + 150 + int((1 - q) * 30)
                _koniec(ov, W // 2, yb, jutro)
                ov.putalpha(ov.getchannel("A").point(lambda v: int(v * q)))
                im = im.convert("RGBA"); im.alpha_composite(ov); im = im.convert("RGB")
        p.stdin.write(im.tobytes())
    p.stdin.close(); p.wait()
    return out if p.returncode == 0 and Path(out).exists() else None


def _koniec(img, cx, cy, jutro):
    """„DZIEŃ N ✓” (znaczek w kolorze marki) i fioletowa belka „JUTRO DZIEŃ N+1” – czcionka jak w napisach."""
    fp = HERE / "fonts" / "BarlowCondensed-ExtraBold.ttf"
    f1 = ImageFont.truetype(str(fp), 118); f2 = ImageFont.truetype(str(fp), 56)
    d = ImageDraw.Draw(img)
    t1, t2 = f"DZIEŃ {jutro - 1} ", "✓"
    try:
        fcheck = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 100)
    except Exception:
        fcheck = f1
    w1, w2 = d.textlength(t1, font=f1), d.textlength(t2, font=fcheck)
    x = cx - (w1 + w2) / 2
    d.text((x, cy), t1, font=f1, fill=(255, 255, 255), anchor="lm")
    d.text((x + w1, cy + 4), t2, font=fcheck, fill=(143, 120, 255), anchor="lm")
    t3 = f"JUTRO DZIEŃ {jutro}"
    w3 = d.textlength(t3, font=f2)
    y3 = cy + 120
    d.rectangle([cx - w3 / 2 - 24, y3 - 40, cx + w3 / 2 + 24, y3 + 38], fill=(143, 120, 255))
    d.text((cx, y3), t3, font=f2, fill=(255, 255, 255), anchor="mm")


def _pill(img, cx, cy, txt, size, fg, bg, medium=False):
    """Napis w „pudełku” jak natywny tekst TikToka."""
    f = ImageFont.truetype(str(HERE / "fonts" / ("Poppins-Medium.ttf" if medium else "Poppins-Bold.ttf")), size)
    d = ImageDraw.Draw(img); bb = d.textbbox((0, 0), txt, font=f, anchor="lt")
    w, h = bb[2] - bb[0], bb[3] - bb[1]; px, py = int(size * .5), int(size * .28)
    d.rounded_rectangle([cx - w / 2 - px, cy - h / 2 - py, cx + w / 2 + px, cy + h / 2 + py], int(size * .33), fill=bg)
    d.text((cx, cy), txt, font=f, fill=fg, anchor="mm")
