"""Seria „Dziwne połączenia”: 2 odcinki w tygodniu (wt i pt 15:00). Bartłomiej wrzuca nagranie, a odcinek trafia
w najbliższy wolny termin, zawsze dopiero następnego dnia lub później
z licznikiem dnia i nazwą połączenia na ekranie."""
import json, subprocess, threading, time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, JSONResponse

from social import ROOT

TZ = ZoneInfo("Europe/Warsaw")
DIR = ROOT / "polaczenia"
DIR.mkdir(parents=True, exist_ok=True)
SF = DIR / "stan.json"
FONT = Path(__file__).parent / "faceless_fonts" / "Inter-Black.otf"
DNI = (1, 4)  # wtorek, piątek
NAZWY_DNI = "wt i pt"
PRZYP_OD = datetime(2027, 1, 1, tzinfo=TZ)  # przypomnienia dopiero od startu serii
GODZ, MIN = 15, 0
router = APIRouter()
_lock = threading.Lock()

PLAN = ["Chipsy z Nutellą", "Ogórek kiszony z Nutellą", "Banan z musztardą", "Pierniki z chipsami", "Lody z ketchupem",
        "Czekoladowy Mikołaj z kabanosem", "Kabanos w Nutelli", "Parówka z Nutellą", "Mandarynka z chipsami", "Ser żółty z dżemem",
        "Chipsy z lodami", "Śledź z Nutellą", "Ogórek kiszony z lodami", "Banan z chipsami", "Piernik z kabanosem",
        "Kabanos z dżemem", "Makowiec z serem żółtym", "Lody z musztardą", "Śledź z dżemem", "Kapusta kiszona z czekoladą",
        "Mandarynka w Nutelli", "Czekoladowy Mikołaj z serem żółtym", "Pierniki z musztardą", "Śledź, piernik i mandarynka z Nutellą"]


def _S():
    try:
        return json.loads(SF.read_text())
    except Exception:
        return {"dni": {}, "wlasne": {}}


def _save(S):
    SF.write_text(json.dumps(S, ensure_ascii=False, indent=1))


def nazwa(n, S=None):
    S = S or _S()
    return S["wlasne"].get(str(n)) or (PLAN[n - 1] if n <= len(PLAN) else "")


def _pub(n, S=None):
    """Najbliższy wtorek/piątek GODZ:MIN od jutra, którego nie zajmuje inny odcinek."""
    S = S or _S()
    zajete = {x.get("pub_ts") for k, x in S["dni"].items() if k != str(n) and x.get("status") == "zaplanowany"}
    d = datetime.now(TZ).date() + timedelta(days=1)
    while True:
        w = datetime.combine(d, datetime.min.time(), TZ).replace(hour=GODZ, minute=MIN)
        if d.weekday() in DNI and w.timestamp() not in zajete:
            return w
        d += timedelta(days=1)


def _opis(n, nz, w):
    tagi = "#dziwnepolaczenia #jedzenie #foodtok" + (" #vlogmas" if w.month == 12 and w.day <= 24 else "")
    return f"Dziwne połączenia #{n}. {nz}. Zjadłbyś to? Napisz, co mam połączyć następnym razem 👇\n{tagi}"


def _nakladka(n, nz, out):
    from PIL import Image, ImageDraw, ImageFont
    im = Image.new("RGBA", (1080, 1920), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    f1 = ImageFont.truetype(str(FONT), 60)
    t1 = f"#{n}"
    w1 = d.textlength(t1, font=f1)
    d.rounded_rectangle(((1080 - w1) / 2 - 34, 160, (1080 + w1) / 2 + 34, 262), 51, fill=(157, 140, 240, 235))
    d.text((540, 211), t1, font=f1, fill="white", anchor="mm")
    sz, txt = 64, nz.upper()
    f2 = ImageFont.truetype(str(FONT), sz)
    lines = [txt]
    if d.textlength(txt, font=f2) > 960:
        ws = txt.split()
        h = (len(ws) + 1) // 2
        lines = [" ".join(ws[:h]), " ".join(ws[h:])]
        while sz > 36 and max(d.textlength(x, font=f2) for x in lines) > 960:
            sz -= 4
            f2 = ImageFont.truetype(str(FONT), sz)
    y = 330
    for ln in lines:
        d.text((540, y), ln, font=f2, fill="white", anchor="mm", stroke_width=6, stroke_fill=(0, 0, 0, 220))
        y += sz + 14
    im.save(out)


def render(src, out, n, nz):
    png = DIR / f"nakladka{n}.png"
    _nakladka(n, nz, png)
    vf = "[0:v]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,setsar=1[v];[v][1:v]overlay=0:0[o]"
    r = subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(src), "-i", str(png), "-filter_complex", vf, "-map", "[o]", "-map", "0:a:0?",
                        "-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k",
                        "-movflags", "+faststart", str(out)], capture_output=True, text=True, timeout=900)
    if r.returncode:
        raise RuntimeError(r.stderr[-400:])


def _do(n, src):
    import planer
    S = _S()
    nz = nazwa(n, S)
    d = S["dni"].setdefault(str(n), {})
    d.update(status="montuje się", nazwa=nz, err="")
    _save(S)
    out = DIR / f"dzien{n}.mp4"
    try:
        render(src, out, n, nz)
        w = _pub(n)
        opis = _opis(n, nz, w)
        src_id = f"dp:{n}:{int(time.time())}"
        it = planer._add({"src": src_id, "kind": "film", "series": "polaczenia", "group": "prywatne", "label": f"Dziwne połączenia {n}: {nz}",
                          "file": str(out), "when": w.timestamp(), "platforms": planer._film_pl(), "caption": opis, "tiktok": opis,
                          "yt_title": f"{nz} 😳 Dziwne połączenia #{n} #shorts"[:90], "yt_desc": opis})
        if it:
            with planer._lock:
                P = planer.plan()
                old = d.get("pid")
                for x in P:
                    if x["id"] == it["id"]:
                        x["status"] = "approved"
                P = [x for x in P if not (old and x["id"] == old and x.get("status") not in ("published", "publishing"))]
                planer.save(P)
        with _lock:
            S = _S()
            S["dni"][str(n)].update(status="zaplanowany", pub=w.strftime("%d.%m %H:%M"), pub_ts=w.timestamp(), pid=it and it["id"])
            _save(S)
    except Exception as e:
        with _lock:
            S = _S()
            S["dni"][str(n)].update(status="błąd", err=str(e)[:300])
            _save(S)
    finally:
        try:
            Path(src).unlink()
        except Exception:
            pass


def _petla():
    """O 10:00 w dzień przed wtorkiem/piątkiem przypomnienie, jeśli na jutro nie ma odcinka."""
    last = None
    while True:
        try:
            now = datetime.now(TZ)
            jutro = (now + timedelta(days=1)).date()
            if now >= PRZYP_OD and now.hour == 10 and last != now.date() and jutro.weekday() in DNI:
                S = _S()
                if not any(x.get("pub_ts") and datetime.fromtimestamp(x["pub_ts"], TZ).date() == jutro for x in S["dni"].values()):
                    n = _nast(S)
                    from extra import push_all
                    push_all("🍫 Dziwne połączenia", f"Nagraj dziś #{n}: {nazwa(n, S)}. Wychodzi jutro o {GODZ}:{MIN:02d}", "/polaczenia")
                last = now.date()
        except Exception:
            pass
        time.sleep(600)


def _nast(S):
    n = 1
    while str(n) in S["dni"] and S["dni"][str(n)].get("status") != "błąd":
        n += 1
    return n


threading.Thread(target=_petla, daemon=True).start()


@router.get("/api/polaczenia")
def stan():
    S = _S()
    nast = _nast(S)
    ile = max(len(PLAN), max([int(k) for k in S["dni"]] + [0]) + 3, nast + 2)
    dni = []
    for n in range(1, ile + 1):
        x = S["dni"].get(str(n), {})
        dni.append({"n": n, "nazwa": nazwa(n, S),
                    "status": x.get("status", ""), "pub": x.get("pub", ""), "err": x.get("err", ""), "plik": (DIR / f"dzien{n}.mp4").exists()})
    return {"dni": dni, "nastepny": nast, "godz": f"{GODZ}:{MIN:02d}", "dni_tyg": NAZWY_DNI, "kiedy": _pub(nast, S).strftime("%d.%m")}


@router.post("/api/polaczenia/{n}/nazwa")
async def ustaw(n: int, req: Request):
    b = await req.json()
    with _lock:
        S = _S()
        v = (b.get("nazwa") or "").strip()[:60]
        if v:
            S["wlasne"][str(n)] = v
        else:
            S["wlasne"].pop(str(n), None)
        _save(S)
    return {"ok": True}


@router.put("/api/polaczenia/{n}/plik")
async def wrzuc(n: int, req: Request):
    if not 1 <= n <= 400:
        return JSONResponse({"error": "zły dzień"}, 400)
    tmp = DIR / f"surowy{n}_{int(time.time())}.mp4"
    with tmp.open("wb") as fh:
        async for ch in req.stream():
            fh.write(ch)
    if tmp.stat().st_size < 50_000:
        tmp.unlink()
        return JSONResponse({"error": "plik za mały"}, 400)
    with _lock:
        S = _S()
        S["dni"].setdefault(str(n), {})["status"] = "montuje się"
        _save(S)
    threading.Thread(target=_do, args=(n, tmp), daemon=True).start()
    return {"ok": True}


@router.get("/api/polaczenia/{n}/film")
def film(n: int):
    f = DIR / f"dzien{n}.mp4"
    return FileResponse(f) if f.exists() else JSONResponse({"error": "nie ma"}, 404)
