#!/usr/bin/env python3
"""
MONTUJ DZIEŃ - automatyczny montaż daily filmu jedzeniowego (styl "Redukcja dzień X").

Co robi:
  1. Bierze wszystkie klipy i zrzuty ekranu (Fitatu) z folderu dnia
  2. Układa je po nazwie pliku (IMG_1234, IMG_1235... = kolejność nagrywania z iPhone'a)
  3. Każdy zrzut ekranu "przykleja" do klipu nagranego tuż przed nim i pokazuje go
     na środku ekranu pod koniec tego klipu
  4. Na pierwszym klipie wstawia tytuł na górze (z pliku opis.txt)
  5. Na końcu dokłada naklejki FOLLOW i LIKE
  6. Podkłada muzykę w tle i zapisuje gotowy film 1080x1920 do folderu "gotowe"

Użycie:
  python3 montuj.py DailyContent/dzien_20

Folder dnia:
  dzien_20/
    IMG_4001.MOV      <- śniadanie (klip)
    IMG_4002.PNG      <- zrzut z Fitatu do śniadania
    IMG_4003.MOV      <- kawa (klip bez zrzutu = zwykły przerywnik)
    IMG_4004.MOV      <- obiad
    IMG_4005.PNG      <- zrzut do obiadu
    opis.txt          <- tytuł, np. 3 linijki:
                           Redukcja dzień 20
                           2100 kcal
                           dzień treningowy
"""

import argparse
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
try:
    import ai_fix  # noqa: F401  (Claude: ponów bez wyłączenia myślenia, gdy model go nie przyjmie)
except Exception:
    pass

from PIL import ImageChops, Image, ImageDraw, ImageFilter, ImageFont

# ---------------------------------------------------------------------------
# USTAWIENIA STYLU - tu możesz śmiało zmieniać wartości
# ---------------------------------------------------------------------------
W, H, FPS = 1080, 1920, 30

TITLE_SECONDS = 3.5        # jak długo tytuł jest na ekranie na początku
TITLE_FONT_SIZE = 78
PLAKIETKA = "CHALLENGE 10 000 ZŁ"   # żółta plakietka nad tytułem w serii 100 dni (pusta = wyłączona)
TITLE_TOP = 300            # odległość tytułu od górnej krawędzi (px) – cały tytuł w kadrze 3:4 widocznym na siatce profilu (okładka)
YELLOW = (143, 120, 255)   # akcent marki: fiolet (dawniej żółty/czerwony, nazwa zostaje)

CZYSTY_GLOS = True         # lekkie odszumienie (lodówka, okap), bez dudnienia, delikatna kompresja – głos równy w każdym klipie
GLOS_CZYSTY = "highpass=f=80,afftdn=nf=-28:nr=10:tn=1,acompressor=threshold=-20dB:ratio=2.5:attack=8:release=150:makeup=2,"
GLOS_DOGRANY = "highpass=f=80,acompressor=threshold=-20dB:ratio=2.5:attack=8:release=150:makeup=2,"   # ta sama kompresja co w klipach (równa głośność), bez odszumiania
NAPISY = True              # napisy z mowy (słowo, które właśnie mówisz, świeci na żółto)
NAPISY_Y = 1300            # środek napisów (px od góry)
NAPISY_SIZE = 80
NAPISY_SLOW = 3            # max słów naraz
NAPISY_PRZES = 0.03        # napisy minimalnie po początku słowa (czas słów jest już dopasowany do dźwięku – wyrownaj_czas)

ZOOM_NA_CIECIACH = 1.0     # „punch-in” co drugi fragment po wycięciu (1.0 = wyłączone)

HOOK_Z_DZIENNIKA = True    # wstęp z nagrań pozowania wgranych w Dzienniku (od 18.12 znowu – „spędź dzień” z losowym klipem słabo trzymał widzów)
KARTA_POMIARY_S = 5.0      # ile sekund karta z pomiarami jest na wstępie
DZIEN_SEKUNDY = 5.0        # jak długo licznik dni jest na ekranie (po tytule)
DZIEN_LICZNIK = True       # mały licznik „DZIEŃ N / 100” z kreską postępu w lewym górnym rogu (seria 100 dni na masie)
LICZNIK = True             # licznik zjedzonych kalorii (rośnie przy każdym posiłku, dane z dziennika)
KARTA_Z_BOKU = True        # karta posiłku wjeżdża z prawej z lekkim odbiciem
KARTA_WJAZD = 0.5          # s
LICZNIK_Y = 138           # na wysokości „DZIEŃ N / 100”, po prawej

KARTY_Z_DZIENNIKA = False # karta posiłku rysowana z danych dziennika (zamiast screena)
KOLORY = False             # korekcja kolorów wyłączona (17.12: wyglądało nienaturalnie) – kolory jak z telefonu
EFEKTY_DZWIEKOWE = True    # „pop” przy karcie posiłku + „tik” przy liczeniu kcal, „pyk” przy liczniku
PRZEJSCIA = True           # „drgnięcie” na każdym cięciu między klipami (własny styl, od 01.2027)
KARTA_Z_GORY = True        # karta z Zjadai zjeżdża z góry jak powiadomienie i wyjeżdża do góry
PLUS_KCAL = True           # „+812” nad kartą wlatuje w licznik kcal
LOGO_START = ""            # logo na pierwsze 0,7 s ("" = bez) – wyłączone na życzenie
ZNAK = "@bartuchno · masa 100 dni"   # mały podpis w lewym górnym rogu przez cały film ("" = bez)
DZIEN_NR = None            # numer dnia (ustawiany w main) – pokazywany w liczniku kcal
ZAPETLENIE = 0.5           # s: koniec filmu przenika w pierwszą klatkę (0 = wyłączone)
OKLADKA = True             # gotowe/<film>_okladka.jpg – klatka z tytułem „Dzień N” (okładka na IG)
PASEK_POSTEPU = False      # cienki żółty pasek na górze, rośnie przez cały film
HOOK_NA_START = True       # pod tytułem: dni parzyste pozowanie, nieparzyste najładniejsze danie (wybiera AI), potem dzień po kolei
HOOK_POZA_SECONDS = 3.0    # ile sekund pozowania na starcie
HOOK_JEDZENIE = False      # True = najpierw ładne jedzenie na wstępie; False = zawsze pozowanie/siłownia
HOOK_MAX_POZ = 4           # po tylu pozowaniach z rzędu na starcie wchodzi klip z siłowni
HOOK_SILOWNIA = True       # klipy z siłowni na start, rzadziej niż pozowanie (pozowanie daje więcej wyświetleń)
HOOK_MIN_OCENA = 6         # danie poniżej tej oceny AI (1-10) -> na start siłownia/pozowanie
HOOK_GLOS_DB = -3.0       # głos na wstępie trochę ciszej niż reszta filmu (skompresowany głos brzmi głośniej)
HOOK_TLO_GLOS = 0.25       # dźwięk siłowni pod Twoim głosem (0-1)
KONIEC_SECONDS = 0         # karta końcowa „Jutro dzień N + Obserwuj” (0 = bez)

WYKRES_WAGI = False        # wykres ze zrzutu z apki wagi – wyłączony (na życzenie)
WAGA_SECONDS = 3.5         # wykres ze zrzutu z aplikacji wagi (gdy wgrany) – przed podsumowaniem
PODSUMOWANIE_SECONDS = 4.0 # karta z kaloriami i makro dnia na końcu (z dziennika)

SHOT_SECONDS = 3.0         # jak długo zrzut z Fitatu jest widoczny
SHOT_WIDTH = 720           # szerokość zrzutu na ekranie (px, cały ekran = 1080)
SHOT_CORNER = 30           # zaokrąglenie rogów zrzutu

FOLLOW_SECONDS = 1.8       # naklejka FOLLOW
LIKE_SECONDS = 1.8         # naklejka LIKE (na samym końcu)
NAKLEJKI = False           # naklejki FOLLOW / LIKE na końcu (prosty montaż: wyłączone)

MUSIC_VOLUME = 0.07        # głośność muzyki (0-1) - cicho, żeby był słychać Twój głos
MUSIC_DUCKING = True       # muzyka dodatkowo przycicha, kiedy mówisz
GLOSNOSC_LUFS = -16.0      # wspólna głośność mowy: każdy klip i głos na wstępie wyrównane do tego poziomu
CLIP_SOUND_VOLUME = 1.0    # Twój głos / dźwięk z klipów (1.0 = pełna głośność)

SPEEDUP = 1.2              # przyspieszenie dłuższych klipów
SPEEDUP_ABOVE = 15.0       # ...ale tylko tych dłuższych niż tyle sekund (0 = wszystkie)

SHARPEN = 0.6              # wyostrzenie obrazu (0 = brak, 1 = mocne)
FINAL_CRF = 16             # jakość końcowa (mniej = lepiej i większy plik; 16 = bardzo dobra)

VIDEO_EXT = {".mov", ".mp4", ".m4v"}
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".heic", ".webp"}

HERE = Path(__file__).resolve().parent
# na serwerze: font i muzyka leżą w /root/dziennik/montaz (ścieżki podaje serwer przez zmienne)
FONT_PATH = Path(os.environ.get("MONTAZ_FONT") or HERE / "Montserrat.ttf")
if not FONT_PATH.exists():
    FONT_PATH = HERE / "fonts" / "BarlowCondensed-Bold.ttf"
DEFAULT_MUSIC = Path(os.environ.get("MONTAZ_MUSIC") or HERE / "muzyka_tlo.mp3")


# ---------------------------------------------------------------------------
def run(cmd):
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        print("\nBŁĄD ffmpeg:\n", " ".join(str(c) for c in cmd), "\n", r.stderr[-2500:])
        sys.exit(1)
    return r


def font(size, weight=700):
    f = ImageFont.truetype(str(FONT_PATH), size)
    try:
        f.set_variation_by_axes([weight])
    except Exception:
        pass
    return f


def natural_key(p: Path):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", p.name)]


def probe(path):
    r = run(["ffprobe", "-v", "error", "-show_entries",
             "format=duration:stream=codec_type,color_transfer",
             "-of", "json", str(path)])
    data = json.loads(r.stdout)
    dur = float(data["format"]["duration"])
    streams = data.get("streams", [])
    has_audio = any(s.get("codec_type") == "audio" for s in streams)
    transfer = next((s.get("color_transfer", "") for s in streams
                     if s.get("codec_type") == "video"), "")
    return dur, has_audio, transfer


# ---------------------------------------------------------------------------
# GRAFIKI
# ---------------------------------------------------------------------------
def draw_title_png(lines, out, badge=None):
    """Tytuł na białych/żółtych paskach (wersja bez animacji)."""
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    grad = Image.new("L", (1, 700))
    for yy in range(700):
        grad.putpixel((0, yy), int(128 * (1 - yy / 700)))
    shade = Image.new("RGBA", (W, 700), (0, 0, 0, 255))
    shade.putalpha(grad.resize((W, 700)))
    img.alpha_composite(shade)
    y = TITLE_TOP
    if badge:   # żółta plakietka serii nad tytułem (stawka challenge'u)
        fb = font(int(TITLE_FONT_SIZE * 0.56), 800)
        bb = ImageDraw.Draw(img).textbbox((0, 0), badge, font=fb)
        bw, bh = bb[2] - bb[0] + 48, bb[3] - bb[1] + 26
        bar = Image.new("RGBA", (bw + 80, bh + 80), (0, 0, 0, 0))
        d = ImageDraw.Draw(bar)
        d.rounded_rectangle([40, 40, 40 + bw, 40 + bh], 14, fill=(255, 212, 59))
        d.text((40 + 24 - bb[0], 40 + 13 - bb[1]), badge, font=fb, fill=(17, 17, 17))
        bar = bar.rotate(1.0, resample=Image.BICUBIC, expand=True)
        img.alpha_composite(bar, ((W - bar.width) // 2, y - 40 - bh - 16))
    ai = next((k for k, x in enumerate(lines) if k > 0 and re.search(r"kcal|\d ?cm", x, re.I)), len(lines) - 1 if len(lines) > 1 else -1)
    for i, line in enumerate(lines):
        fs = TITLE_FONT_SIZE if i == 0 else int(TITLE_FONT_SIZE * 0.78)
        f = font(fs, 800)
        bb = ImageDraw.Draw(img).textbbox((0, 0), line, font=f)
        while bb[2] - bb[0] > W - 160 and fs > 36:      # za długa linijka – mniejsza czcionka
            fs -= 3; f = font(fs, 800); bb = ImageDraw.Draw(img).textbbox((0, 0), line, font=f)
        tw, th = bb[2] - bb[0], bb[3] - bb[1]
        px, py = (34, 18) if i == 0 else (28, 14)
        bw, bh = tw + 2 * px, th + 2 * py
        bar = Image.new("RGBA", (bw + 80, bh + 80), (0, 0, 0, 0))
        sh = Image.new("RGBA", bar.size, (0, 0, 0, 0))
        ImageDraw.Draw(sh).rounded_rectangle([40, 52, 40 + bw, 52 + bh], 18, fill=(0, 0, 0, 110))
        bar.alpha_composite(sh.filter(ImageFilter.GaussianBlur(14)))
        d = ImageDraw.Draw(bar)
        d.rounded_rectangle([40, 40, 40 + bw, 40 + bh], 18, fill=YELLOW if i == ai else (255, 255, 255))
        d.text((40 + px - bb[0], 40 + py - bb[1]), line, font=f, fill=(255, 255, 255) if i == ai else (17, 17, 17))
        bar = bar.rotate(-1.2 if i % 2 == 0 else 1.0, resample=Image.BICUBIC, expand=True)
        img.alpha_composite(bar, ((W - bar.width) // 2, y - 40))
        y += bh + 16
    img.save(out)


def wytnij_karte(im):
    """Zrzut listy posiłków (np. Zjadai): wycina najwyższą całą kartę = ostatnio dodany posiłek."""
    import numpy as np
    g = np.asarray(im.convert("L")).astype(int)
    h, w = g.shape
    if h < w * 1.3:
        return im
    pas = np.median(g[:, int(w * 0.06):int(w * 0.09)], axis=1)
    tlo = np.median(g[:, :int(w * 0.03)], axis=1)
    karta = (pas - tlo > 6) & (pas > 15) & (pas < 70)
    bands, y0 = [], None
    for y, k in enumerate(list(karta) + [False]):
        if k and y0 is None:
            y0 = y
        elif not k and y0 is not None:
            if y - y0 > h * 0.08:
                bands.append((y0, y))
            y0 = None
    pelne = [(a, b) for a, b in bands if a > h * 0.02 and b < h * 0.97]
    if not pelne:
        return im
    a, b = pelne[0]
    m = int(w * 0.035)
    x0, x1 = int(w * 0.03), int(w * 0.97)
    top = max(a - m // 2, int(h * 0.05))   # pasek z godziną i baterią iPhone’a nie wchodzi
    return im.crop((x0, top, x1, min(h, b + m)))


def prepare_screenshot(src, out):
    """Zrzut ekranu: skalowanie, zaokrąglone rogi, cień. Zwraca (x, y) pozycji."""
    im = Image.open(src).convert("RGBA")
    try:
        if not Path(src).name.startswith(".zj_"):   # .zj_ = karta już wycięta przy przygotowaniu dnia
            im = wytnij_karte(im)   # zrzut listy z Zjadai: tylko karta ostatniego posiłku
    except Exception:
        pass
    scale = SHOT_WIDTH / im.width
    new_w, new_h = SHOT_WIDTH, int(im.height * scale)
    max_h = H - 260
    if new_h > max_h:                      # bardzo długi zrzut - dopasuj do wysokości
        scale = max_h / im.height
        new_w, new_h = int(im.width * scale), max_h
    im = im.resize((new_w, new_h), Image.LANCZOS)

    mask = Image.new("L", (new_w, new_h), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, new_w - 1, new_h - 1],
                                           SHOT_CORNER, fill=255)
    im.putalpha(mask)

    pad = 40
    canvas = Image.new("RGBA", (new_w + 2 * pad, new_h + 2 * pad), (0, 0, 0, 0))
    sh = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    ImageDraw.Draw(sh).rounded_rectangle([pad, pad + 10, pad + new_w, pad + new_h + 10],
                                         SHOT_CORNER, fill=(0, 0, 0, 140))
    sh = sh.filter(ImageFilter.GaussianBlur(18))
    canvas = Image.alpha_composite(canvas, sh)
    canvas.alpha_composite(im, (pad, pad))
    canvas.save(out)
    x = (W - canvas.width) // 2
    y = (H - canvas.height) // 2
    if Path(src).name.startswith(".zj_"):   # karta z Zjadai: nad napisami (jak karta z danych) – napisy lecą dalej
        y = max(140, NAPISY_Y - 175 - canvas.height)
    return x, y


def draw_pill(text, icon, out):
    """Naklejka w stylu TikToka: czarna pigułka z białym napisem i ikoną."""
    f = font(66, 800)
    tmp = ImageDraw.Draw(Image.new("RGBA", (10, 10)))
    bb = tmp.textbbox((0, 0), text, font=f)
    tw, th = bb[2] - bb[0], bb[3] - bb[1]
    icon_w, gap, px, ph = 60, 22, 48, 118
    w = px + icon_w + gap + tw + px
    img = Image.new("RGBA", (w, ph), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([0, 0, w - 1, ph - 1], ph // 2, fill=(0, 0, 0, 235))
    cx, cy = px, ph // 2
    if icon == "check":
        d.line([(cx + 4, cy + 2), (cx + 22, cy + 20), (cx + 56, cy - 18)],
               fill="white", width=11, joint="curve")
    else:  # serce
        r = 15
        d.ellipse([cx + 2, cy - 20, cx + 2 + 2 * r, cy - 20 + 2 * r], fill="white")
        d.ellipse([cx + 28, cy - 20, cx + 28 + 2 * r, cy - 20 + 2 * r], fill="white")
        d.polygon([(cx + 1, cy - 4), (cx + 59, cy - 4), (cx + 30, cy + 26)], fill="white")
    d.text((px + icon_w + gap - bb[0], (ph - th) / 2 - bb[1]), text, font=f, fill="white")
    img.save(out)
    return img.size


# ---------------------------------------------------------------------------
# ANIMACJE (Remotion) – tytuł wjeżdża linijkami, karty i naklejki „wskakują”.
# Gdy Remotion nie jest zainstalowany albo coś pójdzie nie tak, zostają zwykłe PNG.
# ---------------------------------------------------------------------------
GRAFIKI = HERE / "grafiki"
ANIM = {}          # ścieżka PNG -> (klip .mov z przezroczystością, przesunięcie x, y)


ANIM_CACHE = None   # folder pamięci animacji (ustawiany w main: <dzień>/.anim_cache)


def podpis_pliku(x):
    """Podpis pliku po treści (małe w całości, duże: rozmiar + początek i koniec)."""
    import hashlib
    try:
        pth = Path(str(x))
        if not pth.is_file():
            return str(x)
        n = pth.stat().st_size
        h = hashlib.sha1(str(n).encode())
        with pth.open("rb") as f:
            if n <= 8_000_000:
                h.update(f.read())
            else:
                h.update(f.read(2_000_000)); f.seek(-2_000_000, 2); h.update(f.read())
        return h.hexdigest()[:16]
    except Exception:
        return str(x)


def z_pamieci(klucz, out, zrob):
    """Wynik (plik) z pamięci, a jak go nie ma – zrob() i zapamiętaj."""
    import hashlib
    if ANIM_CACHE is None:
        return zrob()
    k = hashlib.sha1(json.dumps(klucz, default=str, sort_keys=True).encode()).hexdigest()[:16]
    cf = ANIM_CACHE / f"{k}{Path(out).suffix}"
    if cf.exists():
        shutil.copy(cf, out)
        return out
    r = zrob()
    try:
        if r and Path(r).exists():
            ANIM_CACHE.mkdir(exist_ok=True); shutil.copy(r, cf)
    except Exception:
        pass
    return r


def animate(jobs, work):
    if not jobs or os.environ.get("MONTAZ_BEZ_ANIMACJI") or not (GRAFIKI / "node_modules").is_dir() \
            or not shutil.which("node"):
        return
    import hashlib
    def _klucz(j):
        pr = j["job"].get("props", {})
        pliki = {k: podpis_pliku(work / v) for k, v in pr.items() if isinstance(v, str) and (work / v).is_file()}
        return hashlib.sha1(json.dumps([j["job"].get("comp"), pr, pliki], sort_keys=True, default=str).encode()).hexdigest()[:16]
    reszta = []
    for j in jobs:
        cf = ANIM_CACHE / f"{_klucz(j)}.mov" if ANIM_CACHE else None
        if cf and cf.exists():
            shutil.copy(cf, j["job"]["out"]); ANIM[j["png"]] = (j["job"]["out"], j["dx"], j["dy"])
        else:
            reszta.append(j)
    if len(reszta) < len(jobs):
        print(f"Animacje z pamięci: {len(jobs) - len(reszta)}", flush=True)
    jobs = reszta
    if not jobs:
        return
    spec = work / "animacje.json"
    spec.write_text(json.dumps({"public": str(work), "jobs": [j["job"] for j in jobs]}, ensure_ascii=False))
    print("Animacje grafik…", flush=True)
    try:
        r = subprocess.run(["node", str(GRAFIKI / "render.mjs"), str(spec)], cwd=str(GRAFIKI),
                           capture_output=True, text=True, timeout=900)
        out = (r.stdout or "") + (r.stderr or "")
    except Exception as e:
        print(f"  animacje: {e} – zostają zwykłe grafiki", flush=True)
        return
    for j in jobs:
        if Path(j["job"]["out"]).exists():
            ANIM[j["png"]] = (j["job"]["out"], j["dx"], j["dy"])
            if ANIM_CACHE:
                try:
                    ANIM_CACHE.mkdir(exist_ok=True); shutil.copy(j["job"]["out"], ANIM_CACHE / f"{_klucz(j)}.mov")
                except Exception:
                    pass
    msg = next((l for l in out.splitlines() if l.startswith("animacje:")), out.strip()[-300:])
    print(f"  {msg}", flush=True)


def anim_job(png, seconds, style, work):
    """Zadanie animacji dla gotowego PNG (karta/naklejka). Płótno większe o margines na „wyskok”."""
    w, h = Image.open(png).size
    m = int(max(w, h) * 0.08)
    return {"png": str(png), "dx": -m, "dy": -m, "job": {
        "comp": "Obraz", "out": str(work / (Path(png).stem + ".mov")),
        "props": {"width": w + 2 * m, "height": h + 2 * m, "imgW": w, "imgH": h, "seconds": seconds,
                  "src": Path(png).name, "style": style}}}


def title_job(lines, png, work, badge=None):
    shutil.copy(NAPISY_FONT if NAPISY_FONT.exists() else FONT_PATH, work / "font_tytul.ttf")   # tytuł tą samą czcionką co napisy
    size = TITLE_FONT_SIZE   # za długa linijka (np. „w domu rodzinnym przed świętami”) – mniejszy tytuł, żeby nie wychodził poza kadr
    for i, line in enumerate(lines):
        r = 1.0 if i == 0 else 0.78
        while size > 40:
            f = font(int(size * r), 800)
            bb = ImageDraw.Draw(Image.new("RGB", (8, 8))).textbbox((0, 0), line, font=f)
            if bb[2] - bb[0] + 2 * 34 <= W - 140:
                break
            size -= 3
    h = int(TITLE_TOP + len(lines) * (size * 1.4 + 20) + 160)
    return {"png": str(png), "dx": 0, "dy": 0, "job": {
        "comp": "Tytul", "out": str(work / "tytul.mov"),
        "props": {"width": W, "height": h, "seconds": TITLE_SECONDS, "lines": lines, "size": size,
                  "top": TITLE_TOP, "font": "font_tytul.ttf", "badge": badge or ""}}}


def _wjazd_x(x, start):
    """x karty wjeżdżającej z prawej z lekkim odbiciem (easeOutBack, KARTA_WJAZD s)."""
    if not KARTA_Z_BOKU:
        return str(x)
    p = f"clip((t-{start:.3f})/{KARTA_WJAZD},0,1)"
    return f"'{x}+{W}*(1-(1+1.9*pow({p}-1,3)+0.9*pow({p}-1,2)))'"


def _wjazd_y(y, h, start, end):
    """y karty zjeżdżającej z góry (jak powiadomienie) i wyjeżdżającej do góry na końcu."""
    dist = y + h + 60
    pin = f"clip((t-{start:.3f})/0.42,0,1)"
    pout = f"clip((t-{end - 0.32:.3f})/0.32,0,1)"
    return f"'{y}-{dist}*(1-(1+1.5*pow({pin}-1,3)+0.5*pow({pin}-1,2)))-{dist}*pow({pout},2)'"


def overlay_input(png, start, x, y, n, last, slide=False):
    """Animowany klip zamiast PNG (jeśli jest): (wejścia, filtry) albo None. slide=True: karta wjeżdża z boku."""
    a = ANIM.get(str(png))
    if not a:
        return None
    mov, dx, dy = a
    if slide and KARTA_Z_GORY:
        try:
            hh = Image.open(png).size[1]
        except Exception:
            hh = 900
        return (["-i", mov], [f"[{n}:v]setpts=PTS+{start:.3f}/TB[s{n}]",
                              f"[{last}][s{n}]overlay=x={x + dx}:y={_wjazd_y(y + dy, hh - 2 * dy, start, start + SHOT_SECONDS)}:eof_action=pass[v{n}]"])
    xs = _wjazd_x(x + dx, start) if slide else str(x + dx)
    return (["-i", mov], [f"[{n}:v]setpts=PTS+{start:.3f}/TB[s{n}]",
                          f"[{last}][s{n}]overlay=x={xs}:y={y + dy}:eof_action=pass[v{n}]"])


# ---------------------------------------------------------------------------
# NAPISY Z MOWY (z transkrypcji Groq) – po 1-3 słowa, aktualne słowo na żółto
# ---------------------------------------------------------------------------
def map_words(words, keep, speed, src_dur):
    """Czas słów z oryginalnego klipu -> czas w zmontowanym fragmencie (po cięciach i przyspieszeniu)."""
    pieces = keep or [(0.0, src_dur)]
    out = []
    for w in words:
        s0, e0 = float(w["start"]), float(w["end"])
        off = 0.0
        for a, b in pieces:
            if a - 0.05 <= s0 < b:
                out.append(((off + max(s0, a) - a) / speed, (off + min(e0, b) - a) / speed, w["word"]))
                break
            off += b - a
    return out


def wyrownaj_czas(video, words):
    """Rozpoznawanie mowy podaje czasy słów z małym przesunięciem (raz za wcześnie, raz za późno – zależnie od silnika i kodowania mp3).
    Szukamy w dźwięku klipu miejsc, gdzie po ciszy zaczyna się mowa, i porównujemy z czasem słów, które zaczynają się po przerwie.
    Mediana różnic = przesunięcie całego klipu; poprawiamy nim wszystkie słowa (w granicach -0,35…+0,45 s)."""
    import array
    try:
        raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(video), "-map", "0:a:0", "-ac", "1", "-ar", "8000", "-f", "s16le", "-"],
                             capture_output=True, timeout=60).stdout
    except Exception:
        return 0.0
    a = array.array("h", raw)
    F = 80                                     # 10 ms
    env = [(sum(x * x for x in a[i:i + F]) / F) ** 0.5 for i in range(0, len(a) - F, F)]
    if len(env) < 50:
        return 0.0
    srt = sorted(env)
    thr = max(srt[len(srt) // 5] * 3.5, srt[int(len(srt) * 0.98)] * 0.12, 120)
    ons = [i / 100 for i in range(15, len(env)) if env[i] > thr and env[i - 1] <= thr and max(env[i - 15:i]) < thr]   # mowa po ≥150 ms ciszy
    if not ons:
        return 0.0
    ds, prev_end = [], -9.0
    for w in sorted(words, key=lambda w: float(w["start"])):
        st = float(w["start"])
        if st - prev_end >= 0.25:              # słowo po przerwie – jego początek widać w dźwięku
            near = min(ons, key=lambda o: abs(o - st))
            if abs(near - st) <= 0.6:
                ds.append(near - st)
        prev_end = float(w["end"])
    if len(ds) < 2:
        return 0.0
    ds.sort()
    off = max(-0.35, min(0.45, ds[len(ds) // 2]))
    if abs(off) < 0.02:
        return 0.0
    for w in words:
        w["start"] = round(float(w["start"]) + off, 3)
        w["end"] = round(float(w["end"]) + off, 3)
    print(f"[napisy] {Path(video).name}: czas słów przesunięty o {off:+.2f} s do głosu ({len(ds)} punktów)", flush=True)
    return off


def _clean(word):
    w = re.sub(r"^[\"'„”(\[]+|[\"'„”)\],.;:…!]+$", "", word.strip())
    return re.sub(r"(?<!\d)[.,;:…!]+|[.,;:…!]+(?!\d)", "", w).strip()   # kropki i przecinki w napisach precz (zostają tylko w liczbach: 56,7)


NAPISY_FONT = HERE / "fonts" / "BarlowCondensed-ExtraBold.ttf"   # styl „transmisja sportowa”: wąskie, grube, wielkie litery
NAPISY_AKCENT = YELLOW   # liczby w napisach w kolorze marki (fiolet)


def font_napisy(size):
    try:
        return ImageFont.truetype(str(NAPISY_FONT), size)
    except Exception:
        return font(size, 850)


NAPISY_SLOWO_PO_SLOWIE = True   # słowa pojawiają się dokładnie wtedy, gdy je mówisz (układ grupy stały)


def draw_caption(words, active, out, scale=1.0, swiezy=False):
    size = int(NAPISY_SIZE * 1.42)   # wąska czcionka – duży stopień (czytelność na jasnym jedzeniu)
    while True:
        f = font_napisy(int(size * scale))
        d = ImageDraw.Draw(Image.new("RGBA", (10, 10)))
        space = d.textlength(" ", font=f)
        widths = [d.textlength(w, font=f) for w in words]
        total = sum(widths) + space * (len(words) - 1)
        if total <= 960 * scale or size < 50:
            break
        size -= 4
    img = Image.new("RGBA", (W, 320), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    x = (W - total) / 2
    sw = max(3, int(7 * scale))   # grubszy czarny obrys + cień – czytelne na każdym tle
    for i, (w, ww) in enumerate(zip(words, widths)):
        if NAPISY_SLOWO_PO_SLOWIE and i > active:   # jeszcze niewypowiedziane – miejsce zostaje, napis się nie przesuwa
            x += ww + space
            continue
        kol = NAPISY_AKCENT if re.search(r"\d", w) else (255, 255, 255)
        if swiezy and i == active:   # pierwsza klatka nowego słowa: półprzezroczyste i lekko niżej – „dochodzi” płynnie
            lay = Image.new("RGBA", img.size, (0, 0, 0, 0))
            ImageDraw.Draw(lay).text((x, 168), w, font=f, anchor="lm", fill=kol, stroke_width=sw, stroke_fill=(10, 10, 10))
            lay.putalpha(lay.getchannel("A").point(lambda v: int(v * 0.45)))
            img.alpha_composite(lay)
        else:
            d.text((x, 160), w, font=f, anchor="lm", fill=kol, stroke_width=sw, stroke_fill=(10, 10, 10))
        x += ww + space
    sh = Image.new("RGBA", img.size, (0, 0, 0, 0))
    sh.putalpha(img.getchannel("A").point(lambda v: int(v * 0.8)).filter(ImageFilter.GaussianBlur(12)))
    sh = Image.composite(Image.new("RGBA", img.size, (0, 0, 0, 255)), sh, sh.getchannel("A"))
    base = Image.new("RGBA", img.size, (0, 0, 0, 0))
    base.alpha_composite(sh, (0, 6))
    base.alpha_composite(img)
    base.save(out)


def ai_fix_words(trans, day, kontekst=None):
    """Poprawia przekręcone słowa w napisach (np. „owszanymi” → „owsianymi”, „rozdzika” → „z dzika”) przez Claude.
    Czasy słów zostają. Wynik zapamiętany w napisy_poprawki.json. Bez klucza / sieci – napisy bez zmian."""
    import urllib.request, hashlib
    key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    clips = {n: [w["word"] for w in v.get("words", [])] for n, v in trans.items() if v.get("words")}
    if not key or not clips:
        return trans
    try:
        from transkrybuj import slownik_ok
        known = [x for x in json.loads(Path(os.environ.get("MONTAZ_SLOWNIK", "")).read_text(encoding="utf-8")) if slownik_ok(x)]
        known = [k for k in known if not (str(k.get("na", "")).lower().strip() == "dzik" and "dzik" not in str(k.get("z", "")).lower())]
    except Exception:
        known = []
    # słownik i wersja polecenia w hashu – po nowej poprawce napisy liczą się od nowa, a nie z pamięci
    known = [k for k in known if _podobne(k.get("z", ""), k.get("na", ""))]   # stare błędne wpisy w słowniku nie podpowiadają AI
    kontekst = kontekst or {}
    wszystkie = sorted({str(x).strip() for v in kontekst.values() for x in v if str(x or "").strip()})
    h = hashlib.sha1(json.dumps([clips, known[-80:], wszystkie, "v4"], ensure_ascii=False).encode()).hexdigest()[:12]
    cf = day / "napisy_poprawki.json"
    fixes = None
    try:
        c = json.loads(cf.read_text(encoding="utf-8"))
        fixes = c["fixes"] if c.get("hash") == h else None
    except Exception:
        pass
    znane = ("Znane, wcześniej poprawione błędy (stosuj tak samo): "
             + "; ".join(f"„{k['z']}” → „{k['na']}”" for k in known[-80:]) + "\n") if known else ""
    if fixes is None:
        prompt = znane + ("Napisy do polskiego filmu o jedzeniu na masie i redukcji (posiłki, kalorie, makro, fast food). Automatyczne rozpoznawanie mowy "
                  "przekręca słowa. Popraw TYLKO słowa źle rozpoznane (np. „owszanymi” → „owsianymi”, „rozdzika” → „z dzika”, "
                  "„kaszę mannow” → „kasza manna”, „orki” → „orkisz”), "
                  "biorąc pod uwagę sens zdania. Poprawiaj też złe końcówki (przypadek), które rozpoznawanie myli z podobnie brzmiącymi, "
                  "patrząc na sens: miejsce → „na górze”, „na dole”, „w środku” (np. „na górze są borówki”), kierunek → „na górę” "
                  "(np. „idę na górę”); tak samo „w lodówce/do lodówki”, „na talerzu/na talerz”. "
                  "Nie zmieniaj poprawnych słów, liczb ani stylu mówienia. NIGDY nie zamieniaj prawdziwego słowa na inne prawdziwe słowo "
                  "tylko dlatego, że wg Ciebie lepiej pasuje (np. „na trzy” zostaje „na trzy”, nie „na to”) – autor mówi po swojemu. "
                  "Liczebników (trzy, dwa, pięć…) i cyfr nie ruszaj wcale. Gdy nie masz pewności – zostaw słowo. Jedno słowo może "
                  "zostać zastąpione krótką frazą, jeśli rozpoznawanie skleiło słowa.\n"
                  'Odpowiedz wyłącznie JSON-em: {"NAZWA_KLIPU": {"NUMER_SŁOWA": "poprawione"}} – tylko zmienione słowa.\n\n'
                  + (("Kontekst: nazwy posiłków i produktów z dziennika z tego dnia (autor o nich mówi – przekręcone nazwy produktów i marek "
                      "poprawiaj na te z listy, np. „Miller Mee” → „Müller Milk”, jeśli tak jest na liście): " + "; ".join(wszystkie[:120]) + "\n"
                      "Typowe przekręcenia tego autora: „Moi elektrodzicy” → „No i elektrolity”, „morerami” → „morelami”.\n\n") if wszystkie else
                     "Typowe przekręcenia tego autora: „Moi elektrodzicy” → „No i elektrolity”, „morerami” → „morelami”.\n\n")
                  + "\n".join(f"### {n}" + (f" (posiłek: {', '.join(str(x) for x in kontekst.get(n, []) if x)})" if kontekst.get(n) else "")
                               + "\n" + " ".join(f"{i}:{w}" for i, w in enumerate(ws)) for n, ws in clips.items()))
        body = {"model": os.environ.get("MODEL_DEFAULT", "claude-sonnet-5"), "max_tokens": 3000, "thinking": {"type": "disabled"},
                "system": "Odpowiadasz wyłącznie poprawnym JSON, bez żadnego tekstu przed ani po.",
                "messages": [{"role": "user", "content": prompt}]}
        try:
            req = urllib.request.Request("https://api.anthropic.com/v1/messages", data=json.dumps(body).encode(),
                                         headers={"x-api-key": key, "anthropic-version": "2023-06-01",
                                                  "content-type": "application/json"})
            with urllib.request.urlopen(req, timeout=120) as r:
                res = json.loads(r.read().decode())
            txt = "".join(b.get("text", "") for b in res.get("content", []) if b.get("type") == "text")
            fixes = json.loads(txt[txt.find("{"):txt.rfind("}") + 1])
            cf.write_text(json.dumps({"hash": h, "fixes": fixes}, ensure_ascii=False), encoding="utf-8")
        except Exception as e:
            print(f"Poprawki napisów (AI): pominięte ({e.__class__.__name__})", flush=True)
            return trans
    n = 0
    for name, fx in (fixes or {}).items():
        ws = trans.get(name, {}).get("words", [])
        for i, new in (fx or {}).items():
            try:
                i = int(i)
            except ValueError:
                continue
            stare = re.sub(r"[^\wąćęłńóśźż]", "", ws[i]["word"].lower()) if 0 <= i < len(ws) else ""
            if stare and (re.search(r"\d", stare) or _slowo_liczba(stare) is not None):
                continue      # liczb i liczebników AI nie poprawia („na trzy” ≠ „na to”)
            if stare in SLOWA_STALE and stare not in {str(k.get("z", "")).lower() for k in known}:
                continue      # krótkich, zwykłych słów AI nie zamienia („do tego” ≠ „na to”), chyba że jest to w słowniku poprawek
            if 0 <= i < len(ws) and str(new).strip() and str(new).strip() != ws[i]["word"]:
                z_listy = any(str(new).strip().lower() in str(x).lower() for x in wszystkie)
                if not _podobne(stare, str(new)) and not (z_listy and _podobne(stare, str(new), 0.35)):
                    continue  # AI wstawiło inne słowo zamiast poprawić przekręcone – zostaje to, co powiedziałeś (wyjątek: nazwa z dziennika)
                ws[i]["word"] = str(new).strip(); n += 1
    print(f"Poprawki napisów (AI): {n} słów", flush=True)
    return trans


def _podobne(a, b, prog=0.55):
    """Poprawka ma brzmieć podobnie do rozpoznanego słowa („owszanymi” → „owsianymi”), a nie być innym słowem."""
    import difflib, unicodedata
    n = lambda t: re.sub(r"[^a-z]", "", unicodedata.normalize("NFKD", str(t).lower().replace("ł", "l")).encode("ascii", "ignore").decode())
    a, b = n(a), n(b)
    return bool(a and b) and difflib.SequenceMatcher(None, a, b).ratio() >= prog


# zwykłe krótkie słowa – zawsze są prawdziwymi słowami, więc AI nie może ich „poprawiać” na inne
SLOWA_STALE = set("""a aby ale albo bo by być był była było co czy dla do dwa ja jak jest jeszcze już ją je jego jej ich i
im mam ma mi mnie mój moje na nad nie no o od oraz po pod potem przed przez przy razem są się ta tak także tam te tego tej ten
teraz to tu tylko tym u w we więc wszystko z za ze że żeby jem jemy""".split())


# słowa, które rozpoznawanie mowy notorycznie przekręca (końcówka słowa po normalizacji -> poprawka)
STALE_POPRAWKI = {"owszanymi": "owsianymi", "owszanych": "owsianych", "owszana": "owsiana", "owszanka": "owsianka",
                  "owszankę": "owsiankę", "rozdzika": "dzika", "zdzika": "z dzika", "skyrem": "skyrem",
                  "mannow": "manna", "mannowa": "manna", "mannową": "manną", "mannowej": "mannej",
                  "orki": "orkisz", "orkiż": "orkisz", "orkis": "orkisz"}
HALUCYNACJE = {"dzieki", "dziekuje", "dziekujemy", "napisy", "subskrybuj"}
# całe zwroty, które Whisper dopisuje w ciszy (zwykle na końcu klipu)
HALUCYNACJE_ZWROTY = [["dzieki", "za", "uwage"], ["dziekuje", "za", "uwage"], ["dzieki", "za", "obejrzenie"],
                      ["dziekuje", "za", "obejrzenie"], ["dziekuje", "bardzo"], ["dzieki", "za", "ogladanie"],
                      ["dziekuje", "za", "ogladanie"], ["dziekujemy", "za", "uwage"], ["do", "zobaczenia", "w", "nastepnym"]]


# liczebniki przy „dzień” -> cyfry („trzydziesty siódmy dzień” -> „37 dzień”)
_NUM_STEMS = sorted({
    "setn": 100, "dwusetn": 200, "dwieście": 200,
    "dwudziest": 20, "dwadzieści": 20, "trzydziest": 30, "trzydzieści": 30, "czterdziest": 40,
    "czterdzieści": 40, "pięćdziesi": 50, "sześćdziesi": 60, "siedemdziesi": 70, "osiemdziesi": 80,
    "dziewięćdziesi": 90,
    "jedenast": 11, "dwunast": 12, "trzynast": 13, "czternast": 14, "piętnast": 15, "szesnast": 16,
    "siedemnast": 17, "osiemnast": 18, "dziewiętnast": 19,
    "dziesiąt": 10, "dziesięć": 10, "dziesięci": 10,
    "pierwsz": 1, "jeden": 1, "jedn": 1, "drug": 2, "dwóch": 2, "dwu": 2, "trzeci": 3, "trzech": 3,
    "czwart": 4, "cztery": 4, "czterech": 4, "piąt": 5, "pięć": 5, "pięci": 5, "szóst": 6, "sześć": 6,
    "sześci": 6, "siódm": 7, "siedem": 7, "siedmi": 7, "ósm": 8, "osiem": 8, "ośmi": 8,
    "dziewiąt": 9, "dziewięć": 9, "dziewięci": 9}.items(), key=lambda kv: -len(kv[0]))
_NUM_EXACT = {"sto": 100, "dwa": 2, "trzy": 3, "dwie": 2}
_DAY_WORDS = {"dzień", "dnia", "dni", "dniu", "dniem", "numer", "nr"}


def _num_val(w):
    if w.isdigit():
        return int(w)
    if w in _NUM_EXACT:
        return _NUM_EXACT[w]
    return next((v for st, v in _NUM_STEMS if w.startswith(st)), None)


def days_as_digits(trans):
    nrm = lambda w: re.sub(r"[^\wąćęłńóśźż]", "", w.lower())
    for v in trans.values():
        ws = v.get("words", [])
        i = 0
        while i < len(ws):
            vals, j = [], i
            while j < len(ws) and _num_val(nrm(ws[j]["word"])) is not None:
                x = _num_val(nrm(ws[j]["word"]))
                if vals and x >= min(vals):        # „sto trzydzieści siedem” rośnie w dół, inaczej to nowa liczba
                    break
                vals.append(x)
                j += 1
                if re.search(r"[,.!?;:]$", ws[j - 1]["word"]):   # przecinek kończy liczbę
                    break
            prev = [nrm(w["word"]) for w in ws[max(0, i - 2):i]]
            near = (prev[-1:] and prev[-1] in _DAY_WORDS) or (j < len(ws) and nrm(ws[j]["word"]) in _DAY_WORDS
                                                             and not re.search(r"[,.!?;:]$", ws[j - 1]["word"]))
            if vals and near \
                    and not all(nrm(ws[k]["word"]).isdigit() for k in range(i, j)):
                tail = re.sub(r"^[\wąćęłńóśźżĄĆĘŁŃÓŚŹŻ]+", "", ws[j - 1]["word"])   # zachowaj kropkę/przecinek
                ws[i]["word"] = str(sum(vals)) + tail
                for k in range(i + 1, j):
                    ws[k]["word"] = ""
            i = max(j, i + 1)
    return trans


_LICZ_DOKL = {}
for _v, _f in [(2, "dwa dwie dwóch dwoma dwu"), (3, "trzy trzech trzema"), (4, "cztery czterech czterema"), (5, "pięć pięciu"),
               (6, "sześć sześciu"), (7, "siedem siedmiu"), (8, "osiem ośmiu"), (9, "dziewięć dziewięciu"), (10, "dziesięć dziesięciu"),
               (11, "jedenaście jedenastu"), (12, "dwanaście dwunastu"), (13, "trzynaście trzynastu"), (14, "czternaście czternastu"),
               (15, "piętnaście piętnastu"), (16, "szesnaście szesnastu"), (17, "siedemnaście siedemnastu"), (18, "osiemnaście osiemnastu"),
               (19, "dziewiętnaście dziewiętnastu"), (20, "dwadzieścia dwudziestu"), (30, "trzydzieści trzydziestu"),
               (40, "czterdzieści czterdziestu"), (50, "pięćdziesiąt pięćdziesięciu"), (60, "sześćdziesiąt sześćdziesięciu"),
               (70, "siedemdziesiąt siedemdziesięciu"), (80, "osiemdziesiąt osiemdziesięciu"), (90, "dziewięćdziesiąt dziewięćdziesięciu"),
               (100, "sto stu"), (200, "dwieście dwustu"), (300, "trzysta trzystu"), (400, "czterysta czterystu"), (500, "pięćset pięciuset"),
               (600, "sześćset sześciuset"), (700, "siedemset siedmiuset"), (800, "osiemset ośmiuset"), (900, "dziewięćset dziewięciuset"),
               (1000, "tysiąc tysiące tysięcy tysiąca")]:
    for _x in _f.split():
        _LICZ_DOKL[_x] = _v


def liczby_w_slowach(ws):
    """Napisy: liczebniki słownie → cyfry („cztery jajka” → „4 jajka”, „dwa tysiące sto” → „2100”), czas zostaje z pierwszego do ostatniego słowa.
    Tylko pełne formy liczebników (bez „trzymam”, „jednak”); „jeden/jedna” zostają słowami."""
    nrm = lambda w: re.sub(r"[^\wąćęłńóśźż]", "", str(w).lower())
    k = 0
    while k < len(ws):
        j = k
        while j < len(ws) and nrm(ws[j]["word"]) in _LICZ_DOKL:
            j += 1
        if j > k:
            tot, cur = 0, 0
            for x in ws[k:j]:
                v = _LICZ_DOKL[nrm(x["word"])]
                if v == 1000:
                    tot += max(cur, 1) * 1000; cur = 0
                else:
                    cur += v
            ws[k]["word"] = str(tot + cur)
            ws[k]["end"] = ws[j - 1]["end"]
            for x in ws[k + 1:j]:
                x["word"] = ""
            k = j
        else:
            k += 1
    return ws


_GODZ_PORZ = [("dwudziest", 20), ("dziewiętnast", 19), ("osiemnast", 18), ("siedemnast", 17), ("szesnast", 16), ("piętnast", 15),
              ("czternast", 14), ("trzynast", 13), ("dwunast", 12), ("jedenast", 11), ("dziesiąt", 10), ("dziewiąt", 9), ("ósm", 8),
              ("siódm", 7), ("szóst", 6), ("piąt", 5), ("czwart", 4), ("trzeci", 3), ("drugi", 2), ("drug", 2), ("pierwsz", 1)]
_PRZED_GODZ = {"o", "na", "około", "koło", "do", "od", "po", "przed", "godzinie", "godzina", "godz", "gdzieś"}


def godziny_cyframi(ws):
    """Napisy: godziny cyframi – „około 6.30” → „około 6:30”, „o szóstej trzydzieści” → „o 6:30”, „na dziewiątą” → „na 9:00”."""
    nrm = lambda w: re.sub(r"[^\wąćęłńóśźż:.,]", "", str(w).lower()).strip(".,")
    idx = [i for i, w in enumerate(ws) if nrm(w["word"])]
    for n, i in enumerate(idx):
        w = nrm(ws[i]["word"]); prev = nrm(ws[idx[n - 1]]["word"]) if n else ""
        nxt = nrm(ws[idx[n + 1]]["word"]) if n + 1 < len(idx) else ""
        m = re.fullmatch(r"(\d{1,2})[.,:](\d{2})", w)
        if m and int(m.group(1)) <= 23 and int(m.group(2)) <= 59 and not re.match(r"kg|kilo|kcal|kalor|gram|g$|%|procent|zł|cm", nxt):
            ws[i]["word"] = re.sub(r"(\d{1,2})[.,:](\d{2})", r"\1:\2", ws[i]["word"]); continue
        if prev in _PRZED_GODZ and not w[:1].isdigit():
            h = next((v for r, v in _GODZ_PORZ if w.startswith(r) and len(w) - len(r) <= 3), None)
            # godzina = forma żeńska („o szóstej”, „na dziewiątą”), a nie „na drugi dzień” / „trzecią serię”
            if h is None or not re.search(r"(ej|ą)$", w) or re.match(r"dzie|dnia|raz|seri|tydz|porcj|miejsc|kaw|dani|posił|częś|ćwicz|trening|klip|rok|miesi|godzin", nxt):
                continue
            j = n + 1
            if h == 20 and j < len(idx):   # „dwudziestej pierwszej” → 21
                h2 = next((v for r, v in _GODZ_PORZ if nrm(ws[idx[j]]["word"]).startswith(r) and v <= 4), None)
                if h2:
                    h += h2; ws[idx[j]]["word"] = ""; j += 1
            mm = "00"
            if j < len(idx) and re.fullmatch(r"\d{1,2}", nrm(ws[idx[j]]["word"])) and int(nrm(ws[idx[j]]["word"])) < 60:
                mm = f"{int(nrm(ws[idx[j]]['word'])):02d}"; ws[i]["end"] = ws[idx[j]]["end"]; ws[idx[j]]["word"] = ""
            tail = re.sub(r"^[\wąćęłńóśźż]+", "", ws[i]["word"])
            ws[i]["word"] = f"{h}:{mm}{tail}"
    return ws


def clean_words(trans):
    """Stałe poprawki słów + usuwanie „dzięki” wymyślonego przez rozpoznawanie mowy w ciszy."""
    import unicodedata
    nrm = lambda w: re.sub(r"[^\wąćęłńóśźż]", "", w.lower())
    nh = lambda w: re.sub(r"[^a-z0-9]", "", unicodedata.normalize("NFKD", w.lower().replace("ł", "l")).encode("ascii", "ignore").decode())   # bez ogonków: „dziekuje” = „dziękuję”
    for v in trans.values():
        ws = v.get("words", [])
        liczby_w_slowach(ws)
        godziny_cyframi(ws)
        for w in ws:   # śmieci z rozpoznawania: samotna litera („K”) i słowa „trwające” kilka sekund – napis wisiał i rozjeżdżał się z mową
            k = nrm(w["word"])
            if len(k) == 1 and k not in "aiouwz" and not k.isdigit():   # cyfry („4 kanapki”) zostają
                w["word"] = ""
            elif w["end"] - w["start"] > 1.4:
                w["start"] = round(max(w["start"], w["end"] - 0.7), 3)
        for i, w in enumerate(ws):
            k = nrm(w["word"])
            if k in STALE_POPRAWKI:
                fix = STALE_POPRAWKI[k]
                # „z rozdzika” -> „z dzika”, ale „sos rozdzika” -> „sos z dzika”
                if k == "rozdzika" and not (i and nrm(ws[i - 1]["word"]) == "z"):
                    fix = "z dzika"
                w["word"] = fix
                # „kaszę mannow” -> „kasza manna”
                if fix == "manna" and i and nrm(ws[i - 1]["word"]) in ("kaszę", "kaszy", "kasze"):
                    ws[i - 1]["word"] = "kasza"
            if nh(w["word"]) in HALUCYNACJE:
                gap_before = w["start"] - ws[i - 1]["end"] if i else 9
                gap_after = ws[i + 1]["start"] - w["end"] if i + 1 < len(ws) else 9
                if gap_before > 0.6 and gap_after > 0.6:      # samotne „dzięki” w ciszy = wymyślone
                    w["word"] = ""
        # zwroty-halucynacje: na końcu klipu albo po pauzie – usuwamy całe
        norm_ws = [nh(w["word"]) for w in ws]
        for z in HALUCYNACJE_ZWROTY:
            for i in range(len(ws) - len(z) + 1):
                if norm_ws[i:i + len(z)] == z:
                    end = i + len(z)
                    gap_before = ws[i]["start"] - ws[i - 1]["end"] if i else 9
                    at_end = end >= len(ws) or all(not norm_ws[j] for j in range(end, len(ws)))
                    zawsze = "uwage" in z or "obejrzenie" in z or "ogladanie" in z or "nastepnym" in z
                    if zawsze or at_end or gap_before > 0.3:
                        for j in range(i, end):
                            ws[j]["word"] = ""
    return days_as_digits(trans)


def user_subs(trans, day, tylko_dzien=False):
    """Zamiany słów w napisach wpisane w aplikacji (uwagi do montażu) – napisy_zamiany.json."""
    subs = [] if tylko_dzien else [{"z": "taki o", "na": "takiego"}]   # stałe: rozpoznawanie mowy pisze „taki o” zamiast „takiego”
    from transkrybuj import slownik_ok
    for f in ([] if tylko_dzien else [os.environ.get("MONTAZ_SLOWNIK")]) + [day / "napisy_zamiany.json"]:   # stały słownik + poprawki z tego dnia
        try:
            L = json.loads(Path(f).read_text(encoding="utf-8")) if f else []
            subs += [x for x in L if slownik_ok(x) and _podobne(x.get("z", ""), x.get("na", ""))] if f == os.environ.get("MONTAZ_SLOWNIK") else L
        except Exception:
            pass
    subs = [x for x in subs if not (str(x.get("na", "")).lower().strip() == "dzik" and "dzik" not in str(x.get("z", "")).lower())]
    nrm = lambda w: re.sub(r"[^\wąćęłńóśźż]", "", w.lower())
    n = 0
    for s in subs:
        z = [nrm(x) for x in s["z"].split() if nrm(x)]
        if not z:
            continue
        # napisy = to, co mówisz: automatyczne zamiany mogą tylko POPRAWIĆ źle usłyszane słowa, nie dopisywać nowych.
        # Dopisywać wolno tylko ręcznie w edytorze napisów (wtedy zamiana ma swój klip).
        if not s.get("klip") and len([x for x in str(s["na"]).split() if nrm(x)]) > len(z):
            continue
        dopisek = False
        trafione = False
        for kk, v in trans.items():
            if s.get("klip") and kk != s["klip"]:
                continue
            if dopisek and trafione:
                break
            ws = v.get("words", [])
            i = -1
            while True:
                i += 1
                if i > len(ws) - len(z):
                    break
                if [nrm(ws[i + k]["word"]) for k in range(len(z))] == z:
                    # zamiana już wcześniej zadziałała (albo te słowa i tak są w nagraniu) – nie dublujemy dopisku
                    nn = [nrm(x) for x in str(s["na"]).split() if nrm(x)]
                    if len(nn) > len(z) and nn[:len(z)] == z:
                        reszta = nn[len(z):]
                        dalej = [nrm(w["word"]) for w in ws[i + len(z):i + len(z) + len(reszta) + 3] if nrm(w["word"])]
                        if dalej[:len(reszta)] == reszta or " ".join(reszta) in " ".join(dalej):
                            continue
                    # nowe słowa dostają WŁASNE czasy w miejscu starych – inaczej cała fraza wisiała jako jeden duży napis
                    nowe = str(s["na"]).split()
                    a, b = ws[i]["start"], ws[i + len(z) - 1]["end"]
                    if len(nowe) == len(z):
                        for k, w in enumerate(nowe):
                            ws[i + k]["word"] = w
                    else:
                        krok = (b - a) / max(1, len(nowe))
                        for k in range(len(z)):
                            ws[i + k]["word"] = ""
                        ws[i:i + len(z)] = [{"word": w, "start": round(a + k * krok, 3), "end": round(a + (k + 1) * krok, 3)} for k, w in enumerate(nowe)] or ws[i:i + len(z)]
                    n += 1
                    trafione = True
                    if dopisek:
                        break
    # ta sama fraza (3+ słowa) dwa razy pod rząd w jednym klipie = dubel z poprawek → zostaje raz
    for v in trans.values():
        ws = v.get("words", [])
        for L in range(6, 2, -1):
            i = 0
            while i + 2 * L <= len(ws):
                a = [nrm(w["word"]) for w in ws[i:i + L]]
                b = [nrm(w["word"]) for w in ws[i + L:i + 2 * L]]
                if all(a) and a == b:
                    del ws[i + L:i + 2 * L]
                    n += 1
                else:
                    i += 1
    if n:
        print(f"Zamiany słów z aplikacji: {n}", flush=True)
    return trans


def napisy_reczne(trans, day):
    """Tekst klipu wpisany ręcznie w centrum = ostateczne napisy. Czasy słów: ze starych słów (te same zostają, zmienione dzielą czas)."""
    import difflib
    try:
        R = json.loads((day / "napisy_reczne.json").read_text(encoding="utf-8"))
    except Exception:
        return trans
    for clip, txt in R.items():
        v = trans.get(clip)
        if not v or not v.get("words"):
            continue
        ws = [w for w in v["words"] if _clean(str(w.get("word", "")))]
        if not ws:
            continue
        A = [_clean(w["word"]).lower() for w in ws]
        B = str(txt).split()
        out = []
        for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, A, [_clean(b).lower() for b in B], autojunk=False).get_opcodes():
            if op == "equal":
                out += [dict(ws[i1 + k], word=B[j1 + k]) for k in range(i2 - i1)]
            elif j2 > j1:
                a = ws[i1]["start"] if i1 < len(ws) else (out[-1]["end"] if out else ws[-1]["end"])
                b = ws[i2 - 1]["end"] if i2 > i1 else (ws[i1]["start"] if i1 < len(ws) else a + 0.3 * (j2 - j1))
                b = max(b, a + 0.12 * (j2 - j1))
                krok = (b - a) / (j2 - j1)
                out += [{"word": B[j1 + k], "start": round(a + k * krok, 3), "end": round(a + (k + 1) * krok, 3)} for k in range(j2 - j1)]
        v["words"] = out
        print(f"Napisy ręczne: {clip}", flush=True)
    return trans


def build_captions(words, hide, work, granice=()):
    """words: [(start, end, słowo)] na osi całego filmu. Zwraca plik ffconcat z PNG albo None.
    granice: czasy końców klipów – napis nigdy nie przechodzi przez cięcie (słowa z następnego klipu nie wskakują na poprzedni)."""
    G = sorted(granice)
    gr_po = lambda t: next((c for c in G if c > t + 0.01), 1e9)
    words = [(a + NAPISY_PRZES, b + NAPISY_PRZES, _clean(w).upper()) for a, b, w in sorted(words) if _clean(w)]
    words = [x for x in words if not any(h0 - 0.05 < x[0] < h1 for h0, h1 in hide)]
    if not words:
        return None
    groups, cur = [], []
    LACZ = SLOWA_STALE | {"tutaj", "będzie", "mamy", "oraz", "plus", "czyli", "też", "jeszcze", "który", "która", "które", "kcal", "kalorii", "g", "gram"}
    sl = lambda w: w.lower() in LACZ
    for i, wd in enumerate(words):
        przerwa = cur and (wd[0] - cur[-1][1] > (0.25 if NAPISY_SLOWO_PO_SLOWIE else 0.6) or any(h0 <= wd[0] and cur[-1][0] < h0 for h0, _ in hide)
                           or gr_po(cur[0][0]) <= wd[0] + 0.01)
        pelny = cur and (len(cur) >= NAPISY_SLOW or sum(len(x[2]) + 1 for x in cur) + len(wd[2]) > 16)
        if przerwa:
            groups.append(cur); cur = []
        elif pelny:
            # „KASZA | MANNA”: dwa zwykłe słowa obok siebie (nazwa produktu) nie rozdzielamy – ostatnie słowo przechodzi do nowego napisu
            if (len(cur) >= 2 and not sl(cur[-1][2]) and not sl(wd[2]) and not cur[-1][2][:1].isdigit()
                    and len(cur[-1][2]) + len(wd[2]) + 1 <= 18 and wd[0] - cur[-1][1] < 0.3):
                groups.append(cur[:-1]); cur = [cur[-1]]
            else:
                groups.append(cur); cur = []
        cur.append(wd)
    groups.append(cur)
    events = []                                  # (start, koniec, png)
    n = 0
    for gi, g in enumerate(groups):
        nxt = groups[gi + 1][0][0] if gi + 1 < len(groups) else 1e9
        g_end = min(min(g[-1][1], g[-1][0] + 0.9) + (0.08 if NAPISY_SLOWO_PO_SLOWIE else 0.35), nxt, gr_po(g[0][0]))   # po ostatnim słowie napis szybko znika (przerwa w mowie = pusto)
        for h0, h1 in hide:
            if g[0][0] < h0 < g_end:
                g_end = h0
        texts = [x[2] for x in g]
        for i, (a, b, _) in enumerate(g):
            st = max(g[0][0], max([c for c in G if c <= g[0][0] + 0.01], default=0.0)) if i == 0 else a   # napis razem ze słowem, nie przed nim
            en = g[i + 1][0] if i + 1 < len(g) else g_end
            if en - st < 0.04:
                continue
            if NAPISY_SLOWO_PO_SLOWIE and en - st > 0.12:   # nowe słowo „dochodzi” przez 2 klatki
                png = work / f"nap_{n}.png"; n += 1
                draw_caption(texts, i, png, swiezy=True)
                events.append((st, st + 0.066, png))
                st += 0.066
            elif i == 0 and en - st > 0.15:      # „wskoczenie” całej grupy
                png = work / f"nap_{n}.png"; n += 1
                draw_caption(texts, i, png, 0.86)
                events.append((st, st + 0.07, png))
                st += 0.07
            png = work / f"nap_{n}.png"; n += 1
            draw_caption(texts, i, png)
            events.append((st, en, png))
    blank = work / "nap_pusty.png"
    Image.new("RGBA", (W, 320), (0, 0, 0, 0)).save(blank)
    lines, t = ["ffconcat version 1.0"], 0.0
    for a, b, png in events:
        if a < t:
            a = t
        if b - a < 0.02:
            continue
        if a - t > 0.01:
            lines += [f"file '{blank}'", f"duration {a - t:.3f}"]
        lines += [f"file '{png}'", f"duration {b - a:.3f}"]
        t = b
    lines += [f"file '{blank}'", "duration 1.0", f"file '{blank}'"]
    cf = work / "napisy.txt"
    cf.write_text("\n".join(lines) + "\n")
    print(f"Napisy: {len(groups)} grup, {len(words)} słów", flush=True)
    return cf


def draw_summary_png(d, out):
    """Podsumowanie dnia bez animacji."""
    img = Image.new("RGBA", (W, H), (8, 8, 10, 158))
    dr = ImageDraw.Draw(img)
    cy = 560
    dr.text((W / 2, cy), "PODSUMOWANIE DNIA", font=font(32, 700), fill=(255, 255, 255, 190), anchor="mm")
    dr.text((W / 2, cy + 90), d["label"], font=font(46, 800), fill="white", anchor="mm")
    dr.text((W / 2, cy + 270), f"{d['kcal']}", font=font(210, 900), fill=YELLOW, anchor="mm")
    dr.text((W / 2, cy + 410), "kcal" + (f"  ·  cel {d['goal']}" if d.get("goal") else ""), font=font(48, 700),
            fill="white", anchor="mm")
    tw = (W - 140 - 40) / 3
    for i, (l, v) in enumerate([("BIAŁKO", d["p"]), ("WĘGLE", d["c"]), ("TŁUSZCZ", d["fat"])]):
        x = 70 + i * (tw + 20)
        dr.rounded_rectangle([x, cy + 500, x + tw, cy + 700], 28, fill=(16, 16, 18, 215), outline=(255, 255, 255, 40), width=2)
        dr.text((x + 24, cy + 530), l, font=font(23, 700), fill=(255, 255, 255, 170))
        dr.text((x + 24, cy + 640), f"{v} g", font=font(70, 900), fill="white", anchor="ls")
    img.save(out)


LW, LH = 330, 150


def draw_counter(val, goal, out, hot=False):
    """Licznik kcal w prawym górnym rogu: sama liczba kcal i czerwony pasek do celu (pełny ponad cel).
    hot=True – czerwona poświata (właśnie doszedł posiłek)."""
    img = Image.new("RGBA", (LW, LH), (0, 0, 0, 0))
    Wd, Hd = LW - 30, LH - 30
    x0b, y0b = 15, 15
    sh = Image.new("RGBA", img.size, (0, 0, 0, 0))
    ImageDraw.Draw(sh).rounded_rectangle([x0b, y0b + 6, x0b + Wd, y0b + Hd + 6], 28, fill=(143, 120, 255, 170) if hot else (0, 0, 0, 95))
    img.alpha_composite(sh.filter(ImageFilter.GaussianBlur(12 if hot else 9)))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([x0b, y0b, x0b + Wd, y0b + Hd], 28, fill=(16, 16, 20, 168),
                        outline=(143, 120, 255, 255) if hot else (255, 255, 255, 60), width=3 if hot else 2)
    fn, fs = font_napisy(80), font_napisy(38)
    x0, xr = x0b + 24, x0b + Wd - 24
    num, rest = f"{val:,}".replace(",", " "), " KCAL"
    wn, w2 = d.textlength(num, font=fn), d.textlength(rest, font=fs)
    while wn + w2 > xr - x0 and fn.size > 40:   # duża liczba (np. 10 000 przy wyzwaniu) – mniejsza czcionka, zawsze się mieści
        fn = font_napisy(fn.size - 4); wn = d.textlength(num, font=fn)
    xs = x0 + ((xr - x0) - (wn + w2)) / 2
    d.text((xs, y0b + 84), num, font=fn, fill=YELLOW if hot else (255, 255, 255), anchor="ls")
    d.text((xs + wn, y0b + 84), rest, font=fs, fill=(235, 235, 240), anchor="ls")
    y = y0b + 96
    d.rounded_rectangle([x0, y, xr, y + 9], 5, fill=(255, 255, 255, 55))
    if goal:
        p = max(0.0, min(1.0, val / goal))
        if p > 0.01:
            d.rounded_rectangle([x0, y, x0 + max(9, int((xr - x0) * p)), y + 9], 5, fill=(143, 120, 255, 255))
    img.save(out)


def draw_plus(k, out):
    """„+812” – wyskakuje nad kartą i wlatuje w licznik."""
    f = font_napisy(96)
    txt = f"+{k}"
    tw = int(ImageDraw.Draw(Image.new("RGBA", (8, 8))).textlength(txt, font=f)) + 40
    img = Image.new("RGBA", (tw, 130), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.text((tw / 2, 66), txt, font=f, fill=(255, 255, 255), anchor="mm", stroke_width=4, stroke_fill=(10, 10, 10))
    d.text((tw / 2 - d.textlength(txt, font=f) / 2 + d.textlength("+", font=f), 66), str(k), font=f, fill=YELLOW, anchor="lm",
           stroke_width=4, stroke_fill=(10, 10, 10))
    sh = Image.new("RGBA", img.size, (0, 0, 0, 0))
    sh.putalpha(img.getchannel("A").point(lambda v: int(v * 0.7)).filter(ImageFilter.GaussianBlur(10)))
    base = Image.new("RGBA", img.size, (0, 0, 0, 0)); base.alpha_composite(Image.composite(Image.new("RGBA", img.size, (0, 0, 0, 255)), sh, sh.getchannel("A")), (0, 6))
    base.alpha_composite(img)
    base.save(out)
    return tw


def draw_znak(out):
    f = font_napisy(34)
    tw = int(ImageDraw.Draw(Image.new("RGBA", (8, 8))).textlength(ZNAK.upper(), font=f)) + 20
    tw_ = HERE / "twarz.png"   # twarz z dziar (rysunek) przed podpisem
    tz = None
    if tw_.exists():
        tz = Image.open(tw_).convert("RGBA"); tz = tz.crop(tz.getbbox())
        tz = tz.resize((int(tz.width * 62 / tz.height), 62), Image.LANCZOS)
    ox = tz.width + 12 if tz else 0
    img = Image.new("RGBA", (tw + ox, 66), (0, 0, 0, 0))
    if tz:
        sh = Image.new("RGBA", img.size, (0, 0, 0, 0)); a = tz.split()[3].point(lambda v: int(v * .55))
        sh.paste((0, 0, 0, 255), (10, 2), a); sh = sh.filter(ImageFilter.GaussianBlur(3)); img.alpha_composite(sh)
        img.alpha_composite(tz, (8, 2))
    d = ImageDraw.Draw(img)
    d.text((10 + ox, 33), ZNAK.upper(), font=f, fill=(255, 255, 255, 215), anchor="lm", stroke_width=2, stroke_fill=(0, 0, 0, 150))
    img.save(out)


def draw_logo(out):
    f = font_napisy(150)
    tw = int(ImageDraw.Draw(Image.new("RGBA", (8, 8))).textlength(LOGO_START, font=f))
    bw, bh = tw + 80, 190
    img = Image.new("RGBA", (bw + 30, bh + 30), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rectangle([22, 22, 22 + bw, 22 + bh], fill=YELLOW)   # czerwony „cień” przesunięty
    d.rectangle([0, 0, bw, bh], fill=(255, 255, 255))
    d.text((bw / 2, bh / 2 + 6), LOGO_START, font=f, fill=(11, 11, 11), anchor="mm")
    img.save(out)


def build_counter(adds, goal, start, end, work):
    """adds: [(czas, kcal)] – licznik od 0, przy każdym posiłku szybko odlicza w górę."""
    adds = sorted((t, k) for t, k in adds if start <= t < end)
    if not adds:
        return None
    lines, t, val, n = ["ffconcat version 1.0"], 0.0, 0, 0
    blank = work / "lic_pusty.png"
    Image.new("RGBA", (LW, LH), (0, 0, 0, 0)).save(blank)

    def put(png, a, b):
        nonlocal t
        if b - a > 0.005:
            lines.extend([f"file '{png}'", f"duration {b - a:.3f}"])
            t = b

    put(blank, 0.0, start)
    cur = work / "lic_start.png"; draw_counter(0, goal, cur)   # osobna nazwa – lic_0 to pierwsza klatka odliczania
    for at, k in adds:
        put(cur, t, at)
        steps = 14
        for i in range(1, steps + 1):
            v = round(val + k * (1 - (1 - i / steps) ** 3))
            png = work / f"lic_{n}.png"; n += 1
            draw_counter(v, goal, png, hot=True)
            put(png, t, t + 0.045)
        val += k
        cur = work / f"lic_{n}.png"; n += 1
        draw_counter(val, goal, cur)
    put(cur, t, end)
    lines += [f"file '{blank}'", "duration 1.0", f"file '{blank}'"]
    cf = work / "licznik.txt"
    cf.write_text("\n".join(lines) + "\n")
    print(f"Licznik kalorii: {len(adds)} posiłków, razem {val} kcal", flush=True)
    return cf


def draw_meal_card(meal, out):
    """Karta posiłku (jasna, w stylu aplikacji): nazwa, kcal na zielono, produkty z gramaturą, paski makro. Zwraca (x, y) na ekranie."""
    cw, pad = 900, 48
    items = [i for i in (meal.get("items") or []) if i.get("name")][:9]
    rh = 54 if len(items) <= 5 else 46 if len(items) <= 7 else 40   # wszystkie produkty – przy dłuższej liście mniejsze wiersze
    ch = pad + 64 + 26 + len(items) * rh + 30 + 100 + pad - 10
    img = Image.new("RGBA", (cw + 80, ch + 80), (0, 0, 0, 0))
    sh = Image.new("RGBA", img.size, (0, 0, 0, 0))
    ImageDraw.Draw(sh).rounded_rectangle([40, 52, 40 + cw, 52 + ch], 40, fill=(0, 0, 0, 120))
    img.alpha_composite(sh.filter(ImageFilter.GaussianBlur(22)))
    d = ImageDraw.Draw(img)
    x0, y0 = 40, 40
    d.rounded_rectangle([x0, y0, x0 + cw, y0 + ch], 40, fill=(255, 255, 255, 244))
    y = y0 + pad
    d.text((x0 + pad, y + 54), str(meal.get("name") or "Posiłek"), font=font(58, 800), fill=(25, 25, 25), anchor="ls")
    d.text((x0 + cw - pad, y + 54), f"{int(meal.get('kcal') or 0)} kcal", font=font(58, 900), fill=(40, 170, 90), anchor="rs")
    y += 64 + 26
    fi, fq = font(36 if rh == 54 else 31 if rh == 46 else 28, 500), font(30 if rh == 54 else 27 if rh == 46 else 25, 500)
    for it in items:
        prawa = (f"{it.get('qty')} · " if it.get("qty") else "") + f"{int(it.get('kcal') or 0)} kcal"
        wq = d.textlength(prawa, font=fq)
        name = str(it["name"])
        while d.textlength(name, font=fi) > cw - 2 * pad - wq - 30 and len(name) > 4:
            name = name[:-2]
        if name != str(it["name"]):
            name = name.rstrip(" …") + "…"
        d.text((x0 + pad, y + rh - 16), name, font=fi, fill=(50, 50, 50), anchor="ls")
        d.text((x0 + cw - pad, y + rh - 16), prawa, font=fq, fill=(135, 135, 135), anchor="rs")
        y += rh
    y += 30
    kc = max(1.0, float(meal.get("kcal") or 0))
    tw = (cw - 2 * pad - 2 * 30) / 3
    for k, (lab, key, mn, col) in enumerate([("Białko", "p", 4, (90, 190, 120)), ("Węgle", "c", 4, (240, 180, 50)), ("Tłuszcze", "f", 9, (90, 150, 240))]):
        tx = x0 + pad + k * (tw + 30)
        v = int(meal.get(key) or 0)
        d.text((tx, y + 34), f"{lab} {v} g", font=font(32, 700), fill=(60, 60, 60), anchor="ls")
        d.rounded_rectangle([tx, y + 58, tx + tw, y + 80], 11, fill=(230, 230, 230))
        frac = min(1.0, v * mn / kc)   # udział kalorii z tego makro w posiłku
        if frac > 0.02:
            d.rounded_rectangle([tx, y + 58, tx + max(22, tw * frac), y + 80], 11, fill=col)
    img.save(out)
    return (W - img.width) // 2, max(140, NAPISY_Y - 175 - img.height)   # nad napisami – napisy lecą dalej, nie znikają pod kartą


def draw_pomiary_png(p, out, frac=1.0, stany=None):
    """Karta z pomiarami ciała (z pomiary.json): ciemna, 2 kolumny obwodów, dzień serii u góry. frac<1 = liczby w trakcie odliczania."""
    rows = [(k, v) for k, v in (p.get("wymiary") or {}).items() if v not in (None, "")][:10]
    cw, pad, rh = 920, 40, 84
    ch = pad + 70 + 40 + ((len(rows) + 1) // 2) * (rh + 12) + 50 + pad
    img = Image.new("RGBA", (cw + 80, ch + 80), (0, 0, 0, 0))
    sh = Image.new("RGBA", img.size, (0, 0, 0, 0))
    ImageDraw.Draw(sh).rounded_rectangle([40, 52, 40 + cw, 52 + ch], 44, fill=(0, 0, 0, 140))
    img.alpha_composite(sh.filter(ImageFilter.GaussianBlur(22)))
    d = ImageDraw.Draw(img)
    x0, y0 = 40, 40
    d.rounded_rectangle([x0, y0, x0 + cw, y0 + ch], 44, fill=(16, 18, 28, 225), outline=(123, 224, 168, 150), width=3)
    y = y0 + pad
    d.text((x0 + pad, y + 56), str(p.get("tytul") or "Pomiary"), font=font(62, 800), fill=(255, 255, 255), anchor="ls")
    if p.get("dzien"):
        d.text((x0 + cw - pad, y + 52), str(p["dzien"]), font=font(36, 700), fill=(123, 224, 168), anchor="rs")
    y += 70
    if p.get("podtytul"):
        d.text((x0 + pad, y + 24), str(p["podtytul"]), font=font(32, 500), fill=(200, 200, 210), anchor="ls")
    y += 40
    kw = (cw - 2 * pad - 24) / 2
    for i, (k, v) in enumerate(rows):
        cx = x0 + pad + (i % 2) * (kw + 24)
        cy = y + (i // 2) * (rh + 12)
        wj, frac, bl = stany[i] if stany else (1.0, frac, 0.0)   # wjazd wiersza 0..1, odliczanie 0..1, zielony błysk 0..1
        if wj <= 0:
            continue
        rw = Image.new("RGBA", img.size, (0, 0, 0, 0)); d = ImageDraw.Draw(rw)
        g = int(20 + 70 * bl)
        d.rounded_rectangle([cx, cy, cx + kw, cy + rh], 22, fill=(int(255 - 180 * bl), 255, int(255 - 120 * bl), g))
        d.text((cx + 24, cy + rh / 2 + 13), str(k), font=font(36, 600), fill=(225, 225, 232), anchor="ls")
        try:
            fv = float(str(v).replace(",", "."))
            num = (f"{fv * frac:.1f}" if fv % 1 else str(round(fv * frac))).replace(".", ",")
        except ValueError:
            num = str(v)
        fu = font(26, 600)
        wu = d.textlength(" cm", font=fu)
        d.text((cx + kw - 24 - wu, cy + rh / 2 + 15), num, font=font(48, 800), fill=(255, 255, 255), anchor="rs")
        d.text((cx + kw - 24, cy + rh / 2 + 15), " cm", font=fu, fill=(170, 170, 180), anchor="rs")
        if wj < 1:   # wiersz wjeżdża z boku (parzyste z lewej, nieparzyste z prawej) i się pojawia
            rw = ImageChops.multiply(rw, Image.new("RGBA", rw.size, (255, 255, 255, int(255 * wj))))
            rw = rw.transform(rw.size, Image.AFFINE, (1, 0, (-1 if i % 2 == 0 else 1) * 60 * (1 - wj), 0, 1, 0))
        img.alpha_composite(rw)
        d = ImageDraw.Draw(img)
    if p.get("stopka") and (not stany or stany[-1][1] >= 1):
        d.text((x0 + cw / 2, y0 + ch - pad + 4), str(p["stopka"]), font=font(30, 500), fill=(180, 180, 190), anchor="ms")
    if out:
        img.save(out)
    return img


def pomiary_klatki(p, sd, sekundy, fps=30):
    """Animacja karty pomiarów: wyskok z obrotem, wiersze wjeżdżają po kolei z liczbami odliczanymi w górę i zielonym
    błyskiem, na końcu karta odpływa w górę. Klatki RGBA (z marginesem na obrót) → sd/k_%03d.png."""
    ease = lambda x: 1 - (1 - max(0.0, min(1.0, x))) ** 3
    n_r = len([v for v in (p.get("wymiary") or {}).values() if v not in (None, "")][:10])
    M = 90
    for k in range(int(sekundy * fps)):
        t = k / fps
        st = []
        for i in range(n_r):
            t0 = 0.55 + i * 0.17
            fl = (t - t0 - 0.65) / 0.5
            st.append((ease((t - t0) / 0.35), ease((t - t0) / 0.65), (1 - abs(2 * fl - 1)) if 0 < fl < 1 else 0.0))
        card = draw_pomiary_png(p, None, stany=st)
        cv = Image.new("RGBA", (card.width + 2 * M, card.height + 2 * M), (0, 0, 0, 0))
        x = (t - 0.0) / 0.55   # wyskok: sprężyście, z lekkim obrotem
        sc = 0.4 + 0.6 * (1 + 2.2 * (x - 1) ** 3 + 1.2 * (x - 1) ** 2) if x < 1 else 1.0
        rot = -4 * (1 - ease(x))
        al = ease(x / 0.6)
        wy = ease((t - (sekundy - 0.45)) / 0.4)   # odpływa w górę i znika
        sc *= 1 - 0.08 * wy; al *= 1 - wy
        if al > 0.01:
            c2 = card.resize((max(1, int(card.width * sc)), max(1, int(card.height * sc))), Image.BICUBIC).rotate(rot, Image.BICUBIC, expand=True)
            if al < 1:
                c2.putalpha(c2.getchannel("A").point(lambda v: int(v * al)))
            cv.alpha_composite(c2, ((cv.width - c2.width) // 2, (cv.height - c2.height) // 2 - int(50 * wy)))
        cv.save(sd / f"k_{k:03d}.png", compress_level=1)
    return str(sd / "k_%03d.png")


def koniec_job(nxt, png, work):
    shutil.copy(FONT_PATH, work / "font_tytul.ttf")
    return {"png": str(png), "dx": 0, "dy": 0, "job": {
        "comp": "Koniec", "out": str(work / "koniec.mov"),
        "props": {"width": W, "height": H, "seconds": KONIEC_SECONDS, "font": "font_tytul.ttf", "next": nxt}}}


def draw_koniec_png(nxt, out):
    img = Image.new("RGBA", (W, H), (8, 8, 10, 150))
    d = ImageDraw.Draw(img)
    d.text((W / 2, 780), "JUTRO", font=font(36, 700), fill=(255, 255, 255, 200), anchor="mm")
    t = f"Dzień {nxt}" if nxt else "Kolejny dzień"
    f = font(100, 900)
    tw = d.textlength(t, font=f)
    d.rounded_rectangle([W / 2 - tw / 2 - 42, 850, W / 2 + tw / 2 + 42, 990], 22, fill="white")
    d.text((W / 2, 922), t, font=f, fill=(17, 17, 17), anchor="mm")
    c = "Obserwuj, żeby nie przegapić"
    fc_ = font(44, 800)
    cw_ = d.textlength(c, font=fc_)
    d.rounded_rectangle([W / 2 - cw_ / 2 - 42, 1060, W / 2 + cw_ / 2 + 42, 1150], 45, fill=YELLOW)
    d.text((W / 2, 1106), c, font=fc_, fill=(255, 255, 255), anchor="mm")
    img.save(out)


def make_sfx(work):
    """Krótkie efekty dźwiękowe generowane na miejscu (bez plików z internetu): „pop” karty, „pyk” licznika, „tik” liczenia kcal."""
    wh, pop, tik = work / "sfx_whoosh.wav", work / "sfx_pop.wav", work / "sfx_tik.wav"
    run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "aevalsrc='0.9*sin(2*PI*(180+700*exp(-t*35))*t)*exp(-t*28)':d=0.18:s=44100",
         "-af", "volume=0.30", "-ar", "44100", "-ac", "2", str(wh)])   # „pop” – karta wyskakuje
    run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "aevalsrc='0.6*sin(2*PI*2600*t)*exp(-t*350)':d=0.03:s=44100",
         "-af", "volume=0.16", "-ar", "44100", "-ac", "2", str(tik)])   # „tik” – liczą się kalorie
    run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=1150:duration=0.09",
         "-af", "afade=t=out:st=0.0:d=0.09,volume=0.30", "-ar", "44100", "-ac", "2", str(pop)])
    return wh, pop, tik


def summary_job(d, png, work):
    shutil.copy(FONT_PATH, work / "font_tytul.ttf")
    return {"png": str(png), "dx": 0, "dy": 0, "job": {
        "comp": "Podsumowanie", "out": str(work / "podsumowanie.mov"),
        "props": {"width": W, "height": H, "seconds": PODSUMOWANIE_SECONDS, "font": "font_tytul.ttf",
                  "cta": "Obserwuj – jutro kolejny dzień", **d}}}


def load_summary(day):
    """podsumowanie.json (zapisuje go zrob_dzien.py z danych dziennika)."""
    try:
        d = json.loads((day / "podsumowanie.json").read_text(encoding="utf-8"))
        if int(d.get("kcal") or 0) <= 0:
            return None
        return {"label": str(d.get("label") or "DZIEŃ"), "kcal": int(d["kcal"]), "goal": d.get("goal"),
                "p": int(d.get("p") or 0), "c": int(d.get("c") or 0), "fat": int(d.get("f") or 0),
                "gp": d.get("gp"), "gc": d.get("gc"), "gf": d.get("gf"), "train": bool(d.get("train")), "karty": d.get("karty") or {}, "src": d.get("src") or "",
                "licznik": {k: int(v) for k, v in (d.get("licznik") or {}).items() if v}}
    except Exception:
        return None


# ---------------------------------------------------------------------------
# WIDEO
# ---------------------------------------------------------------------------
def auto_kolor(video, transfer, dur):
    """Analiza kilku klatek: lekkie wyrównanie jasności i balansu bieli (gray-world, tylko połowa różnicy)."""
    try:
        from PIL import ImageStat
        hdr = ""
        if transfer in ("arib-std-b67", "smpte2084"):
            hdr = ("zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,"
                   "tonemap=tonemap=hable:desat=0,zscale=t=bt709:m=bt709:r=tv,format=yuv420p,")
        rs, gs, bs, sds = [], [], [], []
        for frac in (0.2, 0.5, 0.8):
            r = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{dur*frac:.2f}", "-i", str(video), "-frames:v", "1",
                                "-vf", f"scale=96:-2,{hdr}format=rgb24", "-f", "rawvideo", "-"],
                               capture_output=True, timeout=60)
            if not r.stdout:
                continue
            n = len(r.stdout) // 3
            w = 96; h = n // w
            img = Image.frombytes("RGB", (w, h), r.stdout[:w * h * 3])
            st_ = ImageStat.Stat(img); m = st_.mean
            rs.append(m[0]); gs.append(m[1]); bs.append(m[2])
            sds.append(ImageStat.Stat(img.convert("L")).stddev[0] / 255)
        if not rs:
            return ""
        R, G, B = (sum(x) / len(x) / 255 for x in (rs, gs, bs))
        Y = 0.2126 * R + 0.7152 * G + 0.0722 * B
        cl = lambda v, a, b: max(a, min(b, v))
        f = []
        # jednolite kolory: każdy klip ciągniemy do tej samej jasności, kontrastu i bieli (75% różnicy, z limitami)
        jas = cl((0.46 - Y) * 0.75, -0.08, 0.09) if abs(Y - 0.46) > 0.025 else 0.0
        try:
            from PIL import ImageStat as _IS
            sd = sum(sds) / len(sds) if sds else 0.22
        except Exception:
            sd = 0.22
        kon = cl(1 + (0.22 - sd) / 0.22 * 0.5, 0.92, 1.12) if abs(sd - 0.22) > 0.02 else 1.0
        if jas or kon != 1.0:
            f.append(f"eq=brightness={jas:.3f}:contrast={kon:.3f}")
        gr = cl(1 + (G / max(R, 1e-3) - 1) * 0.7, 0.9, 1.06)   # mniej korygujemy czerwień – jedzenie ma być ciepłe
        gb = cl(1 + (G / max(B, 1e-3) - 1) * 0.55, 0.9, 1.04)   # ciepłe światło w domu zostaje ciepłe
        if abs(gr - 1) > 0.01 or abs(gb - 1) > 0.01:
            f.append(f"colorchannelmixer=rr={gr:.3f}:bb={gb:.3f}")
        if Y < 0.34:   # ciemny klip (wieczór przy lampie): mniej szumu i trochę ciepła, żeby jedzenie nie było szare
            f.append("hqdn3d=2.5:2:5:4,colorbalance=rm=0.03:gm=0.005:bm=-0.03")
        return ("," + ",".join(f)) if f else ""
    except Exception as e:
        print(f"auto_kolor: {e}", file=sys.stderr)
        return ""


def _klatka_jpg(video, t, hdr):
    r = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{max(0.0, t):.2f}", "-i", str(video), "-frames:v", "1",
                        "-vf", f"scale=360:-2,{hdr}format=yuvj420p", "-q:v", "5", "-f", "mjpeg", "-"],
                       capture_output=True, timeout=60)
    return r.stdout


def okno_bez_ruchu(v, dl, wariant=0):
    """Fragment pozowania, który zaczyna się i kończy w momencie bez ruchu (trzymana poza), a nie w połowie przejścia."""
    from PIL import ImageChops, ImageStat
    dur = probe(v)[0]
    if dur <= dl + 0.2:
        return 0.0, dur
    try:
        r = subprocess.run(["ffmpeg", "-v", "error", "-i", str(v), "-vf", "fps=10,scale=32:56,format=gray",
                            "-f", "rawvideo", "-"], capture_output=True, timeout=180)
        fr = [Image.frombytes("L", (32, 56), r.stdout[k:k + 32 * 56]) for k in range(0, len(r.stdout) - 32 * 56 + 1, 32 * 56)]
        d = [0.0] + [ImageStat.Stat(ImageChops.difference(fr[k], fr[k - 1])).mean[0] for k in range(1, len(fr))]
        sm = [sum(d[max(0, k - 2):k + 3]) / len(d[max(0, k - 2):k + 3]) for k in range(len(d))]
        L = int(round(dl * 10))
        koszt = lambda s0: sm[s0] + 1.3 * sm[min(len(sm) - 1, s0 + L - 1)] + 0.02 * abs(s0 + L / 2 - len(sm) / 2)
        okna = []          # najlepsze okna, które na siebie nie nachodzą – przy kolejnym użyciu nagrania inna poza
        for s0 in sorted(range(0, max(1, len(sm) - L)), key=koszt):
            if all(abs(s0 - o) >= L * 0.8 for o in okna):
                okna.append(s0)
            if len(okna) >= 6:
                break
        dobre = [o for o in okna if koszt(o) <= koszt(okna[0]) * 4 + 2.0]
        dobre = dobre if len(dobre) >= 3 else okna[:3]   # zawsze kilka różnych fragmentów nagrania do wyboru
        a = dobre[wariant % len(dobre)] / 10
        return a, min(dur, a + dl)
    except Exception:
        a = max(0.0, dur / 2 - dl / 2)
        return a, min(dur, a + dl)


def wybierz_hook(plan, day, n, licz, dl=TITLE_SECONDS, forma_start=False, losowy=False):
    """Hook pod tytułem: najładniejszy posiłek wg AI; gdy żaden nie jest ładny – pozowanie,
    a po HOOK_MAX_POZ pozowaniach z rzędu klip z siłowni.
    Zwraca (plik, start, koniec, źródło) albo None (tytuł zostaje na pierwszym klipie)."""
    import base64, urllib.request
    pozy = Path(os.environ.get("MONTAZ_POZY", "") or "/nonexistent")
    wszystkie = sorted(f for f in pozy.glob("*") if f.suffix.lower() in VIDEO_EXT) if pozy.is_dir() and HOOK_Z_DZIENNIKA else []
    pozy_l = [f for f in wszystkie if not f.name.startswith("silka_")]
    silka_l = [f for f in wszystkie if f.name.startswith("silka_")]
    hist_f = pozy / "historia_hookow.json"
    try:
        hist = json.loads(hist_f.read_text(encoding="utf-8"))
    except Exception:
        hist = {}
    def zapisz(src):
        try:
            hist[str(n)] = src
            hist_f.write_text(json.dumps(dict(sorted(hist.items(), key=lambda x: int(x[0]))[-60:])), encoding="utf-8")
        except Exception:
            pass
    def ja():
        # mieszanie: losowo (stałe dla danego dnia), ok. 1/3 siłownia; ten sam rodzaj najwyżej 2 razy z rzędu
        import random
        ost = [hist.get(str(k)) for k in (n - 1, n - 2)]
        if ost[0] == ost[1] == "silownia":   # siłownia max 2 razy z rzędu; pozowanie może iść seriami
            chce_silke = False
        else:
            chce_silke = random.Random(n * 7919).random() < 0.2   # ok. 1 na 5 dni siłownia
        silka = bool(silka_l) and (not pozy_l or (HOOK_SILOWNIA and chce_silke))
        L = silka_l if silka else pozy_l
        src = "silownia" if silka else "pozowanie"
        uzyte = sum(1 for k, v in hist.items() if v == src and int(k) < n)
        v = L[uzyte % len(L)]
        a, b = okno_bez_ruchu(v, max(dl, HOOK_POZA_SECONDS), uzyte // len(L) + n)   # inny fragment nagrania każdego dnia
        zapisz(src)
        return v, a, b, src
    try:   # ujęcie formy na wstęp wybrane w Centrum (Edytuj klipy → Klipy na wstęp)
        _wp = (day / "wstep_poza.txt").read_text(encoding="utf-8").strip() if (day / "wstep_poza.txt").exists() else ""
        _vp = next((f for f in wszystkie if f.name == _wp), None)
        if _vp:
            a, b = okno_bez_ruchu(_vp, max(dl, HOOK_POZA_SECONDS), n)
            print(f"[hook] ujęcie na wstęp wybrane w Centrum: {_vp.name}", flush=True)
            return _vp, a, b, "silownia" if _vp.name.startswith("silka_") else "pozowanie"
    except Exception as e:
        print(f"[hook] wybrane ujęcie: {e}", flush=True)
    if forma_start and pozy_l:   # dzień 1/100 (konkurs Zjadai): forma startowa = najnowsze nagranie pozowania
        v = max(pozy_l, key=lambda f: f.stat().st_mtime)
        a, b = okno_bez_ruchu(v, max(dl, HOOK_POZA_SECONDS), 0)
        print(f"[hook] dzień 1/100 – forma startowa z {v.name}", flush=True)
        return v, a, b, "pozowanie"
    try:   # klip na wstęp wybrany ręcznie w Montażowni
        _hk = json.loads((day / "hook_klip.json").read_text(encoding="utf-8")).get("klip")
        _p = next((p for p in plan if p[0].name == _hk), None)
        if _p:
            v, _, keep = _p
            dur = probe(v)[0]
            kp = [(max(0.0, x), min(dur, y)) for x, y in (keep or [(0.0, dur)]) if min(dur, y) - max(0.0, x) > 0.5] or [(0.0, dur)]
            a, b = max(kp, key=lambda r: r[1] - r[0])
            st = a + max(0.0, (b - a) - dl) / 2
            print(f"[hook] klip wybrany ręcznie: {v.name}", flush=True)
            return v, st, min(dur, st + dl), "losowy"
    except Exception:
        pass
    if losowy and plan:   # „Spędź dzień z łysym”: wstęp = najpierw klip, gdzie nagrywasz siebie (przednia kamera), inaczej losowy (stały dla danego dnia)
        import random
        rng = random.Random(n * 131 + len(plan))
        def _przod(v):
            for f in (v.parent / f"orig_{v.name}.bak", v):   # klip z dogranym głosem: metadane z oryginału
                if not f.exists():
                    continue
                r = run(["ffprobe", "-v", "error", "-show_entries", "format_tags:stream_tags", "-of", "json", str(f)])
                try:
                    d = json.loads(r.stdout)
                    tags = dict(d.get("format", {}).get("tags", {}))
                    for s_ in d.get("streams", []):
                        tags.update(s_.get("tags", {}))
                except Exception:
                    continue
                if any("front" in str(x).lower() or "przedni" in str(x).lower() for x in tags.values()):
                    return True
            return False
        selfie = [i for i, p in enumerate(plan) if _przod(p[0])]
        i = rng.choice(selfie) if selfie else rng.randrange(len(plan))
        if selfie:
            print(f"[hook] klipy z przedniej kamery: {[plan[k][0].name for k in selfie]}", flush=True)
        v, _, keep = plan[i]
        dur = probe(v)[0]
        kp = [(max(0.0, x), min(dur, y)) for x, y in (keep or [(0.0, dur)]) if min(dur, y) - max(0.0, x) > 0.5] or [(0.0, dur)]
        a, b = max(kp, key=lambda r: r[1] - r[0])
        st = a + rng.random() * max(0.0, (b - a) - dl)
        print(f"[hook] losowy klip z dnia: {v.name} od {st:.1f}s", flush=True)
        return v, st, min(b, st + dl) if b - st >= dl else min(dur, st + dl), "losowy"
    if not HOOK_JEDZENIE and wszystkie:      # wstęp zawsze z Tobą: pozowanie, co 5. dzień siłownia
        return ja()
    if len(plan) < 2:
        return ja() if wszystkie else None
    if len(plan) < 2:
        return None
    # kandydaci: 3 klatki z końcowej części każdego klipu (tam zwykle gotowe danie)
    kand = []
    for i, (v, _, keep) in enumerate(plan):
        dur, _, tr = probe(v)
        kp = [(max(0.0, x), min(dur, y)) for x, y in (keep or [(0.0, dur)]) if min(dur, y) - max(0.0, x) > 0.5] or [(0.0, dur)]
        a, b = kp[-1]
        hdr = ("zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,tonemap=tonemap=hable:desat=0,"
               "zscale=t=bt709:m=bt709:r=tv,format=yuv420p,") if tr in ("arib-std-b67", "smpte2084") else ""
        for f in (0.35, 0.65, 0.92):
            t = a + (b - a) * f
            kand.append((i, t, a, b, _klatka_jpg(v, t, hdr)))
    kand = [k for k in kand if k[4]]
    wyb, ocena = None, None
    cache = day / "hook.json"
    sig = [p[0].name for p in plan]
    try:
        c = json.loads(cache.read_text(encoding="utf-8"))
        if c.get("sig") == sig:
            wyb = int(c["nr"]); ocena = c.get("ocena")
    except Exception:
        pass
    key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if wyb is None and key and kand:
        content = []
        for j, k in enumerate(kand):
            content += [{"type": "text", "text": f"Kadr {j}:"},
                        {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                                     "data": base64.b64encode(k[4]).decode()}}]
        content.append({"type": "text", "text":
            "To kadry z filmu „co jem w ciągu dnia na redukcji” (TikTok). Wybierz JEDEN kadr, który najlepiej zatrzyma "
            "scrollowanie jako pierwsza klatka: najbardziej apetyczne, gotowe danie, dobrze widoczne, ostre, ładne kolory "
            "i światło. Odrzuć kadry rozmazane, ciemne, z samym opakowaniem, gotowaniem bez efektu albo bez jedzenia. "
            "Oceń też uczciwie ten najlepszy kadr w skali 1-10 (10 = danie jak z reklamy, 5 = zwykłe, nic specjalnego, "
            "1 = nieapetyczne albo nic nie widać). "
            'Odpowiedz tylko JSON: {"kadr": NUMER, "ocena": LICZBA, "dlaczego": "krótko"}'})
        body = {"model": os.environ.get("MODEL_DEFAULT", "claude-sonnet-5"), "max_tokens": 3000, "thinking": {"type": "disabled"},
                "messages": [{"role": "user", "content": content}]}
        try:
            req = urllib.request.Request("https://api.anthropic.com/v1/messages", data=json.dumps(body).encode(),
                                         headers={"x-api-key": key, "anthropic-version": "2023-06-01",
                                                  "content-type": "application/json"})
            with urllib.request.urlopen(req, timeout=120) as r:
                res = json.loads(r.read().decode())
            txt = "".join(x.get("text", "") for x in res.get("content", []) if x.get("type") == "text")
            o = json.loads(txt[txt.find("{"):txt.rfind("}") + 1])
            wyb = int(o["kadr"])
            ocena = o.get("ocena")
            if not 0 <= wyb < len(kand):
                wyb = None
            else:
                print(f"[hook] AI: kadr {wyb}, ocena {ocena}/10 – {o.get('dlaczego', '')}", flush=True)
                cache.write_text(json.dumps({"sig": sig, "nr": wyb, "ocena": ocena}), encoding="utf-8")
        except Exception as e:
            print(f"[hook] AI pominięte ({e.__class__.__name__})", flush=True)
    try:
        slabe = ocena is not None and float(ocena) < HOOK_MIN_OCENA
    except Exception:
        slabe = False
    if slabe and wszystkie:      # nic ładnego do pokazania – zamiast jedzenia pozowanie (albo siłownia)
        print(f"[hook] jedzenie za słabe ({ocena}/10) – na start pozowanie/siłownia", flush=True)
        return ja()
    if wyb is not None and wyb < len(kand):
        i, t, a, b, _ = kand[wyb]
    else:   # bez AI: największy posiłek wg dziennika, a bez danych ostatni klip
        i = max(range(len(plan)), key=lambda x: licz.get(plan[x][0].name, 0)) if licz else len(plan) - 1
        dd = probe(plan[i][0])[0]
        a, b = ([(max(0.0, x), min(dd, y)) for x, y in (plan[i][2] or []) if min(dd, y) - max(0.0, x) > 0.5] or [(0.0, dd)])[-1]
        t = b - 0.3 - dl / 2
    zapisz("jedzenie")
    s0 = min(max(a, t - dl / 2), max(a, b - dl))
    if min(b, s0 + dl) - s0 < 0.5:
        return None
    if i == 0 and s0 < 1.0:
        return None          # najlepszy kadr to sam początek filmu – tytuł i tak leci na nim
    return plan[i][0], s0, min(b, s0 + dl), "jedzenie"


def przygotuj_glos(n, work, tryb=None, faza=None, day=None):
    """Twoje nagranie zdania z tytułem (rotacja po dniach): bez ciszy na początku/końcu, wyrównana głośność.
    Zwraca (plik wav, długość) albo None."""
    gd = Path(os.environ.get("MONTAZ_GLOS", "") or "/nonexistent")
    lista = sorted(f for f in gd.glob("glos_*") if not f.name.endswith((".part", ".txt"))) if gd.is_dir() else []
    if not lista:
        return None
    # nagrania specjalne (rozpoznane po tym, co mówisz) – tylko na swój dzień, poza zwykłą rotacją
    SPEC = {"ostatni": r"ostatni\w* dzie", "start": r"startow|przed startem|forma start"}
    def _txt(f):
        c = f.with_name(f.name + ".txt")
        if c.exists():
            return c.read_text(encoding="utf-8").strip()
        try:   # nowe nagranie: transkrypcja raz, zapamiętana obok
            sys.path.insert(0, str(Path(__file__).parent))
            import transkrybuj
            mp3 = work / (f.stem + "_spec.mp3")
            run(["ffmpeg", "-y", "-i", str(f), "-vn", "-ac", "1", "-b:a", "96k", str(mp3)])
            t = re.sub(r"\s+", " ", (transkrybuj.transcribe(mp3, transkrybuj.api_key()) or {}).get("text", "")).strip().rstrip(".!")
            if t:
                c.write_text(t, encoding="utf-8")
            return t
        except (SystemExit, Exception):
            return ""
    rodzaj = {f.name: next((k for k, r in SPEC.items() if re.search(r, _txt(f), re.I)), None) for f in lista}
    # świeże nagranie (ostatnie 36 h, jeszcze nieużyte w żadnym innym dniu) = nagrane pod ten dzień → ma pierwszeństwo,
    # także przed etapem serii i przed głosówką zapamiętaną przy poprzednim montażu tego dnia
    hf0 = gd / "historia_glosu.json"
    try:
        hist0 = json.loads(hf0.read_text(encoding="utf-8"))
    except Exception:
        hist0 = {}
    inne = {v for k, v in hist0.items() if k != str(n)}
    try:   # głosówka wybrana ręcznie w Centrum (Edytuj klipy → Głosówka na wstęp)
        _wyb = (day / "glos_wstep.txt").read_text(encoding="utf-8").strip() if day and (day / "glos_wstep.txt").exists() else ""
    except Exception:
        _wyb = ""
    _wf = next((f for f in lista if f.name == _wyb), None)
    if _wf:
        print(f"[hook] głosówka wybrana w Centrum: {_wf.name}", flush=True)
        lista, tryb = [_wf], "swieza"
    swieze = [] if _wf else None
    if swieze is None:
        swieze = [f for f in lista if not rodzaj[f.name] and f.name not in inne and time.time() - f.stat().st_mtime < 36 * 3600]
    if not _wf and not tryb and swieze:
        src = max(swieze, key=lambda f: f.stat().st_mtime)
        print(f"[hook] świeża głosówka pod ten dzień: {src.name}", flush=True)
        try:
            hist0[str(n)] = src.name
            hf0.write_text(json.dumps(dict(sorted(hist0.items(), key=lambda x: int(x[0]))[-90:])), encoding="utf-8")
        except Exception:
            pass
        lista = [src]; tryb = "swieza"
    if tryb == "swieza":
        pass
    elif tryb in SPEC:
        spec = [f for f in lista if rodzaj[f.name] == tryb]
        if not spec:
            print(f"[hook] brak nagrania „{tryb}” – zwykła głosówka", flush=True)
        lista = spec[-1:] or [f for f in lista if not rodzaj[f.name]] or lista
    else:
        lista = [f for f in lista if not rodzaj[f.name]] or lista
        if faza:   # etap serii (np. początki masy): tylko pasujące nagrania, nigdy stare z redukcji
            ok = lambda f, r: re.search(r, _txt(f), re.I) and not re.search(r"redukc", _txt(f), re.I)
            wsz = lista
            lista = [f for f in lista if ok(f, faza)] or [f for f in lista if ok(f, r"\bmas")] or \
                [f for f in wsz if not re.search(r"redukc", _txt(f) or "", re.I)]   # lepiej jakakolwiek głosówka niż cichy wstęp
            if not lista:
                print(f"[hook] brak głosówki do etapu ({faza}) – wstęp bez głosu", flush=True)
                return None
    # rotacja po historii: ten sam dzień = to samo nagranie (ponowny montaż), nowy dzień = najdawniej użyte,
    # nigdy to samo co dzień wcześniej (dawniej n % liczba nagrań – po dodaniu nagrania potrafiło się powtórzyć)
    hf = gd / "historia_glosu.json"
    try:
        hist = json.loads(hf.read_text(encoding="utf-8"))
    except Exception:
        hist = {}
    nazwy = [f.name for f in lista]
    if tryb:
        src = lista[-1]
    elif hist.get(str(n)) in nazwy:
        src = gd / hist[str(n)]
    else:
        ostatnio = {}
        for k, v in hist.items():
            if v in nazwy and int(k) < n:
                ostatnio[v] = max(ostatnio.get(v, -1), int(k))
        wczoraj = hist.get(str(n - 1))
        kand = [x for x in nazwy if x != wczoraj] or nazwy
        src = gd / min(kand, key=lambda x: (ostatnio.get(x, -1), nazwy.index(x)))
        try:
            hist[str(n)] = src.name
            hf.write_text(json.dumps(dict(sorted(hist.items(), key=lambda x: int(x[0]))[-90:])), encoding="utf-8")
        except Exception:
            pass
    out = work / "glos_hook.wav"
    # początek: tniemy do pierwszego słowa (szum/stuki przed nim też), koniec: łagodnie – ciche „wzrostu” zostaje
    hp = "highpass=f=75"   # dawniej 3× 110 Hz – głos brzmiał cienko, „jak z radia”
    try:    # próg względem najgłośniejszego miejsca nagrania (Twój głos) – szum i basy przed słowami są dużo ciszej
        vd = subprocess.run(["ffmpeg", "-hide_banner", "-i", str(src), "-vn", "-af", f"{hp},volumedetect", "-f", "null", "-"],
                            capture_output=True, text=True, timeout=120).stderr
        mx = float(re.search(r"max_volume:\s*(-?[\d.]+) dB", vd).group(1))
    except Exception:
        mx = 0.0
    poczatek = f"silenceremove=start_periods=1:start_threshold={mx - 15:.0f}dB:start_silence=0.08:detection=peak"
    # koniec względem głośności nagrania (ciche nagranie = ciche „wzrostu”) i z zapasem 0,4 s
    koniec = f"silenceremove=start_periods=1:start_threshold={mx - 45:.0f}dB:start_silence=0.25"
    try:
        run(["ffmpeg", "-y", "-i", str(src), "-vn", "-af",
             f"{hp},{poczatek},areverse,{koniec},areverse,afade=t=in:d=0.04,volume={-2 - mx:.1f}dB,"
             "acompressor=threshold=-20dB:ratio=1.8:attack=15:release=200:makeup=1.5,alimiter=limit=0.89,aresample=44100",
             "-ac", "2", "-t", "60", str(out)])   # specjalne (start masy, pomiary) bywają dłuższe – dawniej limit 20 s ucinał koniec
        dur = probe(out)[0]
        if dur > 1.0:   # koniec = ostatnie słowo z transkrypcji + 0,3 s (szuranie/szelest to nie mowa)
            try:
                sys.path.insert(0, str(Path(__file__).parent))
                import transkrybuj
                mp3 = work / "glos_hook_koniec.mp3"
                run(["ffmpeg", "-y", "-i", str(out), "-ac", "1", "-b:a", "96k", str(mp3)])
                ws = (transkrybuj.transcribe(mp3, transkrybuj.api_key()) or {}).get("words") or []
                _nh = lambda w: re.sub(r"[^a-z]", "", __import__("unicodedata").normalize("NFKD", str(w).lower().replace("ł", "l")).encode("ascii", "ignore").decode())
                while ws and _nh(ws[-1].get("word", "")) in ("dzieki", "dziekuje", "dziekujemy", "za", "uwage", "obejrzenie", "ogladanie", "napisy", ""):
                    ws.pop()   # „dziękuję za uwagę” wymyślone ze szurania na końcu
                ost = max((float(w.get("end", 0)) for w in ws if str(w.get("word", "")).strip()), default=0.0)
                if 1.0 < ost < dur - 0.4:
                    cut = work / "glos_hook_cut.wav"
                    k = ost + 0.3
                    run(["ffmpeg", "-y", "-i", str(out), "-t", f"{k:.2f}", "-af", f"afade=t=out:st={max(0.0, k - 0.15):.2f}:d=0.15", str(cut)])
                    out, dur = cut, probe(cut)[0]
                    print(f"[hook] głosówka do ostatniego słowa: {dur:.1f}s", flush=True)
            except (SystemExit, Exception) as e:
                print(f"[hook] koniec głosówki z transkrypcji nieznany ({e})", flush=True)
        if dur > 1.0:   # zapas: cisza/szum na końcu wg głośności
            try:
                sd = subprocess.run(["ffmpeg", "-hide_banner", "-i", str(out), "-af", "silencedetect=noise=-30dB:d=0.4",
                                     "-f", "null", "-"], capture_output=True, text=True, timeout=60).stderr
                st = [float(x) for x in re.findall(r"silence_start: ([\d.]+)", sd)]
                en = [float(x) for x in re.findall(r"silence_end: ([\d.]+)", sd)]
                # ostatnia cisza trwa do końca pliku (nowy ffmpeg i tak wypisuje jej silence_end – równy długości pliku)
                if st and st[-1] > 1.0 and (len(en) < len(st) or en[-1] >= dur - 0.1):
                    koniec_mowy = st[-1] + 0.3
                    if koniec_mowy < dur - 0.2:
                        cut = work / "glos_hook_cut.wav"
                        run(["ffmpeg", "-y", "-i", str(out), "-t", f"{koniec_mowy:.2f}", "-af", "afade=t=out:st="
                             f"{max(0.0, koniec_mowy - 0.15):.2f}:d=0.15", str(cut)])
                        out, dur = cut, probe(cut)[0]
                        print(f"[hook] głosówka przycięta do końca mowy: {dur:.1f}s", flush=True)
            except Exception:
                pass
        return (out, dur, src.name, src) if dur > 0.3 else None
    except (SystemExit, Exception) as e:
        print(f"[hook] głos pominięty ({e.__class__.__name__})", flush=True)
        return None


def tekst_glosu(glos):
    """Co mówisz w nagraniu głosu (Whisper/Groq) – zapamiętane obok nagrania, liczone raz."""
    out, _, _, src = glos
    cache = src.with_name(src.name + ".txt")
    if cache.exists():
        return cache.read_text(encoding="utf-8").strip()
    try:
        sys.path.insert(0, str(Path(__file__).parent))
        import transkrybuj
        mp3 = out.with_suffix(".mp3")
        run(["ffmpeg", "-y", "-i", str(out), "-ac", "1", "-b:a", "96k", str(mp3)])
        res = transkrybuj.transcribe(mp3, transkrybuj.api_key())
        t = re.sub(r"\s+", " ", (res or {}).get("text", "")).strip().rstrip(".!")
        t = re.sub(r"(\d+)\s*(centymetr\w*)", r"\1 cm", t, flags=re.I)
        if t:
            cache.write_text(t, encoding="utf-8")
        return t
    except (SystemExit, Exception) as e:
        print(f"[hook] tekst głosu nieznany ({e})", flush=True)
        return ""


_LICZ = [  # rdzenie polskich liczebników (każdy przypadek), od najdłuższych
    ("dziewięćset", 900), ("osiemset", 800), ("siedemset", 700), ("sześćset", 600), ("pięćset", 500),
    ("czterysta", 400), ("czterech set", 400), ("trzysta", 300), ("trzystu", 300), ("dwieście", 200), ("dwustu", 200),
    ("stu", 100), ("sto", 100),
    ("dziewięćdziesi", 90), ("osiemdziesi", 80), ("siedemdziesi", 70), ("sześćdziesi", 60), ("pięćdziesi", 50),
    ("czterdzie", 40), ("trzydzie", 30), ("dwudzie", 20), ("dwadzieścia", 20),
    ("dziewiętna", 19), ("osiemna", 18), ("siedemna", 17), ("szesna", 16), ("piętna", 15), ("czterna", 14),
    ("trzyna", 13), ("dwana", 12), ("jedena", 11), ("dziesię", 10), ("dziesi", 10),
    ("dziewię", 9), ("ośmi", 8), ("osiem", 8), ("siedm", 7), ("siedem", 7), ("sześ", 6), ("pięci", 5), ("pięć", 5),
    ("czter", 4), ("trzy", 3), ("trzech", 3), ("dw", 2), ("jedn", 1)]


def _slowo_liczba(w):
    w = w.lower()
    for rdzen, v in _LICZ:
        if w.startswith(rdzen):
            return v
    return None


def liczby_slowne(t):
    """„przy stu sześćdziesięciu trzech centymetrach” -> „przy 163 cm” (rozpoznawanie mowy pisze liczby słownie)."""
    w, out, k = t.split(), [], 0
    while k < len(w):
        j, suma = k, 0
        while j < len(w) and _slowo_liczba(w[j].strip(",.")) is not None:
            suma += _slowo_liczba(w[j].strip(",.")); j += 1
        if j > k and (j - k >= 2 or (j < len(w) and re.match(r"(?i)centymetr|cm|kilo|kg|kcal|kalori|dni|dzień", w[j]))):
            out.append(str(suma)); k = j
        else:
            out.append(w[k]); k += 1
    t = " ".join(out)
    return re.sub(r"(?i)(\d+)\s*centymetr\w*", r"\1 cm", t)


def tytul_z_glosu(title, tekst):
    """„Dzień N” + to, co mówisz w nagraniu, w 2 wyrównanych linijkach (tylko gdy tytuł jest domyślny)."""
    tekst = re.sub(r"[\(\[][^\)\]]*[\)\]]", "", tekst or "").strip(" .,!")   # bez „(śmiech)”, „[muzyka]” itp.
    # Whisper lubi dopisać zmyślone zakończenie („Dziękuję za obejrzenie”, „Napisy stworzone przez…”) – zostaje tylko zdanie z tytułem
    tekst = re.sub(r"(?i)[.!?…]?\s*(dzięki|dziękuję|napisy|subskryb|zapraszam|do zobaczenia|amara).*$", "", tekst).strip(" .,!")
    if len(tekst) > 90 and re.search(r"[.!?]", tekst):
        tekst = re.split(r"[.!?]", tekst)[0].strip(" .,!")
    if not tekst or len(title) < 2 or len(tekst) > 90:
        print(f"[hook] tytuł bez zmian (tekst głosu: {tekst!r})", flush=True)
        return title
    # tylko domyślny tytuł (nowy „Tyle jem…” albo stary „… dzień N / 2100 kcal / dzień treningowy”) – własny zostaje
    dom = lambda l: bool(re.match(r"^(tyle jem|jem co chcę|edycja świąteczna$|wracam do formy|100 dni na masie$|pierwszy tydzień$|w domu przed świętami$|wracam do liczenia kcal$|\d[\d\s]*kcal$|dzień (nie)?treningowy$|przy \d+ ?cm( wzrostu)?$)", l.strip().lower()))
    if not all(dom(l) for l in title[1:]):
        return title
    m = re.search(r"dzie[nń]\s*(\d+)", title[0], re.I)
    title = [f"Dzień {m.group(1)}" if m else title[0]] + title[1:]
    tekst = liczby_slowne(tekst)
    tekst = re.sub(r"(\d+ ?cm)(?! wzrostu)", r"\1 wzrostu", tekst)     # „163 cm wzrostu”
    tekst = re.sub(r"(\d+) (cm|kg|kcal|zł)", "\\1\u00a0\\2", tekst)     # „163 cm” nigdy nie rozdzielone
    tekst = re.sub(r"\b(przy|na|w|i|z|o|do) ", "\\1\u00a0", tekst)          # krótkie słowo nie zostaje samo na końcu linijki
    w = tekst.split(" ")
    for n_l in (2, 3):        # linijki do ~22 znaków, żeby paski mieściły się na ekranie
        lines, cur = [], []
        cel = len(tekst) / n_l
        for x in w:
            if cur and (len(" ".join(cur + [x])) > 22 or (len(" ".join(cur)) >= cel and len(lines) < n_l - 1)):
                lines.append(" ".join(cur)); cur = []
            cur.append(x)
        lines.append(" ".join(cur))
        if len(lines) <= n_l and all(len(l) <= 24 for l in lines):
            break
    lines = [l.replace("\u00a0", " ") for l in lines]
    lines[0] = lines[0][:1].upper() + lines[0][1:]
    return [title[0]] + lines


_LUFS = {}


def lufs(path):
    """Zmierzona głośność nagrania (LUFS, jak w TikToku/YouTube). None = cisza/brak dźwięku."""
    k = str(path)
    if k not in _LUFS:
        try:
            r = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", k, "-vn", "-af", "ebur128", "-f", "null", "-"],
                               capture_output=True, text=True, timeout=300).stderr
            v = float(re.findall(r"I:\s*(-?[\d.]+) LUFS", r)[-1])
            _LUFS[k] = v if v > -60 else None
        except Exception:
            _LUFS[k] = None
    return _LUFS[k]


def glosnosc_reczna(video):
    """Głośność klipu/głosówki ustawiona ręcznie w edytorze (dB, „gv” w przyciecia.json) – dodawana po wyrównaniu."""
    try:
        c = json.loads((Path(video).parent / "przyciecia.json").read_text(encoding="utf-8")).get(Path(video).name) or {}
        return max(-15.0, min(30.0, float(c.get("gv") or 0)))
    except Exception:
        return 0.0


def wyrownaj_db(path, maks_plus=14.0):
    """Ile dB dodać/odjąć, żeby nagranie miało GLOSNOSC_LUFS (z limitem, żeby nie pompować szumu)."""
    v = lufs(path)
    return 0.0 if v is None else max(-12.0, min(maks_plus, GLOSNOSC_LUFS - v))


def dolej_glos(seg, glos, tlo, work):
    """Głos na wierzch hooka; oryginalny dźwięk ujęcia (siłownia) zostaje cicho w tle (tlo = głośność, 0 = cisza)."""
    out = work / "seg_hook_glos.mp4"
    run(["ffmpeg", "-y", "-i", str(seg), "-i", str(glos), "-filter_complex",
         f"[0:a]volume={tlo}[t];[1:a]volume={wyrownaj_db(glos) + HOOK_GLOS_DB:.1f}dB,adelay=60|60,apad[g];[t][g]amix=inputs=2:duration=first:normalize=0[a]",
         "-map", "0:v", "-map", "[a]", "-c:v", "copy", "-c:a", "aac", "-b:a", "256k", "-ar", "44100", str(out)])
    return out


def base_filter(transfer, auto=""):
    """Skalowanie do 1080x1920 (wypełnienie + przycięcie). HDR z iPhone'a -> SDR."""
    hdr = ""
    if transfer in ("arib-std-b67", "smpte2084"):
        hdr = ("zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,"
               "tonemap=tonemap=hable:desat=0,zscale=t=bt709:m=bt709:r=tv,format=yuv420p,")
    # najpierw 30 kl./s i 1080x1920, dopiero potem HDR→SDR – iPhone nagrywa 4K/60, a przeliczanie HDR na pełnych 4K/60
    # (liczby zmiennoprzecinkowe) było główną przyczyną ~40-minutowego montażu; obraz praktycznie bez różnicy
    return (f"fps={FPS},scale={W}:{H}:force_original_aspect_ratio=increase:flags=lanczos,"
            f"crop={W}:{H},setsar=1,{hdr}unsharp=5:5:{SHARPEN}:5:5:0{auto if KOLORY else ''}"
            + (",eq=contrast=1.06:saturation=1.16,curves=all='0/0 0.8/0.79 1/0.96',colorbalance=rm=0.025:bm=-0.025:rh=0.015:bh=-0.02" if KOLORY else ""))


def render_segment(video, shots, title_png, workdir, idx, keep=None, tail=0.0, mute=False):
    """Z pamięcią: klip, którego nic nie zmieniło (plik, cięcia, karty, głośność, ustawienia), nie jest renderowany drugi raz –
    poprawka jednego klipu = renderuje się tylko on (reszta z pamięci)."""
    import hashlib, inspect
    _sig = podpis_pliku
    try:
        cfg = {k: v for k, v in globals().items() if k.isupper() and isinstance(v, (int, float, str, bool))}
        key = hashlib.sha1(json.dumps([
            _sig(video), [[_sig(y) for y in (sh if isinstance(sh, (list, tuple)) else [sh])] for sh in (shots or [])],
            _sig(title_png) if title_png else None, keep, round(float(tail), 3), mute, glosnosc_reczna(video),
            (Path(video).parent / f"orig_{Path(video).name}.bak").exists(), cfg,
            hashlib.sha1(inspect.getsource(_render_segment_raw).encode()).hexdigest()], default=str, sort_keys=True).encode()).hexdigest()[:16]
        cdir = Path(video).parent / ".seg_cache"
        cf, cj = cdir / f"{key}.mp4", cdir / f"{key}.json"
        if cf.exists() and cj.exists():
            meta = json.loads(cj.read_text())
            out = Path(workdir) / f"seg_{idx:03d}_c.mp4"
            shutil.copy(cf, out)
            print(f"[segment] {Path(video).name}: bez zmian – z pamięci", flush=True)
            return (out, meta["d"], meta["speed"], [tuple(x) for x in meta["keep"]] if meta["keep"] else meta["keep"], meta["src_dur"], meta["card_at"])
    except Exception as e:
        print("[segment] pamięć:", e, flush=True)
        cf = None
    res = _render_segment_raw(video, shots, title_png, workdir, idx, keep, tail, mute)
    try:
        if cf is not None:
            cdir.mkdir(exist_ok=True)
            shutil.copy(res[0], cf)
            cj.write_text(json.dumps({"d": res[1], "speed": res[2], "keep": res[3], "src_dur": res[4], "card_at": res[5]}))
            stare = sorted(cdir.glob("*.mp4"), key=lambda q: q.stat().st_mtime)
            for q in stare[:-80]:   # pamięć ostatnich ~80 kawałków
                q.unlink(missing_ok=True); q.with_suffix(".json").unlink(missing_ok=True)
    except Exception as e:
        print("[segment] zapis pamięci:", e, flush=True)
    return res


def _render_segment_raw(video, shots, title_png, workdir, idx, keep=None, tail=0.0, mute=False):
    dur, has_audio, transfer = probe(video)
    has_audio = has_audio and not mute
    src_dur = dur
    pre = []                                   # filtry wycinające fragmenty (jeśli są)
    vsrc, asrc = "0:v", "0:a"
    if keep:
        keep = [(max(0.0, a), min(dur, b)) for a, b in keep if min(dur, b) - max(0.0, a) > 0.05]
        if not keep:
            sys.exit(f"{video.name}: po wycięciu nic nie zostało")
        k = len(keep)
        use_audio = has_audio and CLIP_SOUND_VOLUME > 0
        pre.append(f"[0:v]split={k}" + "".join(f"[vs{i}]" for i in range(k)))
        if use_audio:
            pre.append(f"[0:a]asplit={k}" + "".join(f"[as{i}]" for i in range(k)))
        for i, (a, b) in enumerate(keep):
            pre.append(f"[vs{i}]trim=start={a:.3f}:end={b:.3f},setpts=PTS-STARTPTS[vt{i}]")
            if use_audio:
                fo = max(0.0, b - a - 0.03)    # krótkie wyciszenie na cięciu = brak trzasków
                pre.append(f"[as{i}]atrim=start={a:.3f}:end={b:.3f},asetpts=PTS-STARTPTS,"
                           f"afade=t=in:d=0.03,afade=t=out:st={fo:.3f}:d=0.03[at{i}]")
        pairs = "".join(f"[vt{i}]" + (f"[at{i}]" if use_audio else "") for i in range(k))
        pre.append(f"{pairs}concat=n={k}:v=1:a={1 if use_audio else 0}[vc]" + ("[ac]" if use_audio else ""))
        vsrc, asrc = "vc", "ac"
        dur = sum(b - a for a, b in keep)
    glos_dograny = (video.parent / f"orig_{video.name}.bak").exists()   # głos nagrany w Montażowni: bez przyspieszania i bez drugiego odszumiania
    speed = SPEEDUP if dur > SPEEDUP_ABOVE and not glos_dograny else 1.0   # dłuższe klipy -> przyspieszenie
    dur = dur / speed
    need = len(shots) * SHOT_SECONDS
    extra = max(0.0, need + 0.8 - dur) + tail  # za krótki klip / podsumowanie -> zamrożenie ostatniej klatki
    total = dur + extra

    inputs = ["-i", str(video)]
    fc = pre + [f"[{vsrc}]" + (f"setpts=PTS/{speed}," if speed != 1.0 else "") + base_filter(transfer, auto_kolor(video, transfer, src_dur))
          + (f",tpad=stop_mode=clone:stop_duration={extra:.3f}" if extra > 0 else "")
          + "[v0]"]
    last, n = "v0", 1
    if keep and len(keep) > 1 and ZOOM_NA_CIECIACH > 1.0:
        # co drugi fragment po cięciu lekko przybliżony – cięcie wygląda na zamierzone
        zw, zh = int(W * ZOOM_NA_CIECIACH) // 2 * 2, int(H * ZOOM_NA_CIECIACH) // 2 * 2
        t, wins = 0.0, []
        for i, (a, b) in enumerate(keep):
            if i % 2:
                wins.append(f"between(t,{t:.3f},{t + (b - a) / speed - 0.001:.3f})")
            t += (b - a) / speed
        fc.append(f"[v0]split[za][zb];[zb]scale={zw}:{zh}:flags=bicubic,crop={W}:{H}[zc];"
                  f"[za][zc]overlay=0:0:enable='{'+'.join(wins)}'[vz]")
        last = "vz"

    if title_png:
        an = overlay_input(title_png, 0.0, 0, 0, n, last)
        if an:
            inputs += an[0]; fc += an[1]
        else:
            inputs += ["-loop", "1", "-t", f"{total:.3f}", "-i", str(title_png)]
            fc.append(f"[{last}][{n}:v]overlay=0:0:enable='lte(t,{TITLE_SECONDS})'[v{n}]")
        last, n = f"v{n}", n + 1

    start = total - need - tail
    for png, (x, y) in shots:
        s, e = start, start + SHOT_SECONDS
        an = overlay_input(png, s, x, y, n, last, slide=True)
        if an:
            inputs += an[0]; fc += an[1]
        else:
            inputs += ["-loop", "1", "-t", f"{total:.3f}", "-i", str(png)]
            fc.append(f"[{n}:v]format=rgba,fade=t=in:st={s:.3f}:d=0.2:alpha=1[s{n}]")
            if KARTA_Z_GORY:
                hh = Image.open(png).size[1]
                fc.append(f"[{last}][s{n}]overlay=x={x}:y={_wjazd_y(y, hh, s, e)}:enable='between(t,{s:.3f},{e:.3f})'[v{n}]")
            else:
                fc.append(f"[{last}][s{n}]overlay=x={_wjazd_x(x, s)}:y={y}:enable='between(t,{s:.3f},{e:.3f})'[v{n}]")
        last, n = f"v{n}", n + 1
        start = e

    # audio: dźwięk klipu (albo cisza), zawsze stereo 44.1k - żeby dało się skleić
    if has_audio and CLIP_SOUND_VOLUME > 0:
        tempo = f"atempo={speed}," if speed != 1.0 else ""   # szybciej, ale bez zmiany wysokości głosu
        fc.append(f"[{asrc}]{tempo}{(GLOS_DOGRANY if glos_dograny else GLOS_CZYSTY) if CZYSTY_GLOS else ''}volume={CLIP_SOUND_VOLUME},volume={wyrownaj_db(video, 20.0 if glos_dograny else 14.0) + glosnosc_reczna(video):.1f}dB,"
                  f"{'alimiter=limit=0.95,' if CZYSTY_GLOS else ''}aformat=sample_rates=44100:"
                  f"channel_layouts=stereo,apad[a]")
        amap = "[a]"
    else:
        inputs += ["-f", "lavfi", "-t", f"{total:.3f}",
                   "-i", "anullsrc=channel_layout=stereo:sample_rate=44100"]
        amap = f"{n}:a"

    out = workdir / f"seg_{idx:03d}.mp4"
    run(["ffmpeg", "-y", "-threads", "0", *inputs,
         "-filter_complex", ";".join(fc),
         "-map", f"[{last}]", "-map", amap, "-t", f"{total:.3f}",
         "-c:v", "libx264", "-preset", "ultrafast", "-crf", "10", "-pix_fmt", "yuv420p",
         "-c:a", "aac", "-b:a", "256k", "-ar", "44100", "-ac", "2", str(out)])
    return out, total, speed, keep, src_dur, total - need - tail


def draw_dzien(n, tot, out):
    """„DZIEŃ 3 / 100” + kreska postępu na półprzezroczystym ciemnym tle (czytelne na jasnej ścianie i na jedzeniu)."""
    f1, f2 = font(66, 900), font(42, 700)
    t1, t2 = f"DZIEŃ {n}", f" / {tot}"
    w1 = int(f1.getlength(t1)); w2 = int(f2.getlength(t2))
    bw = max(w1 + w2, 300); px, py = 28, 20
    Wd, Hd = bw + 2 * px, 66 + 30 + 2 * py
    img = Image.new("RGBA", (Wd + 24, Hd + 24), (0, 0, 0, 0))
    sh = Image.new("RGBA", img.size, (0, 0, 0, 0)); ImageDraw.Draw(sh).rounded_rectangle([12, 16, 12 + Wd, 16 + Hd], 26, fill=(0, 0, 0, 90))
    img.alpha_composite(sh.filter(ImageFilter.GaussianBlur(8)))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([12, 12, 12 + Wd, 12 + Hd], 26, fill=(10, 10, 12, 165))
    x0, y0 = 12 + px, 12 + py
    d.text((x0, y0 + 58), t1, font=f1, fill="white", anchor="ls")
    d.text((x0 + w1, y0 + 58), t2, font=f2, fill=(255, 255, 255, 190), anchor="ls")
    y = y0 + 78
    d.rounded_rectangle([x0, y, x0 + bw, y + 11], 5, fill=(255, 255, 255, 70))
    d.rounded_rectangle([x0, y, x0 + max(11, int(bw * min(1, n / tot))), y + 11], 5, fill=(143, 120, 255, 255))
    img.save(out)


def finalize(segments, total, workdir, music, out_path, captions=None, summary_png=None, counter=None,
             koniec_png=None, sfx=(), dzien=None, wykres=None, przejscia=(), plusy=(), d_end=None):
    lst = workdir / "lista.txt"
    lst.write_text("".join(f"file '{s}'\n" for s in segments))
    joined = workdir / "polaczone.mp4"
    run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", str(joined)])

    inputs, fc, last, n = ["-i", str(joined)], [], "0:v", 1
    if przejscia:   # „drgnięcie” na cięciu: obraz podskakuje w pionie z rozmyciem ruchu (~0,16 s, czas filmu bez zmian)
        e1 = "+".join(f"between(t,{t - 0.08:.3f},{t:.3f})" for t in przejscia)
        e2 = "+".join(f"between(t,{t:.3f},{t + 0.09:.3f})" for t in przejscia)
        fc.append(f"[0:v]split=3[pa][pb][pd];"
                  f"[pb]crop=iw:ih*0.92:0:ih*0.08,scale=iw:ih/0.92,gblur=sigma=0.5:sigmaV=38:steps=2,setsar=1[pc];"
                  f"[pd]crop=iw:ih*0.93:0:0,scale=iw:ih/0.93,gblur=sigma=0.5:sigmaV=30:steps=2,setsar=1[pe];"
                  f"[pa][pc]overlay=0:0:enable='{e1}'[sw0];[sw0][pe]overlay=0:0:enable='{e2}'[sw]")
        last = "sw"
    if captions:
        inputs += ["-f", "concat", "-safe", "0", "-i", str(captions)]
        fc.append(f"[{last}][{n}:v]overlay=0:{NAPISY_Y - 160}:eof_action=pass[c{n}]")
        last, n = f"c{n}", n + 1
    if counter:
        inputs += ["-f", "concat", "-safe", "0", "-i", str(counter)]
        fc.append(f"[{last}][{n}:v]overlay={W - LW - 10}:{LICZNIK_Y}:eof_action=pass[c{n}]")
        last, n = f"c{n}", n + 1
    for k_i, (t, k) in enumerate(plusy or ()):   # „+812”: wyskakuje nad kartą, chwilę stoi i wlatuje w licznik kcal
        pp = workdir / f"plus_{k_i}.png"
        pw = draw_plus(k, pp)
        x0, y0 = (W - pw) / 2, 250
        x1, y1 = W - LW / 2 - pw / 2 - 10, LICZNIK_Y + 40
        q = f"clip((t-{t + 0.35:.3f})/0.38,0,1)"
        inputs += ["-loop", "1", "-t", f"{t + 1.2:.3f}", "-i", str(pp)]
        fc.append(f"[{n}:v]format=rgba,fade=t=in:st={t:.3f}:d=0.12:alpha=1,fade=t=out:st={t + 0.62:.3f}:d=0.12:alpha=1[pl{n}]")
        fc.append(f"[{last}][pl{n}]overlay=x='{x0:.0f}+({x1 - x0:.0f})*pow({q},2)':y='{y0}+({y1 - y0:.0f})*pow({q},2)-40*(1-clip((t-{t:.3f})/0.2,0,1))':"
                  f"enable='between(t,{t:.3f},{t + 0.75:.3f})'[c{n}]")
        last, n = f"c{n}", n + 1
    if ZNAK:   # mały podpis @bartuchno w lewym górnym rogu (do podsumowania)
        zp = workdir / "znak.png"; draw_znak(zp)
        zend = d_end if d_end else total
        inputs += ["-loop", "1", "-t", f"{total:.3f}", "-i", str(zp)]
        fc.append(f"[{last}][{n}:v]overlay=36:150:enable='between(t,0.8,{zend:.3f})'[c{n}]")
        last, n = f"c{n}", n + 1
    if LOGO_START:   # logo na start: wskakuje, stoi chwilę, znika
        lp = workdir / "logo.png"; draw_logo(lp)
        lw_, lh_ = Image.open(lp).size
        inputs += ["-loop", "1", "-t", "1.0", "-i", str(lp)]
        fc.append(f"[{n}:v]format=rgba,scale=w='{lw_}*(0.7+0.3*min(1,t/0.12))':h=-1:eval=frame,"
                  f"fade=t=out:st=0.55:d=0.15:alpha=1[lg{n}]")
        fc.append(f"[{last}][lg{n}]overlay=x='(W-w)/2':y='(H-h)/2-120':enable='lte(t,0.7)':eof_action=pass[c{n}]")
        last, n = f"c{n}", n + 1
    if dzien:   # licznik dni: po tytule, do podsumowania
        dpng, d0, d1 = dzien
        inputs += ["-loop", "1", "-t", f"{total:.3f}", "-i", str(dpng)]
        fc.append(f"[{n}:v]format=rgba,fade=t=in:st={d0:.3f}:d=0.35:alpha=1,fade=t=out:st={max(d0, d1 - 0.3):.3f}:d=0.3:alpha=1[dz{n}]")
        fc.append(f"[{last}][dz{n}]overlay=22:138:enable='between(t,{d0:.3f},{d1:.3f})'[c{n}]")
        last, n = f"c{n}", n + 1
    if wykres:   # zrzut z aplikacji wagi: przyciemnione tło + karta rozwija się (przed podsumowaniem)
        wmov, wx, wy, w0, w1 = wykres
        fc.append(f"[{last}]drawbox=x=0:y=0:w=iw:h=ih:color=black@0.5:t=fill:enable='between(t,{w0:.3f},{w1:.3f})'[wd{n}]")
        inputs += ["-i", wmov]
        fc.append(f"[{n}:v]setpts=PTS+{w0:.3f}/TB[wg{n}]")
        fc.append(f"[wd{n}][wg{n}]overlay={wx}:{wy}:eof_action=pass[c{n}]")
        last, n = f"c{n}", n + 1
    if summary_png:
        st = max(0.0, total - PODSUMOWANIE_SECONDS - (KONIEC_SECONDS if koniec_png else 0))
        a = ANIM.get(str(summary_png))
        if a:
            inputs += ["-i", a[0]]
            fc.append(f"[{n}:v]setpts=PTS+{st:.3f}/TB[q{n}]")
            fc.append(f"[{last}][q{n}]overlay=0:0:eof_action=pass[c{n}]")
        else:
            inputs += ["-loop", "1", "-t", f"{total:.3f}", "-i", str(summary_png)]
            fc.append(f"[{n}:v]format=rgba,fade=t=in:st={st:.3f}:d=0.25:alpha=1[q{n}]")
            fc.append(f"[{last}][q{n}]overlay=0:0:enable='gte(t,{st:.3f})'[c{n}]")
        last, n = f"c{n}", n + 1
    if koniec_png:
        st = max(0.0, total - KONIEC_SECONDS)
        a = ANIM.get(str(koniec_png))
        if a:
            inputs += ["-i", a[0]]
            fc.append(f"[{n}:v]setpts=PTS+{st:.3f}/TB[q{n}]")
            fc.append(f"[{last}][q{n}]overlay=0:0:eof_action=pass[c{n}]")
        else:
            inputs += ["-loop", "1", "-t", f"{total:.3f}", "-i", str(koniec_png)]
            fc.append(f"[{n}:v]format=rgba,fade=t=in:st={st:.3f}:d=0.2:alpha=1[q{n}]")
            fc.append(f"[{last}][q{n}]overlay=0:0:enable='gte(t,{st:.3f})'[c{n}]")
        last, n = f"c{n}", n + 1
    if PASEK_POSTEPU:
        inputs += ["-f", "lavfi", "-i", f"color=c=0x8F78FF:s={W}x10:r={FPS}:d={total + 1:.3f}"]
        fc.append(f"[{last}]drawbox=x=0:y=0:w=iw:h=10:color=black@0.35:t=fill[pb{n}]")
        fc.append(f"[pb{n}][{n}:v]overlay=x='-w+w*t/{total:.3f}':y=0:shortest=1[c{n}]")
        last, n = f"c{n}", n + 1

    fw = Image.open(workdir / "follow.png").width
    lw = Image.open(workdir / "like.png").width
    f_start = max(0.0, total - FOLLOW_SECONDS - LIKE_SECONDS)
    l_start = total - LIKE_SECONDS
    for png, st, en, x in ([(workdir / "follow.png", f_start, l_start, W - fw - 50),
                            (workdir / "like.png", l_start, total, W - lw - 50)] if NAKLEJKI else []):
        a = ANIM.get(str(png))
        if a:
            inputs += ["-i", a[0]]
            fc += [f"[{n}:v]setpts=PTS+{st:.3f}/TB[p{n}]",
                   f"[{last}][p{n}]overlay={x + a[1]}:{230 + a[2]}:eof_action=pass[c{n}]"]
        else:
            inputs += ["-loop", "1", "-t", f"{total:.3f}", "-i", str(png)]
            fc.append(f"[{last}][{n}:v]overlay={x}:230:enable='between(t,{st:.3f},{en:.3f})'[c{n}]")
        last, n = f"c{n}", n + 1
    if ZAPETLENIE and total > 6:   # koniec płynnie przechodzi w pierwszą klatkę – film „bez szwu” się zapętla
        first = workdir / "pierwsza_klatka.png"
        run(["ffmpeg", "-y", "-v", "error", "-i", str(joined), "-frames:v", "1", str(first)])
        if first.exists():
            st = total - ZAPETLENIE
            inputs += ["-loop", "1", "-t", f"{total:.3f}", "-i", str(first)]
            fc.append(f"[{n}:v]format=rgba,fade=t=in:st={st:.3f}:d={ZAPETLENIE - 0.05:.3f}:alpha=1[lp{n}]")
            fc.append(f"[{last}][lp{n}]overlay=0:0:enable='gte(t,{st:.3f})'[c{n}]")
            last, n = f"c{n}", n + 1
    fc.append(f"[{last}]null[v]")
    if music and Path(music).exists():
        inputs += ["-stream_loop", "-1", "-i", str(music)]
        fc.append(f"[{n}:a]volume={MUSIC_VOLUME},aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=stereo,"
                  f"afade=t=out:st={max(0, total - 1.5):.3f}:d=1.5[m0]")
        if MUSIC_DUCKING:
            # głos steruje przyciszaniem muzyki (sidechain) - gdy mówisz, muzyka schodzi w dół
            fc.append("[0:a]aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=stereo,"
                      "asplit=2[voice][key]")
            fc.append("[m0][key]sidechaincompress=threshold=0.02:ratio=10:attack=15:release=400[m]")
            voice = "[voice]"
        else:
            fc.append("[m0]anull[m]")
            voice = "[0:a]"
        # czysta suma głos + muzyka (bez przyciszania głosu) - działa tak samo w każdej wersji ffmpeg
        fc.append(f"{voice}[m]amerge=inputs=2,pan=stereo|c0=c0+c2|c1=c1+c3[a]")
        amap = "[a]"
        n += 1
    else:
        amap = "0:a"
    if sfx:      # efekty dźwiękowe: [(czas, plik)]
        labels = []
        for k, (t, f) in enumerate(sfx):
            inputs += ["-i", str(f)]
            ms = int(max(0, t) * 1000)
            fc.append(f"[{n}:a]aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=stereo,"
                      f"adelay={ms}|{ms}[sx{k}]")
            labels.append(f"[sx{k}]"); n += 1
        base = amap if amap.startswith("[") else f"[{amap}]"
        fc.append(f"{base}aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=stereo[ab]")
        fc.append(f"[ab]{''.join(labels)}amix=inputs={len(labels) + 1}:duration=first:normalize=0[asfx]")
        amap = "[asfx]"

    run(["ffmpeg", "-y", "-threads", "0", *inputs, "-filter_complex", ";".join(fc),
         "-map", "[v]", "-map", amap, "-t", f"{total:.3f}",
         "-c:v", "libx264", "-preset", "fast", "-crf", str(FINAL_CRF), "-profile:v", "high",
         "-pix_fmt", "yuv420p", "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709",
         "-c:a", "aac", "-b:a", "256k", "-movflags", "+faststart", str(out_path)])


# ---------------------------------------------------------------------------
def parse_cuts(opts, line):
    """od=3.2  do=20  wytnij=8.1-10.4  (wytnij można podać kilka razy albo po przecinku).
    Zwraca listę fragmentów DO ZOSTAWIENIA [(start, koniec), ...] albo None."""
    if not opts:
        return None
    start, end, cuts = 0.0, 1e9, []
    try:
        for o in opts:
            k, v = o.split("=", 1)
            k = k.lower()
            if k == "od":
                start = float(v.replace(",", "."))
            elif k == "do":
                end = float(v.replace(",", "."))
            elif k == "wytnij":
                for part in v.split(";"):
                    for rng in part.split(","):
                        a, b = rng.split("-")
                        cuts.append((float(a), float(b)))
            else:
                raise ValueError(k)
    except ValueError:
        sys.exit(f"kolejnosc.txt: nie rozumiem linijki: {line.strip()}")
    keep, cur = [], start
    for a, b in sorted(cuts):
        if b <= cur or a >= end:
            continue
        if a > cur:
            keep.append((cur, a))
        cur = max(cur, b)
    if cur < end:
        keep.append((cur, end))
    return keep


def main():
    ap = argparse.ArgumentParser(description="Montuje daily film jedzeniowy z folderu dnia.")
    ap.add_argument("folder", help="folder dnia, np. DailyContent/dzien_20")
    ap.add_argument("--muzyka", default=str(DEFAULT_MUSIC), help="plik muzyki (mp3/wav)")
    ap.add_argument("--bez-muzyki", action="store_true", help="bez muzyki (dodasz dźwięk w TikToku)")
    ap.add_argument("--tytul", default=None, help="tytuł, linijki rozdzielone znakiem |  (zamiast opis.txt)")
    ap.add_argument("--nazwa", default=None, help="nazwa pliku wynikowego bez .mp4 (domyślnie nazwa folderu)")
    args = ap.parse_args()

    day = Path(args.folder).resolve()
    global ANIM_CACHE
    ANIM_CACHE = day / ".anim_cache"
    if not day.is_dir():
        sys.exit(f"Nie ma folderu: {day}")

    # karta z pomiarami ciała (pomiary.png z centrum) – nie jest zrzutem posiłku, idzie na wstęp na ujęcie formy
    pomiary = next((p for p in sorted(day.iterdir()) if p.stem.lower().startswith("pomiary") and p.suffix.lower() in IMAGE_EXT), None)
    pomiary_seq = None
    if pomiary is None and (day / "pomiary.json").exists():   # liczby z centrum → karta rysowana tutaj, z rosnącymi liczbami
        try:
            pj = json.loads((day / "pomiary.json").read_text(encoding="utf-8"))
            sd = day / ".pomiary_klatki"
            shutil.rmtree(sd, ignore_errors=True); sd.mkdir()
            pomiary_seq = pomiary_klatki(pj, sd, KARTA_POMIARY_S + 0.45)
            pomiary = sd / "k_000.png"
        except Exception as e:
            print(f"[pomiary] karta nie wyszła ({e})", flush=True)
    files = sorted([p for p in day.iterdir() if p != pomiary and p.suffix.lower() in VIDEO_EXT | IMAGE_EXT
                    and not p.name.startswith(".")], key=natural_key)
    if not any(p.suffix.lower() in VIDEO_EXT for p in files):
        sys.exit("W folderze nie ma żadnych klipów wideo.")

    kolejnosc = day / "kolejnosc.txt"
    if kolejnosc.exists():
        # ręczna kolejność: każda linijka = klip, a po nim (opcjonalnie) jego zrzut(y), np.
        #   IMG_5168.MOV IMG_5189.PNG
        #   IMG_5177.MOV
        plan = []
        for line in kolejnosc.read_text(encoding="utf-8").splitlines():
            try:
                tokens = shlex.split(line, comments=True)   # nazwy ze spacjami w cudzysłowie
            except ValueError:
                sys.exit(f"kolejnosc.txt: zła linijka: {line.strip()}")
            if not tokens:
                continue
            names = [t for t in tokens if "=" not in t]
            opts = [t for t in tokens if "=" in t]
            paths = [day / n for n in names]
            missing = [p.name for p in paths if not p.exists()]
            if missing:
                sys.exit(f"kolejnosc.txt: nie ma pliku {', '.join(missing)}")
            plan.append([paths[0], paths[1:], parse_cuts(opts, line)])
        files = []
    else:
        plan = []

    # zrzut ekranu -> doklejony do ostatniego klipu przed nim
    pending = []
    for p in files:
        if p.suffix.lower() in VIDEO_EXT:
            plan.append([p, pending, None])
            pending = []
        elif plan:
            plan[-1][1].append(p)
        else:
            pending.append(p)          # zrzut przed pierwszym klipem -> do pierwszego klipu

    opis = day / "opis.txt"
    if args.tytul:
        title = [l.strip() for l in args.tytul.split("|") if l.strip()]
    elif opis.exists():
        title = [l.strip() for l in opis.read_text(encoding="utf-8").splitlines() if l.strip()]
    else:
        title = [day.name.replace("_", " ").capitalize()]

    work = Path(tempfile.mkdtemp(prefix="montuj_"))
    try:
        m_n0 = re.search(r"dzie[nń]\s*(\d+)", " ".join(title), re.I)
        globals()["DZIEN_NR"] = int(m_n0.group(1)) if m_n0 else None   # numer dnia w liczniku kcal
        import datetime as _dt
        _t = " ".join(title).lower() if title else ""
        forma_start = ("100 dni na masie" in _t and bool(re.match(r"dzie[nń] 1$", (title[0] if title else "").strip(), re.I))) or \
            ("redukcji" in _t and _dt.date(2026, 12, 11) <= _dt.date.today() <= _dt.date(2026, 12, 12))   # ostatni film z redukcji (10.12) też
        _tryb = ("ostatni" if "redukcji" in _t else "start") if forma_start else None
        if _tryb == "ostatni":   # film z 10.12: ostatni dzień redukcji
            title = [title[0], "Ostatni dzień redukcji", "jutro start masy"]
        _faza = (r"wr[oó]ci\w* do formy|po [śs]wi[aą]t|obżarst|obzarst" if "powrót do formy" in _t
                 else r"zjad|kruszyn|ca[lł]y dzie[nń] jedzenia|dzie[nń] jedzenia" if ("kruszynki" in _t or "co zjadłem" in _t) else r"sp[eę]d[zź]|z [lł]ysym|ze mn[aą] dzie" if "spędź" in _t else r"początk|pierwsz" if "pierwszy tydzień" in _t else r"przed święt|rodzin" if "przed świętami" in _t
                 else r"święt" if "świąteczna" in _t else r"liczeni|po święt" if "liczenia" in _t
                 else r"^(?!.*(początk|pierwsz|święt|liczeni)).*\bmas" if "masie" in _t else None)
        glos = przygotuj_glos(int(m_n0.group(1)) if m_n0 else 0, work, tryb=_tryb, faza=_faza, day=day) if HOOK_NA_START else None
        # „przy 163 cm” -> „przy 163 cm wzrostu” (starszy domyślny tytuł), także gdy przepisanie głosu się nie uda
        title = [re.sub(r"^(przy \d+ ?cm)$", r"\1 wzrostu", l.strip(), flags=re.I) for l in title]
        if glos and _tryb:   # start masy / ostatni dzień: tytuł zostaje ustawiony, a nie z długiej wypowiedzi
            globals()["TITLE_SECONDS"] = min(7.5, max(TITLE_SECONDS, glos[1] + 0.5))
        elif glos:   # tytuł zostaje na ekranie, dopóki mówisz zdanie
            globals()["TITLE_SECONDS"] = min(7.5, max(TITLE_SECONDS, glos[1] + 0.5))   # + chwila na doczytanie
            tg = tekst_glosu(glos)
            print(f"[hook] tekst głosu: {tg!r}", flush=True)
            nowy = tytul_z_glosu(title, tg)
            if nowy != title:
                print(f"[hook] tytuł z głosu: {' / '.join(nowy)}", flush=True)
                title = nowy
        badge = None   # seria 100 dni: żółta plakietka nad tytułem + „Dzień N / 100”
        try:
            _nb = re.fullmatch(r"\s*dzie[nń]\s*(\d+)(?:\s*/\s*100)?(?:\s+masy)?\s*", title[0] if title else "", re.I)
            if PLAKIETKA and _nb and _dt.date.today() >= _dt.date(2026, 12, 11) and int(_nb.group(1)) <= 100:
                badge = PLAKIETKA
                title = [f"Dzień {int(_nb.group(1))} / 100"] + list(title[1:])
        except Exception as e:
            print(f"plakietka: {e}", flush=True)
        title_png = work / "tytul.png"
        draw_title_png(title, title_png, badge)
        draw_pill("FOLLOW", "check", work / "follow.png")
        draw_pill("LIKE", "heart", work / "like.png")
        prepared_all = []
        zj_src = {}   # PNG karty z Zjadai -> wycięta karta (animacja z rosnącymi liczbami)
        for i, (video, shots, keep) in enumerate(plan):
            prepared = []
            for j, s in enumerate(shots):
                png = work / f"shot_{i}_{j}.png"
                prepared.append((png, prepare_screenshot(s, png)))
                if Path(s).name.startswith(".zj_"):
                    zj_src[str(png)] = s
            prepared_all.append(prepared)
        summary = load_summary(day)
        try:   # zrzut głównego ekranu Zjadai zastępuje zwykłe podsumowanie
            zj = json.loads((day / "zjadai_podsumowanie.json").read_text(encoding="utf-8"))
            if not (day / zj["plik"]).exists():
                zj = None
        except Exception:
            zj = None
        if zj:
            summary = dict(summary or {"label": "DZIEŃ", "train": False, "karty": {}, "src": "zjadai", "licznik": {}},
                           kcal=zj["kcal"], goal=zj["cel"], p=zj["p"], c=zj["c"], fat=zj["f"], gp=zj["gp"], gc=zj["gc"], gf=zj["gf"])
        wykres = None
        try:
            _wg = json.loads((day / "waga_zrzut.json").read_text(encoding="utf-8"))
            if WYKRES_WAGI and (day / _wg["plik"]).exists() and not os.environ.get("MONTAZ_BEZ_ANIMACJI"):
                import karta_anim
                _wi = Image.open(day / _wg["plik"])
                _ww = int(min(880, 1250 * _wi.width / _wi.height))
                _mov = karta_anim.render(day / _wg["plik"], work / "waga_wykres.mov", WAGA_SECONDS, _ww, 40, 40, None)
                if _mov:
                    _cw, _ch = _ww + 80, int(_wi.height * _ww / _wi.width) + 80
                    wykres = [_mov, (W - _cw) // 2, max(140, (H - _ch) // 2 - 80)]
                    print("[waga] wykres ze zrzutu z aplikacji wagi", flush=True)
        except FileNotFoundError:
            pass
        except Exception as e:
            print(f"[waga] pominięty ({e})", flush=True)
        summary_png = None
        if summary:
            summary_png = work / "podsumowanie.png"
            draw_summary_png(summary, summary_png)
            if KARTY_Z_DZIENNIKA or summary.get("src") == "fitatu":   # karty posiłków z danych (Fitatu) zamiast screenów
                try:
                    _kr = json.loads((day / "karty_reczne.json").read_text(encoding="utf-8"))
                except Exception:
                    _kr = {}
                for i, (video, shots, keep) in enumerate(plan):
                    meal = summary["karty"].get(video.name)
                    if video.name in _kr:   # w edytorze ustawione ręcznie (też „bez karty”) – bez karty z danych
                        meal = None
                    if meal and not shots:   # wgrany zrzut (np. z Zjadai) ma pierwszeństwo przed kartą z danych
                        png = work / f"karta_dz_{i}_dane.png"
                        prepared_all[i] = [(png, draw_meal_card(meal, png))]
        m_n = re.search(r"dzie[nń]\s*(\d+)", " ".join(title), re.I)
        koniec_png = None
        if KONIEC_SECONDS > 0:
            koniec_png = work / "koniec.png"
            draw_koniec_png(int(m_n.group(1)) + 1 if m_n else None, koniec_png)
        try:
            trans = json.loads((day / "transkrypcja.json").read_text(encoding="utf-8")) if NAPISY else {}
        except Exception:
            trans = {}
        _kon = {}
        try:   # posiłki i produkty z dziennika + nazwy z Zjadai – podpowiedź dla AI przy poprawianiu przekręconych nazw
            for _vn, _m in ((summary or {}).get("karty") or {}).items():
                _kon[_vn] = [_m.get("name")] + [it.get("name") for it in (_m.get("items") or [])]
            _zj = json.loads((day / "zjadai.json").read_text(encoding="utf-8"))
            _kon["_zjadai"] = [w.get("nazwa") for v in _zj.values() for w in v]
        except Exception:
            pass
        trans = ai_fix_words(trans, day, _kon)
        trans = user_subs(trans, day)
        trans = clean_words(trans)
        trans = user_subs(trans, day, tylko_dzien=True)   # drugi raz: ręczne poprawki z centrum widzą napisy już po czyszczeniu (cyfry itp.)
        trans = napisy_reczne(trans, day)
        for _v, _s, _k in plan:   # czas słów dopasowany do prawdziwego dźwięku klipu (napisy równo z głosem)
            if (trans.get(_v.name) or {}).get("words"):
                wyrownaj_czas(_v, trans[_v.name]["words"])
        try:   # dokładnie te napisy, które są na filmie – do ręcznej edycji w centrum
            (day / "napisy_final.json").write_text(json.dumps({n: " ".join(_clean(w["word"]) for w in v.get("words", []) if _clean(str(w.get("word", ""))))
                                                               for n, v in trans.items()}, ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass
        jobs = [title_job(title, title_png, work, badge)]
        if summary and not zj:
            jobs.append(summary_job(dict(summary, cta=(f"Jutro dzień {int(m_n0.group(1)) + 1} · obserwuj, żeby nie przegapić" if m_n0
                                                       else "Obserwuj, żeby nie przegapić jutra")), summary_png, work))
        if koniec_png:
            jobs.append(koniec_job(int(m_n.group(1)) + 1 if m_n else None, koniec_png, work))
        jobs += [anim_job(png, SHOT_SECONDS, "karta", work) for pr in prepared_all for png, _ in pr if str(png) not in zj_src]
        if NAKLEJKI:
            jobs += [anim_job(work / "follow.png", FOLLOW_SECONDS, "naklejka", work),
                     anim_job(work / "like.png", LIKE_SECONDS, "naklejka", work)]
        animate(jobs, work)
        if zj_src and not os.environ.get("MONTAZ_BEZ_ANIMACJI"):   # karty z Zjadai: rozwijanie linia po linii + rosnące kcal i makro
            try:
                import karta_anim
                zinfo = {}
                try:
                    for v in json.loads((day / "zjadai.json").read_text(encoding="utf-8")).values():
                        for e in v if isinstance(v, list) else []:
                            zinfo[e.get("plik")] = e
                except Exception:
                    pass
                print("Animacje kart z Zjadai…", flush=True)
                for png, src in zj_src.items():
                    _o = work / (Path(png).stem + "_zj.mov")
                    mov = z_pamieci(["karta_zj", podpis_pliku(src), SHOT_SECONDS, SHOT_WIDTH, SHOT_CORNER, zinfo.get(Path(src).name),
                                     podpis_pliku(Path(karta_anim.__file__))], _o,
                                    lambda src=src, _o=_o: karta_anim.render(src, _o, SHOT_SECONDS, SHOT_WIDTH, SHOT_CORNER, 40, zinfo.get(Path(src).name)))
                    if mov:
                        ANIM[png] = (mov, 0, 0)
            except Exception as e:
                print(f"  karty Zjadai: {e} – zostają zwykłe", flush=True)
        if zj and summary_png:
            try:
                import zjadai_anim
                print("Podsumowanie z zrzutu Zjadai…", flush=True)
                _o = work / "podsumowanie_zjadai.mp4"
                _jutro = (int(m_n0.group(1)) + 1) if m_n0 else None
                mp4 = z_pamieci(["podsum_zj", [podpis_pliku(x) for x in sorted(day.glob(".zjpod_*"))], podpis_pliku(day / "zjadai_podsumowanie.json"),
                                 PODSUMOWANIE_SECONDS, _jutro, podpis_pliku(Path(zjadai_anim.__file__))], _o,
                                lambda: zjadai_anim.render(day, _o, PODSUMOWANIE_SECONDS, _jutro))
                if mp4:
                    ANIM[str(summary_png)] = (str(mp4), 0, 0)
            except Exception as e:
                print(f"  zrzut Zjadai: {e} – zwykłe podsumowanie", flush=True)

        segments, total, cap_words, hide, adds, sfx_at = [], 0.0, [], [], [], []
        przejscia = []
        granice = []
        licz = dict((summary or {}).get("licznik") or {})
        try:   # klip z kartą z Zjadai: licznik w rogu = kcal z tej karty (to, co widać na ekranie), nie z dziennika
            _zk = {}
            for _v in json.loads((day / "zjadai.json").read_text(encoding="utf-8")).values():
                for e in (_v if isinstance(_v, list) else []):
                    if isinstance(e, dict) and e.get("plik") and e.get("kcal") is not None:
                        _zk[e["plik"]] = int(round(float(e["kcal"])))
            for _vid, _shots, _cuts in plan:
                _kc = next((_zk[s.name] for s in _shots if s.name in _zk), None)
                if _kc:
                    licz[_vid.name] = _kc
        except Exception as e:
            print(f"  licznik z kart Zjadai: {e}", flush=True)
        teaser = None
        po_wstepie = 0.0   # z kartą pomiarów: tytuł, licznik dni i kcal startują dopiero po wstępie
        if HOOK_NA_START:
            nr = int(m_n.group(1)) if m_n else 0
            dl = TITLE_SECONDS   # wstęp tak długi jak zdanie
            if glos:   # wstęp trwa całą głosówkę (wcześniej max 7,5 s – dłuższe zdania były ucinane)
                dl = max(dl, glos[1] + 0.6)
            hk = wybierz_hook(plan, day, nr, licz, dl, forma_start=forma_start or bool(pomiary),   # pomiary → w tle ujęcie formy
                              losowy=("spędź" in _t) and not forma_start)
            if hk:
                v, a, b, src = hk
                ja = src in ("pozowanie", "silownia")    # siłownia/pozowanie: oryginalny dźwięk zostaje; jedzenie: Twój głos z klipu wyciszony
                try:
                    tyt_wstep = title_png   # tytuł zawsze na wstępie (liczniki dnia i kcal z pomiarami dopiero przy posiłkach)
                    seg, d, *_ = render_segment(v, [], tyt_wstep, work, 999, [(a, b)],
                                                tail=max(0.0, dl - (b - a)), mute=not ja)
                    if glos:   # montaż przyspiesza ujęcia – wstęp musi zmieścić całą głosówkę
                        chce = glos[1] + 0.35
                        for _ in range(2):
                            d_r = probe(seg)[0]
                            if d_r >= chce - 0.05:
                                break
                            dl = dl * chce / max(d_r, 0.5) + 0.2
                            b = min(probe(v)[0], a + dl)
                            seg, d, *_ = render_segment(v, [], tyt_wstep, work, 999, [(a, b)],
                                                        tail=max(0.0, dl - (b - a)), mute=not ja)
                        if probe(seg)[0] > chce + 0.25:   # bez ciszy na końcu: wstęp kończy się razem z głosówką
                            krotszy = work / "seg_hook_dl.mp4"
                            run(["ffmpeg", "-y", "-i", str(seg), "-t", f"{chce:.2f}", "-c:v", "libx264", "-preset", "veryfast",
                                 "-crf", "18", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", str(krotszy)])
                            seg = krotszy
                except (SystemExit, Exception) as e:
                    print(f"[hook] wstęp pominięty ({e})", flush=True)
                    seg = None
            if hk and seg is not None and pomiary:
                try:   # karta z pomiarami na całym wstępie (pojawia się po 0,4 s)
                    zp = work / "seg_hook_pomiary.mp4"
                    karta_in = ["-framerate", "30", "-i", pomiary_seq] if pomiary_seq else ["-loop", "1", "-i", str(pomiary)]
                    kd = KARTA_POMIARY_S   # karta tylko chwilę na początku wstępu, potem znika i zostaje sama forma
                    karta_f = ("[1:v]scale=iw*0.96:-1,format=rgba,setpts=PTS+0.4/TB[k];"   # animacja w klatkach: wyskok, wiersze, odpływ
                               "[0:v][k]overlay=(W-w)/2:(H-h)/2+40:eof_action=pass[v]") if pomiary_seq else \
                              (f"[1:v]scale=960:-1,format=rgba,fade=in:st=0.4:d=0.35:alpha=1,fade=out:st={kd:.2f}:d=0.4:alpha=1[k];"
                               f"[0:v][k]overlay=(W-w)/2:(H-h)/2+40:shortest=1:enable='lte(t,{kd + 0.45:.2f})'[v]")
                    run(["ffmpeg", "-y", "-i", str(seg), *karta_in, "-t", f"{probe(seg)[0]:.3f}", "-filter_complex", karta_f,
                         "-map", "[v]", "-map", "0:a?", "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p",
                         "-c:a", "copy", str(zp)])
                    seg = zp
                    print(f"[hook] pomiary: {pomiary.name}", flush=True)
                except (SystemExit, Exception) as e:
                    print(f"[hook] pomiary pominięte ({e})", flush=True)
            if hk and seg is not None:
                if glos:
                    try:   # wstęp krótszy niż głosówka (ujęcie za krótkie / przyspieszone) → ostatnia klatka trzyma się do końca głosu
                        brak = glos[1] + 0.45 - probe(seg)[0]
                        if brak > 0.05:
                            dl_seg = work / "seg_hook_dluzszy.mp4"
                            run(["ffmpeg", "-y", "-i", str(seg), "-vf", f"tpad=stop_mode=clone:stop_duration={brak:.2f}",
                                 "-af", f"apad=pad_dur={brak:.2f}", "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
                                 "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", str(dl_seg)])
                            seg = dl_seg
                            print(f"[hook] wstęp wydłużony o {brak:.1f}s pod głosówkę", flush=True)
                    except (SystemExit, Exception) as e:
                        print(f"[hook] wydłużenie: {e}", flush=True)
                    seg = dolej_glos(seg, glos[0], HOOK_TLO_GLOS if src == "silownia" else 0.0, work)   # przy formie bez tła (muzyka/basy z sali)
                    print(f"[hook] głos: {glos[2]} ({glos[1]:.1f}s)", flush=True)
                try:
                    d = probe(seg)[0]
                except Exception:
                    pass
                segments.append(seg); total += d; teaser = src
                if pomiary:
                    po_wstepie = total
                print(f"[hook] start: {v.name} {a:.1f}-{b:.1f}s ({src})", flush=True)
        for i, (video, shots, keep) in enumerate(plan):
            prepared = prepared_all[i]
            tail = ((PODSUMOWANIE_SECONDS if summary else 0.0) + (KONIEC_SECONDS if koniec_png else 0.0)
                    + (WAGA_SECONDS if wykres else 0.0)) if i == len(plan) - 1 else 0.0
            seg, d, speed, keep, src_dur, card_at = render_segment(
                video, prepared, title_png if i == 0 and teaser is None else None, work, i, keep, tail)
            segments.append(seg)
            for a, b, w in map_words(trans.get(video.name, {}).get("words", []), keep, speed, src_dur):
                cap_words.append((total + a, total + b, w))
            if LICZNIK and licz.get(video.name):
                if prepared:     # licznik rośnie tylko razem z kartą posiłku
                    adds.append((total + card_at + 0.3, licz[video.name]))
            if prepared and EFEKTY_DZWIEKOWE:
                sfx_at.append((total + card_at, "whoosh"))
            if segments[:-1] and PRZEJSCIA:   # każde cięcie między klipami – „drgnięcie”
                przejscia.append(total)
            if prepared and not str(prepared[0][0]).endswith("_dane.png") \
                    and not (shots and all(Path(x).name.startswith(".zj_") for x in shots)):   # karta z danych / z Zjadai stoi nad napisami – napisy zostają
                hide.append((total + card_at, total + card_at + len(prepared) * SHOT_SECONDS))
            try:   # prawdziwa długość pliku (tak skleja go ffmpeg) – inaczej napisy z każdym klipem rozjeżdżały się z obrazem i głosem
                d_real = probe(seg)[0]
                if abs(d_real - d) > 0.01:
                    print(f"[napisy] {video.name}: segment {d_real:.3f}s zamiast {d:.3f}s – liczę od prawdziwej długości", flush=True)
                d = d_real
            except Exception:
                pass
            total += d
            granice.append(total)
            info = f" + zrzut: {', '.join(s.name for s in shots)}" if shots else ""
            if keep:
                info += "  (wycięte fragmenty, zostaje: " + ", ".join(f"{a:.1f}-{b:.1f}s" for a, b in keep) + ")"
            if speed != 1.0:
                info += f"  (przyspieszony x{speed})"
            print(f"[{i + 1}/{len(plan)}] {video.name}{info}", flush=True)

        out_dir = day.parent / "gotowe"
        out_dir.mkdir(exist_ok=True)
        out_path = out_dir / f"{args.nazwa or day.name}.mp4"
        end_extra = KONIEC_SECONDS if koniec_png else 0.0
        if wykres:
            _w1 = total - (PODSUMOWANIE_SECONDS if summary else 0) - end_extra
            wykres += [_w1 - WAGA_SECONDS, _w1]
            hide.append((_w1 - WAGA_SECONDS, total + 1))
            end_extra += WAGA_SECONDS   # licznik dni/kcal kończy się przed wykresem
        if summary:
            hide.append((total - PODSUMOWANIE_SECONDS - end_extra, total + 1))
        if koniec_png:
            hide.append((total - end_extra, total + 1))
        captions = build_captions(cap_words, hide, work, granice) if cap_words else None
        counter = None
        plusy = []
        if adds:
            end = total - (PODSUMOWANIE_SECONDS if summary else 0) - end_extra
            adds = [(max(t, TITLE_SECONDS + 0.2), k) for t, k in adds]
            plusy = [(t, k) for t, k in adds if t < end - 1.0] if PLUS_KCAL else []
            if PLUS_KCAL:
                adds = [(t + 0.75, k) for t, k in adds]   # licznik rośnie, gdy „+812” do niego doleci
            counter = build_counter(adds, summary.get("goal"), po_wstepie or TITLE_SECONDS, end, work)
        sfx = []
        if sfx_at:
            wh, pop, tik = make_sfx(work)
            sfx = [(t + 0.02, wh) for t, _ in sfx_at] + [(t, pop) for t, _ in adds if t < total - end_extra]
            for t, _ in sfx_at:   # liczenie kcal na karcie (0,45–1,45 s po wyskoczeniu): „tik-tik”, coraz rzadziej
                x, krok = 0.45, 0.06
                while x < 1.4:
                    sfx.append((t + x, tik)); x += krok; krok *= 1.12
        # daily jedzenie bez muzyki w tle (na życzenie) – zostaje sam głos i efekty dźwiękowe
        dzien = None
        try:
            _nd = re.search(r"dzie[nń]\s*(\d+)", title[0] if title else "", re.I)
            if DZIEN_LICZNIK and not counter and _nd and (_dt.date.today() >= _dt.date(2026, 12, 11)) and int(_nd.group(1)) <= 100:
                draw_dzien(int(_nd.group(1)), 100, work / "dzien.png")
                d_end = total - (PODSUMOWANIE_SECONDS if summary_png else 0) - (KONIEC_SECONDS if koniec_png else 0) - (WAGA_SECONDS if wykres else 0)
                d0 = po_wstepie + (0.3 if po_wstepie else TITLE_SECONDS + 0.3)
                d_end = min(d_end, d0 + DZIEN_SEKUNDY)   # tylko chwilę po tytule, potem znika
                if d_end - d0 > 2.7:
                    dzien = (work / "dzien.png", d0, d_end)
        except Exception as e:
            print(f"licznik dni: {e}", flush=True)
        finalize(segments, total, work, None, out_path,
                 captions, summary_png, counter, koniec_png, sfx, dzien, tuple(wykres) if wykres else None, przejscia,
                 plusy=plusy, d_end=total - (PODSUMOWANIE_SECONDS if summary_png else 0) - end_extra)
        if OKLADKA:
            try:
                ok = Path(out_path).with_name(Path(out_path).stem + "_okladka.jpg")
                run(["ffmpeg", "-y", "-v", "error", "-ss", f"{min(1.2, max(0.3, TITLE_SECONDS * 0.4)):.2f}", "-i", str(out_path),
                     "-frames:v", "1", "-q:v", "2", str(ok)])
            except Exception as e:
                print(f"okładka: {e}", flush=True)
        print(f"\nGOTOWE ({total:.0f} s): {out_path}")
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    main()
