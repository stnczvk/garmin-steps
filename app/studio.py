"""Studio montażu w Centrum: głosówki na wstęp, ujęcia formy, wybór na dany film i dane dnia z Dziennika.
Pliki leżą tam, skąd bierze je montaż Dziennika (/root/dziennik/montaz/glos i /pozowanie) – nic nie trzeba kopiować."""
import json, os, re, sqlite3, subprocess, time
from datetime import date, timedelta
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse

router = APIRouter()
DZ = Path(os.environ.get("DZIENNIK_HOME", "/root/dziennik"))
GLOS = DZ / "montaz" / "glos"
POZY = DZ / "montaz" / "pozowanie"
JOBS = DZ / "montaz" / "zadania"
DZ_DB = DZ / "dziennik.db"
AUD = (".m4a", ".mp3", ".wav", ".webm", ".aac", ".caf", ".ogg")
VID = (".mov", ".mp4", ".m4v")
JID = re.compile(r"^\d{8}-\d{6}-[0-9a-f]{4}$")


def _rj(p, d):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except Exception:
        return d


def _day(jid):
    if not JID.match(jid or ""):
        return None
    return next((JOBS / jid).glob("dzien_*"), None)


def _safe(name, ext):
    return bool(re.match(r"^[\w.-]+$", name or "")) and name.lower().endswith(ext)


# ---------- głosówki ----------
@router.get("/api/studio/glosy")
def glosy():
    hist = _rj(GLOS / "historia_glosu.json", {})
    dni = {}
    for k, v in hist.items():
        dni.setdefault(v, []).append(int(k))
    out = []
    for f in sorted(GLOS.glob("glos_*"), key=lambda f: f.stat().st_mtime, reverse=True) if GLOS.is_dir() else []:
        if not f.name.lower().endswith(AUD):
            continue
        t = f.with_name(f.name + ".txt")
        out.append({"name": f.name, "tekst": t.read_text(encoding="utf-8").strip() if t.exists() else "",
                    "at": int(f.stat().st_mtime), "dni": sorted(dni.get(f.name, []))[-5:]})
    return {"glosy": out}


@router.get("/api/studio/glosy/{name}")
def glos_plik(name: str):
    f = GLOS / name
    if not _safe(name, AUD) or not f.is_file():
        return {"ok": False}
    return FileResponse(f)


@router.put("/api/studio/glosy")
async def glos_wgraj(req: Request, ext: str = "m4a"):
    ext = re.sub(r"[^a-z0-9]", "", ext.lower())[:4] or "m4a"
    if "." + ext not in AUD:
        return {"ok": False, "error": "nieobsługiwany format"}
    GLOS.mkdir(parents=True, exist_ok=True)
    fn = time.strftime("glos_%Y%m%d-%H%M%S.") + ext
    tmp = GLOS / (fn + ".part")
    with tmp.open("wb") as fh:
        async for ch in req.stream():
            fh.write(ch)
    if tmp.stat().st_size < 2000:
        tmp.unlink(missing_ok=True)
        return {"ok": False, "error": "nagranie za krótkie"}
    tmp.replace(GLOS / fn)
    return {"ok": True, "name": fn}


@router.delete("/api/studio/glosy/{name}")
def glos_usun(name: str):
    f = GLOS / name
    if not _safe(name, AUD) or not f.is_file():
        return {"ok": False}
    kosz = GLOS / "_kosz"   # do kosza, nie na zawsze
    kosz.mkdir(exist_ok=True)
    f.replace(kosz / name)
    t = f.with_name(name + ".txt")
    if t.exists():
        t.replace(kosz / t.name)
    return {"ok": True}


# ---------- ujęcia formy na wstęp ----------
@router.get("/api/studio/pozy")
def pozy():
    hist = _rj(POZY / "historia_hookow.json", {})
    out = []
    for f in sorted(POZY.glob("*"), key=lambda f: f.stat().st_mtime, reverse=True) if POZY.is_dir() else []:
        if f.suffix.lower() in VID:
            out.append({"name": f.name, "at": int(f.stat().st_mtime), "silka": f.name.startswith("silka_")})
    return {"pozy": out, "ostatnie": dict(list(sorted(hist.items(), key=lambda x: int(x[0])))[-7:])}


@router.get("/api/studio/pozy/{name}/thumb")
def poza_thumb(name: str):
    f = POZY / name
    if not _safe(name, VID) or not f.is_file():
        return {"ok": False}
    th = POZY / ".miniatury" / f"{f.stem}_{int(f.stat().st_mtime)}.jpg"
    if not th.exists():
        th.parent.mkdir(exist_ok=True)
        subprocess.run(["ffmpeg", "-y", "-ss", "1", "-i", str(f), "-frames:v", "1", "-vf", "scale=180:-2", "-q:v", "5", str(th)],
                       capture_output=True, timeout=60)
    return FileResponse(th) if th.exists() else {"ok": False}


@router.get("/api/studio/pozy/{name}")
def poza_plik(name: str):
    f = POZY / name
    if not _safe(name, VID) or not f.is_file():
        return {"ok": False}
    return FileResponse(f)


@router.put("/api/studio/pozy")
async def poza_wgraj(req: Request, ext: str = "mov", silka: int = 0):
    ext = re.sub(r"[^a-z0-9]", "", ext.lower())[:4] or "mov"
    if "." + ext not in VID:
        return {"ok": False, "error": "nieobsługiwany format"}
    POZY.mkdir(parents=True, exist_ok=True)
    fn = time.strftime(("silka_" if silka else "poza_") + "%Y%m%d-%H%M%S.") + ext
    tmp = POZY / (fn + ".part")
    with tmp.open("wb") as fh:
        async for ch in req.stream():
            fh.write(ch)
    tmp.replace(POZY / fn)
    return {"ok": True, "name": fn}


# ---------- wybór na konkretny film ----------
@router.get("/api/studio/{jid}/wstep")
def wstep(jid: str):
    d = _day(jid)
    if not d:
        return {"ok": False}
    rd = lambda n: (d / n).read_text(encoding="utf-8").strip() if (d / n).exists() else ""
    return {"ok": True, "glos": rd("glos_wstep.txt"), "poza": rd("wstep_poza.txt")}


@router.post("/api/studio/{jid}/wstep")
async def wstep_set(jid: str, req: Request):
    d = _day(jid)
    if not d:
        return {"ok": False}
    b = await req.json()
    for klucz, plik, ext, kat in (("glos", "glos_wstep.txt", AUD, GLOS), ("poza", "wstep_poza.txt", VID, POZY)):
        if klucz in b:
            v = str(b.get(klucz) or "")
            if v and (not _safe(v, ext) or not (kat / v).is_file()):
                return {"ok": False, "error": f"brak pliku {v}"}
            if v:
                (d / plik).write_text(v + "\n", encoding="utf-8")
            else:
                (d / plik).unlink(missing_ok=True)   # puste = wybór automatyczny
    return wstep(jid)


# ---------- dane dnia z Dziennika ----------
@router.get("/api/studio/{jid}/dane")
def dane(jid: str):
    d = _day(jid)
    if not d:
        return {"ok": False}
    dt = date(int(jid[:4]), int(jid[4:6]), int(jid[6:8]))
    if int(jid[9:11]) < 5:   # montaż po północy = film z poprzedniego dnia
        dt -= timedelta(days=1)
    D = {}
    try:
        con = sqlite3.connect(f"file:{DZ_DB}?mode=ro", uri=True, timeout=5)
        ps = [f"activity/{dt}", f"vlog/{dt}", f"fitatu/{dt}"]
        D = {p: json.loads(x) for p, x in con.execute(f"SELECT path, data FROM docs WHERE path IN (?,?,?)", ps).fetchall() if x}
        con.close()
    except Exception:
        pass
    act = D.get(f"activity/{dt}") or {}
    zj = _rj(d / "zjadai_podsumowanie.json", {})
    tot = (D.get(f"fitatu/{dt}") or {}).get("total") or (D.get(f"vlog/{dt}") or {}).get("total") or {}
    kcal = zj.get("kcal") or tot.get("kcal")
    pm = DZ / "montaz" / "pomiary"
    return {"ok": True, "data": str(dt), "waga": act.get("bw"), "kroki": act.get("steps"), "kcal": round(kcal) if kcal else None,
            "kcal_src": "Zjadai" if zj.get("kcal") else ("Dziennik" if tot.get("kcal") else ""),
            "pomiary": (pm / f"{dt}.json").exists() or (pm / f"{dt}.png").exists()}
