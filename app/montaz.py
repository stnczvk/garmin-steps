"""Montażownia: filmy montowane automatycznie (daily jedzenie z Dziennika na tym samym VPS, vlog z Maca – etap 2).

Jedzenie: zadania montażu Dziennika (/root/dziennik/montaz/zadania) – lista, podgląd, pobieranie filmu.
Strażnik montażu sprawdza każdy gotowy film (obraz, dźwięk, czarne klatki, cisza, długość) i czyta raport
z cięć; uwagi daje jako gotową poprawkę, którą jednym kliknięciem wysyłasz do montażu w Dzienniku.
Akcje w Dzienniku (ponów / popraw) wymagają w /root/social/.env:  DZIENNIK_PASS=<hasło do dziennika>
"""
import asyncio, json, os, re, subprocess, threading, time
from pathlib import Path

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, JSONResponse

router = APIRouter()
DZ = Path(os.environ.get("DZIENNIK_HOME", "/root/dziennik"))
JOBS = DZ / "montaz" / "zadania"
DZ_LOCAL = os.environ.get("DZIENNIK_LOCAL", "http://127.0.0.1:8100")
DZ_URL = os.environ.get("DZIENNIK_URL", "https://bartek-dziennik.duckdns.org")
JID = re.compile(r"^[0-9]{8}-[0-9]{6}-[a-z0-9]{4}$")
_dz = {"cookie": None}


def _masa_tags(text, want=("#masa", "#dc", "#viral")):   # 31.12.2026: #dc i #viral zamiast #nadwyzkakaloryczna i #cojemwciagudnia (lepszy zasięg)
    """Od 11.12.2026 masa: wywala hasztagi o redukcji/odchudzaniu, dokłada hasztagi masy do bloku hasztagów."""
    import re as _r
    t = _r.sub(r"(?<![\w#])#\w*(?:redukc|odchudz|deficyt|chudn|nadwyzkakaloryczn|cojemwciagudnia)\w*", "", text or "", flags=_r.I)
    t = _r.sub(r"[ \t]{2,}", " ", t).rstrip()
    _f = lambda x: x.lower().translate(str.maketrans("ąćęłńóśźż", "acelnoszz"))
    brak = [h for h in want if not _r.search(_r.escape(_f(h)) + r"(?![\w])", _f(t))]
    if brak:
        t += " " + " ".join(brak)
    return t.strip()


def _zj_tags(text, ment):
    """Konkurs Zjadai: oznaczenia (@zjadai, @ogsliwa) przed blokiem hashtagów, #zjadaichallenge w hashtagach."""
    import re as _r
    t = text or ""
    for m in ment:
        t = _r.sub(r"(?<![\w.@])" + _r.escape(m) + r"(?![\w.])\s?", "", t, flags=_r.I)
    t = t.rstrip()
    if not _r.search(r"#zjadaichallenge(?![\w.])", t, _r.I):
        t += " #zjadaichallenge"
    m = _r.search(r"(?:(?<=\s)|^)#[\w-]+(?:\s+#[\w-]+)*\s*$", t)
    tag = " ".join(ment)
    if not m:
        return (t + " " + tag).strip()
    a = m.start()
    return (t[:a].rstrip() + ("\n\n" if "\n" in t[:a] or a == 0 else " ") + tag + " " + t[a:]).strip() if a else (tag + " " + t)


def _rd(name, default):
    from social import _read
    return _read(name, default)


def _wr(name, data):
    from social import _write
    _write(name, data)


def _job(jid):
    if not JID.match(jid or ""):
        return None
    d = JOBS / jid
    return d if d.is_dir() else None


def _alive(d):
    """Czy dla tego zadania działa jeszcze proces montażu (montaz_job.py <katalog>)."""
    m = d / ".przygotowanie"   # trwa dokładanie głosów (przed startem montażu) – to też „żyje”
    if m.exists() and time.time() - m.stat().st_mtime < 900:
        return True
    key = str(d)
    try:
        for p in Path("/proc").iterdir():
            if p.name.isdigit():
                try:
                    c = (p / "cmdline").read_bytes().replace(b"\0", b" ").decode(errors="ignore")
                except Exception:
                    continue
                if "montaz_job" in c and key in c:
                    return True
    except Exception:
        return True   # nie da się sprawdzić – nie zgadujemy
    return False


def _status(d):
    try:
        st = json.loads((d / "status.json").read_text())
    except Exception:
        st = {}
    if st.get("state") == "working" and time.time() - st.get("at", 0) > 1800:
        st.update(state="error", error="Montaż przestał odpowiadać (ponad 30 min bez postępu).")
    elif st.get("state") == "working" and time.time() - st.get("at", 0) > 90 and not _alive(d):
        # status „montuje się”, a procesu montażu już nie ma (padł albo serwer się zrestartował)
        f = d / "gotowe"
        if f.is_dir() and any(f.glob("*.mp4")):
            st.update(state="done", step="Gotowy", film=st.get("film") or sorted(f.glob("*.mp4"))[-1].name)
        else:
            st.update(state="error", error="Montaż został przerwany (proces nie działa) – kliknij Spróbuj ponownie.")
    if st.get("state") == "uploading":
        # wysyłanie z telefonu / karty z Dziennika – jeśli nic się nie dzieje od 15 min, mówimy wprost, co się stało
        try:
            files = [f for f in d.rglob("*") if f.is_file()]
            last = max(f.stat().st_mtime for f in files)
            clips = [f for f in files if f.suffix.lower() in (".mov", ".mp4", ".m4v") and "gotowe" not in f.parts]
        except Exception:
            last, clips = time.time(), []
        if time.time() - last > 900:
            st["stalled"] = True
            st["clips"] = len(clips)
            st["step"] = (f"Klipy wysłane ({len(clips)}), ale montaż nie wystartował – Dziennik nie dokończył kart. Uruchom montaż ręcznie."
                          if clips else "Wysyłanie klipów przerwane – nic nie doszło. Zacznij jeszcze raz (ekran telefonu nie może gasnąć).")
    try:
        st["title"] = json.loads((d / "title.json").read_text())
    except Exception:
        st["title"] = []
    st["id"] = d.name
    st["kind"] = "jedzenie"
    return st


def _film(d, st):
    f = d / "gotowe" / str(st.get("film", ""))
    return f if st.get("state") == "done" and f.is_file() else None


@router.get("/api/mont/{jid}/kadr")
def mont_kadr(jid: str):
    """Ostra klatka ze środka gotowego filmu – tło karty montażu na ekranie głównym."""
    import shutil
    d = _job(jid)
    st = _status(d) if d else {}
    f = _film(d, st) if d else None
    if not f:
        return JSONResponse({"error": "brak filmu"}, status_code=404)
    out = d / ".kadr.jpg"
    if not out.exists() or out.stat().st_mtime < f.stat().st_mtime:
        ff = shutil.which("ffmpeg") or "ffmpeg"
        try:
            dur = float(subprocess.run([shutil.which("ffprobe") or "ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(f)],
                                       capture_output=True, text=True, timeout=20).stdout.strip() or 20)
        except Exception:
            dur = 20.0
        subprocess.run([ff, "-y", "-v", "error", "-ss", f"{max(1.0, dur * 0.45):.2f}", "-i", str(f), "-frames:v", "1", "-vf", "scale=900:-2", "-q:v", "3", str(out)],
                       timeout=60, check=False)
    if not out.exists():
        return JSONResponse({"error": "nie udało się"}, status_code=500)
    return FileResponse(out, media_type="image/jpeg", headers={"Cache-Control": "max-age=3600"})


@router.get("/api/mont/jobs")
def jobs(lite: int = 0):
    out = []
    hidden = set(_rd("mont_hidden.json", []))
    if JOBS.is_dir():
        for d in sorted((x for x in JOBS.iterdir() if x.is_dir() and JID.match(x.name)), reverse=True)[:30]:
            if d.name in hidden:
                continue
            st = _status(d)
            st.pop("log", None)
            if lite:   # ekran Dziś: bez ciężkich pól (raport cięć, transkrypcja)
                for k in ("raport", "transkrypcja", "napisy", "log_full"):
                    st.pop(k, None)
            st["check"] = _rd("mont_checks.json", {}).get(d.name)
            out.append(st)
    return {"ok": JOBS.is_dir(), "jobs": out, "dziennik": DZ_URL, "can_act": bool(os.environ.get("DZIENNIK_PASS")),
            "vlog": {"helper": None, "jobs": []} if lite else _rd("mont_vlog.json", {"helper": None, "jobs": []}),
            "error": None if JOBS.is_dir() else f"Nie widzę montaży Dziennika w {JOBS}"}


@router.post("/api/mont-clean")
async def mont_clean(req: Request):
    """Usuwa nieudane próby montażu (vlog/przepis z listy, jedzenie – ukrywa) razem z ich powiadomieniami.
    {"vjob": id} | {"job": id} | {"all_failed": true}"""
    b = await req.json()
    vj, fj = set(), set()
    with _vl:
        v = _V()
        for j in v["jobs"]:
            if j["state"] == "error" and (b.get("all_failed") or j["id"] == b.get("vjob")):
                vj.add(j["id"])
        v["jobs"] = [j for j in v["jobs"] if j["id"] not in vj]
        _wr("mont_vlog.json", v)
    for jid in vj:
        shutil.rmtree(VUP / os.path.basename(jid), ignore_errors=True)
    if JOBS.is_dir():
        for d in JOBS.iterdir():
            if d.is_dir() and JID.match(d.name) and (b.get("all_failed") or d.name == b.get("job")) and (lambda st: st.get("state") == "error" or st.get("stalled"))(_status(d)):
                fj.add(d.name)
    if fj:
        _wr("mont_hidden.json", sorted({*_rd("mont_hidden.json", []), *fj})[-300:])
    from social import _read as sr, _write as sw
    N = sr("notifs.json", [])
    keep = [n for n in N if not ((n.get("data") or {}).get("vjob") in vj or (n.get("data") or {}).get("job") in fj
                                 or (b.get("all_failed") and n.get("kind") == "montaz" and str(n.get("title", "")).startswith("❌")))]
    sw("notifs.json", keep)
    return {"ok": True, "vlog": len(vj), "food": len(fj), "notifs": len(N) - len(keep)}


@router.get("/api/mont/{jid}")
def job(jid: str):
    d = _job(jid)
    if not d:
        return JSONResponse({"error": "nie ma"}, status_code=404)
    st = _status(d)
    day = next(d.glob("dzien_*"), None)
    if day and (day / "raport.txt").exists():
        st["raport"] = (day / "raport.txt").read_text(encoding="utf-8")[:4000]
    if day and (day / "transkrypcja.txt").exists():
        st["transkrypcja"] = (day / "transkrypcja.txt").read_text(encoding="utf-8")[:4000]
    st["check"] = _rd("mont_checks.json", {}).get(jid)
    try:
        st["poprawiony"] = bool(day) and (day / "kolejnosc.txt").read_text(encoding="utf-8").startswith("# POPRAWKI –") \
            and "cofnięte" not in (day / "kolejnosc.txt").read_text(encoding="utf-8").splitlines()[0]
    except Exception:
        st["poprawiony"] = False
    return st


@router.post("/api/mont/{jid}/przywroc")
async def przywroc_klipy(jid: str, req: Request):
    """Klipy pominięte filtrem „tylko jedzenie” → zawsze w filmie (zawsze.txt w folderze dnia) i ponowny montaż."""
    d = _job(jid)
    day = d and next(d.glob("dzien_*"), None)
    b = await req.json()
    kl = [os.path.basename(str(x)) for x in (b.get("klipy") or [])]
    if not day or not kl:
        return {"ok": False}
    zf = day / "zawsze.txt"
    old = set(zf.read_text(encoding="utf-8").split()) if zf.exists() else set()
    zf.write_text("\n".join(sorted(old | set(kl))) + "\n", encoding="utf-8")
    C = _rd("mont_checks.json", {})
    C.pop(jid, None)
    _wr("mont_checks.json", C)
    return {"ok": True, "klipy": sorted(old | set(kl))}


@router.post("/api/mont/{jid}/tytul")
async def zmien_tytul(jid: str, req: Request):
    """Nowy tytuł filmu (3 linijki) – wejdzie przy „Zmontuj ponownie”."""
    d = _job(jid)
    b = await req.json()
    tt = [str(x).strip()[:80] for x in (b.get("tytul") or []) if str(x).strip()][:3]
    if not d or not tt:
        return {"ok": False}
    (d / "title.json").write_text(json.dumps(tt, ensure_ascii=False))
    return {"ok": True, "tytul": tt}


@router.get("/api/mont/{jid}/karuzela")
def karuzela(jid: str):
    d = _job(jid)
    k = d / "gotowe" / "karuzela" if d else None
    info = []
    try:
        info = [l.strip() for l in (d / "log.txt").read_text(encoding="utf-8", errors="ignore").splitlines() if l.startswith("karuzela:")][-8:]
    except Exception:
        pass
    fs = sorted(k.glob("*.jpg")) if k and k.is_dir() else []
    busy = jid in _karu_busy
    if not fs and d and not busy and _karu_try.get(jid, 0) < time.time() - 900:
        try:
            _st = json.loads((d / "status.json").read_text(encoding="utf-8"))
            # po filmie karuzelę robi sam montaż (do 25 min) – wchodzimy dopiero, gdy jej po tym czasie nadal nie ma
            done = _st.get("state") == "done" and time.time() - float(_st.get("finished") or 0) > 1600
        except Exception:
            done = False
        if False and done and next(d.glob("dzien_*"), None):   # karuzele wyłączone (31.12.2026); wcześniej: karuzeli brak (np. restart serwera w trakcie) → robimy ją sami w tle
            _karu_try[jid] = time.time()
            busy = True
            threading.Thread(target=_karu_bg, args=(jid, d), daemon=True).start()
    return {"slides": [f.name for f in fs], "v": [int(f.stat().st_mtime) for f in fs], "info": info, "busy": busy}


_karu_busy, _karu_try = set(), {}


def _karu_bg(jid, d):
    _karu_busy.add(jid)
    try:
        out = _karu_run(d)
        with (d / "log.txt").open("a", encoding="utf-8") as lf:
            lf.write(out[-1500:] + "\n")
    except Exception as e:
        with (d / "log.txt").open("a", encoding="utf-8") as lf:
            lf.write(f"karuzela: {str(e)[:300]}\n")
    finally:
        _karu_busy.discard(jid)


def _karu_run(d, *extra):
    day = next(d.glob("dzien_*"), None)
    if not day:
        raise RuntimeError("brak folderu dnia")
    py = DZ / "venv" / "bin" / "python"
    tool = DZ / "src" / "app" / "montaz" / "karuzela.py"
    r = subprocess.run([str(py if py.exists() else "python3"), str(tool), str(day), str(d / "gotowe" / "karuzela"), *extra],
                       capture_output=True, text=True, timeout=1500, cwd=str(tool.parent), env=_env())
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout)[-300:])
    return r.stdout


@router.get("/api/mont/{jid}/karu-kand")
def karu_kand(jid: str, fresh: int = 0):
    """Kandydaci na zdjęcia w karuzeli (po kilkanaście klatek z każdego posiłku)."""
    d = _job(jid)
    if not d:
        return JSONResponse({"error": "nie ma"}, status_code=404)
    f = d / "gotowe" / "karuzela" / "kandydaci.json"
    if fresh or not f.exists():
        try:
            _karu_run(d, "--kandydaci")
        except Exception as e:
            return JSONResponse({"error": str(e)[:300]}, status_code=500)
    J = json.loads(f.read_text(encoding="utf-8"))
    try:
        J["wybor"] = json.loads((d / "gotowe" / "karuzela" / "wybor.json").read_text(encoding="utf-8"))
    except Exception:
        J["wybor"] = {}
    return J


@router.get("/api/mont/{jid}/karu-kand/{name}")
def karu_kand_img(jid: str, name: str):
    d = _job(jid)
    f = d / "gotowe" / "karuzela" / "kand" / os.path.basename(name) if d else None
    return FileResponse(f, media_type="image/jpeg") if f and f.is_file() else JSONResponse({"error": "nie ma"}, status_code=404)


@router.post("/api/mont/{jid}/karu-nowa")
async def karu_nowa(jid: str):
    """Karuzela od nowa z aktualnym wyglądem (np. po zmianie serii) – zostają ręcznie wybrane zdjęcia."""
    d = _job(jid)
    if not d:
        return JSONResponse({"error": "nie ma"}, status_code=404)
    import asyncio
    try:
        out = await asyncio.to_thread(_karu_run, d)
    except Exception as e:
        return JSONResponse({"error": str(e)[:300]}, status_code=500)
    return {"ok": True, "log": out[-400:]}


@router.post("/api/mont/{jid}/karu-wybor")
async def karu_wybor(jid: str, req: Request):
    """Ręczny wybór zdjęcia do slajdu posiłku → karuzela robi się od nowa (ten sam folder, te same nazwy plików)."""
    d = _job(jid)
    if not d:
        return JSONResponse({"error": "nie ma"}, status_code=404)
    b = await req.json()
    wf = d / "gotowe" / "karuzela" / "wybor.json"
    try:
        W = json.loads(wf.read_text(encoding="utf-8"))
    except Exception:
        W = {}
    if isinstance(b.get("wybor"), dict):   # kilka posiłków naraz: {klip: czas klatki} – karuzela robi się od nowa tylko raz
        for k, v in b["wybor"].items():
            W[str(k)] = float(v)
    elif b.get("reset"):
        W.pop(str(b.get("clip")), None)
    else:
        W[str(b["clip"])] = float(b["t"])
    wf.write_text(json.dumps(W), encoding="utf-8")
    import asyncio
    try:
        out = await asyncio.to_thread(_karu_run, d)
    except Exception as e:
        return JSONResponse({"error": str(e)[:300]}, status_code=500)
    return {"ok": True, "log": out[-400:]}


@router.get("/api/mont/{jid}/karuzela/{name}")
def karuzela_slide(jid: str, name: str):
    d = _job(jid)
    f = d / "gotowe" / "karuzela" / os.path.basename(name) if d else None
    return FileResponse(f, media_type="image/jpeg") if f and f.is_file() else JSONResponse({"error": "nie ma"}, status_code=404)


@router.get("/api/mont/{jid}/film")
def film(jid: str, req: Request, dl: int = 0):
    d = _job(jid)
    f = d and _film(d, _status(d))
    if not f:
        return JSONResponse({"error": "Film nie jest gotowy."}, status_code=404)
    if dl:
        return FileResponse(f, media_type="video/mp4", filename=f.name)
    from lite import stream
    return stream(f, req)


# ---------- akcje w Dzienniku (przez jego API, z hasłem z .env) ----------
def _dz_call(method, path, **kw):
    pw = os.environ.get("DZIENNIK_PASS")
    if not pw:
        raise RuntimeError("Dopisz DZIENNIK_PASS=<hasło do dziennika> do /root/social/.env i zrób social-update.")
    for attempt in range(2):
        if not _dz["cookie"]:
            r = httpx.post(DZ_LOCAL + "/api/login", json={"password": pw}, timeout=15)
            if r.status_code >= 300 or "dz" not in r.cookies:
                raise RuntimeError("Dziennik nie przyjął hasła (DZIENNIK_PASS).")
            _dz["cookie"] = r.cookies["dz"]
        r = httpx.request(method, DZ_LOCAL + path, cookies={"dz": _dz["cookie"]}, timeout=60,
                          headers={"x-forwarded-proto": "https"}, **kw)
        if r.status_code == 401 and attempt == 0:
            _dz["cookie"] = None
            continue
        return r
    return r


@router.post("/api/mont-fitatu")
async def mont_fitatu(req: Request):
    """Plik CSV z Fitatu → Dziennik (karty posiłków i podsumowanie do montażu daily)."""
    raw = await req.body()
    try:
        r = _dz_call("POST", "/api/hook/fitatu", content=raw)
    except Exception as e:
        return {"ok": False, "error": str(e)[:200]}
    j = r.json() if r.content else {}
    return j if r.status_code < 300 else {"ok": False, "error": j.get("error") or f"błąd {r.status_code}"}


@router.get("/api/mont/{jid}/napisy")
def napisy_get(jid: str):
    try:
        return _dz_call("GET", f"/api/montaz/{jid}/napisy").json()
    except Exception as e:
        return {"klipy": [], "error": str(e)[:200]}


@router.post("/api/mont/{jid}/napisy")
async def napisy_set(jid: str, req: Request):
    try:
        r = _dz_call("POST", f"/api/montaz/{jid}/napisy", json=await req.json())
    except Exception as e:
        return {"ok": False, "error": str(e)[:200]}
    j = r.json() if r.content else {}
    if r.status_code >= 300:
        return {"ok": False, "error": j.get("error") or f"błąd {r.status_code}"}
    C = _rd("mont_checks.json", {})
    C.pop(jid, None)
    _wr("mont_checks.json", C)
    return {"ok": True, "zmiany": j.get("zmiany")}


@router.post("/api/mont/{jid}/{action}")
async def act(jid: str, action: str, req: Request):
    if action == "kolejnosc":   # te ścieżki łapie ta ogólna trasa (jest wcześniej) – przekazujemy dalej
        return await kolejnosc(jid, req)
    if action == "glos-tryb":
        return glos_tryb(jid)
    if not _job(jid) or action not in ("redo", "fix", "check", "start", "cofnij"):
        return JSONResponse({"error": "nie ma"}, status_code=404)
    if action == "check":
        C = _rd("mont_checks.json", {})
        C.pop(jid, None)
        _wr("mont_checks.json", C)
        return check(jid) or {"error": "Film nie jest gotowy."}
    if action in ("redo", "start", "fix"):
        try:   # montaż od nowa → stare szkice postów z tego filmu znikają z „Zaplanowanych postów”
            import planer
            planer.drop([f"food:{jid}", f"karu:{jid}"])
        except Exception as e:
            print("planer drop", e, flush=True)
        try:   # opis z pamięci jest ze starego montażu (np. jeszcze z redukcji) – napisze się od nowa
            _c = _rd("mont_opis.json", {})
            _c.pop(jid, None); _c.pop("k:" + jid, None)
            _wr("mont_opis.json", _c)
        except Exception as e:
            print("opis cache", e, flush=True)
    if action == "cofnij":     # cofnięcie przypadkowej poprawki: cięcia sprzed niej (albo od nowa automatycznie)
        day = next(_job(jid).glob("dzien_*"))
        ko, kp = day / "kolejnosc.txt", day / "kolejnosc_przed_poprawka.txt"
        if kp.exists():
            t = kp.read_text(encoding="utf-8").splitlines()
            if t and t[0].startswith(("# AUTO", "# RĘCZNY")):
                t[0] = "# POPRAWKI – cofnięte, cięcia sprzed poprawki"
            ko.write_text("\n".join(t) + "\n", encoding="utf-8")
            kp.unlink()
        elif ko.exists() and ko.read_text(encoding="utf-8").startswith("# POPRAWKI"):
            ko.unlink()                     # brak kopii (stara poprawka) – cięcia policzą się od nowa
        zp = day / "napisy_zamiany_przed_poprawka.json"
        if zp.exists():
            zp.replace(day / "napisy_zamiany.json")
        L = _rd("mont_lessons.json", [])   # przypadkowa uwaga nie uczy montażu
        for k in range(len(L) - 1, -1, -1):
            if L[k].get("kind") == "jedzenie" and L[k].get("ep") == jid:
                L.pop(k); _wr("mont_lessons.json", L); break
        action = "redo"
    if action in ("redo", "start"):
        C = _rd("mont_checks.json", {})
        C.pop(jid, None)
        _wr("mont_checks.json", C)
        return start(jid)
    try:
        if False:
            pass
        else:
            b = await req.json()
            add_lesson("jedzenie", jid, str(b.get("comment", ""))[:600])
            r = _dz_call("POST", f"/api/montaz/{jid}/fix", json={"comment": str(b.get("comment", ""))[:1500]})
    except Exception as e:
        return {"ok": False, "error": str(e)[:200]}
    ok = r.status_code < 300
    if ok:
        C = _rd("mont_checks.json", {})
        C.pop(jid, None)
        _wr("mont_checks.json", C)
    try:
        err = None if ok else (r.json().get("error") or r.text)[:200]
    except Exception:
        err = r.text[:200]
    return {"ok": ok, "error": err}


# ---------- nowy montaż prosto z centrum (silnik montażu Dziennika na tym samym serwerze) ----------
import secrets, shutil, sys, zipfile
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

CLIP, CARD = {".mov", ".mp4", ".m4v"}, {".png", ".jpg", ".jpeg"}
DZ_APP = DZ / "src" / "app"
START_DAY = os.environ.get("MONTAZ_START", "2026-09-08")
# serie daily po redukcji (jak w Dzienniku, zrob_dzien.SERIE): od kiedy, klucz, linijka tytułu; każda liczy dni od 1
SERIE = [(date(2026, 12, 11), "masa", "100 dni na masie"),          # konkurs Zjadai (decyzja 10.12); etapy = ten sam klucz, dni liczone dalej
         (date(2026, 12, 12), "masa", "100 dni na masie", "pierwszy tydzień"),
         (date(2026, 12, 16), "masa", "Spędź dzień z kruszynką", ""),
         (date(2026, 12, 18), "masa", "Co zjadłem w ciągu dnia", "na masie u rodziców przed świętami"),   # nowy format od 16.12
         (date(2026, 12, 24), "masa", "Co zjadłem w Wigilię", "na masie u rodziców"),
         (date(2026, 12, 25), "masa", "Cheat day w pierwszy dzień Świąt", "8000+ kcal w jeden dzień"),
         (date(2026, 12, 26), "masa", "Najgorszy dzień jedzeniowy", "od kilku tygodni"),
         (date(2026, 12, 27), "masa", "Co zjadłem w ciągu dnia", "powrót do formy po świętach"),
         (date(2026, 12, 29), "masa", "Co jem na masie", "przy 163 cm wzrostu")]
SERIA_OPIS = {   # klucz: (początek opisu, „na …”, opis serii dla AI, hasztagi)
    "wychodzenie": ("Wychodzę z redukcji, dzień", "po redukcji", "wychodzenie z redukcji: redukcja się skończyła, stopniowo podnoszę kalorie i pilnuję formy",
                    "#poredukcji #reversediet #cojemwciagudnia #dieta #fit #jedzenie"),
    "utrzymanie": ("Utrzymanie formy, dzień", "na utrzymaniu", "utrzymanie formy po redukcji, jem na zero",
                   "#utrzymaniewagi #poredukcji #cojemwciagudnia #dieta #fit #jedzenie"),
    "swieta": ("Jem co chcę w domu rodzinnym, dzień", "w domu rodzinnym na Święta",
               "edycja świąteczna: Święta w domu rodzinnym, jem co chcę i pokazuję uczciwie, ile to kcal",
               "#swieta #jedzenie #cojemwciagudnia #wigilia #domrodzinny #fit"),
    "powrot": ("Wracam do formy po Świętach, dzień", "po Świętach",
               "powrót do formy po Świętach: wracam do liczenia kalorii, treningów i formy sprzed Świąt",
               "#powrotdoformy #poswietach #cojemwciagudnia #dieta #fit #jedzenie"),
    "masa": ("100 dni na masie, dzień", "na masie", "100 dni na masie: 100 dni budowania sylwetki w konkursie aplikacji Zjadai, jem na nadwyżce. "
             "Od 16.12 format „Spędź dzień z kruszynką” (163 cm, cel: forma życia) – pokazuję cały dzień: jedzenie, pracę, siłownię",
             "#zjadaichallenge #masa #nadwyzkakaloryczna #cojemwciagudnia #silownia #fit"),
}


def _seria(day):
    akt = [x for x in SERIE if day >= x[0]]
    if not akt:
        return None
    x = akt[-1]   # etapy tej samej serii liczą dni od jej pierwszego dnia
    return (min(y[0] for y in SERIE if y[1] == x[1]),) + tuple(x[1:])


def _env():
    env = dict(os.environ)
    for f in (DZ / ".env",):
        try:
            for line in f.read_text().splitlines():
                for k in ("GROQ_API_KEY", "ANTHROPIC_API_KEY", "MODEL_DEFAULT"):
                    if line.startswith(k + "=") and line.split("=", 1)[1].strip() and not env.get(k):
                        env[k] = line.split("=", 1)[1].strip()
                if line.startswith("GROQ_API_KEY="):
                    env["GROQ_API_KEY"] = line.split("=", 1)[1].strip()
        except Exception:
            pass
    # jak w Dzienniku: hook na start (pozowanie/siłownia, Twój głos) i słownik poprawek napisów
    env["MONTAZ_POZY"] = str(DZ / "montaz" / "pozowanie")
    env["MONTAZ_GLOS"] = str(DZ / "montaz" / "glos")
    env["MONTAZ_SLOWNIK"] = str(DZ / "montaz" / "slownik.json")
    env["MONTAZ_MUSIC"] = str(DZ / "montaz" / "muzyka_tlo.mp3")
    env["MONTAZ_FONT"] = str(DZ / "montaz" / "Montserrat.ttf")
    env["DZ_HOME"] = str(DZ)
    env["DZ_DB"] = str(DZ / "dziennik.db")      # bez tego montaż z centrum nie miał podsumowania dnia (karta końcowa)
    return env


@router.get("/api/mont-suggest")
def suggest(d: str = ""):
    """Podpowiedź tytułu jak w Dzienniku: „Dzień N” / „Tyle jem na redukcji” / „przy 163 cm” (kcal są w podsumowaniu na końcu)."""
    try:
        day = date.fromisoformat(d) if d else datetime.now(ZoneInfo("Europe/Warsaw")).date()
    except ValueError:
        day = datetime.now(ZoneInfo("Europe/Warsaw")).date()
    n = (day - date.fromisoformat(START_DAY)).days + 1
    ser = _seria(day)
    if ser:
        n = (day - ser[0]).days + 1
    return {"date": day.isoformat(), "n": n, "dziennik": DZ_URL,
            "title": [l for l in (f"Dzień {n} masy" if ser and ser[1] == "masa" and day >= date(2026, 12, 18) and "masie" not in (ser[2] + (ser[3] if len(ser) > 3 else "")) else f"Dzień {n}", ser[2] if ser else "Tyle jem na redukcji", ser[3] if ser and len(ser) > 3 else "przy 163 cm wzrostu") if l]}


@router.post("/api/mont-new")
async def new(req: Request):
    b = await req.json()
    title = [str(x).strip()[:60] for x in (b.get("title") or []) if str(x).strip()][:4]
    n = int(b.get("n") or 0)
    if not title:
        return JSONResponse({"error": "Wpisz tytuł."}, status_code=400)
    if not (DZ_APP / "montaz_job.py").exists():
        return JSONResponse({"error": f"Nie widzę silnika montażu Dziennika ({DZ_APP})."}, status_code=500)
    jid = datetime.now(ZoneInfo("Europe/Warsaw")).strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(2)
    day = JOBS / jid / f"dzien_{n}"
    day.mkdir(parents=True)
    (JOBS / jid / "title.json").write_text(json.dumps(title, ensure_ascii=False))
    (JOBS / jid / "status.json").write_text(json.dumps({"state": "uploading", "step": "Wysyłanie klipów…", "src": "centrum",
                                                       "autotitle": bool(b.get("autotitle")),
                                                       "date": str(b.get("date", ""))[:10], "at": time.time()}))
    # miejsce na dysku: klipy zostają tylko w 2 ostatnich zadaniach (gotowe filmy zostają)
    for d in sorted(x for x in JOBS.iterdir() if x.is_dir() and JID.match(x.name))[:-3]:
        for dd in d.glob("dzien_*"):
            for f in dd.iterdir():
                if f.suffix.lower() in CLIP:
                    f.unlink(missing_ok=True)
    return {"id": jid}


POMIARY = DZ / "montaz" / "pomiary"   # karty pomiarów ciała: RRRR-MM-DD.png (dzień filmu)


@router.put("/api/mont/pomiary")
async def mont_pomiary(req: Request, d: str = ""):
    """Karta z pomiarami ciała na dany dzień – trafi na wstęp daily z tej daty."""
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", d):
        return JSONResponse({"error": "zła data"}, status_code=400)
    POMIARY.mkdir(parents=True, exist_ok=True)
    data = await req.body()
    if data.startswith(b"\x89PNG") and len(data) < 5_000_000:   # gotowa karta
        (POMIARY / f"{d}.png").write_bytes(data)
        (POMIARY / f"{d}.json").unlink(missing_ok=True)
        return {"ok": True}
    try:   # albo same liczby – kartę narysuje montaż: {"wymiary": {"Barki": 113, …}, "dzien": "…", "podtytul": "…", "stopka": "…"}
        p = json.loads(data)
        assert isinstance(p.get("wymiary"), dict) and p["wymiary"]
    except Exception:
        return JSONResponse({"error": "wyślij PNG albo JSON z wymiarami"}, status_code=400)
    (POMIARY / f"{d}.json").write_text(json.dumps(p, ensure_ascii=False), encoding="utf-8")
    (POMIARY / f"{d}.png").unlink(missing_ok=True)   # liczby wygrywają z gotowym obrazkiem – karta z animacją
    return {"ok": True}


@router.post("/api/mont/dzis")
def mont_dzis():
    """„Dodaj klip” z ekranu Dziś: dzisiejszy montaż jedzenia (albo nowy, czekający na edycję), do którego trafią klipy z telefonu."""
    teraz = datetime.now(ZoneInfo("Europe/Warsaw"))
    d0 = teraz.date().isoformat()
    if JOBS.is_dir():
        for d in sorted((x for x in JOBS.iterdir() if x.is_dir() and JID.match(x.name)), reverse=True)[:10]:
            st = _status(d)
            if (st.get("date") == d0 or d.name.startswith(teraz.strftime("%Y%m%d"))) and st.get("state") != "error" and next(d.glob("dzien_*"), None):
                try:
                    tyt = (json.loads((d / "title.json").read_text()) or [""])[0]
                except Exception:
                    tyt = ""
                return {"id": d.name, "nowy": False, "stan": st.get("state"), "tytul": tyt}
    sg = suggest(d0)
    title = [t for t in (sg.get("title") or []) if t][:3] or ["Dzień"]
    jid = teraz.strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(2)
    day = JOBS / jid / f"dzien_{int(sg.get('n') or 0)}"
    day.mkdir(parents=True)
    (JOBS / jid / "title.json").write_text(json.dumps(title, ensure_ascii=False))
    (JOBS / jid / "status.json").write_text(json.dumps({"state": "glos", "step": "Dograj głos do wybranych klipów i kliknij Zmontuj", "src": "centrum",
                                                       "date": d0, "at": time.time()}, ensure_ascii=False))
    return {"id": jid, "nowy": True, "stan": "glos", "tytul": title[0]}


@router.put("/api/mont/{jid}/file")
async def upload(jid: str, req: Request, kind: str = "clip", i: int = 0, name: str = "", ts: int = 0):
    d = _job(jid)
    if not d:
        return JSONResponse({"error": "nie ma"}, status_code=404)
    day = next(d.glob("dzien_*"))
    ext = Path(name).suffix.lower()
    if kind == "glos":   # głos dograny w przeglądarce do konkretnego klipu (name = klip_01.mov)
        klip = Path(name).name
        if not (day / klip).exists():
            return JSONResponse({"error": "Nie ma takiego klipu"}, status_code=404)
        for old in day.glob(f"glos_{Path(klip).stem}.*"):
            old.unlink()
        fn = f"glos_{Path(klip).stem}{Path(req.query_params.get('typ', '.webm')).suffix or '.webm'}"
        tmp = day / (fn + ".part")
        with tmp.open("wb") as f:
            async for chunk in req.stream():
                f.write(chunk)
        tmp.replace(day / fn)
        return {"ok": True, "name": fn, "dur": _dur(day / fn)}
    if kind == "foto":   # zdjęcie posiłku → krótki klip (powolne przybliżenie), dalej jak zwykły klip: głos, karta, przycinanie
        if ext not in CARD:
            return JSONResponse({"error": "To nie zdjęcie: " + name[:40]}, status_code=400)
        nums = [int(m.group(1)) for x in day.iterdir() if (m := re.match(r"(?:orig_)?klip_(\d+)", x.name))]
        fn = f"klip_{max(nums or [0]) + 1:02d}.mp4"
        src = day / f".foto_{Path(fn).stem}{ext}"
        with src.open("wb") as f:
            async for chunk in req.stream():
                f.write(chunk)
        when = datetime.fromtimestamp(ts if ts > 1_600_000_000 else time.time(), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000000Z")
        (day / f".foto_{Path(fn).stem}.when").write_text(when)
        r = await asyncio.to_thread(_foto_klip, src, day / fn, 4.0, when)   # bez głosu 4 s; z głosem długość = długość głosówki
        if r.returncode != 0 or not (day / fn).exists():
            return JSONResponse({"error": "Nie udało się zrobić klipu ze zdjęcia: " + (r.stderr or "")[-200:]}, status_code=500)
        zf = day / "zdjecia_posilkow.json"   # dla montażu: to posiłek, nawet bez głosu
        try:
            zl = json.loads(zf.read_text(encoding="utf-8"))
        except Exception:
            zl = []
        zf.write_text(json.dumps(zl + [fn]), encoding="utf-8")
        try:
            ko_ = day / "kolejnosc_klipow.json"; o_ = json.loads(ko_.read_text(encoding="utf-8"))
            ko_.write_text(json.dumps(o_ + [fn]), encoding="utf-8")
        except Exception:
            pass
        threading.Thread(target=lambda: (_zrob_strip(d, day / fn), _zrob_podglady(d, [day / fn])), daemon=True).start()
        return {"ok": True, "name": fn}
    if ext not in (CLIP if kind == "clip" else CARD):
        return JSONResponse({"error": "Nieobsługiwany plik: " + name[:40]}, status_code=400)
    if kind == "clip" and i <= 0:   # dokładanie klipów w ciągu dnia – następny wolny numer
        nums = [int(m.group(1)) for x in day.iterdir() if (m := re.match(r"(?:orig_)?klip_(\d+)", x.name))]
        i = max(nums or [0]) + 1
    fn = f"klip_{i:02d}{ext}" if kind == "clip" else (re.sub(r"[^a-z0-9ąćęłńóśźż-]+", "-", Path(name).stem.lower())[:60].strip("-") or f"karta-{i}") + ext
    tmp = day / (fn + ".part")
    with tmp.open("wb") as f:
        async for chunk in req.stream():
            f.write(chunk)
    tmp.replace(day / fn)
    if kind == "clip":   # ręczna kolejność już ułożona → nowy klip na koniec
        ko_ = day / "kolejnosc_klipow.json"
        try:
            o_ = json.loads(ko_.read_text(encoding="utf-8"))
            if fn not in o_:
                ko_.write_text(json.dumps(o_ + [fn]), encoding="utf-8")
        except Exception:
            pass
    if kind != "clip" and ts > 1_600_000_000:   # godzina zrobienia zrzutu – po niej zrzut trafia do posiłku nagranego tuż przed nim
        os.utime(day / fn, (ts, ts))
    if kind == "clip":   # lekka wersja do edytora robi się od razu po wysłaniu, a nie dopiero przy otwarciu edytora
        threading.Thread(target=lambda: (_zrob_strip(d, day / fn), _zrob_podglady(d, [day / fn])), daemon=True).start()
    return {"ok": True, "name": fn, "size": (day / fn).stat().st_size}


def _foto_klip(src, out, dur, when):
    """Zdjęcie → pionowy klip (nieruchomy kadr) o zadanej długości."""
    vf = "scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,fps=30,format=yuv420p"   # nieruchome zdjęcie, bez przybliżania
    return subprocess.run(["ffmpeg", "-v", "error", "-y", "-loop", "1", "-i", str(src), "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo",
                           "-vf", vf, "-t", f"{dur:.2f}", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-c:a", "aac", "-shortest",
                           "-metadata", f"creation_time={when}", "-movflags", "+faststart", "-f", "mp4", str(out)], capture_output=True, text=True, timeout=600)


GLOS_EXT = (".webm", ".m4a", ".mp4", ".ogg", ".wav", ".aac", ".mp3")


def _dur(f):
    try:
        return round(float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(f)],
                                          capture_output=True, text=True, timeout=30).stdout.strip() or 0), 1)
    except Exception:
        return 0


_NAGR = {}


def _nagrano(f):
    """Godzina NAGRANIA klipu (z iPhone'a) – ta sama kolejność co w montażu; z pamięcią, ffprobe raz na plik."""
    k = (str(f), f.stat().st_mtime_ns)
    if k in _NAGR:
        return _NAGR[k]
    t = f.stat().st_mtime
    try:
        import datetime as _dt
        r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format_tags=com.apple.quicktime.creationdate,creation_time",
                            "-of", "json", str(f)], capture_output=True, text=True, timeout=20)
        tags = json.loads(r.stdout or "{}").get("format", {}).get("tags", {})
        for key in ("com.apple.quicktime.creationdate", "creation_time"):
            v = tags.get(key)
            if v:
                v2 = re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", v.replace("Z", "+00:00"))
                t = _dt.datetime.fromisoformat(v2).timestamp()
                break
    except Exception:
        pass
    _NAGR[k] = t
    return t


@router.get("/api/mont/{jid}/klipy")
def klipy(jid: str):
    """Klipy montażu z informacją, czy mają dograny głos (do panelu „Dograj głos”)."""
    d = _job(jid)
    day = next(d.glob("dzien_*"), None) if d else None
    if not day:
        return JSONResponse({"error": "nie ma"}, status_code=404)
    out = []
    try:
        order = json.loads((day / "kolejnosc_klipow.json").read_text(encoding="utf-8"))
    except Exception:
        order = []
    try:
        hook = json.loads((day / "hook_klip.json").read_text(encoding="utf-8")).get("klip")
    except Exception:
        hook = None
    try:
        ciecia = json.loads((day / "przyciecia.json").read_text(encoding="utf-8"))
    except Exception:
        ciecia = {}
    try:
        _tr = json.loads((day / "transkrypcja.json").read_text(encoding="utf-8"))
    except Exception:
        _tr = {}
    try:
        _pom = set(json.loads((day / "pominiete.json").read_text(encoding="utf-8")))
    except Exception:
        _pom = set()
    _nap = {}
    for _f in ("napisy_final.json", "napisy_reczne.json"):   # ręczne nadpisują to, co wyszło w ostatnim montażu
        try:
            _nap.update({k: (_f, v) for k, v in json.loads((day / _f).read_text(encoding="utf-8")).items()})
        except Exception:
            pass
    fs = sorted((x for x in day.iterdir() if x.suffix.lower() in CLIP and x.name.startswith("klip_")),
                key=lambda x: (order.index(x.name) if x.name in order else 10_000, _nagrano(x), x.name))   # bez ręcznej kolejności: jak w filmie – od śniadania (godzina nagrania)
    for f in fs:
        g = next(iter(day.glob(f"glos_{f.stem}.*")), None)
        out.append({"name": f.name, "dur": _dur(f), "glos": g.name if g else None, "glos_dur": _dur(g) if g else 0, "ciecie": ciecia.get(f.name),
                    "proxy": _proxy_path(d, f).exists(), "tekst": ((_tr.get(f.name) or {}).get("text") or "")[:300],
                    "napisy": (_nap.get(f.name) or (None, (_tr.get(f.name) or {}).get("text") or ""))[1],
                    "napisy_reczne": (_nap.get(f.name) or ("",))[0] == "napisy_reczne.json", "pominiety": f.name in _pom})
    brak = [day / k["name"] for k in out if not k["proxy"]]
    if brak and not _PROXY_LOCK.locked():
        threading.Thread(target=_zrob_podglady, args=(d, brak), daemon=True).start()
    return {"klipy": out, "state": _status(d).get("state"), "reczna": bool(order), "hook": hook}


@router.post("/api/mont/{jid}/kolejnosc")
async def kolejnosc(jid: str, req: Request):
    """Kolejność klipów ułożona ręcznie (None = wróć do automatycznej) i klip na wstęp."""
    d = _job(jid)
    day = next(d.glob("dzien_*"), None) if d else None
    if not day:
        return JSONResponse({"error": "nie ma"}, status_code=404)
    b = await req.json()
    if "order" in b:
        if b["order"]:
            (day / "kolejnosc_klipow.json").write_text(json.dumps([Path(x).name for x in b["order"]]), encoding="utf-8")
        else:
            (day / "kolejnosc_klipow.json").unlink(missing_ok=True)
    if b.get("pomin_klip"):   # „pomiń w filmie” z Edytuj klipy
        f = day / "pominiete.json"
        try:
            pm = set(json.loads(f.read_text(encoding="utf-8")))
        except Exception:
            pm = set()
        (pm.add if b.get("pomin") else pm.discard)(Path(b["pomin_klip"]).name)
        f.write_text(json.dumps(sorted(pm)), encoding="utf-8")
    if b.get("napisy_klip"):   # napisy klipu wpisane ręcznie w „Edytuj klipy” (puste = znowu automat)
        f = day / "napisy_reczne.json"
        try:
            nr = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            nr = {}
        t = " ".join(str(b.get("napisy") or "").split())
        if t:
            nr[Path(b["napisy_klip"]).name] = t
        else:
            nr.pop(Path(b["napisy_klip"]).name, None)
        f.write_text(json.dumps(nr, ensure_ascii=False), encoding="utf-8")
    if b.get("karta_klip"):   # {"karta_klip": klip, "karta": plik | "" (bez karty) | null (automat)}
        f = day / "karty_reczne.json"
        try:
            kr = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            kr = {}
        kl = Path(b["karta_klip"]).name
        if b.get("karta") is None:
            kr.pop(kl, None)
        else:
            pl = Path(str(b["karta"])).name
            if pl:
                for k2 in [k for k, v in kr.items() if v == pl]:   # jedna karta = jeden klip
                    kr.pop(k2)
            kr[kl] = pl
        f.write_text(json.dumps(kr, ensure_ascii=False), encoding="utf-8")
    if b.get("ciecie_klip"):   # ręczne przycięcie klipu: od / do / wytnij [[a, b], …] (sekundy klipu)
        f = day / "przyciecia.json"
        try:
            cc = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            cc = {}
        c = b.get("ciecie") or {}
        c = {k: v for k, v in {"od": c.get("od"), "do": c.get("do"), "gp": round(float(c["gp"]), 2) if c.get("gp") else None, "gs": round(float(c["gs"]), 2) if c.get("gs") is not None else None,
                               "vo": round(float(c["vo"]), 2) if c.get("vo") else None, "gv": round(max(-15.0, min(30.0, float(c["gv"]))), 1) if c.get("gv") else None, "vd": round(float(c["vd"]), 2) if c.get("vd") is not None else None,
                               "wytnij": [[float(x), float(y)] for x, y in (c.get("wytnij") or []) if float(y) > float(x)]}.items() if v not in (None, [])}
        if c:
            cc[Path(b["ciecie_klip"]).name] = c
        else:
            cc.pop(Path(b["ciecie_klip"]).name, None)
        f.write_text(json.dumps(cc), encoding="utf-8")
    if "hook" in b:
        if b["hook"]:
            (day / "hook_klip.json").write_text(json.dumps({"klip": Path(b["hook"]).name}), encoding="utf-8")
        else:
            (day / "hook_klip.json").unlink(missing_ok=True)
    return {"ok": True}


_PROXY_LOCK = threading.Lock()


def _proxy_path(d, f):
    return d / "miniatury" / f"{f.stem}_{int(f.stat().st_mtime)}_p2.mp4"   # p2: 720p, wyraźniejszy podgląd w edytorze


def _strip_path(d, f):
    return d / "miniatury" / f"{f.stem}_{int(f.stat().st_mtime)}_s24.jpg"


def _zrob_strip(d, f):
    sp = _strip_path(d, f)
    if not sp.exists():
        sp.parent.mkdir(exist_ok=True)
        du = _dur(f) or 1
        tmp = sp.with_suffix(".tmp.jpg")
        for skip in (["-skip_frame", "nokey"], []):   # najpierw same klatki kluczowe (szybko); krótki klip ma ich za mało → pełne dekodowanie
            subprocess.run(["ffmpeg", "-v", "error", "-y", *skip, "-i", str(f), "-vf", f"fps=24/{du:.2f},scale=-2:160,tile=24x1",
                            "-frames:v", "1", "-q:v", "5", str(tmp)], timeout=180)
            if tmp.exists() and tmp.stat().st_size > 0:
                break
        if tmp.exists():
            tmp.replace(sp)
    return sp


def _zrob_podglady(d, files):
    """Lekkie wersje klipów do edytora (480p, częste klatki kluczowe – szybkie przewijanie na telefonie) + pasek klatek."""
    with _PROXY_LOCK:
        for f in files:
            try:
                if not f.exists():
                    continue
                pp = _proxy_path(d, f)
                pp.parent.mkdir(exist_ok=True)
                if not pp.exists():
                    tmp = pp.with_suffix(".tmp.mp4")
                    r = subprocess.run(["nice", "-n", "15", "ffmpeg", "-v", "error", "-y", "-i", str(f), "-vf", "scale=-2:720:flags=bicubic,format=yuv420p", "-c:v", "libx264",
                                        "-preset", "veryfast", "-crf", "23", "-g", "8", "-threads", "2", "-c:a", "aac", "-b:a", "96k", "-ac", "1",
                                        "-movflags", "+faststart", str(tmp)], timeout=600)
                    if r.returncode == 0 and tmp.exists():
                        tmp.replace(pp)
            except Exception as e:
                print("podglad", f.name, e, flush=True)


@router.get("/api/mont/{jid}/klip")
def klip_plik(jid: str, name: str, thumb: int = 0, t: float = -1, proxy: int = 0, strip: int = 0):
    d = _job(jid)
    day = next(d.glob("dzien_*"), None) if d else None
    f = day / Path(name).name if day else None
    if not f or not f.exists() or not (f.suffix.lower() in CLIP or f.name.startswith(("glos_", ".zj_"))):
        return JSONResponse({"error": "nie ma"}, status_code=404)
    if thumb:   # t >= 0: klatka paska do przycinania (mała), inaczej miniatura z listy
        ss = f"{t:.2f}" if t >= 0 else "0.8"
        tf = d / "miniatury" / (f"{f.stem}_{int(f.stat().st_mtime)}_{ss}.jpg" if t >= 0 else f.stem + ".jpg")
        if not tf.exists():
            tf.parent.mkdir(exist_ok=True)
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", ss, "-i", str(f), "-frames:v", "1", "-vf", "scale=-2:" + ("160" if t >= 0 else "360"), str(tf)], timeout=60)
        if tf.exists():
            return FileResponse(tf, media_type="image/jpeg")
    if strip and f.suffix.lower() in CLIP:
        sp = _zrob_strip(d, f)
        if sp.exists():
            return FileResponse(sp, media_type="image/jpeg", headers={"Cache-Control": "max-age=86400"})
    if proxy and f.suffix.lower() in CLIP and _proxy_path(d, f).exists():
        return FileResponse(_proxy_path(d, f), media_type="video/mp4")
    return FileResponse(f)


_KARTY_RUN, _KARTY_PROBY = set(), {}


@router.get("/api/mont/{jid}/karty")
def mont_karty(jid: str):
    """Karty posiłków (Zjadai) do ręcznego przypisania w „Edytuj klipy” + obecne przypisanie."""
    d = _job(jid)
    day = next(d.glob("dzien_*"), None) if d else None
    if not day:
        return JSONResponse({"error": "nie ma"}, status_code=404)
    try:
        cache = json.loads((day / "zjadai.json").read_text(encoding="utf-8"))
    except Exception:
        cache = {}
    imgs = [p for p in day.iterdir() if p.suffix.lower() in (".png", ".jpg", ".jpeg", ".heic", ".webp") and not p.name.startswith(".")]
    brak = [p for p in imgs if f"v2:{p.name}:{p.stat().st_size}" not in cache]
    sig = "|".join(sorted(p.name for p in brak))
    if brak and _KARTY_PROBY.get(jid) == sig and jid not in _KARTY_RUN:
        brak = []   # już czytane – zostały zrzuty, które nie są listą posiłków
    if brak and jid not in _KARTY_RUN:
        _KARTY_PROBY[jid] = sig   # odczyt kart przez Dziennik w tle (AI czyta zrzuty, chwilę trwa)
        _KARTY_RUN.add(jid)
        py = DZ / "venv" / "bin" / "python"
        def _run():
            try:
                subprocess.run(["nice", "-n", "5", str(py if py.exists() else sys.executable), str(DZ_APP / "montaz" / "zrob_dzien.py"), str(day), "--karty"],
                               env=_env(), cwd=str(DZ_APP / "montaz"), capture_output=True, timeout=600)
            finally:
                _KARTY_RUN.discard(jid)
        threading.Thread(target=_run, daemon=True).start()
    czeka = bool(brak) or jid in _KARTY_RUN
    karty, seen = [], set()
    for v in cache.values():
        for k in v:
            key = (k.get("nazwa"), k.get("godzina"))
            if key not in seen and (day / k["plik"]).exists():
                seen.add(key); karty.append(k)
    try:
        reczne = json.loads((day / "karty_reczne.json").read_text(encoding="utf-8"))
    except Exception:
        reczne = {}
    auto = {}
    ko = day / "kolejnosc.txt"
    if ko.exists():
        for line in ko.read_text(encoding="utf-8").splitlines():
            t = line.split("#", 1)[0].split()
            if len(t) > 1 and t[0].startswith("klip_"):
                z = next((x for x in t[1:] if x.startswith(".zj_")), None)
                if z:
                    auto[t[0]] = z
    return {"karty": karty, "reczne": reczne, "auto": auto, "czeka": czeka}


@router.get("/api/mont/{jid}/fala")
def klip_fala(jid: str, name: str, n: int = 240):
    """Fala dźwięku klipu (n słupków 0–1) do paska przycinania."""
    import array
    d = _job(jid)
    day = next(d.glob("dzien_*"), None) if d else None
    f = day / Path(name).name if day else None
    if not f or not f.exists():
        return JSONResponse({"error": "nie ma"}, status_code=404)
    n = max(20, min(600, n))
    cf = d / "miniatury" / f"{f.stem}_{int(f.stat().st_mtime)}_{n}.fala.json"
    if cf.exists():
        return json.loads(cf.read_text())
    r = subprocess.run(["ffmpeg", "-v", "error", "-i", str(f), "-vn", "-ac", "1", "-ar", "4000", "-f", "s16le", "-"], capture_output=True, timeout=120)
    a = array.array("h"); a.frombytes(r.stdout[:len(r.stdout) // 2 * 2])
    if not a:
        out = {"p": [0] * n}
    else:
        step = max(1, len(a) // n)
        pk = [max((abs(x) for x in a[i * step:(i + 1) * step]), default=0) for i in range(n)]
        mx = max(pk) or 1
        out = {"p": [round((v / mx) ** 0.6, 3) for v in pk]}
    cf.parent.mkdir(exist_ok=True)
    cf.write_text(json.dumps(out))
    return out


@router.delete("/api/mont/{jid}/glos")
def glos_usun(jid: str, name: str):
    d = _job(jid)
    day = next(d.glob("dzien_*"), None) if d else None
    if day:
        for g in day.glob(f"glos_{Path(name).stem}.*"):
            g.unlink()
    return {"ok": True}


@router.post("/api/mont/{jid}/glos-tryb")
def glos_tryb(jid: str):
    """Po wysłaniu klipów: zamiast montażu czekamy na dogranie głosu."""
    d = _job(jid)
    if not d:
        return JSONResponse({"error": "nie ma"}, status_code=404)
    st = _status(d)
    st.update(state="glos", step="Dograj głos do wybranych klipów i kliknij Zmontuj", at=time.time())
    (d / "status.json").write_text(json.dumps(st, ensure_ascii=False))
    return {"ok": True}


def _wgraj_glosy(day):
    """Głos dograny do klipu zastępuje dźwięk klipu (oryginał wyciszony), a gdy głos jest dłuższy – ostatnia klatka trwa dłużej.
    Oryginał zostaje jako orig_klip_XX.*.bak, więc kolejny montaż zawsze startuje od czystego klipu."""
    try:
        _cc = json.loads((day / "przyciecia.json").read_text(encoding="utf-8"))
    except Exception:
        _cc = {}
    for g in sorted(day.glob("glos_klip_*.*")):
        try:
            (day.parent / ".przygotowanie").touch()
        except Exception:
            pass
        if g.suffix.lower() not in GLOS_EXT:
            continue
        stem = g.stem[len("glos_"):]
        klip = next((c for c in day.iterdir() if c.stem == stem and c.suffix.lower() in CLIP), None)
        if not klip:
            continue
        orig = day / f"orig_{klip.name}.bak"
        if not orig.exists():
            klip.replace(orig)
        # nic się nie zmieniło (oryginał, głosówka, jej ustawienia) → zostaje klip z poprzedniego montażu, bez ponownego kodowania
        _c0 = {k: v for k, v in (_cc.get(klip.name) or {}).items() if k in ("od", "gs", "gp", "vo", "vd")}
        _sig = json.dumps([orig.stat().st_size, int(orig.stat().st_mtime), g.stat().st_size, int(g.stat().st_mtime), _c0, "v1"], sort_keys=True)
        _sf = day / f".glos_sig_{klip.name}.json"
        if klip.exists() and _sf.exists() and _sf.read_text() == _sig:
            continue
        # tylko cisza na końcu – początek i pauzy zostają, żeby głos trafiał w obraz tak jak przy nagrywaniu
        # (ciszę z przodu i pauzy i tak wytnie montaż razem z obrazem)
        cz = day / f"tmp_cisza_{stem}.wav"
        sr = "areverse,silenceremove=start_periods=1:start_threshold=-42dB:start_silence=0.15,areverse"
        rr = subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(g), "-af", sr, "-ac", "1", "-ar", "48000", str(cz)],
                            capture_output=True, text=True, timeout=300)
        gsrc = cz if rr.returncode == 0 and cz.exists() and (_dur(cz) or 0) > 0.5 else g
        cd, gd = _dur(orig), _dur(gsrc)
        if not gd:
            continue
        has_a = "audio" in subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type", "-of", "csv=p=0", str(orig)],
                                          capture_output=True, text=True).stdout
        _c1 = _cc.get(klip.name) or {}
        od = float(_c1.get("od") or 0)   # nagrywanie startuje obraz od początku przycięcia
        gs = float(_c1["gs"]) if _c1.get("gs") is not None else od   # gs = miejsce w klipie, od którego leciał obraz przy nagrywaniu (przycinanie go nie rusza)
        dl = gs + float(_c1.get("gp") or 0)   # gp = ręczne przesunięcie głosu w edytorze (s, może być ujemne)
        vo, vd = float(_c1.get("vo") or 0), _c1.get("vd")   # ucięcie samego głosu (jak klipu): od vo do vd s nagrania
        st_cut = max(vo, -dl)
        pre = f"atrim=start={st_cut:.2f}" + (f":end={float(vd):.2f}" if vd is not None else "") + ",asetpts=PTS-STARTPTS," if (st_cut > 0 or vd is not None) else ""
        dl = max(0.0, dl + st_cut)
        if vd is not None:
            gd = max(0.3, min(gd, float(vd)) - st_cut)
        elif st_cut > 0:
            gd = max(0.3, gd - st_cut)
        ext_v = max(0.0, gd + dl + 0.4 - cd)
        fsrc = next(iter(day.glob(f".foto_{klip.stem}.*[!n]")), None)   # klip ze zdjęcia: robimy go od nowa na długość głosu (przybliżenie przez cały czas)
        if fsrc and fsrc.suffix != ".when" and abs((gd + dl + 0.4) - cd) > 0.2:
            try:
                wh = (day / f".foto_{klip.stem}.when").read_text().strip()
            except Exception:
                wh = datetime.fromtimestamp(orig.stat().st_mtime, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000000Z")
            if _foto_klip(fsrc, orig, gd + dl + 0.4, wh).returncode == 0:
                cd, ext_v = _dur(orig), 0.0
        glos = f"[1:a]{pre}highpass=f=70,adelay={int(dl * 1000)}|{int(dl * 1000)}[g]"   # bez odszumiania tutaj – montaż i tak czyści głos raz
        fc = f"[0:v]tpad=stop_mode=clone:stop_duration={ext_v:.2f}[v];{glos};[g]anull[a]"   # dźwięk z klipu wyłączony – zostaje sam Twój głos
        tmp = day / f"tmp_{klip.name}"
        r = subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(orig), "-i", str(gsrc), "-filter_complex", fc, "-map", "[v]", "-map", "[a]",
                            "-map_metadata", "0", "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p",
                            "-c:a", "aac", "-b:a", "192k", "-movflags", "+use_metadata_tags", str(tmp)], capture_output=True, text=True, timeout=600)
        cz.unlink(missing_ok=True)
        if r.returncode == 0 and tmp.exists():
            tmp.replace(klip)
            try:   # podpis po przetworzeniu (klip ze zdjęcia mógł zostać zrobiony od nowa)
                _sf.write_text(json.dumps([orig.stat().st_size, int(orig.stat().st_mtime), g.stat().st_size, int(g.stat().st_mtime), _c0, "v1"], sort_keys=True))
            except Exception:
                pass
            st_ = orig.stat(); os.utime(klip, (st_.st_atime, st_.st_mtime))   # godzina nagrania zostaje
        else:
            tmp.unlink(missing_ok=True)
            if not klip.exists():
                orig.replace(klip)
            print("głos:", r.stderr[-300:], flush=True)
    # głos usunięty → klip wraca do oryginału
    for o in day.glob("orig_klip_*.bak"):
        name = o.name[len("orig_"):-len(".bak")]
        if not list(day.glob(f"glos_{Path(name).stem}.*")):
            o.replace(day / name)
    # transkrypcja była robiona ze starego dźwięku klipów → do zrobienia od nowa (inaczej napisy, cięcia i karty idą z oryginału)
    tj = day / "transkrypcja.json"
    try:
        tr = json.loads(tj.read_text(encoding="utf-8"))
        zm = [k for k, v in tr.items() if isinstance(v, dict) and (day / k).exists()
              and (v.get("size") != (day / k).stat().st_size or abs((v.get("duration") or 0) - (_dur(day / k) or 0)) > 0.15)]
        if zm:
            for k in zm:
                tr.pop(k, None)
            tj.write_text(json.dumps(tr, ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception:
        pass


def _other_working(jid):
    """Czy inny montaż jedzenia właśnie się robi (serwer montuje jeden film naraz)."""
    if not JOBS.is_dir():
        return None
    for x in JOBS.iterdir():
        if x.is_dir() and JID.match(x.name) and x.name != jid and _status(x).get("state") == "working":
            return x.name
    return None


def queue_tick():
    """Gdy nic się nie montuje – startuje najstarszy montaż z kolejki."""
    if not JOBS.is_dir() or _other_working(""):
        return
    q = [(st.get("qat") or st.get("at") or 0, x.name) for x in JOBS.iterdir()
         if x.is_dir() and JID.match(x.name) and (st := _status(x)).get("state") == "queued"]
    if q:
        start(min(q)[1])


def start(jid):
    d = _job(jid)
    st = _status(d)
    if st.get("state") == "working":
        return {"ok": True}
    day = next(d.glob("dzien_*"))
    if not any(f.suffix.lower() in CLIP for f in day.iterdir()):
        return {"ok": False, "error": "Nie ma żadnego klipu (stare klipy są usuwane – wgraj je jeszcze raz w nowym montażu)."}
    env = _env()
    if not env.get("GROQ_API_KEY"):
        return {"ok": False, "error": "Brak klucza Groq w /root/dziennik/.env (potrzebny do transkrypcji)."}
    other = _other_working(jid)
    if other:   # jeden montaż naraz – ten czeka w kolejce, ruszy sam, gdy poprzedni się skończy
        keep = {k: v for k, v in st.items() if k in ("date", "src")}
        keep.update(state="queued", step="W kolejce – ruszy, gdy skończy się poprzedni montaż", at=time.time(), qat=st.get("qat") or time.time())
        (d / "status.json").write_text(json.dumps(keep, ensure_ascii=False))
        return {"ok": True, "queued": True}
    tt = json.loads((d / "title.json").read_text())
    if len(tt) > 1 and tt[1].lower().startswith(("spędź", "cały dzień jedzenia")):   # stary tytuł formatu „Spędź…” (z 163 cm) → aktualny z SERIE
        ser = _seria(date(int(jid[:4]), int(jid[4:6]), int(jid[6:8])))
        if ser:   # tytuł zawsze wg aktualnej serii dla daty filmu
            t0 = re.sub(r"^(Dzień \d+)( masy)?$", r"\1", tt[0])
            if ser[1] == "masa" and jid[:8] >= "20261218" and "masie" not in (ser[2] + (ser[3] if len(ser) > 3 else "")):
                t0 += " masy"
            tt = [l for l in (t0, ser[2], ser[3] if len(ser) > 3 else "") if l]
            (d / "title.json").write_text(json.dumps(tt, ensure_ascii=False))
    (day / "opis.txt").write_text("\n".join(tt) + "\n", encoding="utf-8")
    try:   # karta z pomiarami ciała wgrana na ten dzień → montaż wstawia ją na wstęp (ujęcie formy)
        for ext in (".png", ".json"):   # stara karta z poprzedniego montażu nie może wygrać z nową (np. obrazek z liczbami)
            (day / f"pomiary{ext}").unlink(missing_ok=True)
        for ext in (".png", ".json"):
            pm = POMIARY / f"{jid[:4]}-{jid[4:6]}-{jid[6:8]}{ext}"
            if pm.exists():
                shutil.copy(pm, day / f"pomiary{ext}")
    except Exception as e:
        print("pomiary:", e, flush=True)
    ko = day / "kolejnosc.txt"
    if ko.exists() and ko.read_text(encoding="utf-8").startswith(("# AUTO", "# RĘCZNY")):
        ko.unlink()
    (day / "raport.txt").unlink(missing_ok=True)
    shutil.rmtree(d / "gotowe", ignore_errors=True)
    keep = {k: v for k, v in st.items() if k in ("date", "src")}
    keep.update(state="working", step="Start…", at=time.time())
    (d / "status.json").write_text(json.dumps(keep, ensure_ascii=False))
    py = DZ / "venv" / "bin" / "python"
    try:   # wyskakujące powiadomienie w apce (bez pusha na telefon)
        from extra import notify_store
        notify_store("🎬 Montaż ruszył", " ".join(tt[:2]) if tt else d.name, "/#montazownia", kind="montaz", data={"job": d.name})
    except Exception:
        pass

    def _launch():   # najpierw dograne głosy (ffmpeg, kilkanaście sekund), potem montaż – bez blokowania serwera
        if any(day.glob("glos_klip_*.*")) or any(day.glob("orig_klip_*.bak")):
            try:
                (d / ".przygotowanie").touch()
                st2 = _status(d); st2.update(step="Dokładam Twój głos do klipów…"); (d / "status.json").write_text(json.dumps(st2, ensure_ascii=False))
                _wgraj_glosy(day)
            except Exception as e:
                print("głosy:", e, flush=True)
        subprocess.Popen(["nice", "-n", "5", str(py if py.exists() else sys.executable), str(DZ_APP / "montaz_job.py"), str(d)], env=env,
                         cwd=str(DZ_APP), stdout=subprocess.DEVNULL, stderr=open(d / "job_err.txt", "w"), start_new_session=True)
        time.sleep(3)
        (d / ".przygotowanie").unlink(missing_ok=True)
    import threading
    threading.Thread(target=_launch, daemon=True).start()
    return {"ok": True}


@router.get("/api/mont/{jid}/capcut")
def capcut(jid: str):
    """Paczka do ręcznej poprawki w CapCut: klipy w kolejności montażu, karty, muzyka, napisy i raport."""
    d = _job(jid)
    if not d:
        return JSONResponse({"error": "nie ma"}, status_code=404)
    day = next(d.glob("dzien_*"))
    clips = sorted(f for f in day.iterdir() if f.suffix.lower() in CLIP)
    if not clips:
        return JSONResponse({"error": "Klipy tego montażu zostały już usunięte z serwera (zostają tylko w 2 ostatnich)."}, status_code=410)
    order = []
    ko = day / "kolejnosc.txt"
    if ko.exists():
        for line in ko.read_text(encoding="utf-8").splitlines():
            t = line.split("#")[0].split()
            if t and (day / t[0]).exists() and t[0] not in order:
                order.append(t[0])
    order += [c.name for c in clips if c.name not in order]
    out = d / "capcut.zip"
    with zipfile.ZipFile(out, "w", zipfile.ZIP_STORED) as z:
        for k, n in enumerate(order, 1):
            z.write(day / n, f"{k:02d}_{n}")
        for f in day.iterdir():
            if f.suffix.lower() in CARD:
                z.write(f, "karty/" + f.name)
        for f, arc in ((DZ / "montaz" / "muzyka_tlo.mp3", "muzyka_tlo.mp3"), (day / "raport.txt", "raport.txt"),
                       (day / "transkrypcja.txt", "transkrypcja.txt"), (day / "kolejnosc.txt", "plan_ciec.txt")):
            if f.exists():
                z.write(f, arc)
        z.writestr("JAK_POPRAWIC.txt", "1. Rozpakuj paczkę i otwórz CapCut → Nowy projekt (9:16).\n"
                   "2. Przeciągnij klipy 01, 02, 03… w tej kolejności na oś czasu.\n"
                   "3. plan_ciec.txt pokazuje, co montaż wyciął (od= / do= / wytnij= w sekundach), raport.txt – dlaczego.\n"
                   "4. Karty posiłków są w folderze karty/, muzyka: muzyka_tlo.mp3 (cicho w tle).\n")
    return FileResponse(out, media_type="application/zip", filename=f"capcut_{jid}.zip")


# ---------- strażnik montażu ----------
def _probe(f):
    probs, warns = [], []
    try:
        pr = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration:stream=codec_type,width,height,r_frame_rate",
                                        "-of", "json", str(f)], capture_output=True, text=True, timeout=60).stdout)
    except Exception as e:
        return 0, [f"nie da się odczytać pliku: {e}"], []
    dur = float(pr.get("format", {}).get("duration") or 0)
    v = next((s for s in pr.get("streams", []) if s.get("codec_type") == "video"), None)
    a = next((s for s in pr.get("streams", []) if s.get("codec_type") == "audio"), None)
    if not v:
        probs.append("brak obrazu")
    elif (v.get("width"), v.get("height")) != (1080, 1920):
        warns.append(f"rozdzielczość {v.get('width')}x{v.get('height')} (pion 1080x1920 najlepszy)")
    if not a:
        probs.append("brak dźwięku")
    if dur < 10:
        probs.append(f"film za krótki ({dur:.0f} s)")
    elif dur > 180:
        warns.append(f"długi film ({dur:.0f} s) – na TikToka/Reels lepiej do 90 s")
    out = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(f), "-vf", "blackdetect=d=0.8:pix_th=0.10",
                          "-af", "silencedetect=noise=-45dB:d=2.5", "-f", "null", "-"], capture_output=True, text=True, timeout=600).stderr
    blacks = [float(m) for m in re.findall(r"black_start:([\d.]+)", out) if 0.3 < float(m) < dur - 1.5]
    if blacks:
        probs.append("czarny ekran od " + ", ".join(f"{b:.1f}s" for b in blacks[:4]))
    sil = [float(m) for m in re.findall(r"silence_start: ([\d.]+)", out) if float(m) < dur - 6.5]   # końcowa plansza (ok. 5 s) jest cicha celowo
    if sil:
        warns.append("cisza od " + ", ".join(f"{s:.1f}s" for s in sil[:4]))
    return dur, probs, warns


# ---------- nauka strażnika: wzorce z Twoich gotowych filmów ----------
def measure(f, ff="ffmpeg"):
    """Głośność (LUFS), tempo cięć (zmian ujęć na minutę), cisza i długość – te same liczby liczy pomocnik na Macu."""
    out = subprocess.run([ff, "-hide_banner", "-nostats", "-i", str(f), "-vf", "scale=160:-2,select='gt(scene,0.3)',showinfo",
                          "-af", "ebur128,silencedetect=noise=-45dB:d=2.5", "-f", "null", "-"],
                         capture_output=True, text=True, timeout=1800).stderr
    m = re.search(r"Duration: (\d+):(\d+):([\d.]+)", out)
    dur = int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3]) if m else 0
    lufs = re.findall(r"I:\s+(-?[\d.]+) LUFS", out)
    cuts = len(re.findall(r"pts_time:", out))
    sil = sum(float(x) for x in re.findall(r"silence_duration: ([\d.]+)", out))
    return {"dur": round(dur, 1), "lufs": float(lufs[-1]) if lufs else None, "cpm": round(cuts / dur * 60, 1) if dur else 0,
            "sil": round(sil / dur * 100, 1) if dur else 0}


def _q(vals, p):
    v = sorted(x for x in vals if x is not None)
    return v[min(len(v) - 1, int(p * (len(v) - 1) + .5))] if v else None


def baseline(kind):
    W = [x["m"] for x in _rd("mont_wzorce.json", {}).get(kind, [])]
    if len(W) < 3:
        return None
    return {k: (_q([w.get(k) for w in W], .1), _q([w.get(k) for w in W], .5), _q([w.get(k) for w in W], .9)) for k in ("dur", "lufs", "cpm", "sil")} | {"n": len(W)}


def compare(m, kind):
    """Uwagi, gdy film wyraźnie odstaje od Twoich gotowych filmów tego rodzaju."""
    b = baseline(kind)
    if not b:
        return [], None
    w = []
    lo, med, hi = b["lufs"]
    if kind == "jedzenie":
        med = -16.0   # daily jest celowo normalizowane do -16 LUFS (standard TikTok/Reels); stare filmy miały ok. -20
    if m.get("lufs") is not None and med is not None and abs(m["lufs"] - med) > 3:
        w.append(f"głośność {m['lufs']:.0f} LUFS – Twoje gotowe filmy mają ok. {med:.0f} ({'za cicho' if m['lufs'] < med else 'za głośno'})")
    lo, med, hi = b["cpm"]
    if med and m.get("cpm") is not None and (m["cpm"] < lo * .7 or m["cpm"] > hi * 1.3):
        w.append(f"tempo {m['cpm']:.0f} cięć/min – zwykle {lo:.0f}–{hi:.0f} ({'wolniej' if m['cpm'] < lo else 'szybciej'} niż Twoje filmy)")
    lo, med, hi = b["dur"]
    if med and (m["dur"] < lo * .7 or m["dur"] > hi * 1.3):
        w.append(f"długość {m['dur']:.0f} s – zwykle {lo:.0f}–{hi:.0f} s")
    lo, med, hi = b["sil"]
    if m.get("sil", 0) > max(12 if kind == "jedzenie" else 5, (hi or 0) * 1.5):   # daily: cicha plansza końcowa to ~8–10%
        w.append(f"cisza przez {m['sil']:.0f}% filmu – w gotowych zwykle do {hi:.0f}%")
    return w, b


def _btxt(b):
    return (f"Wzorzec z {b['n']} Twoich gotowych filmów: długość {b['dur'][0]:.0f}–{b['dur'][2]:.0f} s, głośność ok. {b['lufs'][1]:.0f} LUFS, "
            f"{b['cpm'][0]:.0f}–{b['cpm'][2]:.0f} cięć/min.") if b else ""


@router.post("/api/mont-hook/wzorzec")
async def hook_wzorzec(req: Request):
    """Pomocnik na Macu zgłasza gotowy film (vlog WNBF albo jedzenie) – strażnik uczy się z niego i sprawdza nowe eksporty."""
    if not _tok(req):
        return JSONResponse({"error": "token"}, status_code=401)
    b = await req.json()
    kind = "vlog" if b.get("kind") == "vlog" else "jedzenie"
    name, m, mt = str(b.get("name", ""))[:120], b.get("m") or {}, float(b.get("mtime") or 0)
    if not m.get("dur"):
        return {"ok": False}
    W = _rd("mont_wzorce.json", {})
    L = W.setdefault(kind, [])
    if any(x["name"] == name for x in L):
        return {"ok": True, "known": True}
    warns, base = compare(m, kind)
    L.append({"name": name, "m": m, "mtime": mt, "at": time.time()})
    W[kind] = L[-60:]
    _wr("mont_wzorce.json", W)
    if kind == "vlog" and base and time.time() - mt < 3 * 86400:  # świeży eksport – raport strażnika
        from extra import push_all
        V = _rd("mont_vlog_checks.json", [])
        V.append({"name": name, "m": m, "warnings": warns, "at": time.time()})
        _wr("mont_vlog_checks.json", V[-30:])
        push_all("🎬 Strażnik: " + name + (" – OK" if not warns else " – uwagi"),
                 "Zgodny z Twoimi gotowymi vlogami." if not warns else "; ".join(warns)[:170], "/#montazownia", kind="montaz")
    return {"ok": True, "warnings": warns}


from social import ROOT as SOCIAL_ROOT  # noqa: E402
VFILM = SOCIAL_ROOT / "vlog_films"


@router.put("/api/mont-hook/film")
async def hook_film(req: Request, name: str = "", kind: str = "vlog", mtime: float = 0, full: int = 0, opis: str = ""):
    """Mac wysyła lekką kopię (720p) gotowego, wyeksportowanego vloga/przepisu – do obejrzenia w Montażowni.
    full=1: kopia 1080p do publikacji (planer postów) – zapisywana obok jako <nazwa>.pub.mp4."""
    if not _tok(req):
        return JSONResponse({"error": "token"}, status_code=401)
    nm = re.sub(r"[^\w .()#-]+", "_", os.path.splitext(os.path.basename(name))[0])[:100] or "film"
    VFILM.mkdir(parents=True, exist_ok=True)
    if full:
        tmp = VFILM / (nm + ".pub.part")
        with tmp.open("wb") as f:
            async for chunk in req.stream():
                f.write(chunk)
        if tmp.stat().st_size < 10000:
            tmp.unlink(missing_ok=True)
            return {"ok": False, "error": "pusty plik"}
        tmp.replace(VFILM / (nm + ".pub.mp4"))
        try:
            import planer
            planer.on_film(nm, kind)
        except Exception as e:
            print("planer", e, flush=True)
        return {"ok": True}
    tmp = VFILM / (nm + ".part")
    with tmp.open("wb") as f:
        async for chunk in req.stream():
            f.write(chunk)
    if tmp.stat().st_size < 10000:
        tmp.unlink(missing_ok=True)
        return {"ok": False, "error": "pusty plik"}
    tmp.replace(VFILM / (nm + ".mp4"))
    M = _rd("mont_vlog_films.json", {})
    base = re.sub(r"\s+v\d+$", "", nm)
    for x in [x for x in M.values() if x["name"] != nm and re.sub(r"\s+v\d+$", "", x["name"]) == base]:
        (VFILM / (x["name"] + ".mp4")).unlink(missing_ok=True)   # nowa wersja tego samego odcinka – stara znika
        (VFILM / (x["name"] + ".pub.mp4")).unlink(missing_ok=True)
        M.pop(x["name"], None)
    M[nm] = {"name": nm, "kind": kind if kind in KINDS else "vlog", "mtime": mtime or time.time(), "at": time.time()}
    if opis:   # klipy z vloga YT: gotowy opis od razu z Maca
        try:
            M[nm]["opis"] = json.loads(opis)
        except Exception:
            pass
    keep = sorted(M.values(), key=lambda x: -x["mtime"])[:40]   # 40 najnowszych (klipy z vloga YT po kilka naraz), starsze kasujemy
    for x in M.values():
        if x not in keep:
            (VFILM / (x["name"] + ".mp4")).unlink(missing_ok=True)
            (VFILM / (x["name"] + ".pub.mp4")).unlink(missing_ok=True)
    _wr("mont_vlog_films.json", {x["name"]: x for x in keep})
    return {"ok": True}


def vlog_prompt(tr, name, dur):
    """Polecenie dla AI: tytuł, opis z rozdziałami, tagi i napisy na miniatury vloga YT."""
    return (f"To transkrypcja vloga na YouTube „{name}” ({dur / 60:.0f} min), kanał ŁysyVlog. Autor: Bartłomiej z Lublina, natural bodybuilding, "
              "redukcja, jedzenie, trening, codzienne życie. Każda linia: [sekunda] tekst.\n\n" + tr +
              "\n\nPrzygotuj publikację na YouTube:\n"
              f"- yt_title: do 70 znaków, schemat „luźna, śmieszna fraza z konkretem z odcinka | ŁysyVlog #N” (N = numer odcinka z nazwy „{name}”, "
              "jeśli go nie ma – sam „| ŁysyVlog”). Fraza zaczyna się wielką literą, mówi o czym jest odcinek, z humorem i potocznie jak autor "
              "(celowe „chcem” itp. są okej), np. „Kilka dni diety, jem co chcem | ŁysyVlog #1”, „Siłownia o 6 rano to był błąd | ŁysyVlog #3”; "
              "bez clickbaitu, bez emotek;\n"
              "- yt_desc: opis po polsku. PIERWSZE ~150 znaków widać w wyszukiwarce i nad „…więcej”: od razu konkret z frazą, którą ktoś wpisze "
              "(np. „dzień na redukcji”, „co jem w ciągu dnia”), bez „W tym odcinku…”, „Zapraszam…”. Opis pisze SAM AUTOR w PIERWSZEJ OSOBIE („zjadłem”, „zrobiłem”, „u mnie”), "
              "NIGDY o sobie w trzeciej osobie ani po imieniu (żadnego „z Bartkiem”, „Bartek robi”). Pierwsze zdanie zaczyna się wielką literą i jest pełnym, "
              "naturalnym zdaniem, np. „Kilka dni mojej redukcji: siłownia, kardio i jedzenie, które naprawdę jem.” Vlog zwykle obejmuje kilka dni – liczby z jednego dnia podawaj z informacją, którego dnia dotyczą. Potem 1–2 zdania o tym, co się dzieje "
              "(liczby z filmu), jak człowiek, i jedno PYTANIE do widzów pod komentarz (łatwe do odpowiedzi, za każdym razem inne). "
              "Potem pusta linia i ROZDZIAŁY (pierwszy 0:00, min. 4, "
              "co najmniej 10 s odstępu, krótkie nazwy), w ostatniej linii DOKŁADNIE 3 hashtagi (YouTube pokazuje je nad tytułem): "
              "2 frazy, które ludzie naprawdę wyszukują i pasują do tego odcinka (np. #redukcja, #cojemwciągudnia, #dzieńnaredukcji, #cheatmeal), "
              "a trzeci zawsze #łysyvlog;\n"
              "- tags: 8–15 tagów YouTube (frazy, które ludzie wyszukują);\n"
              "- thumb_text: napis na miniaturę, 2–4 słowa. MUSI mówić o GŁÓWNYM temacie tego odcinka (to samo, o czym jest tytuł, ale innymi słowami) i być zrozumiały bez oglądania: "
              "przede wszystkim konkretne wydarzenie/rzecz/temat odcinka (np. „CHEAT MEAL”, „SIŁOWNIA O 6 RANO”, „PIERWSZE ZAWODY”, „TYDZIEŃ BEZ SŁODYCZY”). "
              "UWAGA: vlog zwykle obejmuje KILKA DNI – nie dawaj liczb z jednego dnia (kcal czy kroki z jednego dnia są bez sensu na miniaturze całego odcinka). "
              "Liczba tylko wtedy, gdy dotyczy całego odcinka (np. „-2 KG W TYDZIEŃ”, „5 DNI DIETY”). "
              "ZAKAZ ogólników i losowych emocji typu „NIE UWIERZYSZ”, „SZOK”, „TO BYŁO COŚ”, „SERIO?”, „WOW” oraz cytatów wyrwanych z kontekstu. "
              "ZAKAZ też nudnych, neutralnych opisów jak z listy zakupów („ŚNIADANIE Z JAJKAMI”, „ZAKUPY I PRACA”, „DUŻO KROKÓW”): napis ma budzić ciekawość "
              "albo kontrast wokół tematu odcinka, np. „KFC NA REDUKCJI?”, „CHEAT MEAL W ŚRODKU TYGODNIA”, „APKA MÓWI: NIEMOŻLIWE”, „ŚWIĘTA BĘDĄ GRUBE”. "
              "Maksymalnie 3–4 KRÓTKIE słowa, żadne słowo dłuższe niż 12 liter;\n"
              "- thumb_t: sekunda filmu z najlepszym kadrem na miniaturę (twarz, emocja albo jedzenie, nie przejście);\n"
              "- thumbs: 4 RÓŻNE propozycje miniatury do wyboru, każda: t (sekunda kadru, różne sceny: twarz z emocją, jedzenie, siłownia, waga) "
              "i text (2–4 słowa, te same zasady co thumb_text: każdy napis o głównym temacie odcinka, tylko inaczej ujęty – np. liczba, efekt, wydarzenie, porównanie; "
              "kadr ma pasować do napisu, np. napis o jedzeniu → kadr z jedzeniem).\n"
              + OPIS_RULES +
              '\nOdpowiedz wyłącznie JSON: {"yt_title": "...", "yt_desc": "...", "tags": ["..."], "thumb_text": "...", "thumb_t": s, "thumbs": [{"t": s, "text": "..."}]}')


@router.post("/api/mont-hook/vlogyt-pakiet")
async def hook_vlogyt_pakiet(req: Request):
    """Mac: transkrypcja gotowego vloga YT → tytuł, opis z rozdziałami, tagi, napis i kadr na miniaturę."""
    if not _tok(req):
        return JSONResponse({"error": "token"}, status_code=401)
    from agency import claude_first as claude, as_json
    import asyncio
    b = await req.json()
    tr, name, dur = (b.get("transkrypcja") or "")[:60000], b.get("name") or "", float(b.get("dur") or 0)
    try:   # transkrypcja zostaje na serwerze – „Nowy opis” w centrum robi opis od nowa bez Maca
        VFILM.mkdir(parents=True, exist_ok=True)
        (VFILM / (re.sub(r"[^\w .()#-]+", "_", os.path.splitext(os.path.basename(name))[0])[:100] + ".tr.json")).write_text(
            json.dumps({"tr": tr, "dur": dur}, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass
    prompt = vlog_prompt(tr, name, dur)
    rozdz = [str(x)[:60] for x in (b.get("rozdzialy") or [])][:40]
    if len(rozdz) >= 3:   # rozdziały z projektu w CapCucie (karty dni / rozdziałów) – dokładne czasy
        prompt += "\nROZDZIAŁY są już ustalone z projektu – wpisz DOKŁADNIE te, bez zmian:\n" + "\n".join(rozdz)
    try:
        txt = await asyncio.to_thread(lambda: claude(prompt, max_tokens=2500, system=__import__("skills").sk("hook", "caption", "seo", "slop")))
    except Exception as e:
        return JSONResponse({"error": str(e)[:200]}, status_code=502)
    j = as_json(txt) or {}
    if len(rozdz) >= 3 and isinstance(j.get("yt_desc"), str):   # podmiana rozdziałów na te z projektu (AI czasem zmienia czasy)
        L = [x for x in j["yt_desc"].split("\n") if not re.match(r"^\s*\d{1,2}:\d{2}(?::\d{2})?\s", x)]
        k = max([i for i, x in enumerate(L) if x.strip().startswith("#")] or [len(L)])
        while k > 0 and not L[k - 1].strip():
            k -= 1
        j["yt_desc"] = re.sub(r"\n{3,}", "\n\n", "\n".join(L[:k] + ["", *rozdz, ""] + L[k:])).strip()
    try:
        t = min(max(5.0, float(j.get("thumb_t") or dur * 0.3)), max(5.0, dur - 5))
    except Exception:
        t = dur * 0.3
    return {"yt_title": human(str(j.get("yt_title") or name))[:100], "yt_desc": human(str(j.get("yt_desc") or ""))[:4800],
            "tags": [str(x)[:60] for x in (j.get("tags") or [])][:15], "thumb_text": human(str(j.get("thumb_text") or ""))[:40], "thumb_t": t,
            "thumbs": [{"t": min(max(3.0, float(x.get("t") or 0)), max(3.0, dur - 3)), "text": human(str(x.get("text") or ""))[:40]}
                       for x in (j.get("thumbs") or []) if isinstance(x, dict) and str(x.get("t", "")).replace(".", "", 1).isdigit()][:4]}


@router.post("/api/mont-hook/kadr-wybor")
async def hook_kadr_wybor(req: Request):
    """Mac: kilka kadrów z okolicy momentu + napis miniatury → AI (z obrazem) wybiera kadr, który pokazuje to, o czym jest napis."""
    if not _tok(req):
        return JSONResponse({"error": "token"}, status_code=401)
    from agency import vision, as_json
    import asyncio
    b = await req.json()
    imgs = [str(x) for x in (b.get("kadry") or [])][:12]
    if not imgs:
        return {"nr": 0}
    p = (f"To kolejne kadry (numerowane od 0, w kolejności) z vloga fitness na YouTube. Napis na miniaturze: „{b.get('napis') or ''}”.\n"
         "Wybierz JEDEN kadr na miniaturę: musi POKAZYWAĆ to, o czym jest napis (napis o jedzeniu/posiłku/cheat mealu → wyraźnie widać to jedzenie; "
         "o siłowni/treningu → siłownia albo ćwiczenie; o wadze → waga; o kardio/krokach → ruch, bieżnia, spacer). "
         "Poza tym: ostry, dobrze oświetlony, bez rozmycia ruchu i przejść; ODRZUĆ kadry z napisami, plakietkami, zegarem i grafikami nałożonymi w montażu "
         "(na miniaturę wejdzie własny napis); najlepszy kadr pokazuje temat I moją twarz z wyrazistą miną (oczy otwarte), a jeśli takiego nie ma – sam temat duży i wyraźny. "
         "pasuje=false, jeśli ŻADEN kadr nie pokazuje tematu napisu.\n"
         'Odpowiedz wyłącznie JSON: {"nr": 0, "pasuje": true}')
    try:
        j = as_json(await asyncio.to_thread(vision, p, imgs, max_tokens=200)) or {}
        n = int(j.get("nr") or 0)
    except Exception as e:
        return {"nr": -1, "error": str(e)[:120]}
    return {"nr": n if 0 <= n < len(imgs) else 0, "pasuje": bool(j.get("pasuje", True))}


@router.post("/api/mont-hook/memy-wybor")
async def hook_memy_wybor(req: Request):
    """Memy z vloga: krótka puenta (całe zdania po numerach) + sytuacja memowa na górze („Kiedy ziomek pyta, jak ci idzie redukcja”)."""
    if not _tok(req):
        return JSONResponse({"error": "token"}, status_code=401)
    from agency import claude_first as claude, as_json
    import asyncio
    b = await req.json()
    zd, name = (b.get("zdania") or "")[:70000], b.get("name") or ""
    ile = max(0, min(5, int(b.get("ile") if b.get("ile") is not None else 5)))
    if not ile or not zd:
        return {"memy": []}
    import planer as _pl
    extra = _pl.klipy_przyklady("mem")
    extra += ("\nTe memy z tego vloga już są – zrób INNE: " + " | ".join(map(str, b["zostaja"]))[:600] + "\n") if b.get("zostaja") else ""
    uzyte = _uzyte_teksty(name)
    if uzyte:
        extra += "\nTE ZDANIA SĄ JUŻ UŻYTE w zatwierdzonych klipach/memach – nie bierz ich na puentę:\n- " + "\n- ".join(t[:200] for t in uzyte)[:2000] + "\n"
    if b.get("uwagi"):
        extra += "\nMOJE UWAGI: " + str(b["uwagi"])[:600] + "\n"
    prompt = (f"To transkrypcja vloga „{name}” (kanał Lysyzsilowni: natural bodybuilding, redukcja, jedzenie, trening, codzienność). "
              "Każda linia to jedno zdanie: [numer | start | długość] tekst.\n\n" + zd + "\n" + extra +
              f"\nZrób DO {ile} MEMÓW wideo na TikToka/Reels – TYLKO takie, które naprawdę bawią albo zaskakują (inaczej z tych fragmentów zrobię zwykłe klipy); "
              "jeśli dobrych puent jest mniej, zwróć mniej, jeśli nie ma żadnej, pustą listę. Mem = na górze tekst sytuacji, a pod nim moja krótka wypowiedź z vloga jako puenta, "
              "która ją zabawnie „odpowiada” (np. sytuacja: „Kiedy ziomek pyta, jak ci idzie redukcja” → puenta: „Dzisiaj zjadłem 4000 kcal”; "
              "„Mama: na obiad jest tylko sałatka. Ja:” → „Na obiad mamy 4 pizze”).\n"
              "Zasady: puenta = 1–2 CAŁE zdania (od, do: numery zdań), razem 3–10 s, sama w sobie zrozumiała, z kontrastem, liczbą albo emocją; "
              "sytuacja = 6–14 słów, codzienna i relatable dla ludzi na diecie/siłowni (formaty: „Kiedy…”, „POV:…”, „Ja, gdy…”, „X: … Ja:”), "
              "humor z dystansem do siebie, bez obrażania, bez emotek i bez myślników; każdy mem o czymś innym.\n"
              "Do każdego opis TikTok i Instagram (krótko, luźno, jedno zdanie, że cały vlog na YouTube: Lysyzsilowni, link w bio, + 3–5 hashtagów) i tytuł Shorts.\n"
              + OPIS_RULES +
              '\nOdpowiedz wyłącznie JSON: {"memy": [{"od": nr, "do": nr, "sytuacja": "...", "tiktok": "...", "instagram": "...", "yt_title": "..."}]}')
    try:
        txt = await asyncio.to_thread(lambda: claude(prompt, max_tokens=2500, system=__import__("skills").sk("hook", "trend", "caption", "slop")))
    except Exception as e:
        return JSONResponse({"error": str(e)[:200]}, status_code=502)
    out = []
    for m in (as_json(txt) or {}).get("memy") or []:
        try:
            o, d_ = int(m["od"]), int(m["do"])
        except Exception:
            continue
        _t = " ".join(_zdania_map(zd).get(n, "") for n in range(o, d_ + 1))
        if any(_podobne(_t, u) > 0.5 for u in uzyte) or any(_podobne(_t, x["tekst"]) > 0.5 for x in _odrzucone(name)):
            continue
        if 0 <= o <= d_ <= o + 2 and str(m.get("sytuacja") or "").strip():
            out.append({"od": o, "do": d_, "sytuacja": human(str(m["sytuacja"]))[:120], "tiktok": human(str(m.get("tiktok") or "")),
                        "instagram": human(str(m.get("instagram") or "")), "yt_title": human(str(m.get("yt_title") or "")), "hook": human(str(m["sytuacja"]))[:80]})
    # memy: bez duplikatów między sobą i tylko naprawdę śmieszne (drugie AI ocenia)
    zm = _zdania_map(zd)
    uniq = []
    for m in out:
        t = " ".join(zm.get(n, "") for n in range(m["od"], m["do"] + 1))
        if any(_podobne(t, u["_tekst"]) > 0.5 or _podobne(m["sytuacja"], u["sytuacja"]) > 0.6 for u in uniq):
            continue
        uniq.append(dict(m, _tekst=t, tytul=m["sytuacja"]))
    if uniq:
        try:
            lista = "\n\n".join(f"### {i}\nSytuacja na górze: {m['sytuacja']}\nPuenta (moje słowa z vloga): {m['_tekst'][:400]}" for i, m in enumerate(uniq))
            j = as_json(await asyncio.to_thread(lambda: claude(
                f"Oceń memy wideo z vloga fitness (TikTok/Reels) jak widz bez kontekstu.\n\n{lista}\n\nOcena 1–10: 8–10 = naprawdę śmieszne albo trafne, puenta pasuje do sytuacji "
                "i jest krótka; 5–7 = da się, ale słabe; 1–4 = nieśmieszne, puenta nie odpowiada sytuacji, za długa albo to zwykłe zdanie bez żartu. Bądź surowy.\n"
                'Odpowiedz wyłącznie JSON: {"oceny": [{"nr": 0, "ocena": 7}]}', max_tokens=800))) or {}
            oc = {int(x["nr"]): int(x["ocena"]) for x in (j.get("oceny") or []) if str(x.get("nr", "")).isdigit()}
            uniq = [m for i, m in enumerate(uniq) if oc.get(i, 10) >= 7]
        except Exception:
            pass
    for m in uniq:
        m.pop("_tekst", None); m.pop("tytul", None)
    return {"memy": uniq[:ile]}


def _uzyte_teksty(name):
    """Co mówię w klipach i memach z tego vloga, które już są zatwierdzone/opublikowane – żeby nowe ich nie powtarzały."""
    import planer as _pl
    nm = re.sub(r"[^\w .()#-]+", "_", os.path.splitext(os.path.basename(name))[0])[:100]
    out = []
    for x in _pl.plan():
        src = str(x.get("src", ""))
        if not (src.startswith(f"vf:{nm} klip ") or src.startswith(f"vf:{nm} mem ")) or x.get("status") not in ("approved", "publishing", "published"):
            continue
        try:
            out.append(json.loads((VFILM / (re.sub(r"[^\w .()#-]+", "_", src[3:])[:120] + ".meta.json")).read_text(encoding="utf-8")).get("tekst") or "")
        except Exception:
            out.append(x.get("label") or "")
    return [t for t in out if t]


def _odrzucone(name):
    import planer as _pl
    nm = re.sub(r"[^\w .()#-]+", "_", os.path.splitext(os.path.basename(name))[0])[:100]
    return _pl.odrzucone_klipy(nm)


def _slowa(t):
    return {w for w in re.findall(r"[a-ząćęłńóśźż0-9]{3,}", (t or "").lower())}


def _podobne(a, b):
    A, B = _slowa(a), _slowa(b)
    return len(A & B) / max(1, min(len(A), len(B))) if A and B else 0.0


def _zdania_map(zd):
    M = {}
    for l in (zd or "").split("\n"):
        m = re.match(r"\s*\[(\d+)\s*\|[^\]]*\]\s*(.*)", l)
        if m:
            M[int(m.group(1))] = m.group(2)
    return M


def _ocena_klipow(name, kand, claude, as_json, prog=7):
    """Drugie AI sprawdza każdy kandydat jak widz bez kontekstu: czy to jedna zrozumiała historia z puentą. Słabe odpadają."""
    if not kand:
        return []
    lista = "\n\n".join(f"### {i}\nTytuł: {k['tytul']}\nCo mówię: {k['_tekst'][:900]}" for i, k in enumerate(kand))
    try:
        j = as_json(claude(f"Oceń kandydatów na krótkie klipy (TikTok/Reels) wycięte z vloga „{name}”. Oceniasz jak widz, który NIE widział vloga.\n\n{lista}\n\n"
                           "Dla każdego daj ocenę 1–10: 8–10 = jedna jasna rzecz, zrozumiała bez reszty filmu, mocny początek i domknięty koniec (puenta, wynik, reakcja); "
                           "5–7 = zrozumiałe, ale słabe; 1–4 = przypadkowy fragment, urwany wątek, odniesienia do czegoś, czego widz nie zna („to”, „tamto”, „jak mówiłem”), "
                           "tytuł nie pasuje do tego, co mówię; codzienne podsumowanie kcal/kroków bez żadnego zwrotu akcji = max 4. Bądź surowy.\n"
                           'Odpowiedz wyłącznie JSON: {"oceny": [{"nr": 0, "ocena": 7, "dlaczego": "..."}]}', max_tokens=1500)) or {}
        oc = {int(x["nr"]): int(x["ocena"]) for x in (j.get("oceny") or []) if str(x.get("nr", "")).isdigit()}
    except Exception:
        return kand
    dobre = [k for i, k in enumerate(kand) if oc.get(i, 10) >= prog]
    if prog >= 8:
        return dobre
    return dobre or sorted([k for i, k in enumerate(kand) if oc.get(i, 0) >= 5], key=lambda k: -oc.get(kand.index(k), 0))[:1]


@router.post("/api/mont-hook/klipy-wybor")
async def hook_klipy_wybor(req: Request):
    """Mac wysyła transkrypcję gotowego vloga z YouTube (z czasami) → AI układa 3–5 krótkich historii na TikToka/Reels/Shorts
    z kilku momentów vloga (nie jeden pocięty kawałek): hook, rozwinięcie, puenta, zaproszenie na cały odcinek."""
    if not _tok(req):
        return JSONResponse({"error": "token"}, status_code=401)
    from agency import claude_first as claude, as_json
    import asyncio
    b = await req.json()
    zd = b.get("zdania") or ""   # numerowane zdania: AI wybiera numery, Mac zamienia je na dokładne czasy (bez urwanych zdań)
    tr, name, dur = (zd or b.get("transkrypcja") or "")[:70000], b.get("name") or "", float(b.get("dur") or 0)
    ile = max(1, min(5, int(b.get("ile") or 5)))
    import planer as _pl
    extra = _pl.klipy_przyklady("klip")
    if b.get("zostaja"):
        extra += "\nTe klipy z tego vloga już są (zatwierdzone) – zrób o CZYMŚ INNYM: " + " | ".join(map(str, b["zostaja"]))[:800] + "\n"
    uzyte = _uzyte_teksty(name)
    odrz = _odrzucone(name)
    if odrz:
        extra += ("\nTE KLIPY ODRZUCIŁEM – NIGDY nie proponuj ich ponownie (ani tego samego momentu, ani tego samego tytułu):\n- "
                  + "\n- ".join(f"„{x['label']}”: {x['tekst'][:250]}" for x in odrz[-20:])[:4000] + "\n")
    if uzyte:
        extra += ("\nTE MOMENTY SĄ JUŻ UŻYTE w zatwierdzonych klipach/memach – NIE wybieraj tych zdań ani tego samego wątku:\n- "
                  + "\n- ".join(t[:300] for t in uzyte)[:3000] + "\n")
    if b.get("uwagi"):
        extra += "\nMOJE UWAGI DO POPRZEDNICH KLIPÓW (popraw to koniecznie): " + str(b["uwagi"])[:800] + "\n"
    prompt = (f"To transkrypcja vloga z YouTube „{name}” ({dur / 60:.0f} min), kanał ŁysyVlog. Autor: Bartłomiej, natural bodybuilding, "
              "redukcja, jedzenie, trening, codzienne życie. " + ("Każda linia to jedno zdanie: [numer | start | długość] tekst. " if zd else "Każda linia: [sekunda] tekst. ") + "\n\n" + tr + "\n" + extra +
              f"\n\nZrób {min(7, ile + 2)} PIONOWYCH KLIPÓW (część odrzucę, więc daj też zapasowe) na TikToka/Reels/Shorts, które PROMUJĄ cały odcinek. "
              + ("Klip to jeden ciągły, samodzielny fragment o JEDNEJ rzeczy (np. ile zjadłem na cheat mealu i co na to waga), który ogląda się "
                 "jak skończona mini historia bez reszty filmu.\n" if zd else
                 "Klip to krótka historia zmontowana z kilku momentów (beatów), które opowiadają JEDNĄ rzecz.\n") +
              "Zasady (jak u dobrych twórców):\n"
              "- początek = najmocniejsze zdanie z liczbą, zaskoczeniem albo emocją (hook w pierwszych 2 s), żadnego „cześć”, „dzisiaj”, wstępu;\n"
              "- NIGDY powitań i zapowiedzi kanału („witam”, „witam widzów”, „w tym odcinku”, „zapraszam”) ani zdań urwanych w pół myśli; "
              "każdy beat musi mieć sens sam w sobie, a cały klip trwa min. 20 s;\n"
              + ("- klip = JEDEN CIĄGŁY fragment vloga podany numerami zdań: od (pierwsze zdanie) do (ostatnie, włącznie), BEZ skakania po filmie; "
                 "w linii masz start i długość zdania – fragment ma 20–45 s (policz!), zaczyna się od zdania, które samo wciąga (liczba, emocja, "
                 "zaskoczenie), a kończy na domkniętej myśli albo puencie, NIGDY w pół wątku; zwróć go jako jeden beat {od, do};\n" if zd else
                 "- 3–6 beatów, każdy 2–10 s (dokładnie od początku do końca zdania, bez urwanych słów, bez „yyy”), razem 20–45 s;\n") +
              ("- w środku coś, co trzyma dalej (pytanie, zwrot akcji, „ale…”), na końcu puenta (wynik, liczba, reakcja);\n" if zd else
               "- w środku coś, co trzyma dalej (pytanie, zwrot akcji, „ale…”); ostatni beat = puenta (wynik, liczba, reakcja);\n"
               "- beaty w kolejności, która ma sens dla widza (nie musi być chronologiczna), bez powtarzania tej samej myśli;\n") +
              "- każdy klip o czymś innym;\n"
              "- NIE wybieraj codziennych podsumowań („dzisiaj zjedzonych kalorii było…, kroków zrobiłem…”) – są w każdym odcinku i nikogo nie ciekawią; "
              "liczba ma sens tylko, gdy coś z niej wynika (wpadka, rekord, zaskoczenie, reakcja). Szukaj historii, wydarzeń, wpadek, opinii, rad i śmiesznych momentów; "
              "lepiej zwrócić 2 dobre klipy niż 5 słabych.\n"
              "Do każdego: tytul = TYTUŁ NA EKRANIE przez cały klip (u góry, jak w klipach z kampanii), 5–9 słów, konkret z liczbą albo "
              "ciekawością, pisany jak człowiek, bez emotek i bez myślników (np. „Zjadłem 4000 kcal i tak zareagowała waga”); "
              "hook = 2–5 słów, DOPEŁNIA to, co mówię (nie powtarza), ciekawość albo liczba; "
              "opis TikTok i Instagram (z jednym naturalnym zdaniem, że cały odcinek jest na YouTube, kanał Lysyzsilowni, link w bio), tytuł YouTube Shorts.\n"
              + OPIS_RULES +
              '\nOdpowiedz wyłącznie JSON: {"klipy": [{"temat": "...", "beats": [' + ('{"od": nr, "do": nr}' if zd else '{"start": s, "end": s}') +
              '], "tytul": "...", "hook": "...", "tiktok": "...", "instagram": "...", "yt_title": "..."}]}')
    try:
        txt = await asyncio.to_thread(lambda: claude(prompt, max_tokens=4000, system=__import__("skills").sk("hook", "reel", "caption", "trend", "slop")))
    except Exception as e:
        return JSONResponse({"error": str(e)[:200]}, status_code=502)
    K = (as_json(txt) or {}).get("klipy") or []
    out = []
    for k in K:
        B = []
        if zd:
            for x in (k.get("beats") or []):
                try:
                    o, d_ = int(x["od"]), int(x["do"])
                except Exception:
                    continue
                if 0 <= o <= d_ <= o + 30:
                    B.append({"od": o, "do": d_})
            if B:
                zm = _zdania_map(zd)
                tekst = " ".join(zm.get(n, "") for bb in B for n in range(bb["od"], bb["do"] + 1))
                if (any(_podobne(tekst, u) > 0.45 for u in uzyte) or any(_podobne(tekst, o.get("_tekst", "")) > 0.45 for o in out)
                        or any(_podobne(tekst, x["tekst"]) > 0.45 or _podobne(str(k.get("tytul") or ""), x["label"]) > 0.7 for x in odrz)):
                    continue   # ten sam moment co zatwierdzony klip albo inny nowy
                out.append({"_tekst": tekst, "beats": B[:7], "temat": str(k.get("temat") or "")[:80], "hook": human(str(k.get("hook") or "")),
                            "tytul": human(str(k.get("tytul") or k.get("hook") or ""))[:90],
                            "tiktok": human(str(k.get("tiktok") or "")), "instagram": human(str(k.get("instagram") or "")),
                            "yt_title": human(str(k.get("yt_title") or ""))})
            continue
        for x in (k.get("beats") or []):
            try:
                a, e = float(x["start"]), float(x["end"])
            except Exception:
                continue
            if 1.0 <= e - a <= 15 and 0 <= a and (not dur or e <= dur + 1):
                B.append({"start": a, "end": e})
        if not B:   # stary format: jeden fragment
            try:
                a, e = float(k["start"]), float(k["end"])
                if 8 <= e - a <= 60:
                    B = [{"start": a, "end": e}]
            except Exception:
                pass
        tot = sum(x["end"] - x["start"] for x in B)
        if not B or tot < 8 or tot > 70:
            continue
        out.append({"start": B[0]["start"], "end": B[-1]["end"], "beats": B[:7], "temat": str(k.get("temat") or "")[:80],
                    "hook": human(str(k.get("hook") or "")), "tiktok": human(str(k.get("tiktok") or "")),
                    "instagram": human(str(k.get("instagram") or "")), "yt_title": human(str(k.get("yt_title") or ""))})
    # pierwszeństwo mają memy; zwykły klip z monologu tylko naprawdę mocny (8/10+); bez memów i mocnych momentów → 1 zwiastun odcinka
    memy_teraz = [z for z in (b.get("zostaja") or []) if str(z).startswith("mem:")]
    if zd and out:
        out = await asyncio.to_thread(_ocena_klipow, name, [dict(o, tytul=o.get("tytul", "")) for o in out], claude, as_json, 8)
        out = out[:1] if memy_teraz else out[:2]
    if zd and not out and not memy_teraz:
        try:
            z = as_json(await asyncio.to_thread(lambda: claude(
                f"To transkrypcja vloga „{name}” (ŁysyVlog: redukcja, jedzenie, trening; zwykle kilka dni). Każda linia: [numer | start | długość] tekst.\n\n{tr}\n\n"
                "Zrób JEDEN ZWIASTUN odcinka na TikToka/Reels: 4–7 krótkich fragmentów z RÓŻNYCH części vloga (każdy = 1–2 pełne zdania, 3–7 s), "
                "razem 20–35 s, które razem pokazują, że w odcinku dużo się dzieje: jedzenie, trening, wydarzenia, reakcje, najlepsze zdania. "
                "Pierwszy fragment = najmocniejszy (emocja, zaskoczenie, konkret). Bez codziennych podsumowań kcal/kroków, bez powitań i zdań urwanych w pół myśli. "
                "tytul = krótki hook o całym odcinku (do 45 znaków, potocznie, bez emotek), hook = to samo krótsze (do 30 znaków).\n"
                'Odpowiedz wyłącznie JSON: {"tytul": "...", "hook": "...", "temat": "zwiastun", "beats": [{"od": 12, "do": 13}]}', max_tokens=1200))) or {}
            B = [{"od": int(x["od"]), "do": int(x["do"])} for x in (z.get("beats") or []) if str(x.get("od", "")).isdigit() and str(x.get("do", "")).isdigit()
                 and 0 <= int(x["od"]) <= int(x["do"]) <= int(x["od"]) + 2]
            if len(B) >= 3:
                t_ = human(str(z.get("tytul") or ""))
                out = [{"beats": B[:7], "temat": "zwiastun odcinka", "hook": human(str(z.get("hook") or "")), "tytul": t_,
                        "tiktok": f"{t_}. Cały odcinek jest na YouTube, link w bio", "instagram": f"{t_}. Cały odcinek na YouTube, link w bio",
                        "yt_title": t_[:90]}]
        except Exception as e:
            print("zwiastun vloga:", e, flush=True)
    for o in out:
        o.pop("_tekst", None)
    return {"klipy": out[:ile]}


VPOD = SOCIAL_ROOT / "vlog_podglad"


@router.post("/api/mont-hook/{jid}/raport")
async def hook_raport(jid: str, req: Request):
    """Mac po montażu: co zostało / co wycięte, napisy, uwagi z montażu – do oceny strażnika."""
    if not _tok(req):
        return JSONResponse({"error": "token"}, status_code=401)
    b = await req.json()
    with _vl:
        v = _V()
        j = _vjob(v, jid)
        if j:
            j["raport"] = str(b.get("raport", ""))[:6000]
            j["napisy"] = str(b.get("napisy", ""))[:6000]
            _wr("mont_vlog.json", v)
    return {"ok": True}


@router.put("/api/mont-hook/{jid}/podglad")
async def hook_podglad(jid: str, req: Request):
    """Podgląd zmontowanego vloga (540x960, jak projekt w CapCut) – do obejrzenia i sprawdzenia przez strażnika."""
    if not _tok(req):
        return JSONResponse({"error": "token"}, status_code=401)
    VPOD.mkdir(parents=True, exist_ok=True)
    f = VPOD / (os.path.basename(jid) + ".mp4")
    tmp = f.with_suffix(".part")
    with tmp.open("wb") as fh:
        async for chunk in req.stream():
            fh.write(chunk)
    if tmp.stat().st_size < 10000:
        tmp.unlink(missing_ok=True)
        return {"ok": False}
    tmp.replace(f)
    for old in sorted(VPOD.glob("*.mp4"), key=lambda x: x.stat().st_mtime)[:-12]:   # 12 ostatnich podglądów
        old.unlink(missing_ok=True)
    with _vl:
        v = _V()
        j = _vjob(v, jid)
        if j:
            j["podglad"] = True
            j["check"] = None
            if j.get("state") in ("claimed", "working", "ask"):
                # podgląd przychodzi dopiero po gotowym projekcie – jeśli „gotowe” zgubiło się po drodze, tu je nadrabiamy
                j.update(state="done", step="Projekt gotowy w CapCut", finished=time.time())
            _wr("mont_vlog.json", v)
    threading.Thread(target=vlog_check, args=(jid,), daemon=True).start()
    return {"ok": True}


@router.get("/api/mont-vlog/{jid}/podglad")
def vlog_podglad(jid: str, req: Request):
    f = VPOD / (os.path.basename(jid) + ".mp4")
    from lite import stream
    return stream(f, req) if f.is_file() else JSONResponse({"error": "nie ma"}, status_code=404)


def vlog_check(jid):
    """Strażnik montażu dla vloga: technika podglądu (czarne klatki, cisza, długość) + ocena AI cięć i napisów."""
    f = VPOD / (os.path.basename(jid) + ".mp4")
    j = _vjob(_V(), jid) or {}
    try:
        dur, probs, warns = _probe(f)
    except Exception as e:
        dur, probs, warns = 0, [], [f"nie udało się sprawdzić podglądu ({str(e)[:60]})"]
    warns = [w for w in warns if "przekl" not in str(w).lower()]   # bez uwag o przekleństwach
    res = {"at": time.time(), "duration": round(dur), "problems": probs, "warnings": warns, "ok": not probs, "review": "", "fix": ""}
    try:
        from agency import ai_ready_any as ai_ready, claude_first as claude, as_json
        if ai_ready() and (j.get("raport") or j.get("napisy")):
            txt = claude("Jesteś strażnikiem montażu vloga „Daily WNBF” (codzienny vlog fit po polsku: posiłki, trening, kardio, "
                         "na końcu podsumowanie dnia z planszą liczb). Dostajesz raport automatycznego montażu: które zdania zostały, "
                         "które wycięto (i dlaczego) oraz napisy w kolejności. Sprawdź: czy nie wycięto czegoś ważnego (liczby, posiłki, "
                         "podsumowanie), czy nie zostały dwa podejścia do tego samego zdania, czy napisy nie mają dziur/błędów w liczbach, "
                         "czy kolejność ma sens.\n\n"
                         f"Odcinek #{j.get('ep')} z {j.get('date')}, długość podglądu {dur:.0f} s\n\nRAPORT:\n{j.get('raport', '')[:3500]}\n\n"
                         f"NAPISY:\n{j.get('napisy', '')[:3000]}\n\n"
                         f"MOJE WCZEŚNIEJSZE POPRAWKI DO INNYCH ODCINKÓW (tylko jako przykłady RODZAJÓW błędów; ich treść dotyczy innych dni – "
                         f"nie wymagaj, żeby ten odcinek mówił o tym samym):\n{_lessons(j.get('kind') or 'vlog') or 'brak'}\n\n"
                         "WAŻNE: przekręcone przez rozpoznawanie mowy nazwy w raporcie to nie błąd montażu – zgłaszaj je tylko, jeśli są w NAPISACH.\n\n"
                         'Odpowiedz JSON: {"ok": true/false, "review": "2-3 zdania oceny po polsku", '
                         '"fix": "jeśli coś trzeba poprawić – polecenie dla montażu po polsku (np. zostaw zdanie o krokach, wytnij drugie podejście do zdania o obiedzie), inaczej pusty"}',
                         max_tokens=500)
            a = as_json(txt) or {}
            res["review"] = str(a.get("review", ""))[:600]
            res["fix"] = str(a.get("fix", ""))[:600]
            if a.get("ok") is False and res["fix"]:
                res["ok"] = False
    except Exception as e:
        res["review"] = f"(ocena AI niedostępna: {str(e)[:80]})"
    with _vl:
        v = _V()
        jj = _vjob(v, jid)
        if jj:
            jj["check"] = res
            _wr("mont_vlog.json", v)
    try:
        from notes import auto_note
        nm = _kn(j) + f" #{j.get('ep')}"
        auto_note("🎥 Vlog", f"{nm} – {j.get('date')}", f"# {nm} ({j.get('date')})\n\n**Strażnik:** {'OK' if res['ok'] and not res['warnings'] else 'są uwagi'} · {res['duration']} s\n\n"
                  + "\n".join(f"- {x}" for x in res["problems"] + res["warnings"]) + (f"\n\n{res['review']}" if res["review"] else "")
                  + (f"\n\n**Sugerowana poprawka:** {res['fix']}" if res["fix"] else "") + (f"\n\n**Poprawka zlecona:** {j.get('fix')}" if j.get("fix") else "")
                  + "\n\n## Moje notatki do odcinka\n\n#vlog")
    except Exception:
        pass
    try:
        from extra import push_all
        nm = _kn(j) + f" #{j.get('ep')}"
        push_all(f"🛡️ Strażnik: {nm} – " + ("OK" if res["ok"] and not res["warnings"] else "są uwagi"),
                 (res["review"] or "; ".join(res["problems"] + res["warnings"]) or "Podgląd gotowy w Gotowych filmach.")[:170],
                 "/#montazownia", kind="montaz", data={"vjob": jid})
    except Exception:
        pass
    return res


@router.post("/api/mont-vlog/{jid}/check")
def vlog_recheck(jid: str):
    threading.Thread(target=vlog_check, args=(jid,), daemon=True).start()
    return {"ok": True}


@router.get("/api/mont-vlog/films")
def vlog_films():
    M = _rd("mont_vlog_films.json", {})
    W = {x["name"]: x.get("m") for x in _rd("mont_wzorce.json", {}).get("vlog", [])}
    C = {x["name"]: x.get("warnings") for x in _rd("mont_vlog_checks.json", [])}
    out = []
    for x in sorted(M.values(), key=lambda x: -x["mtime"]):
        f = VFILM / (x["name"] + ".mp4")
        if f.is_file():
            out.append({**x, "size": f.stat().st_size, "m": W.get(x["name"]), "warnings": C.get(x["name"])})
    return {"films": out}


@router.get("/api/mont-vlog/film/{name}")
def vlog_film(name: str):
    f = VFILM / (os.path.basename(name) + ".mp4")
    return FileResponse(f, media_type="video/mp4") if f.is_file() else JSONResponse({"error": "nie ma"}, status_code=404)


@router.get("/api/mont-wzorce")
def wzorce():
    W = _rd("mont_wzorce.json", {})
    return {k: {"n": len(W.get(k, [])), "base": baseline(k), "names": [x["name"] for x in W.get(k, [])][-8:]} for k in ("vlog", "jedzenie")} | \
        {"vlog_checks": _rd("mont_vlog_checks.json", [])[-6:][::-1]}


def check(jid):
    d = _job(jid)
    st = _status(d) if d else {}
    f = d and _film(d, st)
    if not f:
        return None
    dur, probs, warns = _probe(f)
    try:
        mm = measure(f)
        w2, base = compare(mm, "jedzenie")
        warns += w2
    except Exception:
        mm, base = {}, None
    day = next(d.glob("dzien_*"), None)
    rap = (day / "raport.txt").read_text(encoding="utf-8")[:3000] if day and (day / "raport.txt").exists() else ""
    pomin = []
    try:   # cichy wstęp (brak głosówki) – głośność pierwszych 3 s
        o = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-t", "3", "-i", str(f), "-af", "volumedetect", "-f", "null", "-"],
                           capture_output=True, text=True, timeout=60).stderr
        mx = re.search(r"max_volume: (-?[\d.]+) dB", o)
        if mx and float(mx[1]) < -40:
            probs.append("wstęp bez głosu (pierwsze sekundy są ciche)")
    except Exception:
        pass
    m = re.search(r"pomijam klipy bez jedzenia – (.+)", rap)
    if m:   # klipy wycięte filtrem „tylko jedzenie” – do przywrócenia jednym kliknięciem
        pomin = [x.strip() for x in m[1].split(",") if x.strip().endswith((".mov", ".mp4", ".MOV", ".MP4"))]
        probs.append("pominięte klipy: " + ", ".join(pomin))
    res = {"at": time.time(), "duration": round(dur), "problems": probs, "warnings": warns, "ok": not probs, "review": "", "fix": "",
           "pominiete": pomin}
    tr = (day / "transkrypcja.txt").read_text(encoding="utf-8")[:3000] if day and (day / "transkrypcja.txt").exists() else ""
    try:
        from agency import ai_ready_any as ai_ready, claude_first as claude, as_json
        if ai_ready() and (rap or tr):
            txt = claude("Jesteś strażnikiem montażu krótkich filmów „daily jedzenie” (TikTok/Reels, po polsku). "
                         "Dostajesz raport automatycznych cięć i transkrypcję klipów. Sprawdź: czy nie zostały powtórzone zdania, "
                         "czy nie wycięto czegoś ważnego, czy kolejność posiłków ma sens, czy są pomyłki. Przekleństw NIE zgłaszaj – autor zostawia je świadomie.\n\n"
                         f"Tytuł: {' / '.join(st.get('title') or [])}\nDługość: {dur:.0f} s\n{_btxt(base)}\n\nRAPORT:\n{rap}\n\nTRANSKRYPCJA:\n{tr}\n\n"
                         "Oceniaj WYŁĄCZNIE ten film na podstawie powyższej transkrypcji i raportu – nie zakładaj, co autor powinien był powiedzieć.\n\n"
                         "WAŻNE: transkrypcja jest automatyczna i często przekręca słowa i nazwy (np. sos, potrawy, marki) – takich przekręceń NIE zgłaszaj jako błędów. "
                         "Zgłaszaj tylko realne problemy montażu.\n\n"
                         'Odpowiedz JSON: {"ok": true/false, "review": "2-3 zdania oceny po polsku", '
                         '"fix": "jeśli coś trzeba poprawić – polecenie dla montażysty po polsku (np. wytnij w klipie 2 drugie podejście do zdania o obiedzie), inaczej pusty", '
                         '"cytat": "dokładne słowa z TRANSKRYPCJI albo RAPORTU, których dotyczy problem (skopiuj, nie parafrazuj); pusty, gdy ok"}',
                         max_tokens=500)
            j = as_json(txt) or {}
            res["review"] = str(j.get("review", ""))[:600]
            res["fix"] = str(j.get("fix", ""))[:600]
            # uwaga musi dotyczyć tego filmu: cytat musi naprawdę być w transkrypcji/raporcie – inaczej to zmyślenie strażnika
            norm = lambda x: re.sub(r"[^\wąćęłńóśźż ]", "", re.sub(r"\s+", " ", str(x).lower())).strip()
            cyt = norm(j.get("cytat", ""))
            if res["fix"] and re.search(r"przekl|wulgar|brzydk\w* słow|cenzur", (res["fix"] + " " + res["review"]).lower()):
                res["fix"] = ""   # uwagi o przekleństwach wyłączone (decyzja Bartka)
                res["review"] = re.sub(r"[^.]*(przekl|wulgar)[^.]*\.?\s*", "", res["review"]).strip()
            if res["fix"] and (len(cyt) < 4 or cyt not in norm(tr + " " + rap)):
                res["review"] = (res["review"] + " (uwaga strażnika pominięta – nie dotyczyła tego, co jest w filmie)")[:600]
                res["fix"] = ""
            if j.get("ok") is False and res["fix"]:
                res["ok"] = False
    except Exception as e:
        res["review"] = f"(ocena AI niedostępna: {str(e)[:80]})"
    res["m"] = mm
    C = _rd("mont_checks.json", {})
    prev = C.get(jid) or {}
    res["auto_fixed"] = prev.get("auto_fixed", 0)
    # błąd z oceny AI → strażnik sam zleca poprawkę (raz na film, żeby nie kręcić się w kółko)
    # samo zlecanie poprawki wyłączone – film znikał i montował się drugi raz; sugestia zostaje w ocenie do ręcznego kliknięcia
    if False and res["fix"] and not res["ok"] and not probs and res["auto_fixed"] < 1 and not st.get("fix"):
        try:
            r = _dz_call("POST", f"/api/montaz/{jid}/fix", json={"comment": "[strażnik] " + res["fix"]})
            if r.status_code < 300:
                res["auto_fixed"] = 1
                res["review"] = (res["review"] + " · 🛡️ Strażnik sam zlecił poprawkę: " + res["fix"])[:900]
        except Exception as e:
            print("auto fix", e, flush=True)
    C[jid] = res
    _wr("mont_checks.json", dict(sorted(C.items())[-40:]))
    return res


def _watch():
    from extra import push_all
    time.sleep(90)
    while True:
        try:
            C = _rd("mont_checks.json", {})
            seen = _rd("mont_seen.json", {})
            if JOBS.is_dir():
                for d in sorted(x for x in JOBS.iterdir() if x.is_dir() and JID.match(x.name))[-5:]:
                    st = _status(d)
                    key = f"{st.get('state')}|{st.get('film', '')}|{st.get('at', 0):.0f}"
                    if st.get("state") == "done" and d.name not in C:
                        r = check(d.name)
                        if r and seen.get(d.name) != key:
                            t = " / ".join(st.get("title") or []) or d.name
                            push_all("🎬 Film gotowy" + (" – strażnik: OK" if r["ok"] else " – strażnik ma uwagi"),
                                     f"{t} · {r['duration']} s" + ("" if r["ok"] else " · " + "; ".join(r["problems"] or [r["fix"]])[:120]),
                                     "/#montazownia", kind="montaz", data={"job": d.name})
                    elif st.get("state") == "error" and seen.get(d.name) != key and seen.get(d.name) is not None:
                        push_all("❌ Montaż nie wyszedł", str(st.get("error", ""))[:150], "/#montazownia", kind="montaz", data={"job": d.name})
                    seen[d.name] = key
            _wr("mont_seen.json", dict(sorted(seen.items())[-60:]))
        except Exception as e:
            print("montaz watch", e, flush=True)
        try:
            queue_tick()
        except Exception as e:
            print("kolejka montażu", e, flush=True)
        time.sleep(60)


threading.Thread(target=_watch, daemon=True).start()


# ---------- vlog WNBF: zlecenia dla pomocnika na Macu (montaż robi niezmieniony zmontuj.py w CapCut) ----------
from social import ROOT as SOCIAL_ROOT

VUP = SOCIAL_ROOT / "vlog_upload"
VCLIP = {".mov", ".mp4", ".m4v", ".png", ".jpg", ".jpeg"}
_vl = threading.Lock()


def _V():
    v = _rd("mont_vlog.json", {})
    v.setdefault("helper", {})
    v.setdefault("jobs", [])
    return v


def _vjob(v, jid):
    return next((j for j in v["jobs"] if j["id"] == jid), None)


def _tok(req: Request):
    t, want = req.headers.get("x-mont-token", ""), os.environ.get("MONT_TOKEN", "")
    return bool(want) and secrets.compare_digest(t, want)


@router.get("/api/mont-vlog/state")
def vlog_state():
    with _vl:
        v = _V()
        stale = [j for j in v["jobs"] if j["state"] == "uploading" and time.time() - max(j.get("upd") or 0, j.get("at") or 0) > 900]
        for j in stale:   # telefon przestał wysyłać (zgaszony ekran, aplikacja w tle, brak internetu)
            j.update(state="error", step=f"Wysyłanie klipów przerwane po {len(j.get('files', []))} plikach – wyślij jeszcze raz (ekran telefonu nie może gasnąć)")
        # Mac przestał zgłaszać postęp (wysypał się skrypt, zerwane połączenie, uśpiony Mac) – nie wisi jako „montuje się”
        dead = [j for j in v["jobs"] if j["state"] == "working" and time.time() - (j.get("at") or 0) > 1200]
        for j in dead:
            j.update(state="error", step="Mac przestał odpowiadać w trakcie montażu – kliknij Ponów",
                     lines=(j.get("lines") or []) + ["BŁĄD: brak wieści z Maca od 20 min"])
        if stale or dead:
            _wr("mont_vlog.json", v)
    h = v["helper"]
    online = bool(h.get("seen")) and time.time() - h["seen"] < 90
    return {"configured": bool(os.environ.get("MONT_TOKEN")), "online": online, "seen": h.get("seen"),
            "next_ep": (h.get("last") or 0) + 1, "loose": h.get("loose", 0),
            "next_przepis": (h.get("plast") or 0) + 1, "ploose": h.get("ploose", 0),
            "next_cheat": (h.get("clast") or 0) + 1, "cloose": h.get("cloose", 0), "disk": _rd("mac_disk.json", {}),
            "jobs": [{k: x for k, x in j.items() if k not in ("log_full", "raport", "napisy")} for j in v["jobs"][-12:][::-1]]}


KINDS = {"vlog": "Vlog", "przepis": "Przepis", "cheat": "Cheat meal", "klip": "Klip z vloga YT"}


def _kn(j):
    return KINDS.get((j or {}).get("kind"), "Vlog")


@router.post("/api/mont-vlog/new")
async def vlog_new(req: Request):
    b = await req.json()
    with _vl:
        v = _V()
        jid = datetime.now(ZoneInfo("Europe/Warsaw")).strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(2)
        j = {"id": jid, "kind": b.get("kind") if b.get("kind") in KINDS else "vlog", "title": str(b.get("title") or "")[:120],
             "ep": int(b.get("ep") or 0), "date": str(b.get("date") or "")[:10], "voiceover": bool(b.get("voiceover")),
             "state": "uploading" if b.get("upload") else "queued", "step": "Wysyłanie klipów…" if b.get("upload") else "Czekam na Maca…",
             "files": [], "lines": [], "at": time.time()}
        if j["kind"] == "cheat" and b.get("style") == "zamowienie":
            j["style"] = "zamowienie"     # dymek z komentarzem dodaje TikTok („odpowiedz filmem”)
        if j["kind"] in ("przepis", "cheat") and not j["date"]:
            j["date"] = datetime.now(ZoneInfo("Europe/Warsaw")).strftime("%Y-%m-%d")
        if j["ep"] <= 0 or not re.match(r"^\d{4}-\d{2}-\d{2}$", j["date"]):
            return {"ok": False, "error": "Podaj numer odcinka i datę."}
        v["jobs"] = v["jobs"][-30:] + [j]
        _wr("mont_vlog.json", v)
    return {"ok": True, "id": jid}


@router.put("/api/mont-vlog/{jid}/file")
async def vlog_file(jid: str, req: Request, name: str = ""):
    name = os.path.basename(name)
    if Path(name).suffix.lower() not in VCLIP:
        return JSONResponse({"error": "Nieobsługiwany plik: " + name[:40]}, status_code=400)
    d = VUP / jid
    d.mkdir(parents=True, exist_ok=True)
    tmp = d / (name + ".part")
    with tmp.open("wb") as f:
        async for chunk in req.stream():
            f.write(chunk)
    tmp.replace(d / name)
    with _vl:
        v = _V()
        j = _vjob(v, jid)
        if j and name not in j["files"]:
            j["files"].append(name)
        if j:
            j["upd"] = time.time()
            j["step"] = f"Wysyłanie klipów… ({len(j['files'])} wysłanych)"
            _wr("mont_vlog.json", v)
    return {"ok": True}


@router.post("/api/mont-vlog/{jid}/{action}")
async def vlog_act(jid: str, action: str, req: Request):
    b = await req.json() if action in ("answer", "fix") else {}
    with _vl:
        v = _V()
        j = _vjob(v, jid)
        if not j:
            return {"ok": False, "error": "nie ma"}
        if action == "go":
            j.update(state="queued", step="Czekam na Maca…")
        elif action == "answer":
            j.update(answer={"choice": b.get("choice")}, state="working", step="Zapowiedź wybrana – montuję dalej")
        elif action == "again" and j["state"] in ("done", "error"):
            # ponowny montaż z klipów, które już leżą na Macu w „odc N” (bez wysyłania jeszcze raz)
            nj = {k: j.get(k) for k in ("kind", "title", "ep", "date", "voiceover")}
            nj.update(id=datetime.now(ZoneInfo("Europe/Warsaw")).strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(2),
                      state="queued", step="Montuję ponownie – czekam na Maca…", files=[], lines=[], at=time.time(), again=jid)
            v["jobs"] = v["jobs"][-30:] + [nj]
        elif action == "fix" and j["state"] in ("done", "error") and str(b.get("comment", "")).strip():
            nj = {k: j.get(k) for k in ("kind", "title", "ep", "date", "voiceover")}
            nj.update(id=datetime.now(ZoneInfo("Europe/Warsaw")).strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(2),
                      state="queued", step="Poprawka – czekam na Maca…", files=[], lines=[], at=time.time(), again=jid,
                      fix=str(b["comment"]).strip()[:600])
            v["jobs"] = v["jobs"][-30:] + [nj]
            add_lesson(j.get("kind") or "vlog", j.get("ep"), nj["fix"])
        if action in ("again", "fix"):
            try:   # ponowny montaż vloga/cheat/przepisu → stare szkice postów tego odcinka znikają
                import planer
                planer.drop(series=j.get("kind") or "vlog", ep=j.get("ep"))
            except Exception as e:
                print("planer drop", e, flush=True)
        if action in ("again", "fix") and any(x.get("again") == jid for x in v["jobs"]):
            # nowe podejście już jest – stara wersja znika z listy (razem z podglądem)
            v["jobs"] = [x for x in v["jobs"] if x["id"] != jid]
            (VPOD / (os.path.basename(jid) + ".mp4")).unlink(missing_ok=True)
            shutil.rmtree(VPRE / os.path.basename(jid), ignore_errors=True)
            shutil.rmtree(VUP / os.path.basename(jid), ignore_errors=True)
        elif action == "retry" and j["state"] == "error":
            if not all((VUP / jid / f).is_file() and (VUP / jid / f).stat().st_size for f in j.get("files", [])):
                return {"ok": False, "error": "Klipów tego zlecenia nie ma już w centrum – wyślij je jeszcze raz"}
            j.update(state="queued", step="Ponawiam – czekam na Maca…", ask=None, answer=None, previews=[])
        elif action == "cancel" and j["state"] in ("queued", "uploading"):
            j.update(state="error", step="Anulowano")
        elif action == "stop" and j["state"] in ("working", "ask"):
            j.update(state="error", step="Przerwano ręcznie – możesz ponowić", ask=None)
        _wr("mont_vlog.json", v)
    return {"ok": True}


# — wywoływane przez pomocnika na Macu (token X-Mont-Token) —
@router.get("/api/mont-hook/next")
def hook_next(req: Request, last: int = 0, loose: int = 0, plast: int = 0, ploose: int = 0, clast: int = 0, cloose: int = 0):
    if not _tok(req):
        return JSONResponse({"error": "token"}, status_code=401)
    with _vl:
        v = _V()
        v["helper"] = {"seen": time.time(), "last": last, "loose": loose, "plast": plast, "ploose": ploose, "clast": clast, "cloose": cloose}
        busy = any(x["state"] in ("claimed", "working", "ask") for x in v["jobs"])   # Mac montuje jeden film naraz
        j = None if busy else next((x for x in v["jobs"] if x["state"] == "queued"), None)
        if j:
            j.update(state="claimed", step="Mac otwiera montaż…", claimed=time.time())
        _wr("mont_vlog.json", v)
    if not j and not busy:   # wolny Mac → zlecenia grafik do vloga
        try:
            from grafiki import claim
            gid = claim()
            if gid:
                return {"job": {"id": gid}}
        except Exception as e:
            print("grafiki claim", e, flush=True)
    return {"job": j and {"id": j["id"]}}


@router.get("/api/mont-hook/{jid}/job")
def hook_job(jid: str, req: Request):
    if not _tok(req):
        return JSONResponse({"error": "token"}, status_code=401)
    j = _vjob(_V(), jid)
    return j and {k: j.get(k) for k in ("id", "kind", "title", "ep", "date", "voiceover", "files", "fix", "style", "comment")}


@router.get("/api/mont-hook/{jid}/file")
def hook_file(jid: str, req: Request, name: str = ""):
    if not _tok(req):
        return JSONResponse({"error": "token"}, status_code=401)
    f = VUP / os.path.basename(jid) / os.path.basename(name)
    return FileResponse(f) if f.is_file() else JSONResponse({"error": "nie ma"}, status_code=404)


@router.post("/api/mont-hook/{jid}/{what}")
async def hook_post(jid: str, what: str, req: Request):
    if not _tok(req):
        return JSONResponse({"error": "token"}, status_code=401)
    b = await req.json()
    push = None
    with _vl:
        v = _V()
        j = _vjob(v, jid)
        if not j:
            return {"ok": False}
        if what == "status":
            j["lines"] = (j.get("lines", []) + [str(x)[:300] for x in b.get("lines") or []])[-80:]
            for k in ("state", "step"):
                if b.get(k):
                    j[k] = str(b[k])[:200]
            if b.get("log"):
                j["log_full"] = str(b["log"])[-6000:]
            j["at"] = time.time()
            if b.get("state") in ("done", "error"):
                j["finished"] = time.time()
                push = j
                if b.get("state") == "done":  # przy błędzie klipy zostają (do 3 dni) – można ponowić bez wysyłania jeszcze raz
                    shutil.rmtree(VUP / jid, ignore_errors=True)
                for old in (VUP.iterdir() if VUP.is_dir() else []):
                    if old.is_dir() and time.time() - old.stat().st_mtime > 3 * 86400:
                        shutil.rmtree(old, ignore_errors=True)
        elif what == "ask":
            j.update(ask=[str(t)[:200] for t in (b.get("texts") or [])][:12], state="ask", step="Wybierz zapowiedź", answer=None,
                     previews=sorted(int(i) for i in (b.get("previews") or []) if str(i).isdigit()))
            push = "ask"
        _wr("mont_vlog.json", v)
    if push:
        from extra import push_all
        if push == "ask":
            push_all("🎬 Wybierz hook" if j.get("kind") == "cheat" else "🎬 Wybierz zapowiedź vloga",
                     f"{_kn(j)} #{j['ep']}: " + ("który hook dać na start?" if j.get("kind") == "cheat" else "które zdanie dać na początek?"), "/#montazownia", kind="montaz")
        else:
            ok = j["state"] == "done"
            res = next((l for l in reversed(j["lines"]) if l.startswith("GOTOWE")), "")
            nm = _kn(j)
            push_all(f"🎥 {nm} gotowy w CapCut" if ok else f"❌ Montaż – {nm.lower()} nie wyszedł", (res or j["step"])[:150], "/#montazownia", kind="montaz", data={"vjob": j["id"]})
    return {"ok": True}


VPRE = SOCIAL_ROOT / "vlog_preview"


@router.put("/api/mont-hook/{jid}/preview")
async def hook_preview(jid: str, req: Request, i: int = 0):
    """Krótki podgląd kandydata na zapowiedź (mp4 360p z Maca) – do wyboru w Montażowni."""
    if not _tok(req):
        return JSONResponse({"error": "token"}, status_code=401)
    VPRE.mkdir(parents=True, exist_ok=True)
    for old in sorted(VPRE.iterdir())[:-3]:  # trzymamy podglądy 3 ostatnich montaży
        if old.name != jid:
            shutil.rmtree(old, ignore_errors=True)
    d = VPRE / os.path.basename(jid)
    d.mkdir(exist_ok=True)
    size = 0
    with (d / f"{int(i)}.mp4").open("wb") as f:
        async for chunk in req.stream():
            size += len(chunk)
            if size > 40 * 1048576:
                return JSONResponse({"error": "za duży"}, status_code=413)
            f.write(chunk)
    return {"ok": True}


@router.get("/api/mont-vlog/{jid}/preview/{i}")
def vlog_preview(jid: str, i: int):
    f = VPRE / os.path.basename(jid) / f"{int(i)}.mp4"
    return FileResponse(f, media_type="video/mp4") if f.is_file() else JSONResponse({"error": "nie ma"}, status_code=404)


@router.post("/api/mont-hook/disk")
async def hook_disk(req: Request):
    """Archiwista: raport miejsca z Maca (co godzinę)."""
    if not _tok(req):
        return JSONResponse({"error": "token"}, status_code=401)
    b = await req.json()
    b["at"] = time.time()
    _wr("mac_disk.json", b)
    return {"ok": True}


def archivist():
    """Archiwista na VPS: sprząta tylko pliki tymczasowe centrum (nie rusza filmów ani danych)."""
    freed, cut = 0, time.time()
    def rm(p):
        nonlocal freed
        try:
            sz = sum(f.stat().st_size for f in p.rglob("*") if f.is_file()) if p.is_dir() else p.stat().st_size
            shutil.rmtree(p, ignore_errors=True) if p.is_dir() else p.unlink()
            freed += sz
        except Exception:
            pass
    for d, days in ((VUP, 2), (SOCIAL_ROOT / "vlog_preview", 7)):
        if d.is_dir():
            for x in d.iterdir():
                if cut - x.stat().st_mtime > days * 86400:
                    rm(x)
    bk = SOCIAL_ROOT / "n8n_backups"
    if bk.is_dir():
        files = sorted(bk.glob("*.json"), key=lambda f: f.stat().st_mtime, reverse=True)
        for f in files[40:]:  # 40 najnowszych kopii zostaje
            rm(f)
    if JOBS.is_dir():
        for d in JOBS.iterdir():
            z = d / "capcut.zip"
            if z.exists() and cut - z.stat().st_mtime > 2 * 86400:
                rm(z)
    _wr("archivist.json", {"at": time.time(), "freed_mb": round(freed / 1e6, 1)})
    return freed


@router.get("/api/mont-archivist")
def archivist_state():
    return {"mac": _rd("mac_disk.json", {}), "vps": _rd("archivist.json", {})}


@router.post("/api/mont-archivist/run")
def archivist_run():
    return {"ok": True, "freed_mb": round(archivist() / 1e6, 1)}


def _arch_loop():
    time.sleep(300)
    while True:
        try:
            if time.time() - _rd("archivist.json", {}).get("at", 0) > 86400:
                archivist()
        except Exception as e:
            print("archiwista", e, flush=True)
        time.sleep(3600)


threading.Thread(target=_arch_loop, daemon=True).start()


@router.get("/api/mont-hook/{jid}/answer")
def hook_answer(jid: str, req: Request):
    if not _tok(req):
        return JSONResponse({"error": "token"}, status_code=401)
    j = _vjob(_V(), jid)
    a = j and j.get("answer")
    return {"answered": a is not None, "choice": a and a.get("choice")}


@router.get("/api/mont-vlog/{jid}/log")
def vlog_log(jid: str):
    j = _vjob(_V(), jid)
    return {"log": (j or {}).get("log_full") or "\n".join((j or {}).get("lines", []))}


# ---------- opis i hashtagi do publikacji (TikTok + Instagram) – dla jedzenia, vloga i cheat meala ----------
OPIS_RULES = """Zasady (social media):
TIKTOK: do ~200 znaków, opis to wyszukiwarka – wpleć naturalnie frazę, którą ktoś wpisze (np. „dzień na redukcji”, „co jem na redukcji”,
„cheat meal”), potem jedno krótkie PYTANIE do widzów pasujące do tego filmu, na które łatwo odpisać jednym słowem albo liczbą
(np. „A Ty ile kcal jesz na redukcji?”, „Zjadłbyś to na śniadanie?”, „Płatki czy owsianka?”; za każdym razem inne, nie „co myślicie?”),
na końcu 3–5 hashtagów: 1 szeroki, 2 średnie, 1–2 niszowe (bez #fyp). Może 1 emoji.
HASHTAGI: tylko takie, które opisują TREŚĆ TEGO filmu albo serii (np. #redukcja, #cojemwciągudnia, #cheatmeal, #dietaredukcyjna,
#fitjedzenie, #siłownia, #dzieńzżycia, nazwy dań/produktów z filmu). Ktoś, kto kliknie hashtag, ma trafić na podobne filmy.
NIE dawaj hashtagów z nazwy konta ani skrótów, których widz nie szuka i które nie mówią nic o filmie (np. #wnbf, #dailywnbf,
#vlog22, nazwa kanału), chyba że film naprawdę jest o tym (np. o zawodach WNBF).
INSTAGRAM: pierwsza linijka to hook (do 125 znaków – tyle widać przed „…więcej”), potem 2–3 krótkie linijki konkretu (liczby z filmu),
potem PYTANIE do widzów, na które łatwo odpowiedzieć w komentarzu (nie „co myślicie?”), na końcu 3–5 hashtagów.
Głos: Bartłomiej, luźno, po polsku, jak do kumpla, bez korpo i bez wykrzykników co zdanie. Nie wymyślaj liczb, których nie ma w danych.
NIE WYMYŚLAJ FAKTÓW: pisz tylko o posiłkach, produktach i rzeczach, które są w danych (lista posiłków, to co mówię w filmie). Nie dopisuj przekąsek, słodyczy, deserów, cheatów, treningu, kroków ani samopoczucia, jeśli nie ma ich w danych.
PISZ JAK CZŁOWIEK, NIE JAK AI: żadnych myślników (– — -) jako przerywników w zdaniach; zamiast nich przecinek, kropka albo nowe zdanie.
Bez dwukropków typu „Efekt:”, „Wynik:”, bez wyliczanek ze strzałkami, bez „Oto…”, „Sprawdź…”, „Gotowi?”. Krótkie, proste zdania, jak w zwykłym poście.
STAŁE HASZTAGI dla jedzenia na redukcji (gdy seria to utrzymanie, użyj tych podanych wyżej w danych): zawsze #redukcja #cojemwciągudnia #dietaredukcyjna #odchudzanie + max 1 pasujący do filmu
(np. #cheatmeal, #siłownia). Nigdy #dc, #fyp, #gym ani oznaczeń marek/kont.
Zwróć TYLKO JSON: {"tiktok": "...", "instagram": "..."} (w instagramie nowe linie jako \\n)."""


def human(t):
    """Opis bez „AI-owych” myślników: „dzień na redukcji – 1800 kcal” -> „dzień na redukcji, 1800 kcal”."""
    t = re.sub(r"\s*[–—]\s*$", "", t.strip(), flags=re.M)                 # myślnik na końcu linii
    t = re.sub(r"^\s*[–—-]\s+", "", t, flags=re.M)                        # myślnik na początku linii (wypunktowanie)
    t = re.sub(r"\s+[–—]\s+(?=\S)", ", ", t)                              # myślnik jako przerywnik
    t = re.sub(r"(?<=\w)\s-\s(?=\w)", ", ", t)                           # „ - ” udający myślnik
    t = re.sub(r"[–—]", "-", t)                                             # zostałe (np. zakres 3–4) jako zwykły łącznik
    t = re.sub(r",\s*,", ",", t)
    t = re.sub(r",\s*([.!?])", r"\1", t)
    return t.strip()


@router.post("/api/mont-opis")
async def mont_opis(req: Request):
    b = await req.json()
    kind, jid, force = str(b.get("kind") or ""), os.path.basename(str(b.get("id") or "")), bool(b.get("force"))
    cache = _rd("mont_opis.json", {})
    key = ("k:" + jid) if kind == "karuzela" else jid  # karuzela ma własny opis, niezależny od filmu
    if key in cache and not force:
        return {"ok": True, **{k: (human(v) if k in ("tiktok", "instagram") else v) for k, v in cache[key].items()}}
    if b.get("peek"):   # tylko podgląd zapisanego opisu – bez pisania nowego
        return {"ok": False, "empty": True}
    from agency import ai_ready_any as ai_ready, claude_first as claude, as_json
    _zj = False   # daily z serii masa = konkurs Zjadai → #zjadaichallenge obowiązkowo
    fb = None   # opis awaryjny bez AI (jedzenie/karuzela), żeby post nigdy nie wyszedł bez opisu
    if kind in ("jedzenie", "karuzela"):
        d = JOBS / jid
        if not d.is_dir():
            return {"ok": False, "error": "nie ma takiego montażu"}
        def rd(n, k=2500):
            try:
                return (d / n).read_text(encoding="utf-8", errors="ignore")[:k]
            except Exception:
                return ""
        try:
            _tt = json.dumps(json.loads(rd('title.json', 2000)), ensure_ascii=False)
        except Exception:
            _tt = rd('title.json', 300)
        dn = re.search(r"dzie[nń]\D{0,3}(\d+)", _tt, re.I)
        try:   # kcal TYLKO z dziennika – bez danych AI nie może wymyślać liczby
            _sum = json.loads(rd("podsumowanie.json", 200000) or "{}")
        except Exception:
            _sum = {}
        _so = SERIA_OPIS.get(_sum.get("seria") or "")
        if not _so:   # Dziennik nie podał serii → po dacie montażu (od 11.12.2026 masa)
            try:
                _dj = date(int(jid[:4]), int(jid[4:6]), int(jid[6:8]))
            except Exception:
                _dj = date.today()
            _sx = _seria(_dj)
            _so = SERIA_OPIS.get(_sx[1]) if _sx else None
        _utrz = bool(_so)
        _zj = kind == "jedzenie" and (_sum.get("seria") == "masa" or date.today() >= date(2026, 12, 11))   # od 11.12 każdy daily = konkurs Zjadai
        try:
            _kc = int(float(_sum.get("kcal") or 0))
        except Exception:
            _kc = 0
        _ml = []
        for _m in (_sum.get("posilki") or list((_sum.get("karty") or {}).values())):   # posiłki z Fitatu (jeśli zaimportowane), inaczej z dziennika
            if not isinstance(_m, dict):
                continue
            _it = [str(x.get("name") if isinstance(x, dict) else x) for x in (_m.get("items") or [])][:4]
            _ml.append(f"- {_m.get('name') or 'posiłek'}: {round(float(_m.get('kcal') or 0))} kcal" + (f" ({', '.join(_it)})" if _it else ""))
        _posilki = (f"POSIŁKI TEGO DNIA (dokładnie {len(_ml)}, z {'Fitatu' if _sum.get('src') == 'fitatu' else 'dziennika'}):\n" + "\n".join(_ml) + "\n"
                    f"Jeśli podajesz liczbę posiłków, to TYLKO {len(_ml)}. Nie wymyślaj posiłków ani produktów spoza tej listy.\n") if _ml else \
                   "Nie podawaj liczby posiłków (brak danych z dziennika) i nie wymyślaj konkretnych dań.\n"
        _stare = sorted((v for k, v in cache.items() if isinstance(v, dict) and v.get("instagram")), key=lambda v: v.get("at", 0))[-4:]
        _powt = ("\nOSTATNIE OPISY (nie powtarzaj ich zdań, pierwszego zdania po tytule ani schematu; napisz wyraźnie inaczej, "
                 "oprzyj się na KONKRETNYCH posiłkach z tego dnia):\n" + "\n---\n".join(v["instagram"][:400] for v in _stare)) if _stare else ""
        _ser = _so[0] if _so else "Redukcja dzień"
        ctx = (f"Seria: Daily jedzenie – film „co jem w ciągu dnia {_so[1] + ' (' + _so[2] + ')' if _so else 'na redukcji'}” (posiłki z kartami kcal i makro).\n"
               + (f"UWAGA: redukcja się skończyła, teraz: {_so[2]}. NIE pisz, że jestem na redukcji, nie pisz o odchudzaniu ani deficycie. "
                  f"Hasztagi zamiast #redukcja #dietaredukcyjna #odchudzanie: {_so[3]}\n" if _utrz else "")
               + ((f"TYTUŁ SERII (obowiązkowo): opis na TikToku i pierwsza linijka na Instagramie ZACZYNAJĄ SIĘ dokładnie od „{_ser} {dn.group(1)}, {_kc} kcal”, potem reszta.\n"
                   if _kc else f"TYTUŁ SERII (obowiązkowo): opis na TikToku i pierwsza linijka na Instagramie ZACZYNAJĄ SIĘ od „{_ser} {dn.group(1)}”. "
                   "Dziennik nie ma jeszcze kalorii z tego dnia – NIE podawaj żadnej liczby kcal ani makro w opisie.\n") if dn else "")
               + ("" if _kc else "Nie wpisuj żadnych liczb kcal/makro, których nie ma w danych poniżej.\n")
               + 
               f"Tytuł na filmie: {rd('title.json', 300)}\n" + _posilki
               + (f"Makro dnia: {_kc} kcal, białko {_sum.get('p')} g, węgle {_sum.get('c')} g, tłuszcz {_sum.get('f')} g\n" if _kc else "")
               + f"Co mówię w filmie / raport montażu: {rd('raport.txt', 2000)}" + _powt)
        _pyt = ["Który posiłek z tego dnia zjadłbyś najchętniej?", "Co byś zmienił w tym dniu jedzenia?",
                "Zgadniesz, który posiłek miał najwięcej białka?", "Jaki posiłek mam pokazać jutro?",
                ("Ile kcal jesz na co dzień?" if _utrz else "Ile posiłków dziennie jesz na redukcji?"), "Który posiłek był według ciebie najsłabszy?"]
        _q = _pyt[int(dn.group(1)) % len(_pyt)] if dn else _pyt[0]
        if kind != "karuzela":
            ctx += (f"\nOSTATNIE ZDANIE opisu (TikTok i Instagram, przed hashtagami) to pytanie do widzów, żeby pisali komentarze – "
                    f"użyj tego pytania, możesz lekko zmienić słowa, ale bez myślnika: „{_q}”")
        if _zj and dn and dn.group(1) == "1":
            ctx += ("\nTo PIERWSZY dzień konkursu aplikacji Zjadai (#zjadaichallenge): 100 dni zmiany sylwetki. W opisie napisz krótko, "
                    "że startuję w 100 dniach epickiej masy i pokazuję formę startową, a za 100 dni porównamy.")
        if _zj:
            ctx += "\nW hashtagach OBOWIĄZKOWO #zjadaichallenge i oznaczenie @zjadai (konkurs Zjadai)."
        _tag = _so[3] if _so else "#redukcja #cojemwciagudnia #dieta #fit #jedzenie #odchudzanie"
        _na = _so[1] if _so else "na redukcji"
        _l1 = (f"{_ser} {dn.group(1)}" + (f", {_kc} kcal" if _kc else "")) if dn else f"Co jem w ciągu dnia {_na}"
        if kind == "karuzela":
            _ig = f"{_l1}\n\nCo zjadłem w jeden dzień {_na}. Przesuń do końca i zapisz, jak szukasz pomysłów na posiłki.\nKtóry posiłek wybierasz? 👇\n\n{_tag}"
            _tk = f"{_l1}. Który posiłek wybierasz? {_tag}"
        else:
            _ig = f"{_l1}\n\nTyle jem w ciągu dnia {_na} przy 163 cm wzrostu.\n{_q} 👇\n\n{_tag}"
            _tk = f"{_l1}. Tyle jem {_na} przy 163 cm wzrostu. {_q} {_tag}"
        fb = {"ok": True, "tiktok": _tk, "instagram": _ig, "awaryjny": True}
        if kind == "karuzela":
            ctx = (f"KARUZELA na Instagram (osobny post, NIE film): slajd 1 okładka „Co zjadłem w jeden dzień {_na}?”, potem po 1 zdjęciu "
                   "każdego posiłku z kartą kcal i wszystkimi produktami, plansza z makro dnia, na końcu pytanie „Który posiłek wybierasz?”.\n"
                   + ctx + "\nOpis ma zachęcać do przesunięcia do końca i ZAPISANIA posta (pomysły na posiłki), inny niż opis filmu – "
                   "nie pisz „w filmie”/„obejrzyj”. Pole tiktok = krótka wersja do karuzeli zdjęciowej na TikToku.")
    else:
        j = _vjob(_V(), jid)
        if not j:
            return {"ok": False, "error": "nie ma takiego montażu"}
        seria = {"cheat": "Cheat meal – jem dużo jedzenia na redukcji, pokazane w całości, stoper, na koniec makro",
                 "przepis": "Przepis fit krok po kroku z makro"}.get(j.get("kind"), "Daily WNBF vlog – cały dzień na redukcji: posiłki, trening, kardio, kroki, podsumowanie")
        log_txt = j.get("log_full") or "\n".join(j.get("lines") or [])
        ctx = (f"Seria: {seria}. Odcinek #{j.get('ep')}, data {j.get('date')}.\n"
               f"Napisy z filmu (co mówię): {(j.get('napisy') or '')[:3000]}\nLog montażu (liczby z planszy, hook): {log_txt[-1500:]}")
    if not ai_ready():
        return fb or {"ok": False, "error": "AI niedostępne"}
    try:
        what = "karuzeli zdjęć (Instagram + TikTok foto)" if kind == "karuzela" else "krótkiego filmu (TikTok i Instagram Reels)"
        if date.today() >= date(2026, 12, 11):
            ctx += ("\nUWAGA: od 11.12.2026 jestem na MASIE (100 dni na masie, konkurs Zjadai, jem na nadwyżce). Nie pisz, że jestem na redukcji, "
                    "nie używaj #redukcja #dietaredukcyjna #odchudzanie; zamiast nich np. #masa #nadwyzkakaloryczna.")
            ctx = ctx.replace("na redukcji", "na masie")
        res = as_json(claude(f"Napisz opis do publikacji {what} (autor: Bartłomiej – natural bodybuilding, codzienne jedzenie i trening).\n\n{ctx}\n\n{OPIS_RULES}",
                             max_tokens=700, system=__import__("skills").sk("caption", "seo", "slop"))) or {}
    except Exception as e:
        print("mont_opis AI:", str(e)[:200], flush=True)
        return fb or {"ok": False, "error": str(e)[:120]}
    out = {"tiktok": human(str(res.get("tiktok") or "")), "instagram": human(str(res.get("instagram") or "").replace("\\n", "\n")), "at": time.time()}
    if not out["tiktok"]:
        return fb or {"ok": False, "error": "AI nie zwróciło opisu"}
    if date.today() >= date(2026, 12, 11):   # masa: bez hasztagów o redukcji
        for _k in ("tiktok", "instagram"):
            if isinstance(out.get(_k), str):
                out[_k] = _masa_tags(out[_k])
    if _zj:   # hashtag konkursu zawsze, nawet gdy AI go pominie
        for _k in ("tiktok", "instagram"):
            if isinstance(out.get(_k), str):
                out[_k] = _zj_tags(out[_k], ["@zjadai"] + (["@ogsliwa"] if _k == "instagram" else []))   # oznaczenia przed hashtagami
    cache[key] = out
    _wr("mont_opis.json", dict(list(cache.items())[-80:]))
    return {"ok": True, **out}


# ---------- Strażnik przed CapCut: AI sprawdza plan montażu (napisy, cięcia) i zwraca poprawki ----------
# Uczy się na Twoich wcześniejszych poprawkach („✂️ Popraw montaż”) i uwagach strażnika podglądu.
def add_lesson(kind, ep, text):
    text = str(text or "").strip()
    if not text:
        return
    L = _rd("mont_lessons.json", [])
    L.append({"t": time.time(), "kind": kind, "ep": ep, "text": text[:600]})
    _wr("mont_lessons.json", L[-200:])


def _lessons(kind, n=25):
    L = _rd("mont_lessons.json", [])
    if not L:  # pierwsze uruchomienie: zbierz poprawki z dotychczasowych zleceń
        for j in _V().get("jobs", []):
            if j.get("fix"):
                L.append({"t": j.get("at", 0), "kind": j.get("kind") or "vlog", "ep": j.get("ep"), "text": j["fix"]})
        if L:
            _wr("mont_lessons.json", L)
    fam = {"vlog": ("vlog",), "cheat": ("cheat", "vlog"), "jedzenie": ("jedzenie",)}.get(kind, (kind,))
    out = [f"- [{x['kind']} #{x.get('ep')}] {x['text']}" for x in L if x.get("kind") in fam][-n:]
    ch = [c for c in _rd("mont_vlog_checks.json", []) if c.get("warnings")][-8:]
    out += [f"- [strażnik podglądu] {w}" for c in ch for w in (c.get("warnings") or [])[:3]]
    return "\n".join(out[-40:])


GUARD_RULES = """Sprawdzasz PLAN montażu (zanim trafi do CapCuta) filmu po polsku: Daily WNBF vlog / Cheat meal (Bartłomiej, redukcja, siłownia).
Dostajesz listę napisów z czasem (s) na osi filmu, granice ujęć (klipów) i raport tego, co montaż już wyciął.
Szukaj TYLKO realnych błędów:
1. to samo zdanie/fraza powiedziana 2× (dubel, druga próba, „zobaczymy czy… zobaczymy czy”) – wytnij WCZEŚNIEJSZĄ, gorszą wersję,
2. nieudane podejście/zająknięcie/chrząknięcie/„yyy” na początku ujęcia albo w środku zdania,
3. zdanie urwane w połowie (ucięty początek/koniec myśli), które nic nie wnosi – wytnij je,
4. błędy w napisach: przekręcone słowa (słownik kulinarny/siłowy), godziny i liczby słownie zamiast cyfr („siedemnasta” → „17”),
   napis niezgodny z sensem. Napisy mają być SŁOWO W SŁOWO jak mówię, po polsku.
Nie wycinaj zapowiedzi (hook) z początku, nie wycinaj więcej niż ~6 s w jednym miejscu, nie skracaj filmu „dla tempa”.
WAŻNE: napisy oznaczone (hook) to celowa zapowiedź – zdanie SKOPIOWANE z dalszej części filmu. To samo zdanie później w filmie
to oryginał i NIE jest dublem – nigdy go nie wycinaj z powodu powtórzenia zapowiedzi (dubel liczy się tylko poza hookiem).
Jeśli wszystko OK – zwróć pustą listę. Lepiej nic nie zmienić niż zepsuć.
Zwróć TYLKO JSON: {"fixes": [{"type": "cut", "t0": 12.3, "t1": 14.1, "why": "..."}, {"type": "caption", "i": 17, "text": "...", "why": "..."}],
"notes": ["krótka uwaga dla mnie, jeśli coś jest podejrzane, ale nie da się tego poprawić automatycznie"]}
t0/t1 = czasy na osi filmu (granice słów z listy napisów), i = numer napisu z listy."""


@router.post("/api/mont-hook/straznik")
async def hook_straznik(req: Request):
    if not _tok(req):
        return JSONResponse({"error": "token"}, status_code=401)
    b = await req.json()
    from agency import ai_ready_any as ai_ready, claude_first as claude, as_json, SMART
    if not ai_ready():
        return {"ok": False, "error": "AI niedostępne"}
    kind = str(b.get("kind") or "vlog")
    caps = b.get("captions") or []
    segs = b.get("segs") or []
    capt = "\n".join(f"{c.get('i')}. [{float(c.get('start', 0)):.2f}–{float(c.get('end', 0)):.2f}]{' (hook)' if c.get('hook') else ''} {c.get('text', '')}" for c in caps[:600])
    segt = "\n".join(f"- {s.get('clip')} {float(s.get('start', 0)):.2f}–{float(s.get('start', 0)) + float(s.get('dur', 0)):.2f}{' hook' if s.get('hook') else ''}"
                     f"{' x' + str(s.get('speed')) if s.get('speed') not in (None, 1, 1.0) else ''}" for s in segs[:300])
    lessons = _lessons(kind)
    prompt = (f"{GUARD_RULES}\n\nODCINEK: {kind} #{b.get('ep')} z {b.get('date')}\n\n"
              f"MOJE WCZEŚNIEJSZE POPRAWKI DO INNYCH ODCINKÓW (ucz się z nich RODZAJÓW błędów; ich treść dotyczy innych dni – nie wymagaj, żeby ten odcinek mówił o tym samym):\n{lessons or 'brak'}\n\n"
              f"UJĘCIA:\n{segt}\n\nNAPISY:\n{capt}\n\nJUŻ WYCIĘTE PRZEZ MONTAŻ:\n{str(b.get('cut') or '')[:2500]}")
    try:
        res = as_json(claude(prompt, SMART, 2500)) or {}
    except Exception as e:
        return {"ok": False, "error": str(e)[:150]}
    fixes = [f for f in (res.get("fixes") or []) if isinstance(f, dict) and f.get("type") in ("cut", "caption")][:25]
    notes = [str(n)[:200] for n in (res.get("notes") or [])][:6]
    G = _rd("mont_guard.json", [])
    G.append({"t": time.time(), "kind": kind, "ep": b.get("ep"), "fixes": fixes, "notes": notes})
    _wr("mont_guard.json", G[-40:])
    return {"ok": True, "fixes": fixes, "notes": notes}



# ---------- komentarze widzów (styl cheat meala „Zamówienie od widza”) ----------
_kom_cache = {"t": 0, "items": []}


@router.get("/api/komentarze")
def komentarze(force: int = 0):
    """Ostatnie komentarze pod filmami z kont prywatnych (Instagram + YouTube), najnowsze pierwsze."""
    if not force and time.time() - _kom_cache["t"] < 600:
        return {"items": _kom_cache["items"]}
    import httpx
    from social import _accounts, _ig_token, _google_access
    out, errs = [], []
    C = _rd("cache.json", {}).get("accounts", {})
    for k, a in _accounts().items():
        if a.get("group") != "prywatne":
            continue
        posts = (C.get(k) or {}).get("posts") or []
        try:
            if a.get("platform") == "instagram":
                tok = _ig_token(k, a)
                for p in posts[:12]:
                    if not p.get("comments"):
                        continue
                    r = httpx.get(f"https://graph.instagram.com/{p['id']}/comments", params={"fields": "id,text,username,timestamp,like_count", "limit": 50, "access_token": tok}, timeout=20).json()
                    for c in r.get("data") or []:
                        out.append({"platform": "instagram", "user": c.get("username") or "widz", "text": c.get("text") or "", "t": c.get("timestamp") or "",
                                    "likes": c.get("like_count") or 0, "post": p.get("title") or "", "url": p.get("url") or ""})
            elif a.get("platform") == "youtube":
                h = {"Authorization": f"Bearer {_google_access(a)}"}
                r = httpx.get("https://www.googleapis.com/youtube/v3/commentThreads", params={"part": "snippet", "allThreadsRelatedToChannelId": a.get("channel_id"), "maxResults": 50, "order": "time"}, headers=h, timeout=20).json()
                for it in r.get("items") or []:
                    sn = ((it.get("snippet") or {}).get("topLevelComment") or {}).get("snippet") or {}
                    out.append({"platform": "youtube", "user": (sn.get("authorDisplayName") or "widz").lstrip("@"), "text": sn.get("textOriginal") or "", "t": sn.get("publishedAt") or "",
                                "likes": sn.get("likeCount") or 0, "post": "", "url": f"https://youtu.be/{sn.get('videoId', '')}"})
        except Exception as e:
            errs.append(f"{a.get('platform')}: {str(e)[:80]}")
    me = {(a.get("name") or "").lstrip("@").lower() for a in _accounts().values()}
    out = [c for c in out if c["text"].strip() and c["user"].lower() not in me]
    out.sort(key=lambda c: c["t"], reverse=True)
    _kom_cache.update(t=time.time(), items=out[:150])
    return {"items": out[:150], "errors": errs}


# ---------------------------------------------------------------- klucz Google Vertex (Veo) – wgrywany z przeglądarki
VERTEX_JSON = Path("/root/social/vertex.json")


@router.get("/vertex")
def vertex_strona():
    from fastapi.responses import HTMLResponse
    return HTMLResponse("""<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
<title>Klucz Veo</title><body style="font:16px system-ui;max-width:520px;margin:40px auto;padding:0 16px;background:#111;color:#eee">
<h2>Klucz Google Vertex (Veo)</h2><p id=st>Sprawdzam…</p>
<p>Wybierz plik JSON pobrany z Google Cloud (Konta usługi → Klucze):</p>
<input type=file id=f accept=".json,application/json"><p id=w></p>
<script>
async function st(){const r=await fetch('/api/vertex-klucz');const d=await r.json();
 document.getElementById('st').textContent=r.ok?(d.jest?('✅ Klucz jest wgrany (projekt: '+d.projekt+')'):'❌ Brak klucza'):'Zaloguj się najpierw w centrum.'}
document.getElementById('f').onchange=async e=>{const t=await e.target.files[0].text();
 const r=await fetch('/api/vertex-klucz',{method:'POST',headers:{'Content-Type':'application/json'},body:t});
 const d=await r.json();document.getElementById('w').textContent=d.ok?'Zapisano ✅':('Błąd: '+(d.error||r.status));st()}
st()
</script>""")


@router.get("/api/vertex-klucz")
def vertex_stan():
    try:
        d = json.loads(VERTEX_JSON.read_text())
        return {"jest": True, "projekt": d.get("project_id")}
    except Exception:
        return {"jest": False}


@router.post("/api/vertex-klucz")
async def vertex_zapisz(req: Request):
    try:
        d = await req.json()
    except Exception:
        return JSONResponse({"error": "to nie jest plik JSON"}, status_code=400)
    if d.get("type") != "service_account" or not d.get("private_key") or not d.get("project_id"):
        return JSONResponse({"error": "to nie jest klucz konta usługi Google (brak type=service_account)"}, status_code=400)
    VERTEX_JSON.parent.mkdir(parents=True, exist_ok=True)
    VERTEX_JSON.write_text(json.dumps(d))
    os.chmod(VERTEX_JSON, 0o600)
    return {"ok": True, "projekt": d["project_id"]}


# ---------------------------------------------------------------- Veo (Google Vertex AI) – test scen
_vx_tok = {"t": 0, "v": None}


def _vertex_token():
    """Token OAuth z klucza konta usługi (JWT podpisany RS256, bez google-auth)."""
    import base64 as b64
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding
    if _vx_tok["v"] and time.time() < _vx_tok["t"] - 120:
        return _vx_tok["v"]
    k = json.loads(VERTEX_JSON.read_text())
    e = lambda x: b64.urlsafe_b64encode(x).rstrip(b"=")
    now = int(time.time())
    h = e(json.dumps({"alg": "RS256", "typ": "JWT"}).encode())
    c = e(json.dumps({"iss": k["client_email"], "scope": "https://www.googleapis.com/auth/cloud-platform",
                      "aud": "https://oauth2.googleapis.com/token", "iat": now, "exp": now + 3600}).encode())
    key = serialization.load_pem_private_key(k["private_key"].encode(), password=None)
    sig = e(key.sign(h + b"." + c, padding.PKCS1v15(), hashes.SHA256()))
    r = httpx.post("https://oauth2.googleapis.com/token", timeout=30, data={
        "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": (h + b"." + c + b"." + sig).decode()})
    r.raise_for_status()
    _vx_tok.update(v=r.json()["access_token"], t=now + 3600)
    return _vx_tok["v"]


def _vx_url(model, akcja):
    p = json.loads(VERTEX_JSON.read_text())["project_id"]
    return (f"https://us-central1-aiplatform.googleapis.com/v1/projects/{p}/locations/us-central1/"
            f"publishers/google/models/{model}:{akcja}")


@router.post("/api/mont-hook/veo")
async def hook_veo(req: Request):
    """Mac: obraz (base64 jpg) + opis → zadanie Veo; zwraca nazwę operacji."""
    if not _tok(req):
        return JSONResponse({"error": "token"}, status_code=401)
    b = await req.json()
    model = b.get("model") or "veo-3.1-lite-generate-001"
    inst = {"prompt": b["opis"]}
    if b.get("obraz"):
        inst["image"] = {"bytesBase64Encoded": b["obraz"], "mimeType": "image/jpeg"}
    par = {"aspectRatio": b.get("format", "16:9"), "durationSeconds": int(b.get("dl", 8)), "sampleCount": 1,
           "generateAudio": bool(b.get("dzwiek", True)), "resolution": b.get("rozdz", "720p")}
    try:
        import asyncio
        r = await asyncio.to_thread(lambda: httpx.post(_vx_url(model, "predictLongRunning"), timeout=60,
                                    headers={"Authorization": "Bearer " + _vertex_token()},
                                    json={"instances": [inst], "parameters": par}))
        d = r.json()
        if r.status_code >= 400:
            return {"error": (d.get("error") or {}).get("message", str(d))[:400]}
        return {"op": d.get("name"), "model": model}
    except Exception as e:
        return {"error": f"{type(e).__name__}: {str(e)[:300]}"}


@router.post("/api/mont-hook/veo-stan")
async def hook_veo_stan(req: Request):
    """Mac: {op, model} → status; gdy gotowe, zwraca mp4 jako base64."""
    if not _tok(req):
        return JSONResponse({"error": "token"}, status_code=401)
    b = await req.json()
    try:
        import asyncio
        r = await asyncio.to_thread(lambda: httpx.post(_vx_url(b["model"], "fetchPredictOperation"), timeout=120,
                                    headers={"Authorization": "Bearer " + _vertex_token()}, json={"operationName": b["op"]}))
        d = r.json()
        if r.status_code >= 400 or d.get("error"):
            return {"error": str((d.get("error") or {}).get("message", d))[:400]}
        if not d.get("done"):
            return {"done": False}
        res = d.get("response") or {}
        v = (res.get("videos") or [{}])[0]
        if not v.get("bytesBase64Encoded"):
            return {"done": True, "error": "brak wideo: " + json.dumps(res)[:300]}
        return {"done": True, "mp4": v["bytesBase64Encoded"]}
    except Exception as e:
        return {"error": f"{type(e).__name__}: {str(e)[:300]}"}


# ---------------------------------------------------------------- generator hooków do wyzwań jedzeniowych
@router.post("/api/mont/hooki")
async def mont_hooki(req: Request):
    b = await req.json()
    co, extra = str(b.get("co", ""))[:300], str(b.get("extra", ""))[:300]
    if not co.strip():
        return JSONResponse({"error": "napisz, co jesz"}, status_code=400)
    from agency import claude_first as claude, as_json, SMART
    from skills import sk
    p = f"""Wymyśl hooki (pierwsze zdanie wypowiedziane do kamery w pierwszych 2 s) do mojego krótkiego filmu z wyzwania jedzeniowego na TikTok/IG/Shorts.
Wyzwanie: {co}
Komentarz widza, na który odpowiadam filmem (TikTok „odpowiedz na komentarz” – komentarz widać na ekranie): {extra or "brak – wtedy zwykły hook"}
Jeśli jest komentarz: wstęp ma być REAKCJĄ na ten komentarz, krótką scenką z puentą, która jednocześnie robi hook.
Wzór, który u mnie zadziałał (wyzwanie z twarogiem): „Miałem ochotę na sernik, ale jestem na redukcji… więc zjem 6 kostek twarogu. Za to poświęcenie zostaw follow.”
Czyli: zwykła zachcianka → żart z redukcji → absurdalna ilość z wyzwania → krótkie wezwanie. Daj warianty w tym duchu, ale nie kopiuj go słowo w słowo.
O mnie: Bartek, 163 cm wzrostu, niski, łysy, normalnie jestem na redukcji i codziennie pokazuję, ile jem; wyzwania dostaję od widzów w komentarzach.
Mój styl: luźny, z dystansem do siebie, lekko zaczepny, bez cringe. Wyróżnik: niski typ vs ogromna ilość jedzenia.
Zasady: po polsku, mówione naturalnie (max 12 słów), konkret i liczby zamiast przymiotników, bez „STOP”, bez fałszywej pilności,
bez wymyślonych faktów (nie podawaj kalorii, jeśli nie jesteś pewien), hook musi być spłacony przez film. 8 hooków w RÓŻNYCH strukturach
(liczba/wynik, kontrast, historia od środka, pytanie do widza, błąd/mit, wezwanie do komentarza, porównanie z wzrostem, zakład).
Do każdego tekst na ekran (max 6 słów). Wybierz najlepszy i 2 kolejne.
Zwróć TYLKO JSON: {{"hooki":[{{"mowa":"...","ekran":"...","typ":"nazwa struktury"}}],"top":[nr1,nr2,nr3],"dlaczego":"1-2 zdania czemu nr1 wygrywa"}}"""
    import asyncio
    try:
        r = as_json(await asyncio.to_thread(lambda: claude(p, SMART, 2500, system=sk("hook", "reel"))))
    except Exception as e:
        return {"error": str(e)[:200]}
    if not isinstance(r, dict) or not r.get("hooki"):
        return {"error": "AI nie zwróciło hooków – spróbuj jeszcze raz"}
    return r


@router.post("/api/mont-hook/tts")
async def hook_tts(req: Request):
    """Lektor do filmów faceless: tekst -> mp3. Najpierw Google TTS (kredyty Cloud), potem OpenAI."""
    import base64 as b64
    from fastapi.responses import Response
    if not _tok(req):
        return JSONResponse({"error": "token"}, status_code=403)
    b = await req.json()
    text = (b.get("text") or "")[:1500]
    if not text:
        return JSONResponse({"error": "brak tekstu"}, status_code=400)
    bledy = []
    if VERTEX_JSON.exists() and b.get("engine") != "openai":
        try:
            p = json.loads(VERTEX_JSON.read_text())["project_id"]
            g = str(b.get("gvoice") or "pl-PL-Chirp3-HD-Charon")[:60]
            async with httpx.AsyncClient(timeout=120) as c:
                r = await c.post("https://texttospeech.googleapis.com/v1/text:synthesize",
                                 headers={"Authorization": "Bearer " + _vertex_token(), "x-goog-user-project": p},
                                 json={"input": {"text": text}, "voice": {"languageCode": g[:5], "name": g},
                                       "audioConfig": {"audioEncoding": "MP3", "speakingRate": float(b.get("tempo") or 1.08)}})
            if r.status_code < 300:
                return Response(b64.b64decode(r.json()["audioContent"]), media_type="audio/mpeg")
            bledy.append("google: " + r.text[:300])
        except Exception as e:
            bledy.append("google: " + str(e)[:200])
    k = os.environ.get("OPENAI_API_KEY", "")
    if k:
        voice = b.get("voice") if b.get("voice") in {"onyx", "nova", "echo", "alloy", "shimmer", "fable", "ash", "coral", "sage"} else "onyx"
        body = {"model": "gpt-4o-mini-tts", "voice": voice, "input": text, "response_format": "mp3"}
        if b.get("instructions"):
            body["instructions"] = str(b["instructions"])[:400]
        async with httpx.AsyncClient(timeout=120) as c:
            r = await c.post("https://api.openai.com/v1/audio/speech", headers={"Authorization": "Bearer " + k}, json=body)
        if r.status_code < 300:
            return Response(r.content, media_type="audio/mpeg")
        bledy.append("openai: " + r.text[:200])
    return JSONResponse({"error": " | ".join(bledy) or "brak silnika"}, status_code=502)
