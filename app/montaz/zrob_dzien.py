#!/usr/bin/env python3
"""
ZRÓB DZIEŃ - cały daily film jednym poleceniem.

  1. Transkrypcja (co mówisz w klipach) - jeśli jeszcze jej nie ma dla tych klipów
  2. Tytuł z planera (plan.txt): numer dnia z daty nagrania, dzień treningowy/nie, kcal
  3. Kolejność klipów wg godziny nagrania
  4. Zrzuty dopasowane do posiłku z tego, co mówisz ("na obiad..." -> obiad-....png)
  5. Cięcia z transkrypcji: powtórki nagrania, przekleństwa, długa cisza na początku
  6. Zapis planu montażu do kolejnosc.txt + raport
  7. Montaż -> gotowe/dzien_<N>.mp4

Użycie:
  python3 zrob_dzien.py DailyContent/film              # wszystko
  python3 zrob_dzien.py DailyContent/film --tylko-plan # bez montażu (do sprawdzenia)
  python3 zrob_dzien.py DailyContent/film --od-nowa    # zignoruj istniejący kolejnosc.txt
"""

import argparse
import difflib
import datetime as dt
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import unicodedata
from pathlib import Path
from zoneinfo import ZoneInfo
try:
    import ai_fix  # noqa: F401  (Claude: ponów bez wyłączenia myślenia, gdy model go nie przyjmie)
except Exception:
    pass

HERE = Path(__file__).resolve().parent
TZ = ZoneInfo("Europe/Warsaw")
VIDEO_EXT = {".mov", ".mp4", ".m4v"}
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".heic", ".webp"}
DNI = {"pon": 0, "wt": 1, "śr": 2, "sr": 2, "czw": 3, "pt": 4, "sob": 5, "nd": 6, "niedz": 6}
DNI_PELNE = ["poniedziałek", "wtorek", "środa", "czwartek", "piątek", "sobota", "niedziela"]
SWEAR = re.compile(r"kurw|chuj|pierdol|jeb|szmat")

# posiłek w mowie -> klucz ; kolejność ma znaczenie ("drugie śniadanie" przed "śniadanie")
# dopasowanie na tekście bez polskich znaków (Whisper czasem gubi ogonki albo zdrabnia: "śniadanko", "kolacyjka")
# oprócz nazw posiłków także typowe zwroty zamiast nich ("dzień zaczynamy od…", "na koniec dnia…")
MEAL_SPEECH = [("drugie", r"(drug\w*|ii|2)\s+sniadan"),
               ("sniadanie", r"sniadan|dzien zaczyna\w*|zaczyna\w* dzien|(na|z) (sam )?(start|poczatek) dnia|pierwszy posilek|na dzien dobry"),
               ("obiad", r"obiad|lunch"),
               ("podwieczorek", r"podwieczor"), ("przekaska", r"przekas|przegryz|deser"),
               ("kolacja", r"kolac|kolacyj|(na|z) (sam )?koniec dnia|ostatni posilek|dzien (konczy\w*|zamyka\w*)|na wieczor")]
MEAL_ORDER = ["sniadanie", "drugie", "obiad", "podwieczorek", "przekaska", "kolacja"]
MEAL_HOUR = {"sniadanie": 8.0, "drugie": 11.0, "obiad": 14.5, "podwieczorek": 16.5, "przekaska": 17.0, "kolacja": 20.0}
MEAL_FILE = [("drugie", "drugie"), ("sniadanie", "sniadan"), ("obiad", "obiad"),
             ("podwieczorek", "podwieczor"), ("przekaska", "przekask"), ("kolacja", "kolac")]


def ascii_low(s):
    return unicodedata.normalize("NFKD", s.lower()).encode("ascii", "ignore").decode().replace("ł", "l")


def natural_key(p):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", p.name)]


# ---------------------------------------------------------------------------
# PLANER
# ---------------------------------------------------------------------------
def read_plan(path):
    plan = {"nazwa": "Redukcja", "start": None, "dni_treningowe": set(),
            "kcal_treningowy": None, "kcal_nietreningowy": None, "wyjatki": {}, "kcal_w_tytule": "cel"}
    if not path.exists():
        return plan
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.split("#")[0].strip()
        if "=" not in line:
            continue
        k, v = [x.strip() for x in line.split("=", 1)]
        kl = k.lower()
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", k):
            parts = v.lower().split()
            plan["wyjatki"][dt.date.fromisoformat(k)] = (
                parts[0].startswith("tren"), int(parts[1]) if len(parts) > 1 else None)
        elif kl == "start":
            plan["start"] = dt.date.fromisoformat(v)
        elif kl == "dni_treningowe":
            plan["dni_treningowe"] = {DNI[d.strip().lower()] for d in v.split(",") if d.strip()}
        elif kl in ("kcal_treningowy", "kcal_nietreningowy"):
            plan[kl] = int(v)
        elif kl == "nazwa":
            plan["nazwa"] = v
        elif kl == "kcal_w_tytule":
            plan["kcal_w_tytule"] = v.lower()
    return plan


# Serie daily po redukcji: (od kiedy, klucz, linijka tytułu). Każda seria liczy dni od 1. Nowa seria = nowa linijka.
SERIE = [(dt.date(2026, 12, 11), "masa", "100 dni na masie"),          # konkurs Zjadai (decyzja 10.12); etapy = ten sam klucz, dni liczone dalej
         (dt.date(2026, 12, 12), "masa", "100 dni na masie", "pierwszy tydzień"),
         (dt.date(2026, 12, 16), "masa", "Spędź dzień z kruszynką", ""),
         (dt.date(2026, 12, 18), "masa", "Co zjadłem w ciągu dnia", "na masie u rodziców przed świętami")]   # bez 163 cm (17.12)   # nowy format od 16.12 (test tygodniowy)
# redukcja przedłużona do 19.12 (decyzja 5.12); seria „wychodzenie” ("Tyle jem wychodząc z redukcji") odłożona
#        np. (dt.date(2027, 1, 5), "utrzymanie", "Tyle jem na utrzymaniu"), (dt.date(2027, 2, 1), "masa", "Epicka masa, tyle jem")
UTRZYMANIE_OD = SERIE[0][0]   # koniec serii z redukcją


# ---------- zrzuty z Zjadai: lista posiłków -> osobna karta dla każdego posiłku ----------
def _bloki_kart(im):
    """Granice kart na zrzucie listy (jasny i ciemny motyw): grupy linijek tekstu rozdzielone dużą przerwą.
    Działa też na zrzutach już przyciętych (sama karta albo kilka kart bez paska iPhone'a i menu)."""
    import numpy as np
    g = np.asarray(im.convert("L")).astype(int)
    h, w = g.shape
    caly = h / w > 1.8                                  # pełny ekran telefonu (iPhone ~2,17)
    srod = g[:, int(w * 0.1):int(w * 0.9)]
    tlo = np.median(srod, axis=1, keepdims=True)
    tusz = (np.abs(srod - tlo) > 45).sum(axis=1) > w * 0.004
    y_top, y_bot = (int(h * 0.055), int(h * 0.86)) if caly else (0, h)   # bez paska iPhone'a i dolnego menu aplikacji
    linie, y0 = [], None
    for y in range(y_top, y_bot + 1):
        v = y < y_bot and tusz[y]
        if v and y0 is None:
            y0 = y
        elif not v and y0 is not None:
            linie.append((y0, y)); y0 = None
    grupy = []
    for a, b in linie:
        if grupy and a - grupy[-1][1] < w * 0.095:      # przerwa między kartami (liczona od szerokości – tak samo dla wycinków)
            grupy[-1][1] = b
        else:
            grupy.append([a, b])
    pad = int(w * 0.06)
    if caly:
        grupy = [g2 for g2 in grupy if g2[0] > y_top + 3 and g2[1] < y_bot - 3]   # karty ucięte paskiem/menu – pomijamy
    out = [(max(int(h * 0.05) if caly else 0, a - pad), min(h, b + pad)) for a, b in grupy if b - a > w * 0.1]
    if not out and not caly:
        out = [(0, h)]                                  # wycinek z jedną kartą – cały obraz
    return out


def _przytnij_karte(c):
    """Obcina tło aplikacji wokół karty (pas przy krawędzi w kolorze tła), żeby na filmie nie było obwódki."""
    import numpy as np
    a = np.asarray(c.convert("RGB")).astype(int)
    h, w, _ = a.shape
    edge = np.median(np.concatenate([a[:, :3].reshape(-1, 3), a[:, -3:].reshape(-1, 3)]), axis=0)
    inny = np.abs(a - edge).max(axis=2) > 8
    cols = np.where(inny.mean(axis=0) > 0.5)[0]
    rows = np.where(inny[:, w // 4: 3 * w // 4].mean(axis=1) > 0.5)[0]
    if len(cols) < w * 0.5 or len(rows) < h * 0.4:
        return c
    return c.crop((int(cols[0]), int(rows[0]), int(cols[-1]) + 1, int(rows[-1]) + 1))


def _czytaj_karty(crops):
    """Claude odczytuje z każdej karty nazwę posiłku i godzinę. None = brak AI."""
    import base64, io, urllib.request
    key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if not key or not crops:
        return None
    content = []
    for j, c in enumerate(crops):
        b = io.BytesIO(); c.convert("RGB").resize((540, int(540 * c.height / c.width))).save(b, "JPEG", quality=85)
        content += [{"type": "text", "text": f"Karta {j}:"},
                    {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": base64.b64encode(b.getvalue()).decode()}}]
    content.append({"type": "text", "text": 'To karty posiłków z aplikacji do liczenia kalorii. Dla każdej karty podaj nazwę posiłku (pierwsza linijka), '
                    'godzinę (prawy górny róg), kalorie oraz makro z ikon: białko (udko), węglowodany (pieczywo), tłuszcze (awokado). '
                    'Jeśli to nie jest pełna karta posiłku, daj "nazwa": null. '
                    'Odpowiedz tylko JSON: [{"karta": 0, "nazwa": "obiad", "godzina": "21:04", "kcal": 675, "p": 56.6, "c": 90.4, "f": 10.5}, ...]'})
    req = urllib.request.Request("https://api.anthropic.com/v1/messages", data=json.dumps(
        {"model": os.environ.get("MODEL_DEFAULT", "claude-sonnet-5"), "max_tokens": 3000, "thinking": {"type": "disabled"},
         "messages": [{"role": "user", "content": content}]}).encode(),
        headers={"x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"})
    with urllib.request.urlopen(req, timeout=90) as r:
        t = "".join(x.get("text", "") for x in json.loads(r.read().decode()).get("content", []))
    m = re.search(r"\[.*\]", t, re.S)
    return json.loads(m.group(0)) if m else None


JEDZENIE_RE = re.compile(r"do picia|wypil|\bkaw[aey]\b|herbat|koktajl|kalori|kcal|\bzje|\bjem\b|jedz|posil|przekask|sniadan|obiad|kolacj|deser|bialk|makro|talerz|smacz|pyszn|zamowil")


SPORT_RE = re.compile(r"cardio|kardio|biezn|trening|silown|spacer|krok(?!iet)|spalil|spalon|rower|orbitrek|schod|stepper|bieg|cwicz|pompk|przysiad")
JEM_RE = re.compile(r"owsiank|kurczak|\bryz\b|\bryzem\b|jajk|jajecznic|platk|nalesnik|kanapk|\btost|banan|serek|twarog|makaron|ziemniak|pierog|krokiet|pizz|burger|kebab|\bzje|\bjem\b|zjadl|jedz|talerz|smacz|pyszn|zamowil|do picia|wypil|\bkaw[aeyę]|herbat|koktajl|shake|na (drugie )?(sniadanie|obiad|kolacje|przekaske)\b")   # „cardio przed drugim śniadaniem” ≠ posiłek


TYLKO_JEDZENIE_OD = dt.date(2026, 12, 18)


def nagranie_ekranu(v):
    """Nagranie ekranu telefonu (np. dodawanie posiłku w Zjadai) – nietypowa rozdzielczość, nie z aparatu (1080/720/2160/3840)."""
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height",
                            "-of", "csv=p=0", str(v)], capture_output=True, text=True, timeout=30)
        w, h = sorted(int(x) for x in r.stdout.strip().split(",")[:2])
        return w not in (480, 540, 720, 1080, 1440, 2160) and h > w * 1.9   # ekran iPhone'a: ~19,5:9 (np. 886×1920, 1170×2532)
    except Exception:
        return False


def o_jedzeniu(text):
    """Czy w klipie mówisz o jedzeniu (cardio, praca, zakupy = nie). „Spaliłem 300 kalorii na cardio” to trening, nie posiłek."""
    t = ascii_low(text or "")
    if len(re.findall(r"[a-z]{3,}", t)) < 3:
        return False   # klip bez mówienia albo samo „35 minut” (np. ekran bieżni) – bez karty posiłku
    if SPORT_RE.search(t) and not JEM_RE.search(t):
        return False
    return bool(JEDZENIE_RE.search(t))


def zjadai_odczytaj(day, rep):
    """Karty posiłków ze wszystkich zrzutów Zjadai w folderze dnia (z pamięcią w zjadai.json)."""
    from PIL import Image
    imgs = sorted(p for p in day.iterdir() if p.suffix.lower() in IMAGE_EXT and not p.name.startswith(".") and not p.stem.lower().startswith("pomiary"))
    if not imgs:
        return []
    cache_f = day / "zjadai.json"
    try:
        cache = json.loads(cache_f.read_text(encoding="utf-8"))
    except Exception:
        cache = {}
    karty = []   # (nazwa_ascii, minuty, plik)
    for img in imgs:
        sig = f"v2:{img.name}:{img.stat().st_size}"   # v2: przycięcie do karty + makro do animacji
        if sig not in cache:
            try:
                im = Image.open(img)
                bl = _bloki_kart(im)
                crops = [_przytnij_karte(im.crop((int(im.width * 0.03), a, int(im.width * 0.97), b))) for a, b in bl]
                info = _czytaj_karty(crops) if len(crops) >= 1 else None
            except Exception as e:
                rep.append(f"Zjadai: nie udało się odczytać {img.name} ({e.__class__.__name__})")
                info = None
            if info is None:
                continue
            wpisy = []
            for k, c in enumerate(crops):
                d = next((x for x in info if x.get("karta") == k), {})
                if not d.get("nazwa"):
                    continue
                f = day / f".zj_{img.stem}_{k}.png"
                c.save(f)
                wpisy.append({"plik": f.name, "nazwa": d.get("nazwa"), "godzina": d.get("godzina"), "kcal": d.get("kcal"),
                              **{k: d.get(k) for k in ("p", "c", "f") if isinstance(d.get(k), (int, float))}})
            cache[sig] = wpisy
        karty += cache.get(sig, [])
    cache_f.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
    uniq = {}
    for k in karty:   # ta sama karta na dwóch zrzutach – raz
        uniq.setdefault((ascii_low(str(k["nazwa"])), k.get("godzina")), k)
    return list(uniq.values())


def zjadai_karty(day, ko, videos, times, rep, trans=None):
    """Każdy zrzut listy z Zjadai tniemy na karty posiłków; do klipu idzie karta jego posiłku (po nazwie albo godzinie)."""
    if not ko.exists():
        return
    karty = zjadai_odczytaj(day, rep)
    if not karty:
        return
    def minuty(t):
        m = re.match(r"(\d{1,2})[:.](\d{2})", str(t or ""))
        return int(m.group(1)) * 60 + int(m.group(2)) if m else None
    by_name = {v.name: v for v in videos}
    zwarte = lambda t: re.sub(r"[^a-z0-9]", "", ascii_low(str(t)).replace("'s", "s"))
    def mowa(v):
        t = zwarte((trans or {}).get(v.name, {}).get("text", ""))
        return t + "|" + t.replace("seven", "7").replace("siedem", "7")
    wiersze = []
    for line in ko.read_text(encoding="utf-8").splitlines():
        body, _, kom = line.partition("#")
        tok = body.split()
        if not tok or tok[0] not in by_name or line.lstrip().startswith("#"):
            wiersze.append((line, None, None, None)); continue
        v = by_name[tok[0]]
        meal = next((w for w in ascii_low(kom).split() if w in MEAL_ORDER), None)
        mw = meal_from_file(" ".join(ascii_low((trans or {}).get(v.name, {}).get("text", "")).split()[:25]))
        _txt = ascii_low((trans or {}).get(v.name, {}).get("text", ""))
        if mw:   # posiłek, który mówisz na początku klipu („na śniadanie…”), ważniejszy niż zgadnięty z godziny
            meal = mw
        if not o_jedzeniu(_txt):
            meal = None   # mówisz o czymś innym (cardio, praca, zakupy) – godzina zrzutu nie robi z tego posiłku
            rep.append(f"Zjadai: {v.name} – bez karty (nie mówisz tu o jedzeniu)")
        wiersze.append((tok, v, meal, kom))
    przydz, uzyte = {}, set()
    # 1) karta, której nazwę mówisz w klipie (np. „7 Days”) 2) ta sama nazwa posiłku 3) godzina – tylko klip z posiłkiem
    def podobne(k, v):   # „Fitos cheddar - wafle kukurydziane” ↔ „pół takich wafli kukurydzianych”
        sl = [w for w in re.findall(r"[a-z]{5,}", ascii_low(str(k["nazwa"])))]
        mw_ = set(re.findall(r"[a-z]{4,}", ascii_low((trans or {}).get(v.name, {}).get("text", ""))))
        return sum(1 for w in sl if any(m.startswith(w[:5 if len(w) >= 7 else 4]) for m in mw_))
    for k in karty:
        nz = zwarte(k["nazwa"])
        if len(nz) < 3 or meal_from_file(str(k["nazwa"])):
            continue
        for _, v, meal, _ in wiersze:
            if v is not None and v not in przydz and meal and nz in mowa(v):
                przydz[v] = k; uzyte.add(k["plik"]); break
        else:
            kand = [(podobne(k, v), v) for _, v, meal, _ in wiersze if v is not None and v not in przydz and meal]
            kand = [x for x in kand if x[0] >= 1]
            if kand:
                v = max(kand, key=lambda x: x[0])[1]
                przydz[v] = k; uzyte.add(k["plik"])
    for _, v, meal, _ in wiersze:
        if v is None or v in przydz or not meal:
            continue
        k = next((k for k in karty if k["plik"] not in uzyte and meal_from_file(str(k["nazwa"])) == meal), None)
        if k is None:
            vm = times[v][0].hour * 60 + times[v][0].minute
            cand = [k for k in karty if k["plik"] not in uzyte and not meal_from_file(str(k["nazwa"]))
                    and minuty(k.get("godzina")) is not None and abs(minuty(k["godzina"]) - vm) <= 90]
            k = min(cand, key=lambda k: abs(minuty(k["godzina"]) - vm)) if cand else None
        if k:
            przydz[v] = k; uzyte.add(k["plik"])
    # 4) zostały karty posiłków i klipy z posiłkiem bez karty → po kolei dnia (śniadanie, obiad, kolacja)
    rest_k = sorted([k for k in karty if k["plik"] not in uzyte and meal_from_file(str(k["nazwa"]))],
                    key=lambda k: MEAL_ORDER.index(meal_from_file(str(k["nazwa"]))))
    rest_v = [v for _, v, meal, _ in wiersze if v is not None and v not in przydz and meal]
    for v, k in zip(rest_v, rest_k):
        przydz[v] = k; uzyte.add(k["plik"])
    try:   # karty przypisane ręcznie w „Edytuj klipy” – mają ostatnie słowo ("" = bez karty)
        reczne = json.loads((day / "karty_reczne.json").read_text(encoding="utf-8"))
    except Exception:
        reczne = {}
    if reczne:
        po_pliku = {k["plik"]: k for k in karty}
        for v in list(przydz):
            if v.name in reczne or przydz[v]["plik"] in reczne.values():
                przydz.pop(v)
        for v in videos:
            pl = reczne.get(v.name)
            if pl and pl in po_pliku:
                przydz[v] = po_pliku[pl]
        rep.append(f"Zjadai: karty ułożone ręcznie w edytorze ({len([x for x in reczne.values() if x])})")
    nowe = []
    for tok, v, meal, kom in wiersze:
        if v is None:
            nowe.append(tok); continue
        tok = [t for t in tok if not (Path(t).suffix.lower() in IMAGE_EXT)]
        k = przydz.get(v)
        if k:
            tok.insert(1, k["plik"])
            rep.append(f"Zjadai: {v.name} -> karta „{k['nazwa']}” {k.get('godzina') or ''}")
        nowe.append(" ".join(tok) + (f"   #{kom}" if kom else ""))
    ko.write_text("\n".join(nowe) + "\n", encoding="utf-8")


def seria_dnia(day_date):
    """(klucz, start, linijka tytułu) serii obowiązującej w dniu albo None (redukcja)."""
    akt = [x for x in SERIE if day_date >= x[0]]
    if not akt:
        return None
    x = akt[-1]
    start = min(y[0] for y in SERIE if y[1] == x[1])   # kolejne etapy tej samej serii liczą dni dalej
    return (x[1], start, x[2], (x[3] if len(x) > 3 else "przy 163 cm wzrostu"))
# cel kcal na karuzeli/filmie od utrzymania – ten sam każdego dnia; zmiana = nowa linijka (od kiedy, ile)
CEL_UTRZYMANIE = [(dt.date(2026, 12, 11), 2300), (dt.date(2027, 1, 1), 2500)]   # masa: 2300 do końca roku (Święta u rodziców, mniej ruchu), 2500 od 1.01


def title_for(plan, day_date, rep=None):
    """Tytuł: numer dnia z planera; trening i kcal z dziennika (jeśli dostępny), inaczej z planera."""
    rep = rep if rep is not None else []
    if plan["start"] is None:
        return None, None
    n = (day_date - plan["start"]).days + 1
    ser = seria_dnia(day_date)
    if ser:   # seria po redukcji liczona od dnia 1
        n = (day_date - ser[1]).days + 1
    trening = day_date.weekday() in plan["dni_treningowe"]
    zrodlo = "planer (stały grafik)"
    kcal = None
    info = None
    try:
        sys.path.insert(0, str(HERE))
        import dziennik
        info = dziennik.day_info(day_date)
    except Exception as e:                       # brak hasła / sieci -> sam planer
        rep.append(f"Dziennik: niedostępny ({e}) - tytuł z samego planera")
    if day_date in plan["wyjatki"]:
        trening, kc = plan["wyjatki"][day_date]
        kcal = kc
        zrodlo = "wyjątek w plan.txt"
    elif info and info["trening"]:
        trening, zrodlo = True, "dziennik: " + ", ".join(info["sesje"])
    elif info and trening and info["pierwszy_zapisany_trening"] \
            and day_date.isoformat() >= info["pierwszy_zapisany_trening"]:
        rep.append("  UWAGA: wg grafiku to dzień treningowy, ale w dzienniku nie ma zapisanego treningu "
                   "z tego dnia - zostawiam 'treningowy' (dopisz wyjątek w plan.txt, jeśli treningu nie było)")
    if info:
        eaten = info["zjedzone_kcal"]
        rep.append("Dziennik: " + ("trening: " + ", ".join(info["sesje"]) if info["trening"] else "brak treningu")
                   + (f"; zjedzone {eaten} kcal (" + ", ".join(f"{k} {v}" for k, v in info["posilki_kcal"].items()) + ")"
                      if eaten else "; brak posiłków")
                   + (f"; cardio: {', '.join(info['cardio'])}" if info["cardio"] else ""))
        if kcal is None:
            if plan.get("kcal_w_tytule") == "zjedzone" and eaten:
                kcal = int(round(eaten / 100.0) * 100)
            else:
                cel = info["cel_trening"] if trening else info["cel_odpoczynek"]
                if cel:
                    kcal = int(round(cel / 100.0) * 100)
    if kcal is None:
        kcal = plan["kcal_treningowy"] if trening else plan["kcal_nietreningowy"]
    if info and not info["trening"] and zrodlo.startswith("planer") and not trening:
        zrodlo = "grafik + brak treningu w dzienniku"
    rep.append(f"Dzień treningowy: {'TAK' if trening else 'NIE'} (źródło: {zrodlo})")
    # hook zamiast kcal w tytule (kcal i makro są w podsumowaniu na końcu)
    lines = [f"Dzień {n} masy" if ser and ser[1] == "masa" and day_date >= dt.date(2026, 12, 18) and "masie" not in (ser[2] + (ser[3] if len(ser) > 3 else "")) else f"Dzień {n}", ser[2] if ser else "Tyle jem na " + ("masie" if str(plan['nazwa']).lower().startswith("mas") and day_date < dt.date(2026, 9, 1) else "redukcji"),
             ser[3] if ser else "przy 163 cm wzrostu"]
    return n, [l for l in lines if l]


# ---------------------------------------------------------------------------
# KLIPY
# ---------------------------------------------------------------------------
def recorded_at(video):
    """Data i godzina NAGRANIA (z iPhone'a), a nie skopiowania pliku."""
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                        "format_tags=com.apple.quicktime.creationdate,creation_time",
                        "-of", "json", str(video)], capture_output=True, text=True)
    tags = json.loads(r.stdout or "{}").get("format", {}).get("tags", {})
    for key in ("com.apple.quicktime.creationdate", "creation_time"):
        v = tags.get(key)
        if v:
            try:
                v2 = v.replace("Z", "+00:00")
                v2 = re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", v2)   # +0200 -> +02:00 (Python 3.10)
                t = dt.datetime.fromisoformat(v2)
                if key == "creation_time":
                    return t.astimezone(TZ), "przybliżona (czas zapisu pliku)"
                return t.astimezone(TZ), None
            except ValueError:
                pass
    return dt.datetime.fromtimestamp(video.stat().st_mtime, TZ), "przybliżona (data pliku)"


def meal_from_speech(text):
    """Posiłek, który PIERWSZY pada w wypowiedzi ("na obiad to samo co na kolację" -> obiad)."""
    t = ascii_low(text)
    best = None
    for key, pat in MEAL_SPEECH:
        m = re.search(pat, t)
        if m and (best is None or m.start() < best[0]):
            best = (m.start(), key)
    return best[1] if best else None


def meal_from_file(name):
    n = ascii_low(name)
    for key, pat in MEAL_FILE:
        if pat in n:
            return key
    return None


START_WORDS = {"no", "i", "a", "to", "wiec", "dobra", "dobrze", "okej", "ok", "noi"}
COMMON = {"i", "a", "na", "z", "w", "do", "to", "no", "mam", "jest", "sie", "ze", "jak", "tak", "mamy", "bo",
          "ten", "ta", "po", "od", "dla", "teraz", "tutaj", "jeszcze", "dzis", "dzisiaj"}
FILLER = {"yyy", "eee", "em", "eh", "hmm", "mmm", "yy", "ee"}


def _wn(w):
    return re.sub(r"[^a-z0-9]", "", ascii_low(w))


def _same(a, b):
    """To samo słowo – także urwane ("ob" ~ "obiad") albo z inną końcówką ("obiad" ~ "obiadu")."""
    if not a or not b:
        return False
    if a == b:
        return True
    short, long_ = sorted((a, b), key=len)
    return len(short) >= 2 and long_.startswith(short) and (len(short) >= 3 or len(long_) <= 4) \
        or (len(a) >= 4 and len(b) >= 4 and a[:4] == b[:4])


def word_restarts(words, max_gap=14):
    """Szuka miejsc, gdzie zaczynasz zdanie jeszcze raz: te same 2+ słowa (albo 1 słowo + urwane następne)
    pojawiają się znowu w ciągu kilkunastu słów. Zwraca [(start_cięcia, koniec_cięcia, początek_tekstu_który_zostaje)]."""
    ws = [(_wn(w["word"]), float(w["start"]), float(w["end"])) for w in words]
    ws = [x for x in ws if x[0] and x[0] not in FILLER]
    out, i = [], 0
    while i < len(ws) - 2:
        best = None
        for j in range(i + 1, min(len(ws) - 1, i + 1 + max_gap)):
            if not _same(ws[i][0], ws[j][0]):
                continue
            k = 0
            while j + k < len(ws) and i + k < j and _same(ws[i + k][0], ws[j + k][0]):
                k += 1
            # 2+ zgodne słowa, albo 1 słowo, po którym w pierwszym podejściu jest urwane słowo
            broken = k == 1 and i + 1 < j and len(ws[i + 1][0]) <= 3 and j + 1 < len(ws) and ws[j + 1][0].startswith(ws[i + 1][0])
            # zwykła mowa też powtarza zwroty ("i na", "z jabłkiem") – restart musi być blisko,
            # a dopasowane słowa nie mogą być same krótkie/spójniki
            content = sum(1 for q in range(k) if ws[i + q][0] not in COMMON and len(ws[i + q][0]) >= 3)
            # restart = pierwsze podejście urwane po 0–2 słowach; dłuższy kawałek między to wyliczanie
            # („na trzech mamy dżem malinowy i na trzech masło orzechowe”), a nie powtórka
            close = j - i - k <= 2
            ok = (k >= 3 and content >= 2 and j - i - k <= 2) or (k >= 2 and close and content >= 1) or (broken and close)
            if ok and ws[j][1] - ws[i][1] >= 0.4 and len(ws[i][0]) + len(ws[i + 1][0]) >= 3:
                best = j            # szukamy dalej – przy kilku podejściach zostaje ostatnie
        if best is not None:
            a, b = max(0.0, ws[i][1] - 0.1), ws[best][1] - 0.12
            if b - a >= 0.3:
                out.append((a, b, " ".join(x[0] for x in ws[best:best + 4])))
            i = best
        else:
            i += 1
    return out


def audio_silences(video):
    """Cisza w nagraniu wg głośności (ffmpeg). Próg względem najgłośniejszego miejsca klipu.
    Zwraca ([(start, koniec)], długość klipu)."""
    try:
        r = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(video), "-vn", "-af", "volumedetect",
                            "-f", "null", "-"], capture_output=True, text=True, timeout=300)
        mx = float(re.search(r"max_volume: (-?[\d.]+) dB", r.stderr).group(1))
        h, m, sec = re.search(r"Duration: (\d+):(\d+):([\d.]+)", r.stderr).groups()
        dur = int(h) * 3600 + int(m) * 60 + float(sec)
        thr = min(-30.0, max(-55.0, mx - 28.0))
        r = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(video), "-vn", "-af",
                            f"silencedetect=noise={thr:.0f}dB:d=0.6", "-f", "null", "-"],
                           capture_output=True, text=True, timeout=300)
        out, st = [], None
        for line in r.stderr.splitlines():
            m = re.search(r"silence_start: (-?[\d.]+)", line)
            if m:
                st = max(0.0, float(m.group(1)))
            m = re.search(r"silence_end: ([\d.]+)", line)
            if m and st is not None:
                out.append((st, float(m.group(1))))
                st = None
        if st is not None:
            out.append((st, dur))
        return out, dur
    except Exception:
        return [], None


def _auto_cuts(info):
    """Cięcia z transkrypcji. Zwraca (opcje dla kolejnosc.txt, lista powodów)."""
    chunks = [c for c in info.get("chunks", []) if not c.get("szum")]
    if not chunks:
        return [], [], []
    words = lambda c: [w for w in re.sub(r"[^\w\s]", " ", c["text"].lower()).split() if w]
    cuts, reasons, removed = [], [], set()
    # 1) powtórki: od początku wcześniejszego podejścia do początku ostatniego podejścia
    for i, c1 in enumerate(chunks):
        if i in removed:
            continue
        w1, last_j = words(c1), None
        for j in range(i + 1, len(chunks)):
            w2 = words(chunks[j])
            n = 0
            while n < min(len(w1), len(w2)) and w1[n] == w2[n]:
                n += 1
            # powtórka = drugie podejście mówi prawie to samo (nie tylko zaczyna się tak samo)
            sim = difflib.SequenceMatcher(None, w1, w2[:len(w1) + 2]).ratio() if w1 else 0
            if (n >= 2 and sim >= 0.6) or (w1 and len(w1) <= 3 and w2[:len(w1)] == w1):
                last_j = j
        if last_j is not None:
            a, b = max(0.0, c1["start"] - 0.15), chunks[last_j]["start"] - 0.2
            if b > a:
                cuts.append((a, b))
                removed.update(range(i, last_j))
                reasons.append(f"powtórka nagrania: wycinam {a:.2f}-{b:.2f} s (zostaje ostatnie podejście "
                               f"od \"{' '.join(chunks[last_j]['text'].split()[:5])}...\")")
    # 1b) powtórki na poziomie słów – także bez pauzy i z urwanym słowem ("na ob… na obiad", "no to no to jem")
    for a, b, txt in word_restarts(info.get("words", [])):
        if any(a < cb and b > ca for ca, cb in cuts):
            continue
        cuts.append((a, b))
        reasons.append(f"powtórka (słowa): wycinam {a:.2f}-{b:.2f} s (zostaje od \"{txt}...\")")
    # 1c) "rozciągnięte" słowo – rozpoznawanie mowy skleja powtórzone słowo z pauzą w jedno długie
    #     (np. "na" trwające 1,6 s = "na… na"). Zostawiamy tylko końcówkę, w której słowo faktycznie pada.
    for w in info.get("words", [])[:-1]:
        txt = _wn(w.get("word", ""))
        if not txt or len(txt) > 4 or re.search(r"\d", txt):
            continue
        st, en = float(w["start"]), float(w["end"])
        normal = 0.15 + 0.09 * len(txt)
        if en - st > max(1.0, normal * 2.5):
            a, b = max(0.0, st - 0.05), en - normal - 0.05
            # krótkie słowa startowe tuż przed ("no i", "a", "to") to zwykle pierwsze podejście – też wycinamy
            ws_all = info.get("words", [])
            k = next((n for n, x in enumerate(ws_all) if x is w), None)
            while k and _wn(ws_all[k - 1].get("word", "")) in START_WORDS and st - float(ws_all[k - 1]["start"]) < 3.0:
                k -= 1
                a = max(0.0, float(ws_all[k]["start"]) - 0.05)
            if b - a >= 0.4 and not any(a < cb and b > ca for ca, cb in cuts):
                cuts.append((a, b))
                reasons.append(f"rozciągnięte słowo \"{w['word']}\" ({en - st:.1f} s) – pewnie powtórka/zawieszenie: wycinam {a:.2f}-{b:.2f} s")
    # 2) krótkie fragmenty z przekleństwem (reakcja na pomyłkę)
    for i, c in enumerate(chunks):
        if i in removed or not SWEAR.search(c["text"].lower()):
            continue
        if c["end"] - c["start"] <= 3.5:
            a, b = max(0.0, c["start"] - 0.15), c["end"] + 0.15
            cuts.append((a, b))
            removed.add(i)
            reasons.append(f"przekleństwo: wycinam {a:.2f}-{b:.2f} s (\"{c['text']}\")")
        else:
            reasons.append(f"UWAGA - przekleństwo w dłuższej wypowiedzi, NIE wycinam automatycznie: "
                           f"{c['start']:.2f}-{c['end']:.2f} s \"{c['text']}\"")
    # 2b) szum/szuranie rozpoznane jako „dziękuję za uwagę” – wycinamy z obrazu
    for a, b in info.get("wymyslone", []):
        if b - a >= 0.3:
            cuts.append((a, b))
            reasons.append(f"szum (nie mowa): wycinam {a:.2f}-{b:.2f} s")
    # 3) długa cisza na początku (zanim zaczniesz mówić)
    kept = [c for i, c in enumerate(chunks) if i not in removed]
    if kept and not any(a <= 0.2 for a, _ in cuts) and kept[0]["start"] > 0.9:
        b = kept[0]["start"] - 0.3
        cuts.append((0.0, b))
        reasons.append(f"cisza na początku: wycinam 0.00-{b:.2f} s")
    # 4) cisza w dźwięku (pauzy, wstęp, koniec) – zostawiamy ~0,25 s oddechu
    dur = info.get("dur")
    norm_words = [(float(x["start"]), float(x["end"])) for x in info.get("words", []) if _wn(x.get("word", ""))
                  and float(x["end"]) - float(x["start"]) <= max(1.0, (0.15 + 0.09 * len(_wn(x["word"]))) * 2.5)]
    for s0, e0 in (info.get("silences", []) if norm_words else []):   # klip bez mowy – nie tniemy ciszy
        lead, tail = s0 <= 0.1, dur is not None and e0 >= dur - 0.1
        if tail:
            continue        # cisza na końcu zostaje – zwykle pokazujesz wtedy jedzenie
        a, b = (0.0 if lead else s0 + 0.25), e0 - 0.25
        if b - a < (0.5 if lead else 0.7) or (not lead and b - a > 4.0):
            continue        # długa pauza w środku = pewnie coś pokazujesz bez słów
        if any(ws >= a and we <= b for ws, we in norm_words):
            continue        # rozpoznane słowo w środku – to cicha mowa, nie cisza
        cuts.append((a, b))
        reasons.append(f"cisza: wycinam {a:.2f}-{b:.2f} s")
    # 4b) przerwy między słowami wg transkrypcji – działa też przy hałasie w tle (TV, rozmowy), gdzie głośność nie spada do ciszy
    # słowo „rozciągnięte” (rozpoznawanie mowy dokleja pauzę do słowa, np. „rukolę.” 1,4 s): liczymy jego zwykłą długość od startu
    _ws = []
    for x in info.get("words", []):
        t = _wn(x.get("word", ""))
        if t:
            st0, en0 = float(x["start"]), float(x["end"])
            # liczby („6500”, „550-600”) mówi się dużo dłużej, niż mają znaków → ich końca nie ruszamy (inaczej ucina „…pięćset kalorii”)
            if not re.search(r"\d", x.get("word", "")) and en0 - st0 > 0.9:
                en0 = min(en0, st0 + 0.3 + 0.12 * len(t))
            _ws.append((st0, en0))
    for (_, e1), (s2, _) in zip(_ws, _ws[1:]):
        a, b = e1 + 0.15, s2 - 0.12
        if 0.4 <= b - a <= 2.5 and not any(ca <= a and b <= cb for ca, cb in cuts):
            cuts.append((a, b))
            reasons.append(f"przerwa w mowie: wycinam {a:.2f}-{b:.2f} s")
    # scal nakładające się cięcia
    cuts.sort()
    merged = []
    for a, b in cuts:
        if merged and a <= merged[-1][1] + 0.3:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))
    # po cięciu nie zostawiaj ciszy: zacznij ~0,3 s przed następnym słowem
    wl = [(float(x["start"]), float(x["end"])) for x in info.get("words", []) if _wn(x.get("word", ""))]
    for n, (a, b) in enumerate(merged):
        if any(s0 < b < e0 for s0, e0 in wl):
            continue
        nxt = min((s0 for s0, _ in wl if s0 >= b), default=None)
        if nxt is not None and nxt - b > 0.6:
            merged[n] = (a, nxt - 0.3)
            reasons.append(f"cisza po cięciu: start od {nxt - 0.3:.2f} s")
    # między cięciami zostały tylko "no", "i" albo cisza → jedno cięcie
    m2 = []
    for a, b in merged:
        if m2 and all(_wn(x["word"]) in START_WORDS or not _wn(x["word"]) for x in info.get("words", [])
                      if m2[-1][1] <= float(x["start"]) < a):
            m2[-1] = (m2[-1][0], b)
        else:
            m2.append((a, b))
    merged = m2
    opts = []
    for a, b in merged:
        if dur is not None and b >= dur - 0.05:
            opts.append(f"do={a:.2f}")
        else:
            opts.append(f"od={b:.2f}" if a <= 0.2 else f"wytnij={a:.2f}-{b:.2f}")
    return opts, reasons, merged


def auto_cuts(info):
    """Cięcia + bezpiecznik: z klipu musi zostać sensowny kawałek (min. 1,5 s i 30% długości)."""
    dur = info.get("dur")
    if not dur:
        o, r, _ = _auto_cuts(info)
        return o, r
    need = min(dur, max(1.0, 0.2 * dur))
    for variant in (info, {**info, "silences": []}):
        o, r, m = _auto_cuts(variant)
        left = dur - sum(max(0.0, min(b, dur) - max(a, 0.0)) for a, b in m)
        if left >= need:
            if variant is not info:
                r.append("UWAGA: cięcie ciszy zabrałoby prawie cały klip – pominięte")
            return o, r
    return [], ["UWAGA: automatyczne cięcia zabrałyby prawie cały klip – klip zostaje w całości"]


def day_summary(day_date, n, title):
    """Kalorie i makro dnia z dziennika (dokument vlog/<data>, który zapisuje aplikacja)."""
    import sqlite3
    db = os.environ.get("DZ_DB")
    if not db or not Path(db).exists():
        return None
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        row = con.execute("SELECT data FROM docs WHERE path=?", ("vlog/" + day_date.isoformat(),)).fetchone()
        fit = con.execute("SELECT data FROM docs WHERE path=?", ("fitatu/" + day_date.isoformat(),)).fetchone()
        cel = None
        if not row or not (json.loads(row[0] or "{}").get("goal") or {}).get("kcal"):   # cel z ostatniego dnia, który go ma
            for (x,) in con.execute("SELECT data FROM docs WHERE coll='vlog' AND path<=? ORDER BY path DESC LIMIT 30", ("vlog/" + day_date.isoformat(),)):
                g = (json.loads(x or "{}").get("goal") or {})
                if g.get("kcal"):
                    cel = g
                    break
        con.close()
        d = json.loads(row[0]) if row else None
        if fit:   # posiłki z Fitatu wygrywają; cel i trening zostają z dziennika
            f = json.loads(fit[0])
            d = dict(d or {}, meals=f["meals"], total=f["total"], src="fitatu")
        if d is not None and cel and not (d.get("goal") or {}).get("kcal"):
            d["goal"] = cel
    except Exception:
        return None
    if not d or not (d.get("total") or {}).get("kcal"):
        return None
    t, g = d["total"], dict(d.get("goal") or {})
    cel_u = [k for od, k in CEL_UTRZYMANIE if day_date >= od]
    if cel_u:   # cel kcal z planu (CEL_UTRZYMANIE) – makro dopasowane: białko bez zmian, węgle i tłuszcz w proporcji
        stary = g.get("kcal") or 0
        g["kcal"] = cel_u[-1]
        num = lambda x: isinstance(x, (int, float)) and not isinstance(x, bool)
        if num(stary) and num(g.get("p")) and stary != g["kcal"]:   # makro bywa zakresem [od, do] – wtedy bez przeliczania
            reszta_st = stary - 4 * g["p"]
            reszta_nw = g["kcal"] - 4 * g["p"]
            if reszta_st > 0 and reszta_nw > 0:
                k = reszta_nw / reszta_st
                for x in ("c", "f"):
                    if num(g.get(x)):
                        g[x] = round(g[x] * k)
    m = re.search(r"dzie[nń]\s*(\d+)", (title or [""])[0], re.I)
    label = f"DZIEŃ {m.group(1) if m else n}" if (m or n is not None) else day_date.strftime("%d.%m")
    return {"label": label, "kcal": t["kcal"], "p": t.get("p", 0), "c": t.get("c", 0), "f": t.get("f", 0),
            "goal": g.get("kcal"), "gp": g.get("p"), "gc": g.get("c"), "gf": g.get("f"),
            "train": bool(d.get("workout")), "src": d.get("src") or "",
            "meals": {m["name"]: m for m in d.get("meals", []) if m.get("kcal")}}


DIARY_MEAL = {"sniadanie": "Śniadanie", "drugie": "II śniadanie", "obiad": "Obiad", "podwieczorek": "Przekąski",
              "przekaska": "Przekąski", "kolacja": "Kolacja"}


def counter_plan(ko, meals, trans=None):
    """Licznik kalorii na górze: klip -> kcal posiłku z dziennika (wg karty albo opisu w kolejnosc.txt)."""
    out, used = {}, set()
    for line in ko.read_text(encoding="utf-8").splitlines():
        try:
            toks = shlex.split(line, comments=True)
        except ValueError:
            continue
        names = [t for t in toks if "=" not in t]
        if not names:
            continue
        if trans and not o_jedzeniu((trans.get(names[0]) or {}).get("text", "")):
            continue   # cardio / praca / zakupy – bez karty z dziennika, nawet gdy „na wieczór” brzmi jak kolacja
        key = meal_from_file(names[1]) if len(names) > 1 else None
        if key is None and "#" in line:
            key = next((k for k, pat in MEAL_FILE if pat in ascii_low(line.split("#", 1)[1])), None)
        if key is None and trans:                       # posiłek z tego, co mówisz w klipie
            key = meal_from_speech((trans.get(names[0]) or {}).get("text", ""))
        name = DIARY_MEAL.get(key or "")
        if name and name in meals and name not in used:
            used.add(name)
            out[names[0]] = meals[name]
    return out


def files_hash(files):
    return hashlib.md5(("v4|" + "|".join(f"{p.name}:{p.stat().st_size}" for p in files)).encode()).hexdigest()[:10]   # v4: zrzuty tylko do klipów o jedzeniu


# ---------------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("folder")
    ap.add_argument("--tylko-plan", action="store_true", help="bez montażu")
    ap.add_argument("--od-nowa", action="store_true", help="przygotuj kolejnosc.txt od nowa")
    ap.add_argument("--data", action="store_true", help="wypisz tylko datę nagrania klipów (RRRR-MM-DD)")
    ap.add_argument("--karty", action="store_true", help="tylko odczytaj karty Zjadai ze zrzutów (zjadai.json) – dla edytora")
    args = ap.parse_args()
    day = Path(args.folder).resolve()
    if args.data:
        vids = [p for p in day.iterdir() if p.suffix.lower() in VIDEO_EXT and not p.name.startswith(".")]
        if not vids:
            sys.exit("Brak klipów w folderze.")
        print(min(recorded_at(v)[0] for v in vids).date().isoformat())
        return
    if args.karty:   # edytor w Centrum: karty do ręcznego przypisania
        rep = []
        try:
            import zjadai_anim
            zjadai_anim.wykryj(day, rep)   # zrzut podsumowania dnia to nie lista posiłków
        except Exception:
            pass
        k = zjadai_odczytaj(day, rep)
        print("KARTY " + json.dumps(k, ensure_ascii=False))
        return

    videos = [p for p in day.iterdir() if p.suffix.lower() in VIDEO_EXT and not p.name.startswith(".")]
    images = sorted([p for p in day.iterdir() if p.suffix.lower() in IMAGE_EXT and not p.name.startswith(".") and not p.stem.lower().startswith("pomiary")],
                    key=natural_key)
    if not videos:
        sys.exit("Brak klipów w folderze.")
    times = {v: recorded_at(v) for v in videos}
    videos.sort(key=lambda v: (times[v][0], natural_key(v)))
    rep = []
    try:   # kolejność ułożona ręcznie w Montażowni (centrum) – ważniejsza niż godzina nagrania
        _ord = json.loads((day / "kolejnosc_klipow.json").read_text(encoding="utf-8"))
        _poz = {n: i for i, n in enumerate(_ord)}
        _old = {v: i for i, v in enumerate(videos)}   # (videos.index w trakcie sortowania = ValueError)
        videos.sort(key=lambda v: _poz.get(v.name, 10_000 + _old[v]))
        rep.append("Kolejność klipów: ułożona ręcznie w Montażowni")
    except FileNotFoundError:
        pass
    except Exception as e:
        rep.append(f"Kolejność ręczna pominięta ({e.__class__.__name__})")
    try:   # zrzut głównego ekranu Zjadai = animowane podsumowanie dnia (nie karta posiłku)
        import zjadai_anim
        zjadai_anim.wykryj(day, rep)
        images = [i for i in images if i.exists()]
    except Exception as e:
        rep.append(f"Zjadai: podsumowanie pominięte ({e.__class__.__name__})")

    # --- 1. transkrypcja (jeśli brak albo dotyczy innych klipów) ---
    tj = day / "transkrypcja.json"
    trans = json.loads(tj.read_text(encoding="utf-8")) if tj.exists() else {}
    redo = os.environ.get("ELEVENLABS_API_KEY") and not (day / ".scribe").exists()   # lepszy model – od nowa
    if not redo and not (day / ".tr2").exists():   # zgubione fragmenty („K” przez 4 s) – jeszcze raz, teraz z Whisperem jako zapasem
        sys.path.insert(0, str(HERE))
        from transkrybuj import _podejrzane
        redo = any(_podejrzane(v) for v in trans.values() if isinstance(v, dict))
    (day / ".tr2").touch()
    if redo or not all(v.name in trans and "chunks" in trans[v.name] and trans[v.name].get("size", v.stat().st_size) == v.stat().st_size for v in videos):   # klip podmieniony (np. dograny głos) → od nowa
        print("Transkrypcja...", flush=True)
        r = subprocess.run([sys.executable, str(HERE / "transkrybuj.py"), str(day)], text=True,
                           capture_output=True)
        if r.returncode != 0:
            sys.exit(r.stdout + r.stderr)
        trans = json.loads(tj.read_text(encoding="utf-8"))

    # szum/szuranie rozpoznane jako „dziękuję za uwagę” itp. → to nie mowa: wylatuje ze słów, więc cięcia traktują to jak ciszę
    ZW = [["dzieki", "za", "uwage"], ["dziekuje", "za", "uwage"], ["dzieki", "za", "obejrzenie"], ["dziekuje", "za", "obejrzenie"],
          ["dzieki", "za", "ogladanie"], ["dziekuje", "za", "ogladanie"], ["dziekujemy", "za", "uwage"], ["do", "zobaczenia", "w", "nastepnym"]]
    for k, v in trans.items():
        if not isinstance(v, dict) or not v.get("words"):
            continue
        ws = v["words"]; nw = [_wn(x.get("word", "")) for x in ws]; out = set()
        for z in ZW:
            for i in range(len(ws) - len(z) + 1):
                if nw[i:i + len(z)] == z:
                    out.update(range(i, i + len(z)))
        for i, w in enumerate(nw):
            if w in ("dzieki", "dziekuje", "dziekujemy", "napisy", "subskrybuj"):
                gb = float(ws[i]["start"]) - float(ws[i - 1]["end"]) if i else 9
                ga = float(ws[i + 1]["start"]) - float(ws[i]["end"]) if i + 1 < len(ws) else 9
                if gb > 0.6 and ga > 0.6:
                    out.add(i)
        if out:
            # zakres do wycięcia z obrazu (szuranie to nie cisza, więc samo wycinanie ciszy tego nie złapie)
            ids = sorted(out); grp = [[ids[0]]]
            for i in ids[1:]:
                (grp[-1].append(i) if i == grp[-1][-1] + 1 else grp.append([i]))
            zak = []
            for g in grp:
                a, b = float(ws[g[0]]["start"]), float(ws[g[-1]]["end"])
                for c in v.get("chunks", []):   # cały fragment z samym „dziękuję za uwagę” = szum
                    if c["start"] - 0.3 <= a and b <= c["end"] + 0.3:
                        rest = [w for w in (_wn(t) for t in c.get("text", "").split()) if w and not any(w in z for z in ZW)
                                and w not in ("dzieki", "dziekuje", "dziekujemy", "napisy", "subskrybuj")]
                        if not rest:
                            c["szum"] = True
                            a, b = min(a, c["start"]), max(b, c["end"])
                zak.append((max(0.0, a - 0.1), b + 0.1))
            v["wymyslone"] = zak
            v["words"] = [x for i, x in enumerate(ws) if i not in out]
            rep.append(f"{k}: szum rozpoznany jako „{' '.join(ws[i]['word'] for i in sorted(out))}” – traktuję jak ciszę")

    # --- 2. tytuł ---
    day_date = min(t for t, _ in times.values()).date()
    try:
        _pom = set(json.loads((day / "pominiete.json").read_text(encoding="utf-8")))   # „pomiń w filmie” z Edytuj klipy
    except Exception:
        _pom = set()
    if _pom and any(v.name not in _pom for v in videos):
        rep.append("Pominięte ręcznie: " + ", ".join(v.name for v in videos if v.name in _pom))
        videos = [v for v in videos if v.name not in _pom]
    # seria „co zjadłem w ciągu dnia” (od 18.12): w filmie tylko klipy z jedzeniem, bez vlogowych (praca, cardio, droga)
    if day_date >= TYLKO_JEDZENIE_OD:
        try:
            _kr = json.loads((day / "karty_reczne.json").read_text(encoding="utf-8"))
        except Exception:
            _kr = {}
        try:
            _zdj = set(json.loads((day / "zdjecia_posilkow.json").read_text(encoding="utf-8")))   # zdjęcie posiłku z Centrum = posiłek
        except Exception:
            _zdj = set()
        _glosy = {g.name.split(".")[0][5:] for g in day.glob("glos_*")}   # klip z dogranym głosem = celowo w filmie
        if (day / "zawsze.txt").exists():   # przywrócone w Centrum („Przywróć klip i zmontuj ponownie”)
            _glosy |= {Path(x).stem for x in (day / "zawsze.txt").read_text(encoding="utf-8").split()}
        _jedz = [v for v in videos if o_jedzeniu(trans.get(v.name, {}).get("text", "")) or _kr.get(v.name) or v.name in _zdj
                 or v.stem in _glosy
                 or (nagranie_ekranu(v) and not SPORT_RE.search(ascii_low(trans.get(v.name, {}).get("text", ""))))]   # nagranie ekranu z krokami/treningiem – nie   # nagranie ekranu z Zjadai zostaje
        _out = [v for v in videos if v not in _jedz]
        if _jedz and _out:
            videos = _jedz
            rep.append("Tylko jedzenie: pomijam klipy bez jedzenia – " + ", ".join(v.name for v in _out))
    approx = [n for v, (_, n) in times.items() if n]
    n, title = title_for(read_plan(day.parent / "plan.txt"), day_date, rep)
    opis = day / "opis.txt"
    newest_clip = max(v.stat().st_mtime for v in videos)
    if opis.exists() and opis.stat().st_mtime >= newest_clip:
        title = [l.strip() for l in opis.read_text(encoding="utf-8").splitlines() if l.strip()]
        rep.append(f"Tytuł: z opis.txt (Twój ręczny): {' / '.join(title)}")
        if n is not None and not any(re.search(rf"\b{n}\b", l) for l in title):
            rep.append(f"  UWAGA: wg planera to dzień {n} - sprawdź numer w opis.txt")
    elif title:
        rep.append(f"Tytuł: z planera: {' / '.join(title)}")
        if opis.exists():
            rep.append("  (stary opis.txt pominięty - jest starszy niż klipy)")
    else:
        sys.exit("Brak planera (plan.txt) i opis.txt - nie wiem jaki tytuł wstawić.")
    rep.append(f"Data nagrania: {day_date.strftime('%d.%m.%Y')} ({DNI_PELNE[day_date.weekday()]})"
               + (f"  UWAGA: data {approx[0]}" if approx else ""))

    # --- 3-5. plan montażu ---
    ko = day / "kolejnosc.txt"
    try:
        _rc_txt = (day / "przyciecia.json").read_text(encoding="utf-8")
        reczne_ciecia = json.loads(_rc_txt)
    except Exception:
        _rc_txt, reczne_ciecia = "", {}
    fh = files_hash(videos + images)
    if _rc_txt:
        fh = hashlib.md5((fh + _rc_txt).encode()).hexdigest()[:10]   # zmiana przycięcia = nowy plan
    use_existing = False
    if ko.exists() and args.od_nowa and not ko.read_text(encoding="utf-8").startswith("# AUTO"):
        ko.rename(day / "kolejnosc_reczna.txt")
        rep.append("Ręczny kolejnosc.txt zachowany jako kolejnosc_reczna.txt")
    if ko.exists() and not args.od_nowa:
        txt = ko.read_text(encoding="utf-8")
        referenced = [t for line in txt.splitlines() for t in shlex.split(line, comments=True) if "=" not in t]
        stale = any(not (day / t).exists() for t in referenced)
        auto = txt.startswith("# AUTO")
        if not stale and (not auto or f"[{fh}]" in txt):
            use_existing = True
            rep.append("Plan montażu: istniejący kolejnosc.txt (" + ("automatyczny" if auto else "ręczny") + ")")
        elif not auto:
            ko.rename(day / "kolejnosc_stare.txt")
            rep.append("Stary kolejnosc.txt (od innych klipów) przeniesiony do kolejnosc_stare.txt")

    if use_existing:   # klipy dorzucone po montażu (np. „Dodaj klipy” w Montażowni) – dopisujemy do zachowanego planu
        _ln = ko.read_text(encoding="utf-8").splitlines()
        def _nazwa(l):
            if l.lstrip().startswith("#"):
                return None
            try:
                t = shlex.split(l.split("#", 1)[0])
            except ValueError:
                return None
            return t[0] if t else None
        _vn = {v.name for v in videos}
        _ln = [l for l in _ln if _nazwa(l) is None or _nazwa(l) in _vn or not _nazwa(l).startswith("klip_")]   # klipy pominięte (np. bez jedzenia) wylatują też z zachowanego planu
        w_planie = {_nazwa(l) for l in _ln} - {None}
        brak = [v for v in videos if v.name not in w_planie]
        for v in brak:
            poprz = [u.name for u in videos[:videos.index(v)] if u.name in w_planie]
            idx = max((i for i, l in enumerate(_ln) if _nazwa(l) == poprz[-1]), default=len(_ln) - 1) + 1 if poprz else \
                next((i for i, l in enumerate(_ln) if _nazwa(l)), len(_ln))
            _ln.insert(idx, f"{v.name}   # {times[v][0].strftime('%H:%M')} - dodany później")
            w_planie.add(v.name)
        if True:
            ko.write_text("\n".join(_ln) + "\n", encoding="utf-8")
            rep.append(f"Dopisane do planu klipy dodane później: {', '.join(v.name for v in brak)}")

    if use_existing and reczne_ciecia:   # plan zachowany (np. po poprawkach) – ręczne przycięcia z Montażowni i tak wchodzą
        nowe, zm = [], 0
        for line in ko.read_text(encoding="utf-8").splitlines():
            kod, _, kom = line.partition("#") if not line.lstrip().startswith("#") else ("", "", line)
            try:
                tk = shlex.split(kod)
            except ValueError:
                tk = []
            rc = reczne_ciecia.get(tk[0]) if tk else None
            if rc:
                names = [t for t in tk if "=" not in t]
                opts = [t for t in tk if "=" in t]
                if rc.get("od") is not None:
                    opts = [o for o in opts if not o.startswith("od=")] + [f"od={float(rc['od']):.2f}"]
                if rc.get("do") is not None:
                    _do = float(rc["do"])
                    _ws = (trans.get(tk[0]) or {}).get("words") or []
                    if (day / f"orig_{tk[0]}.bak").exists() and _ws:
                        _do = max(_do, max(float(w["end"]) for w in _ws) + 0.3)
                    opts = [o for o in opts if not o.startswith("do=")] + [f"do={_do:.2f}"]
                for a, b in rc.get("wytnij", []):
                    w = f"wytnij={float(a):.2f}-{float(b):.2f}"
                    if w not in opts:
                        opts.append(w)
                line = " ".join([shlex.quote(x) for x in names] + opts) + (f"   #{kom}" if kom else "")
                zm += 1
            nowe.append(line)
        if zm:
            ko.write_text("\n".join(nowe) + "\n", encoding="utf-8")
            rep.append(f"Ręczne przycięcia z Montażowni dopisane do planu ({zm} klip.)")

    if not use_existing:
        free = {meal_from_file(i.name): i for i in images if meal_from_file(i.name)}
        unnamed = [i for i in images if not meal_from_file(i.name)]
        lines = [f"# AUTO [{fh}] - plan przygotowany automatycznie; możesz go poprawić ręcznie", ""]
        meals, shots, how = {}, {}, {}
        pre = {}   # zrzuty bez nazwy (np. z Zjadai) -> do klipu nagranego tuż przed zrobieniem zrzutu
        for img in sorted(unnamed, key=lambda i: i.stat().st_mtime):
            it = dt.datetime.fromtimestamp(img.stat().st_mtime, TZ)
            cand = [v for v in videos if v not in pre and o_jedzeniu(trans.get(v.name, {}).get("text", "")) and times[v][0] <= it + dt.timedelta(minutes=2)
                    and it - times[v][0] <= dt.timedelta(hours=3)]
            if cand:
                pre[max(cand, key=lambda v: times[v][0])] = img
        unnamed = [i for i in unnamed if i not in pre.values()]
        for v in videos:
            meals[v] = meal_from_speech(trans.get(v.name, {}).get("text", "")) if o_jedzeniu(trans.get(v.name, {}).get("text", "")) else None   # „cardio na wieczór” ≠ kolacja
            shot = free.pop(meals[v], None) if meals[v] else None
            if v in pre:
                if shot is not None:
                    free[meals[v]] = shot
                shot = pre[v]
                how[v] = "wg godziny zrzutu"
            if shot is None and meals[v] and meals[v] != "drugie" and unnamed:
                shot = unnamed.pop(0)       # zrzuty bez nazwy posiłku -> po kolei
            shots[v] = shot
            if shot and v not in how:
                how[v] = "z mowy"
        # karty ustawione ręcznie w aplikacji (karty.json) mają pierwszeństwo
        kj = day / "karty.json"
        manual = json.loads(kj.read_text()) if kj.exists() else {}
        byname = {i.name: i for i in images}
        for v in videos:
            if v.name in manual:
                c = byname.get(manual[v.name] or "")
                if shots[v] and shots[v] != c:
                    free[meal_from_file(shots[v].name) or shots[v].name] = shots[v]
                shots[v], how[v] = c, "ręcznie"
                if c:
                    meals[v] = meal_from_file(c.name) or meals[v]
        taken = {s for s in shots.values() if s}
        free = {k: i for k, i in free.items() if i not in taken}
        unnamed = [i for i in unnamed if i not in taken]
        # karty, których nie udało się dopasować z mowy -> do klipów bez karty, wg godziny nagrania
        left_cards = sorted(free.items(), key=lambda kv: MEAL_ORDER.index(kv[0]) if kv[0] in MEAL_ORDER else 99)
        last_t = None
        for meal_key, img in left_cards:
            cand = [v for v in videos if shots[v] is None and v.name not in manual and (last_t is None or times[v][0] >= last_t)]
            if not cand:
                break
            want = MEAL_HOUR.get(meal_key, 14.0)
            v = min(cand, key=lambda x: abs(times[x][0].hour + times[x][0].minute / 60 - want))
            shots[v], meals[v], how[v] = img, meals[v] or meal_key, "wg godziny nagrania – sprawdź"
            free.pop(meal_key, None)
            last_t = times[v][0]
        # przekąska zawsze przed kolacją (nawet gdy nagrana później)
        kol = [i for i, v in enumerate(videos) if meals.get(v) == "kolacja"]
        if kol:
            przek = [v for v in videos[kol[0]:] if meals.get(v) == "przekaska"]
            if przek:
                videos = videos[:kol[0]] + przek + [v for v in videos[kol[0]:] if v not in przek]
                rep.append("Kolejność: przekąska przesunięta przed kolację")
        for v in videos:
            info = dict(trans.get(v.name, {}))
            info["silences"], info["dur"] = audio_silences(v)
            text = info.get("text", "")
            meal, shot = meals[v], shots[v]
            opts, reasons = auto_cuts(info)
            rc = reczne_ciecia.get(v.name)
            if rc:   # przycięte ręcznie w Montażowni – ma pierwszeństwo przed automatem
                if rc.get("od") is not None:
                    opts = [o for o in opts if not o.startswith("od=")] + [f"od={float(rc['od']):.2f}"]
                if rc.get("do") is not None:
                    _do = float(rc["do"])
                    if (day / f"orig_{v.name}.bak").exists() and info.get("words"):   # dograny głos nie może zostać ucięty
                        _do = max(_do, max(float(w["end"]) for w in info["words"]) + 0.3)
                    opts = [o for o in opts if not o.startswith("do=")] + [f"do={_do:.2f}"]
                opts += [f"wytnij={float(a):.2f}-{float(b):.2f}" for a, b in rc.get("wytnij", [])]
                reasons.append(f"ręcznie w Montażowni: {rc}")
            parts = [shlex.quote(v.name)] + ([shlex.quote(shot.name)] if shot else []) + opts
            lines.append(" ".join(parts) + f"   # {times[v][0].strftime('%H:%M')} {meal or '-'}")
            desc = f"{times[v][0].strftime('%H:%M')}  {v.name}  ->  " + \
                   (f"{meal or '?'} + zrzut {shot.name} ({how.get(v, '')})" if shot else f"{meal or 'bez posiłku'}, bez zrzutu")
            rep.append(desc)
            rep += [f"      {r}" for r in reasons]
            rep += [f"      transkrypcja: {w}" for w in info.get("warnings", [])
                    if not w.startswith(("POWTÓRKA", "PRZEKLEŃSTWO", "SZUM"))]
            if not text.strip():
                rep.append("      UWAGA: brak mowy w tym klipie")
        left = list(free.values()) + unnamed
        if left:
            rep.append("UWAGA: zrzuty bez dopasowanego klipu: " + ", ".join(i.name for i in left))
        ko.write_text("\n".join(lines) + "\n", encoding="utf-8")
    else:
        rep.append(ko.read_text(encoding="utf-8").strip())
    try:
        zjadai_karty(day, ko, videos, times, rep, trans)
    except Exception as e:
        rep.append(f"Zjadai: karty pominięte ({e.__class__.__name__}: {e})")

    nazwa = f"dzien_{n}" if (n is not None and title and str(n) in title[0]) else day.name
    summ = day_summary(day_date, n, title)
    if summ:
        summ["seria"] = (seria_dnia(day_date) or ("redukcja",))[0]
        summ["posilki"] = [{k: m.get(k) for k in ("name", "kcal", "items")} for m in summ["meals"].values()]   # pełna lista z Fitatu/dziennika (do opisów)
        karty = counter_plan(ko, summ.pop("meals"), trans)
        summ["licznik"] = {c: m["kcal"] for c, m in karty.items()}
        summ["karty"] = {c: {k: m.get(k) for k in ("name", "kcal", "p", "c", "f", "items")} for c, m in karty.items()}
        (day / "podsumowanie.json").write_text(json.dumps(summ, ensure_ascii=False), encoding="utf-8")
        rep.append(f"Podsumowanie na końcu: {summ['kcal']} kcal, B {summ['p']} / W {summ['c']} / T {summ['f']}")
    else:
        (day / "podsumowanie.json").unlink(missing_ok=True)
        rep.append("Podsumowanie na końcu: brak danych z dziennika z tego dnia")
    rep.append(f"Plik wynikowy: gotowe/{nazwa}.mp4")
    print("\n".join(rep), flush=True)
    (day / "raport.txt").write_text("\n".join(rep) + "\n", encoding="utf-8")

    if args.tylko_plan:
        return
    print("\nMontaż...", flush=True)
    r = subprocess.run([sys.executable, str(HERE / "montuj.py"), str(day),
                        "--tytul", "|".join(title), "--nazwa", nazwa])
    sys.exit(r.returncode)


if __name__ == "__main__":
    main()
