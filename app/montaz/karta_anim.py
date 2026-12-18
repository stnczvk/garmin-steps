"""Animowane wejście karty posiłku z Zjadai: karta rozwija się z góry, linie wjeżdżają po kolei, liczby (kcal, makro) rosną od zera."""
import subprocess
from pathlib import Path
import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

HERE = Path(__file__).resolve().parent
FONT = HERE / "fonts" / "Poppins-Medium.ttf"
FPS = 30


def _ease(t): t = max(0.0, min(1.0, t)); return 1 - (1 - t) ** 3


def _rows(card):
    a = np.asarray(card.convert("L")).astype(int)
    ink = (np.abs(a - np.median(a, axis=1, keepdims=True)) > 40).mean(axis=1) > 0.004
    out, y, h = [], 0, len(ink)
    while y < h:
        if ink[y]:
            y1 = y
            while y1 < h and ink[y1]:
                y1 += 1
            if y1 - y > 3:
                out.append((y, y1))
            y = y1
        y += 1
    return out


def _clusters(card, r0, r1, gap, jasna=True):
    """Grupy znaków tekstu (szare/czarne na jasnej karcie, białe na ciemnej; bez kolorowych ikon) w wierszu → [(x0, x1, y0, y1)]."""
    a = np.asarray(card.convert("RGB"))[r0:r1].astype(int)
    dark = ((a.max(axis=2) < 110) if jasna else (a.min(axis=2) > 170)) & (a.max(axis=2) - a.min(axis=2) < 40)
    cols = dark.any(axis=0)
    out, x, w = [], 0, len(cols)
    while x < w:
        if cols[x]:
            x1, last = x, x
            while x1 < w and (x1 - last) <= gap:
                if cols[x1]:
                    last = x1
                x1 += 1
            ys = np.where(dark[:, x:last + 1].any(axis=1))[0]
            out.append((x, last + 1, r0 + int(ys.min()), r0 + int(ys.max()) + 1))
            x = last + 1
        x += 1
    return out


def _font_h(txt, h):
    lo, hi = 8, 300
    while lo < hi:
        m = (lo + hi + 1) // 2
        bb = ImageFont.truetype(str(FONT), m).getbbox(txt)
        if bb[3] - bb[1] <= h:
            lo = m
        else:
            hi = m - 1
    return ImageFont.truetype(str(FONT), lo)


def _fmt(v, dec):
    return f"{v:.1f}".replace(".", ",") if dec else str(int(round(v)))


def render(src, out, seconds, width, corner=30, pad=40, info=None):
    """src = wycięta karta (.zj_…png), out = .mov z przezroczystością o rozmiarze jak PNG z prepare_screenshot."""
    info = info or {}
    im = Image.open(src).convert("RGB")
    sc = width / im.width
    card = im.resize((width, int(im.height * sc)), Image.LANCZOS)
    cw, ch = card.size
    bgc = tuple(int(v) for v in np.median(np.asarray(card)[2:12, 10:cw - 10].reshape(-1, 3), axis=0))
    rows = _rows(card)
    jasna = sum(bgc) / 3 > 128            # jasny czy ciemny motyw Zjadai
    tekst = (25, 25, 25) if jasna else (240, 240, 240)
    # liczby do odliczania: 2. wiersz = kcal, 3. wiersz = makro (białko, węgle, tłuszcze)
    nums = []
    try:
        if len(rows) >= 2 and info.get("kcal"):
            cl = _clusters(card, *rows[1], gap=int(cw * 0.012), jasna=jasna)
            if cl:   # liczba może się rozpaść na kilka grup („2” „11”) → sklejamy do szerokości całej liczby (inaczej zostaje „2112”)
                x0, x1, y0, y1 = cl[0]
                wexp = _font_h(_fmt(float(info["kcal"]), False), y1 - y0).getlength(_fmt(float(info["kcal"]), False))
                for c2 in cl[1:]:
                    if x1 - x0 >= wexp * 0.85 or c2[0] - x1 > wexp * 0.6:
                        break
                    x1, y0, y1 = c2[1], min(y0, c2[2]), max(y1, c2[3])
                nums.append(((x0, x1, y0, y1), float(info["kcal"]), False))
        mk = [info.get(k) for k in ("p", "c", "f")]
        if len(rows) >= 3 and all(isinstance(v, (int, float)) for v in mk):
            cl = _clusters(card, *rows[2], gap=int(cw * 0.012), jasna=jasna)
            if len(cl) == 3:
                nums += [(c, float(v), True) for c, v in zip(cl, mk)]
    except Exception:
        nums = []
    fonts = [_font_h(_fmt(v, d), b[3] - b[2]) for b, v, d in nums]
    W_, H_ = cw + 2 * pad, ch + 2 * pad
    mask = Image.new("L", (cw, ch), 0); ImageDraw.Draw(mask).rounded_rectangle([0, 0, cw - 1, ch - 1], corner, fill=255)
    shadow_full = Image.new("L", (W_, H_), 0)

    # tło karty bez tekstu (każdy wiersz zastąpiony pustą linią spod spodu) – linie wjeżdżają na stałe tło, bez szwów
    base = card.copy()
    for r0, r1 in rows:
        a0, a1 = max(0, r0 - 6), min(ch, r1 + 6)
        src_y = a0 - 2 if a0 >= 2 else min(ch - 1, a1 + 2)
        base.paste(card.crop((0, src_y, cw, src_y + 1)).resize((cw, a1 - a0)), (0, a0))
    def ink_alpha(img, bg):
        dif = np.abs(np.asarray(img).astype(int) - np.asarray(bg).astype(int)).max(axis=2) > 10
        return Image.fromarray((dif * 255).astype("uint8")).filter(ImageFilter.MaxFilter(3)).filter(ImageFilter.GaussianBlur(0.6))

    def frame(t):
        c = card.copy(); d = ImageDraw.Draw(c)
        k = _ease((t - 0.45) / 1.0)
        for (b, v, dec), f in zip(nums, fonts):
            x0, x1, y0, y1 = b
            d.rectangle([x0 - 3, y0 - 4, x1 + 3, y1 + 4], fill=bgc)
            txt = _fmt(v * k, dec); bb = f.getbbox(txt)
            d.text((x1 - bb[2], y1 - bb[3]), txt, font=f, fill=tekst)
        lay = base.convert("RGBA")
        for i, (r0, r1) in enumerate(rows):
            q = _ease((t - 0.22 - 0.06 * i) / 0.3)
            if q <= 0:
                continue
            a0, a1 = max(0, r0 - 6), min(ch, r1 + 6)
            strip = c.crop((0, a0, cw, a1)).convert("RGBA")
            al = ink_alpha(strip.convert("RGB"), base.crop((0, a0, cw, a1)))
            strip.putalpha(al.point(lambda v: int(v * q)))
            lay.alpha_composite(strip, (int((1 - q) * 50), a0))
        hh = int(ch * (0.25 + 0.75 * _ease(t / 0.35)))
        m = Image.new("L", (cw, ch), 0); ImageDraw.Draw(m).rounded_rectangle([0, 0, cw - 1, hh], corner, fill=255)
        m = Image.composite(mask, m, m.point(lambda v: 0 if v else 255)) if False else Image.fromarray(np.minimum(np.asarray(mask), np.asarray(m)))
        fade = min(1.0, t / 0.15) * (1.0 if t < seconds - 0.25 else max(0.0, (seconds - t) / 0.25))
        fr = Image.new("RGBA", (W_, H_), (0, 0, 0, 0))
        sh = Image.new("L", (W_, H_), 0); ImageDraw.Draw(sh).rounded_rectangle([pad, pad + 10, pad + cw, pad + hh + 10], corner, fill=int(140 * fade))
        fr.paste((0, 0, 0, 255), (0, 0), sh.filter(ImageFilter.GaussianBlur(18)))
        fr.putalpha(sh.filter(ImageFilter.GaussianBlur(18)))
        lay.putalpha(m.point(lambda v: int(v * fade)))
        fr.alpha_composite(lay, (pad, pad))
        return fr

    p = subprocess.Popen(["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgba", "-s", f"{W_}x{H_}", "-r", str(FPS), "-i", "-",
                          "-c:v", "prores_ks", "-profile:v", "4", "-pix_fmt", "yuva444p10le", "-alpha_bits", "8", str(out)], stdin=subprocess.PIPE)
    for i in range(int(seconds * FPS)):
        p.stdin.write(frame(i / FPS).tobytes())
    p.stdin.close(); p.wait()
    return str(out) if p.returncode == 0 and Path(out).exists() else None
