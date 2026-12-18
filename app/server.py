"""Dziennik treningowy – prywatny serwer (FastAPI + SQLite).

Baza dokumentów w stylu kolekcja/dokument, logowanie hasłem, pośrednik do API Claude
(odczyt etykiet i zrzutów), import kroków i cardio z Garmina.
"""
import asyncio, sys, base64, hashlib, hmac, io, json, os, re, secrets, shutil, sqlite3, subprocess, threading, time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
from fastapi import FastAPI, Request, Response, UploadFile, Form, File, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

HERE = Path(__file__).resolve().parent
ROOT = Path(os.environ.get("DZ_HOME", "/root/dziennik"))


def load_env(p):
    if p.exists():
        for line in p.read_text().splitlines():
            if "=" in line and not line.strip().startswith("#"):
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())


load_env(ROOT / ".env")
API_KEY = os.environ.get("ANTHROPIC_API_KEY", "")
PASS = os.environ.get("DZ_PASS", "")  # scrypt$salt$hash
FOOD_DIR = Path(os.environ.get("FOOD_DATA", str(ROOT / "data")))
STEPS_FILE = Path(os.environ.get("GARMIN_STEPS", "/root/garmin-sync/repo/steps.json"))
GARMIN_SERVICE = os.environ.get("GARMIN_SERVICE", "garmin-steps.service")
AI_DAILY = int(os.environ.get("AI_DAILY_LIMIT", "150"))
MODELS = {"default": os.environ.get("MODEL_DEFAULT", "claude-sonnet-5"),
          "quick": os.environ.get("MODEL_QUICK", "claude-haiku-4-5-20251001")}
TZ = ZoneInfo("Europe/Warsaw")
DB_PATH = ROOT / "dziennik.db"
PATH_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}/[A-Za-z0-9_.:-]{1,120}$")

# ---------- baza ----------
_lock = threading.Lock()
_con = sqlite3.connect(DB_PATH, check_same_thread=False, isolation_level=None)
_con.execute("PRAGMA journal_mode=WAL")
_con.execute("CREATE TABLE IF NOT EXISTS docs(path TEXT PRIMARY KEY, coll TEXT, data TEXT, ts REAL)")
_con.execute("CREATE INDEX IF NOT EXISTS docs_ts ON docs(ts)")
_con.execute("CREATE TABLE IF NOT EXISTS sessions(token TEXT PRIMARY KEY, created REAL, agent TEXT)")
_con.execute("CREATE TABLE IF NOT EXISTS ai_usage(day TEXT PRIMARY KEY, n INTEGER, tin INTEGER, tout INTEGER)")
if "cost" not in [r[1] for r in _con.execute("PRAGMA table_info(ai_usage)").fetchall()]:
    _con.execute("ALTER TABLE ai_usage ADD COLUMN cost REAL DEFAULT 0")
PRICES = {"claude-sonnet-5": (2.0, 10.0), "claude-haiku-4-5-20251001": (1.0, 5.0), "claude-opus-5-5": (4.0, 20.0)}  # $ za 1 mln tokenów (wejście, wyjście)
_last_ts = 0.0


def _now_ts():
    global _last_ts
    t = max(time.time(), _last_ts + 0.000001)
    _last_ts = t
    return t


def put_doc(path, data):
    with _lock:
        _con.execute("INSERT INTO docs(path,coll,data,ts) VALUES(?,?,?,?) ON CONFLICT(path) DO UPDATE SET data=excluded.data, ts=excluded.ts",
                     (path, path.split("/")[0], None if data is None else json.dumps(data, ensure_ascii=False), _now_ts()))


def get_doc(path):
    r = _con.execute("SELECT data FROM docs WHERE path=?", (path,)).fetchone()
    return json.loads(r[0]) if r and r[0] is not None else None


# ---------- logowanie ----------
def check_pass(pw):
    try:
        _, salt, h = PASS.split("$")
        got = hashlib.scrypt(pw.encode(), salt=bytes.fromhex(salt), n=2 ** 14, r=8, p=1).hex()
        return hmac.compare_digest(got, h)
    except Exception:
        return False


def authed(req: Request):
    tok = req.cookies.get("dz")
    if not tok:
        return False
    return _con.execute("SELECT 1 FROM sessions WHERE token=?", (tok,)).fetchone() is not None


_fails = {}

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)


@app.middleware("http")
async def guard(req: Request, call_next):
    p = req.url.path
    if p.startswith("/api/") and p not in ("/api/login", "/api/me", "/api/hook/weight", "/api/hook/vlog", "/api/hook/backup", "/api/hook/redakcja", "/api/hook/montaz_log", "/api/hook/asr", "/api/hook/slownik", "/api/hook/fitatu") and not authed(req):
        return JSONResponse({"error": "auth"}, status_code=401)
    resp = await call_next(req)
    if p in ("/", "/index.html", "/shim.js", "/sw.js"):
        resp.headers["Cache-Control"] = "no-cache"
    return resp


@app.get("/api/me")
def me(req: Request):
    return {"ok": authed(req)} if authed(req) else JSONResponse({"ok": False}, status_code=401)


@app.post("/api/login")
async def login(req: Request):
    ip = req.headers.get("x-forwarded-for", req.client.host if req.client else "?").split(",")[0]
    f = _fails.get(ip, [0, 0])
    if f[0] >= 5 and time.time() - f[1] < 600:
        return JSONResponse({"error": "Za dużo prób. Spróbuj za 10 minut."}, status_code=429)
    body = await req.json()
    if not PASS or not check_pass(str(body.get("password", ""))):
        _fails[ip] = [f[0] + 1, time.time()]
        await asyncio.sleep(1)
        return JSONResponse({"error": "Złe hasło."}, status_code=401)
    _fails.pop(ip, None)
    tok = secrets.token_urlsafe(32)
    _con.execute("INSERT INTO sessions VALUES(?,?,?)", (tok, time.time(), req.headers.get("user-agent", "")[:200]))
    r = JSONResponse({"ok": True})
    r.set_cookie("dz", tok, max_age=400 * 86400, httponly=True, secure=True, samesite="lax")
    return r


@app.post("/api/logout")
def logout(req: Request):
    _con.execute("DELETE FROM sessions WHERE token=?", (req.cookies.get("dz", ""),))
    r = JSONResponse({"ok": True})
    r.delete_cookie("dz")
    return r


# ---------- dokumenty ----------
@app.get("/api/sync")
def sync(since: float = 0):
    rows = _con.execute("SELECT path,data,ts FROM docs WHERE ts>? ORDER BY ts", (since,)).fetchall()
    now = rows[-1][2] if rows else since
    if since == 0:
        rows = [r for r in rows if r[1] is not None]
    return {"now": now, "docs": [{"path": p, "data": (json.loads(d) if d is not None else None)} for p, d, _ in rows]}


@app.put("/api/doc/{path:path}")
async def set_doc(path: str, req: Request):
    if not PATH_RE.match(path):
        raise HTTPException(400, "bad path")
    raw = await req.body()
    if len(raw) > 3_000_000:
        raise HTTPException(413, "too big")
    put_doc(path, json.loads(raw))
    return Response(status_code=204)


@app.delete("/api/doc/{path:path}")
def del_doc(path: str):
    if not PATH_RE.match(path):
        raise HTTPException(400, "bad path")
    put_doc(path, None)
    return Response(status_code=204)


@app.get("/api/export")
def export():
    rows = _con.execute("SELECT path,data FROM docs WHERE data IS NOT NULL").fetchall()
    return {p: json.loads(d) for p, d in rows}


# ---------- AI (Claude) ----------
try:                                   # zdjęcia HEIC z iPhone'a
    from pillow_heif import register_heif_opener
    register_heif_opener()
except Exception:
    pass


def _shrink(data: bytes, mt: str):
    if len(data) < 3_500_000 and mt in ("image/jpeg", "image/png", "image/webp", "image/gif"):
        try:
            from PIL import Image
            im = Image.open(io.BytesIO(data))
            if max(im.size) <= 1600:
                return data, mt
        except Exception:
            return data, mt
    try:
        from PIL import Image
        im = Image.open(io.BytesIO(data)).convert("RGB")
        im.thumbnail((1600, 1600))
        out = io.BytesIO()
        im.save(out, "JPEG", quality=85)
        return out.getvalue(), "image/jpeg"
    except Exception:
        return data, mt


def _json_from(text):
    t = text.strip()
    m = re.search(r"```(?:json)?\s*(.*?)```", t, re.S)
    if m:
        t = m.group(1).strip()
    for opener, closer in (("{", "}"), ("[", "]")):
        i, j = t.find(opener), t.rfind(closer)
        if i != -1 and j > i:
            try:
                return json.loads(t[i:j + 1])
            except Exception:
                pass
    return json.loads(t)


def _openai_key():
    k = os.environ.get("OPENAI_API_KEY", "")
    if not k:
        try:                       # ten sam klucz co Agencja w centrum (jeśli jest)
            for line in Path("/root/social/.env").read_text().splitlines():
                if line.startswith("OPENAI_API_KEY="):
                    k = line.split("=", 1)[1].strip().strip('"')
        except Exception:
            pass
    return k


async def _ai_fallback(content, system):
    """Ta sama prośba (tekst + zdjęcia) przez Groq (Llama 4 – widzi zdjęcia), a gdy się nie uda – OpenAI."""
    parts = []
    for x in content:
        if x["type"] == "text":
            parts.append({"type": "text", "text": x["text"]})
        else:
            parts.append({"type": "image_url", "image_url": {"url": f"data:{x['source']['media_type']};base64,{x['source']['data']}"}})
    msgs = [{"role": "system", "content": system}, {"role": "user", "content": parts}]
    tries = []
    gk = _mz_env().get("GROQ_API_KEY")
    if gk:
        for m in ("meta-llama/llama-4-maverick-17b-128e-instruct", "meta-llama/llama-4-scout-17b-16e-instruct"):
            tries.append(("https://api.groq.com/openai/v1/chat/completions", gk, m))
    ok = _openai_key()
    if ok:
        tries.append(("https://api.openai.com/v1/chat/completions", ok, "gpt-4.1-mini"))
    err = "brak zapasowego klucza AI (Groq/OpenAI)" if not tries else ""
    for url, key, m in tries:
        try:
            async with httpx.AsyncClient(timeout=120, trust_env=False) as c:
                g = await c.post(url, json={"model": m, "temperature": 0.2, "max_completion_tokens": 4000,
                                            "response_format": {"type": "json_object"}, "messages": msgs},
                                 headers={"Authorization": f"Bearer {key}"})
            if g.status_code == 200:
                return {"json": _json_from(g.json()["choices"][0]["message"]["content"] or ""), "via": m}, ""
            err = f"{m} {g.status_code}: {g.text[:150]}"
        except Exception as e:
            err = f"{m} {e.__class__.__name__}: {e}"
    return None, err


@app.post("/api/ai")
async def ai(prompt: str = Form(...), tier: str = Form("default"), files: list[UploadFile] = File(default=[])):
    day = datetime.now(TZ).strftime("%Y-%m-%d")
    row = _con.execute("SELECT n FROM ai_usage WHERE day=?", (day,)).fetchone()
    if row and row[0] >= AI_DAILY:
        return JSONResponse({"error": "Dzienny limit zapytań do AI wyczerpany.", "code": "rate_limited"}, status_code=429)
    content = []
    for f in files[:5]:
        data, mt = _shrink(await f.read(), f.content_type or "image/jpeg")
        content.append({"type": "image", "source": {"type": "base64", "media_type": mt, "data": base64.b64encode(data).decode()}})
    content.append({"type": "text", "text": prompt[:20000]})
    body = {"model": MODELS.get(tier, MODELS["default"]), "max_tokens": 4000,
            "system": "Odpowiadasz wyłącznie poprawnym JSON, bez żadnego tekstu przed ani po.",
            "messages": [{"role": "user", "content": content}]}
    r = None
    if API_KEY:
        try:
            async with httpx.AsyncClient(timeout=120, trust_env=False) as c:
                r = await c.post("https://api.anthropic.com/v1/messages", json=body,
                                 headers={"x-api-key": API_KEY.strip(), "anthropic-version": "2023-06-01"})
        except Exception:
            r = None
    if r is None or r.status_code != 200:
        # zapas (np. brak środków na koncie Anthropic): Groq z obsługą zdjęć, potem OpenAI
        alt, err = await _ai_fallback(content, body["system"])
        if alt is not None:
            _con.execute("INSERT INTO ai_usage(day,n,tin,tout,cost) VALUES(?,?,?,?,?) ON CONFLICT(day) DO UPDATE SET n=n+1",
                         (day, 1, 0, 0, 0))
            return alt
        code = "rate_limited" if r is not None and r.status_code == 429 else "ai_error"
        return JSONResponse({"error": ((r.text[:200] + " | ") if r is not None else "") + err[:200], "code": code},
                            status_code=502 if code == "ai_error" else 429)
    res = r.json()
    u = res.get("usage", {})
    pi, po = PRICES.get(body["model"], (2.0, 10.0))
    cost = (u.get("input_tokens", 0) * pi + u.get("output_tokens", 0) * po) / 1e6
    _con.execute("INSERT INTO ai_usage(day,n,tin,tout,cost) VALUES(?,?,?,?,?) ON CONFLICT(day) DO UPDATE SET n=n+1, tin=tin+excluded.tin, tout=tout+excluded.tout, cost=cost+excluded.cost",
                 (day, 1, u.get("input_tokens", 0), u.get("output_tokens", 0), cost))
    text = "".join(b.get("text", "") for b in res.get("content", []) if b.get("type") == "text")
    try:
        return {"json": _json_from(text)}
    except Exception:
        return JSONResponse({"error": "Nie udało się odczytać odpowiedzi.", "code": "ai_error", "raw": text[:500]}, status_code=502)


@app.get("/api/ai/usage")
def ai_usage():
    rows = _con.execute("SELECT day,n,tin,tout,cost FROM ai_usage ORDER BY day DESC LIMIT 400").fetchall()
    month = datetime.now(TZ).strftime("%Y-%m")
    today = datetime.now(TZ).strftime("%Y-%m-%d")
    m = [r for r in rows if r[0].startswith(month)]
    t = next((r for r in rows if r[0] == today), None)
    return {"limit": AI_DAILY, "today": {"n": t[1] if t else 0, "cost": round(t[4] or 0, 4) if t else 0},
            "month": {"n": sum(r[1] for r in m), "cost": round(sum(r[4] or 0 for r in m), 4)},
            "total": {"n": sum(r[1] for r in rows), "cost": round(sum(r[4] or 0 for r in rows), 4)},
            "days": [{"day": d, "n": n, "cost": round(c or 0, 4)} for d, n, i, o, c in rows[:31]]}


# ---------- Garmin ----------
def garmin_import():
    """Kroki i cardio ze steps.json → activity/<data> (dziś i 2 poprzednie dni)."""
    try:
        s = json.loads(STEPS_FILE.read_text())
    except Exception as e:
        return f"Nie mogę odczytać pliku z Garmina ({e.__class__.__name__})."
    today = datetime.now(TZ).date()
    changed = []
    for k in range(3):
        d = (today - timedelta(days=k)).isoformat()
        cur = get_doc("activity/" + d)
        steps = s.get("days", {}).get(d)
        gc = [{"type": c.get("type"), "min": c.get("min"), "src": "garmin", "gid": c.get("id")} for c in s.get("cardio", {}).get(d, [])]
        if cur is None:
            if steps is None and not gc:
                continue
            new = {"steps": steps, "bw": None, "cardio": gc}
        else:
            new = dict(cur)
            if steps is not None:
                new["steps"] = steps
            new["cardio"] = [c for c in (cur.get("cardio") or []) if c.get("src") != "garmin"] + gc
        if new != cur:
            put_doc("activity/" + d, new)
            changed.append(d)
    return ("Zapisano: " + ", ".join(changed) + ".") if changed else "Bez zmian – dane z Garmina były już wpisane."


_gr_lock = threading.Lock()


def garmin_refresh_job():
    if not _gr_lock.acquire(blocking=False):
        return
    try:
        put_doc("settings/garminlog", {"at": datetime.now(TZ).isoformat(timespec="seconds"), "step": "start"})
        err = ""
        try:
            subprocess.run(["systemctl", "start", GARMIN_SERVICE], timeout=240, check=True, capture_output=True)
        except Exception as e:
            err = f"Pobieranie z Garmina nie powiodło się ({e.__class__.__name__}). "
        res = garmin_import()
        put_doc("settings/garminlog", {"at": datetime.now(TZ).isoformat(timespec="seconds"), "step": "koniec", "result": err + res})
    finally:
        _gr_lock.release()
    sleep_sync(force_today=True)


# ---------- sen z Garmina ----------
_sl_lock = threading.Lock()


def sleep_sync(force_today=False, back=3):
    """Pobiera sen z ostatnich dni (brakujące) – dane zostają na serwerze."""
    if not _sl_lock.acquire(blocking=False):
        return
    try:
        import garmin_sleep
        today = datetime.now(TZ).date()
        if not kv_get("sleep_backfill"):
            back = 30
        n = 0
        for i in range(back):
            d = (today - timedelta(days=i)).isoformat()
            if get_doc("sleep/" + d) and not (force_today and i == 0):
                continue
            s = garmin_sleep.sleep_for(d)
            if s:
                put_doc("sleep/" + d, {**s, "at": datetime.now(TZ).isoformat(timespec="seconds")})
                n += 1
        kv_set("sleep_backfill", "1")
        kv_set("sleep_status", json.dumps({"at": datetime.now(TZ).isoformat(timespec="seconds"), "ok": True, "n": n}))
    except Exception as e:
        kv_set("sleep_status", json.dumps({"at": datetime.now(TZ).isoformat(timespec="seconds"), "ok": False,
                                           "err": e.__class__.__name__ + (": " + str(e)[:120] if "logowania" in str(e) or "garminconnect" in str(e) else "")}))
        print("sleep sync error", e.__class__.__name__, flush=True)
    finally:
        _sl_lock.release()


@app.get("/api/sleep/status")
def sleep_status():
    v = kv_get("sleep_status")
    return json.loads(v) if v else {}


@app.post("/api/sleep/refresh")
def sleep_refresh():
    threading.Thread(target=sleep_sync, kwargs={"force_today": True}, daemon=True).start()
    return {"ok": True}


@app.post("/api/garmin/refresh")
def garmin_refresh():
    threading.Thread(target=garmin_refresh_job, daemon=True).start()
    return {"ok": True}


def watcher():
    """Po każdej automatycznej synchronizacji (timer Garmina) wczytuje nowe dane."""
    last = 0
    while True:
        try:
            m = STEPS_FILE.stat().st_mtime
            if m != last:
                if last and not _gr_lock.locked():
                    res = garmin_import()
                    put_doc("settings/garminlog", {"at": datetime.now(TZ).isoformat(timespec="seconds"), "step": "koniec", "result": res})
                last = m
        except Exception:
            pass
        time.sleep(60)


threading.Thread(target=watcher, daemon=True).start()

# ---------- waga z Apple Health (skrót iPhone) ----------
def vlog_key():
    """Osobny klucz do montażu na Macu (vlog, kopia, redakcja, rozpoznawanie mowy, log) – zmiana linku
    do wagi go nie rusza. Na start taki sam jak dotychczasowy, żeby zapisany na Macu link dalej działał."""
    k = kv_get("vlog_key")
    if not k:
        k = hook_key()
        kv_set("vlog_key", k)
    return k


def hook_key():
    k = kv_get("hook_key")
    if not k:
        k = secrets.token_urlsafe(18)
        kv_set("hook_key", k)
    return k


def key_ok(key: str) -> bool:
    """Link do wagi i link do montażu są wymienne – działa każdy z nich, więc wklejenie
    „nie tego” linku (w skrócie w telefonie albo na Macu) niczego nie psuje."""
    key = str(key or "")
    return bool(key) and (hmac.compare_digest(key, hook_key()) or hmac.compare_digest(key, vlog_key()))


@app.get("/api/hook/info")
def hook_info():
    last = kv_get("hook_last")
    return {"url": f"https://{DOMAIN}/api/hook/weight?key={hook_key()}", "vlog": f"https://{DOMAIN}/api/hook/vlog?key={vlog_key()}",
            "last": json.loads(last) if last else None}


@app.post("/api/hook/redakcja")
async def hook_redakcja(req: Request, key: str = ""):
    """Redakcja transkrypcji vloga dla montażu na Macu (cięcie pomyłek, poprawa napisów) – ten sam klucz co link do montażu."""
    if not key_ok(key):
        raise HTTPException(403, "bad key")
    if not API_KEY:
        return JSONResponse({"error": "Brak klucza API na serwerze."}, status_code=503)
    b = await req.json()
    prompt = str(b.get("prompt", ""))[:80000]
    day = datetime.now(TZ).strftime("%Y-%m-%d")
    body = {"model": MODELS["default"], "max_tokens": 20000,
            "system": "Odpowiadasz wyłącznie poprawnym JSON, bez żadnego tekstu przed ani po.",
            "messages": [{"role": "user", "content": prompt}]}
    r, err = None, ""
    for _ in range(3):      # długi dzień = długa odpowiedź; 300 s potrafiło nie wystarczyć → zapasowy model psuł cięcia
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(600, connect=30), trust_env=False, http2=False) as c:
                r = await c.post(os.environ.get("ANTHROPIC_URL", "https://api.anthropic.com/v1/messages"),
                                 content=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                                 headers={"x-api-key": API_KEY.strip(), "anthropic-version": "2023-06-01",
                                          "content-type": "application/json"})
        except Exception as e:
            r = None; err = f"{e.__class__.__name__}: {e}"
            continue
        if r.status_code not in (429, 500, 529):
            break
        await asyncio.sleep(5)
    if r is None or r.status_code != 200:
        print("redakcja: Claude nie odpowiedział –", (f"{r.status_code}: {r.text[:300]}" if r is not None else err[:300]), flush=True)
        # zapas: Groq (ten sam klucz co do transkrypcji w montażu daily)
        gk = _mz_env().get("GROQ_API_KEY")
        if gk:
            for gm in [m for m in (os.environ.get("GROQ_LLM"), "moonshotai/kimi-k2-instruct-0905", "openai/gpt-oss-120b") if m]:
              try:
                async with httpx.AsyncClient(timeout=300, trust_env=False) as c:
                    g = await c.post("https://api.groq.com/openai/v1/chat/completions",
                                     json={"model": gm, "temperature": 0.2,
                                           "max_completion_tokens": 16000, "response_format": {"type": "json_object"},
                                           "messages": [{"role": "system", "content": body["system"]},
                                                        {"role": "user", "content": prompt}]},
                                     headers={"Authorization": f"Bearer {gk}"})
                if g.status_code == 200:
                    txt = g.json()["choices"][0]["message"]["content"] or ""
                    return {"json": _json_from(txt), "via": gm, "ai_err": (f"{r.status_code}: {r.text[:200]}" if r is not None else err[:200])}
                err = f"groq {gm} {g.status_code}: {g.text[:200]}"
              except Exception as e:
                err = f"groq {gm} {e.__class__.__name__}: {e}"
        else:
            err = "brak klucza Groq"
    if r is None:
        return JSONResponse({"error": err[:300]}, status_code=502)
    if r.status_code != 200:
        h = r.headers
        diag = {"status": r.status_code, "body": r.text[:300], "model": body["model"], "url": str(r.url),
                "ctype": h.get("content-type"), "server": h.get("server"), "req_id": h.get("request-id"),
                "key_typ": (API_KEY[:10] + "…") if API_KEY.startswith("sk-ant-") else f"inny ({len(API_KEY)} zn.)",
                "key_ws": API_KEY != API_KEY.strip(),
                "proxy": [k for k in os.environ if "proxy" in k.lower()], "hdrs": dict(list(h.items())[:8])}
        return JSONResponse({"error": f"AI {r.status_code}; {err[:200]}", "diag": diag}, status_code=502)
    res = r.json()
    u = res.get("usage", {})
    pi, po = PRICES.get(body["model"], (2.0, 10.0))
    cost = (u.get("input_tokens", 0) * pi + u.get("output_tokens", 0) * po) / 1e6
    _con.execute("INSERT INTO ai_usage(day,n,tin,tout,cost) VALUES(?,?,?,?,?) ON CONFLICT(day) DO UPDATE SET n=n+1, tin=tin+excluded.tin, tout=tout+excluded.tout, cost=cost+excluded.cost",
                 (day, 1, u.get("input_tokens", 0), u.get("output_tokens", 0), cost))
    text = "".join(x.get("text", "") for x in res.get("content", []) if x.get("type") == "text")
    try:
        return {"json": _json_from(text)}
    except Exception:
        # pusta / ucięta odpowiedź (np. limit długości) – zapas przez Groq
        gk = _mz_env().get("GROQ_API_KEY")
        if gk:
            for gm in ("moonshotai/kimi-k2-instruct-0905", "openai/gpt-oss-120b"):
                try:
                    async with httpx.AsyncClient(timeout=300, trust_env=False) as c:
                        g = await c.post("https://api.groq.com/openai/v1/chat/completions",
                                         json={"model": gm, "temperature": 0.2, "max_completion_tokens": 16000,
                                               "response_format": {"type": "json_object"},
                                               "messages": [{"role": "system", "content": body["system"]},
                                                            {"role": "user", "content": prompt}]},
                                         headers={"Authorization": f"Bearer {gk}"})
                    if g.status_code == 200:
                        return {"json": _json_from(g.json()["choices"][0]["message"]["content"] or ""), "via": gm}
                except Exception:
                    pass
        return JSONResponse({"error": "zła odpowiedź", "raw": text[:500], "stop": res.get("stop_reason"),
                             "types": [x.get("type") for x in res.get("content", [])], "usage": res.get("usage")},
                            status_code=502)


KEYTERMS_BAZA = ["kcal", "białko", "makro", "węglowodany", "tłuszcze", "redukcja", "siłownia", "odcinek",
                 "WNBF", "Daily WNBF Vlog", "Lublin", "owsianka", "płatki owsiane", "skyr", "twaróg", "sos z Dzika",
                 "kawa", "kurczak", "ryż", "omlet", "serek kanapkowy", "dżem z Łowicza", "kasza manna", "orkisz",
                 "borówki", "gyros"]


def _keyterms():
    """Słowa, które Scribe ma wyłapywać: stała lista + poprawne słowa ze słownika poprawek (uczy się z uwag)."""
    out, seen = [], set()
    for t in KEYTERMS_BAZA + [x.get("na", "") for x in _slownik()]:
        t = str(t).strip()
        if t and len(t) <= 50 and t.lower() not in seen:
            seen.add(t.lower()); out.append(t)
    return out[:1000]


async def _scribe(audio: bytes, key: str, fname="a.mp3", mime="audio/mpeg", lang="pl"):
    """ElevenLabs Scribe – rozpoznawanie mowy (najdokładniejsze dla polskiego). Zwraca JSON odpowiedzi albo None.
    scribe_v2 dostaje listę słów kluczowych; gdy ich nie przyjmie – ponowna próba bez nich."""
    base = {"language_code": "eng" if lang == "en" else "pol", "tag_audio_events": "false", "timestamps_granularity": "word"}
    kt = _keyterms() if lang != "en" else []
    tries = ([("scribe_v2", kt)] if kt else []) + [("scribe_v2", None), ("scribe_v1", None)]
    async with httpx.AsyncClient(timeout=300, trust_env=False) as c:
        for model, terms in tries:
            data = {**base, "model_id": model}
            if terms:
                data["keyterms"] = terms
            r = None
            for attempt in range(3):      # chwilowy błąd (limit, przeciążenie, zerwane połączenie) – ponów
                try:
                    r = await c.post("https://api.elevenlabs.io/v1/speech-to-text", headers={"xi-api-key": key},
                                     data=data, files={"file": (fname, audio, mime)})
                except httpx.HTTPError:
                    r = None
                if r is not None and r.status_code < 429:
                    break
                await asyncio.sleep(3 * (attempt + 1))
            if r is None:
                return None
            if r.status_code == 200:
                return r.json()
            if r.status_code not in (400, 404, 422):
                break
    return None


@app.get("/api/settings/elevenlabs")
def el_get():
    k = _mz_env().get("ELEVENLABS_API_KEY") or ""
    return {"set": bool(k), "hint": (k[:4] + "…" + k[-3:]) if len(k) > 10 else ""}


@app.post("/api/settings/elevenlabs")
async def el_set(req: Request):
    k = str((await req.json()).get("key", "")).strip()
    if k and not re.fullmatch(r"[A-Za-z0-9_\-]{20,200}", k):
        return JSONResponse({"error": "To nie wygląda na klucz ElevenLabs."}, status_code=400)
    if k:   # szybki test klucza
        async with httpx.AsyncClient(timeout=20, trust_env=False) as c:
            r = await c.get("https://api.elevenlabs.io/v1/user/subscription", headers={"xi-api-key": k})
        # klucz tylko z uprawnieniem „Speech to Text” nie może czytać danych konta (też 401) – to jest OK;
        # odrzucamy tylko, gdy ElevenLabs mówi wprost, że klucz jest zły
        if r.status_code == 401 and "invalid_api_key" in r.text:
            return JSONResponse({"error": "ElevenLabs odrzucił ten klucz (nieprawidłowy) – skopiuj go jeszcze raz."}, status_code=400)
    kv_set("elevenlabs_key", k)
    return el_get()


@app.post("/api/hook/asr")
async def hook_asr(req: Request, key: str = ""):
    """Rozpoznawanie mowy (Groq Whisper large-v3) dla montażu vloga na Macu – plik audio w treści zapytania."""
    if not key_ok(key):
        raise HTTPException(403, "bad key")
    gk = _mz_env().get("GROQ_API_KEY")
    if not gk:
        return JSONResponse({"error": "Brak klucza Groq na serwerze."}, status_code=503)
    audio = await req.body()
    if not audio or len(audio) > 24 * 1024 * 1024:
        return JSONResponse({"error": "Brak dźwięku albo plik za duży."}, status_code=400)
    prompt = req.query_params.get("prompt", "")[:800]
    lang = "en" if req.query_params.get("lang") == "en" else "pl"   # klipping (kampanie po angielsku)
    want_words = "lang" in req.query_params                          # klipping chce czasów słów także po polsku
    ek = _mz_env().get("ELEVENLABS_API_KEY")
    if req.query_params.get("via") == "groq":   # klipping streamów: godziny nagrań – tanio przez Groq, ElevenLabs zostaje na Twoje filmy
        ek = None
    if ek:
        res = await _scribe(audio, ek, lang=lang)
        if res and res.get("text"):
            # czasy słów z ElevenLabs – Mac układa napisy dokładnie pod mowę (zamiast z lokalnego rozpoznawania)
            words = [{"w": w["text"].strip(), "start": round(float(w["start"]), 3), "end": round(float(w["end"]), 3)}
                     for w in res.get("words", []) if w.get("type", "word") == "word" and str(w.get("text", "")).strip()
                     and w.get("start") is not None and w.get("end") is not None]
            return {"text": res["text"].strip(), "via": "scribe", "words": words}
    files = {"file": ("a.mp3", audio, "audio/mpeg")}
    data = {"model": "whisper-large-v3", "language": lang, "response_format": "verbose_json" if want_words else "json", "temperature": "0"}
    if want_words:
        data["timestamp_granularities[]"] = "word"
    if prompt:
        data["prompt"] = prompt
    async with httpx.AsyncClient(timeout=180, trust_env=False) as c:
        for _ in range(3):
            r = await c.post("https://api.groq.com/openai/v1/audio/transcriptions", data=data, files=files,
                             headers={"Authorization": f"Bearer {gk}"})
            if r.status_code != 429:
                break
            await asyncio.sleep(8)
    if r.status_code != 200:
        return JSONResponse({"error": f"Groq {r.status_code}: {r.text[:200]}"}, status_code=502)
    J = r.json()
    if want_words and J.get("words"):
        return {"text": (J.get("text") or "").strip(), "via": "scribe",
                "words": [{"w": w["word"].strip(), "start": round(float(w["start"]), 3), "end": round(float(w["end"]), 3)} for w in J["words"]]}
    return {"text": (J.get("text") or "").strip(), "via": "groq"}


@app.get("/api/hook/slownik")
def hook_slownik(key: str = ""):
    """Zapamiętane poprawki słów – Mac (vlog, przepisy) używa ich tak samo jak montaż daily."""
    if not key_ok(key):
        raise HTTPException(403, "bad key")
    return _slownik()


@app.post("/api/hook/slownik")
async def hook_slownik_set(req: Request, key: str = ""):
    """Zmiana słownika poprawek: {"dodaj": [{"z","na"}], "usun": ["z", ...]}."""
    if not key_ok(key):
        raise HTTPException(403, "bad key")
    b = await req.json()
    usun = {str(x).lower() for x in b.get("usun", [])}
    cur = [x for x in _slownik() if x["z"].lower() not in usun]
    MZ_DIR.mkdir(parents=True, exist_ok=True)
    SLOWNIK.write_text(json.dumps(cur, ensure_ascii=False, indent=1), encoding="utf-8")
    dod = [{"z": str(x["z"]).strip(), "na": str(x["na"]).strip()} for x in b.get("dodaj", []) if x.get("z") and x.get("na")]
    if dod:
        _slownik_add(dod)
    return _slownik()


@app.get("/api/hook/montaz_log")
def hook_montaz_log(key: str = ""):
    """Ostatni montaż daily – log i pliki pomocnicze (do sprawdzania błędów, ten sam klucz co link do montażu)."""
    if not key_ok(key):
        raise HTTPException(403, "bad key")
    jobs = sorted(d for d in MZ_JOBS.iterdir() if d.is_dir() and MZ_ID.match(d.name)) if MZ_JOBS.is_dir() else []
    if not jobs:
        return {}
    d = jobs[-1]
    out = {"id": d.name}
    for f in ["log.txt", "job_err.txt", "status.json"]:
        p = d / f
        out[f] = p.read_text(encoding="utf-8", errors="replace")[-20000:] if p.exists() else None
    day = next(d.glob("dzien_*"), None)
    if day:
        for f in ["kolejnosc.txt", "podsumowanie.json", "napisy_poprawki.json", "raport.txt"]:
            p = day / f
            out[f] = p.read_text(encoding="utf-8", errors="replace")[-20000:] if p.exists() else None
        try:
            tr = json.loads((day / "transkrypcja.json").read_text(encoding="utf-8"))
            out["tekst"] = {k: v.get("text", "") for k, v in tr.items()}
        except Exception:
            pass
    out["env_klucz"] = bool(_mz_env().get("ANTHROPIC_API_KEY"))
    return out


@app.get("/api/hook/backup")
def hook_backup(key: str = ""):
    """Kopia zapasowa (dziennik + centrum) do pobrania przez Maca – ten sam klucz co link do montażu."""
    if not key_ok(key):
        raise HTTPException(403, "bad key")
    import tarfile, tempfile
    from starlette.background import BackgroundTask
    tmp = Path(tempfile.mkdtemp(prefix="kopia-"))
    db = tmp / "dziennik.db"
    with _lock:
        _con.execute("VACUUM INTO ?", (str(db),))
    out = tmp / "kopia.tar.gz"
    with tarfile.open(out, "w:gz") as t:
        t.add(db, "dziennik/dziennik.db")
        for f in ROOT.iterdir():   # klucze, tokeny, ustawienia (małe pliki); bez baz z jedzeniem, filmów i logów
            if f.is_file() and ".db" not in f.name and f.suffix != ".log" and f.stat().st_size < 5_000_000:
                t.add(f, "dziennik/" + f.name)
        soc = Path(os.environ.get("SOCIAL_HOME", "/root/social"))
        if (soc / "dane").is_dir():
            for f in (soc / "dane").iterdir():
                if f.is_file() and f.stat().st_size < 50_000_000:
                    t.add(f, "centrum/dane/" + f.name)
        if (soc / ".env").is_file():
            t.add(soc / ".env", "centrum/.env")
    name = f"kopia-{datetime.now(TZ).strftime('%Y-%m-%d')}.tar.gz"
    return FileResponse(out, media_type="application/gzip", filename=name, background=BackgroundTask(shutil.rmtree, tmp, True))


@app.get("/api/hook/vlog")
def hook_vlog(key: str = "", date: str = ""):
    """Dane dnia do montażu vlogu na Macu (posiłki, cele, trening) – zapisuje je sama aplikacja."""
    if not key_ok(key):
        raise HTTPException(403, "bad key")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
        raise HTTPException(400, "bad date")
    d = get_doc("vlog/" + date)
    if not d:
        raise HTTPException(404, "brak danych z tego dnia")
    return d


FITATU_POSILEK = {"śniadanie": "Śniadanie", "ii śniadanie": "II śniadanie", "drugie śniadanie": "II śniadanie", "obiad": "Obiad",
                  "podwieczorek": "Przekąski", "przekąska": "Przekąski", "przekąski": "Przekąski", "kolacja": "Kolacja"}


def _fitatu_nazwa(n):
    """„Nestlé Corn Flakes Chrupiące płatki kukurydziane z witaminami 500 g” → krótko, bez gramatury opakowania."""
    n = re.sub(r"\s*\([^)]*\)", "", str(n or "")).strip()
    n = re.sub(r"\s+\d+([.,]\d+)?\s*(g|kg|ml|l)\b.*$", "", n, flags=re.I).strip()
    n = n[:1].upper() + n[1:]
    return n if len(n) <= 34 else n[:33].rsplit(" ", 1)[0] + "…"


def _fitatu_ilosc(miara, g):
    m = re.match(r"\s*([\d.,]+)x\s*(sztuka|plaster)", str(miara or ""), re.I)
    if m:
        n = float(m.group(1).replace(",", "."))
        n = int(n) if n == int(n) else n
        return f"{n} szt." if m.group(2).lower() == "sztuka" else f"{n} pl."
    return f"{round(g)} g" if g else str(miara or "")


def fitatu_csv(txt):
    """Eksport „Jadłospis” z Fitatu (CSV) → {data: {meals, total}} w kształcie, który montaż już zna."""
    import csv
    num = lambda v: float(str(v or "0").replace(",", ".") or 0)
    dni = {}
    for r in csv.DictReader(io.StringIO(txt.lstrip("\ufeff"))):
        d, pos = (r.get("Data") or "").strip(), (r.get("Posiłek") or "").strip()
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", d) or not r.get("Produkty i potrawy"):
            continue
        meal = FITATU_POSILEK.get(pos.lower(), pos or "Przekąski")
        g = num(r.get("ilość (g)"))
        dni.setdefault(d, {}).setdefault(meal, []).append({
            "name": _fitatu_nazwa(r["Produkty i potrawy"]), "qty": _fitatu_ilosc(r.get("Miara użyteczna"), g),
            "kcal": num(r.get("kalorie (kcal)")), "p": num(r.get("Białka (g)")), "c": num(r.get("Węglowodany (g)")), "f": num(r.get("Tłuszcze (g)"))})
    out = {}
    kolej = ["Śniadanie", "II śniadanie", "Obiad", "Przekąski", "Kolacja"]
    for d, M in dni.items():
        meals = []
        for name in sorted(M, key=lambda x: kolej.index(x) if x in kolej else 9):
            L = M[name]
            meals.append({"name": name, "kcal": round(sum(i["kcal"] for i in L)), "p": round(sum(i["p"] for i in L)),
                          "c": round(sum(i["c"] for i in L)), "f": round(sum(i["f"] for i in L)),
                          "items": [{"name": i["name"], "qty": i["qty"], "kcal": round(i["kcal"])} for i in sorted(L, key=lambda i: -i["kcal"])]})
        tot = {k: sum(m[k] for m in meals) for k in ("kcal", "p", "c", "f")}
        out[d] = {"date": d, "meals": meals, "total": tot, "src": "fitatu", "at": time.time()}
    return out


@app.post("/api/hook/fitatu")
async def hook_fitatu(req: Request, key: str = ""):
    """Eksport z Fitatu (CSV) – z aplikacji albo ze skrótu w iPhonie (?key=…). Montaż bierze z niego karty posiłków i podsumowanie."""
    if not (authed(req) or key_ok(key)):
        raise HTTPException(403, "bad key")
    ct = req.headers.get("content-type", "")
    if ct.startswith("multipart/"):
        form = await req.form()
        f = next((v for v in form.values() if hasattr(v, "read")), None)
        raw = await f.read() if f else b""
    else:
        raw = await req.body()
    try:
        txt = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        txt = raw.decode("cp1250", "replace")
    dni = fitatu_csv(txt)
    if not dni:
        return JSONResponse({"error": "Nie widzę posiłków w pliku – wyślij eksport „Jadłospis” w CSV."}, status_code=400)
    for d, doc in dni.items():
        put_doc("fitatu/" + d, doc)
    return {"ok": True, "dni": {d: v["total"]["kcal"] for d, v in dni.items()}}


@app.post("/api/hook/newkey")
def hook_newkey():
    kv_set("hook_key", secrets.token_urlsafe(18))
    return hook_info()


# ---------- montaż filmu dnia (TikTok) ----------
MZ_DIR = ROOT / "montaz"
MZ_JOBS = MZ_DIR / "zadania"
MZ_ID = re.compile(r"^[0-9]{8}-[0-9]{6}-[a-z0-9]{4}$")
MZ_KIND = {"clip": {".mov", ".mp4", ".m4v"}, "card": {".png", ".jpg", ".jpeg"}}


GLOS = MZ_DIR / "glos"                # Twoje nagrania zdania z tytułem – głos pod hookiem (rotacja)
POZY = MZ_DIR / "pozowanie"           # nagrania z pozowania – hook na start daily (co drugi dzień)
SLOWNIK = MZ_DIR / "slownik.json"      # poprawki słów zapamiętane na stałe (uczą się z uwag w aplikacji)


def _slownik():
    try:   # bez złych wpisów zamieniających zwykłe słowa (kawa…) na „Dzik” – psuły napisy i podpowiedzi dla rozpoznawania mowy
        return [x for x in json.loads(SLOWNIK.read_text(encoding="utf-8"))
                if not (x.get("na", "").lower().strip() == "dzik" and "dzik" not in x.get("z", "").lower())]
    except Exception:
        return []


def _slownik_add(subs):
    sys.path.insert(0, str(HERE / "montaz"))
    from transkrybuj import slownik_ok
    subs = [x for x in subs if slownik_ok(x)]   # do stałego słownika tylko krótkie przekręcenia, zdania zostają w poprawkach dnia
    if not subs:
        return
    cur = [x for x in _slownik() if x["z"].lower() not in {s["z"].lower() for s in subs}]
    cur += [{"z": s["z"], "na": s["na"]} for s in subs]
    MZ_DIR.mkdir(parents=True, exist_ok=True)
    SLOWNIK.write_text(json.dumps(cur[-500:], ensure_ascii=False, indent=1), encoding="utf-8")


def _mz_env():
    env = dict(os.environ)
    try:
        for line in (ROOT / ".env").read_text().splitlines():
            if line.startswith("GROQ_API_KEY="):
                env["GROQ_API_KEY"] = line.split("=", 1)[1].strip()
            if line.startswith("ELEVENLABS_API_KEY=") and line.split("=", 1)[1].strip():
                env["ELEVENLABS_API_KEY"] = line.split("=", 1)[1].strip()
    except Exception:
        pass
    if kv_get("elevenlabs_key"):          # klucz wpisany w aplikacji (Ustawienia → Montaż)
        env["ELEVENLABS_API_KEY"] = kv_get("elevenlabs_key")
    # przerwa w ElevenLabs do odnowienia kredytów (13.11.2026) – wszystko idzie przez Groq, klucz zostaje zapisany
    if time.strftime("%Y-%m-%d") < "2026-11-13":
        env.pop("ELEVENLABS_API_KEY", None)
    env["MONTAZ_MUSIC"] = str(MZ_DIR / "muzyka_tlo.mp3")
    env["MONTAZ_FONT"] = str(MZ_DIR / "Montserrat.ttf")
    env["DZ_DB"] = str(DB_PATH)
    env["MONTAZ_SLOWNIK"] = str(SLOWNIK)
    env["MONTAZ_POZY"] = str(POZY)
    env["MONTAZ_GLOS"] = str(GLOS)
    return env


def _mz_job(jid):
    if not MZ_ID.match(jid or ""):
        raise HTTPException(404)
    d = MZ_JOBS / jid
    if not d.is_dir():
        raise HTTPException(404)
    return d


def _mz_status(d):
    try:
        st = json.loads((d / "status.json").read_text())
    except Exception:
        st = {}
    st["id"] = d.name
    try:
        st["uwagi"] = json.loads((d / "uwagi.json").read_text())[-5:]
    except Exception:
        pass
    if st.get("state") == "working" and time.time() - st.get("at", 0) > 1800:
        st.update(state="error", error="Montaż przestał odpowiadać (ponad 30 min bez postępu).")
    return st


def _mz_cleanup(keep):
    """Zostawia gotowe filmy z 7 dni; klipy tylko z ostatniego zadania (miejsce na dysku)."""
    if not MZ_JOBS.is_dir():
        return
    for d in sorted(MZ_JOBS.iterdir()):
        if not d.is_dir() or d.name == keep:
            continue
        age = time.time() - d.stat().st_mtime
        if age > 14 * 86400:
            shutil.rmtree(d, ignore_errors=True)
            continue
        for day in d.glob("dzien_*"):
            for f in day.iterdir():
                if f.suffix.lower() in MZ_KIND["clip"]:
                    f.unlink(missing_ok=True)


@app.get("/api/montaz/info")
def montaz_info():
    env = _mz_env()
    last = None
    if MZ_JOBS.is_dir():
        jobs = sorted(d for d in MZ_JOBS.iterdir() if d.is_dir() and MZ_ID.match(d.name))
        if jobs:
            last = _mz_status(jobs[-1])
    return {"groq": bool(env.get("GROQ_API_KEY")), "music": (MZ_DIR / "muzyka_tlo.mp3").is_file(),
            "start": kv_get("mz_start") or "2026-09-08", "last": last,
            "ffmpeg": shutil.which("ffmpeg") is not None,
            "voices": sorted(f.name for f in GLOS.iterdir() if f.suffix.lower() in GLOS_EXT) if GLOS.is_dir() else [],
            "voice_txt": {f.name[:-4]: f.read_text(encoding="utf-8").strip() for f in GLOS.glob("glos_*.txt")} if GLOS.is_dir() else {},
            "poses": sorted((f.name for f in POZY.iterdir() if f.suffix.lower() in (".mov", ".mp4", ".m4v")),
                            key=lambda x: x.split("_", 1)[-1]) if POZY.is_dir() else []}


GLOS_EXT = (".m4a", ".mp3", ".wav", ".aac", ".mov", ".mp4", ".m4v", ".caf", ".ogg", ".webm")


@app.put("/api/montaz/voice")
async def montaz_voice_add(req: Request, name: str = ""):
    ext = Path(name).suffix.lower() or ".m4a"
    if ext not in GLOS_EXT:
        return JSONResponse({"error": "To nie jest nagranie głosu."}, status_code=400)
    GLOS.mkdir(parents=True, exist_ok=True)
    fn = f"glos_{datetime.now(TZ).strftime('%Y%m%d-%H%M%S')}_{secrets.token_hex(2)}{ext}"
    tmp, n = GLOS / (fn + ".part"), 0
    with tmp.open("wb") as f:
        async for chunk in req.stream():
            n += len(chunk)
            if n > 200 * 1024 * 1024:
                f.close(); tmp.unlink(missing_ok=True)
                return JSONResponse({"error": "Plik za duży (max 200 MB)."}, status_code=413)
            f.write(chunk)
    tmp.replace(GLOS / fn)
    return {"ok": True, "name": fn}


@app.post("/api/montaz/voice/{name}/text")
async def montaz_voice_text(name: str, req: Request):
    """Ręczna poprawka tekstu nagrania głosu – z niego powstaje tytuł na wstępie."""
    if not re.match(r"^glos_[\w-]+\.\w{2,4}$", name) or not (GLOS / name).is_file():
        raise HTTPException(404)
    t = re.sub(r"\s+", " ", str((await req.json()).get("text", ""))).strip()[:120]
    f = GLOS / (name + ".txt")
    if t:
        f.write_text(t, encoding="utf-8")
    else:
        f.unlink(missing_ok=True)
    return montaz_info()


@app.delete("/api/montaz/voice/{name}")
def montaz_voice_del(name: str):
    if re.match(r"^glos_[\w-]+\.\w{2,4}$", name):
        (GLOS / name).unlink(missing_ok=True)
        (GLOS / (name + ".txt")).unlink(missing_ok=True)
    return montaz_info()


@app.put("/api/montaz/pose")
async def montaz_pose_add(req: Request, name: str = ""):
    ext = Path(name).suffix.lower()
    if ext not in (".mov", ".mp4", ".m4v"):
        return JSONResponse({"error": "To nie jest film."}, status_code=400)
    POZY.mkdir(parents=True, exist_ok=True)
    fn = f"poza_{datetime.now(TZ).strftime('%Y%m%d-%H%M%S')}_{secrets.token_hex(2)}{ext}"
    tmp, n = POZY / (fn + ".part"), 0
    with tmp.open("wb") as f:
        async for chunk in req.stream():
            n += len(chunk)
            if n > 600 * 1024 * 1024:
                f.close(); tmp.unlink(missing_ok=True)
                return JSONResponse({"error": "Film za duży (max 600 MB)."}, status_code=413)
            f.write(chunk)
    tmp.replace(POZY / fn)
    return {"ok": True, "name": fn}


@app.get("/api/montaz/media/{kind}/{name}")
def montaz_media(kind: str, name: str):
    d = {"pose": POZY, "voice": GLOS}.get(kind)
    if not d or not re.match(r"^(poza|silka|glos)_[\w-]+\.\w{2,4}$", name) or not (d / name).is_file():
        raise HTTPException(404)
    return FileResponse(d / name)


@app.delete("/api/montaz/pose/{name}")
def montaz_pose_del(name: str):
    if re.match(r"^(poza|silka)_[\w-]+\.(mov|mp4|m4v)$", name):
        (POZY / name).unlink(missing_ok=True)
    return montaz_info()


@app.post("/api/montaz/pose/{name}/kind")
def montaz_pose_kind(name: str):
    """Przełącza nagranie: pozowanie <-> siłownia (prefiks nazwy pliku)."""
    m = re.match(r"^(poza|silka)_([\w-]+\.(mov|mp4|m4v))$", name)
    if m and (POZY / name).is_file():
        (POZY / name).rename(POZY / (("silka_" if m.group(1) == "poza" else "poza_") + m.group(2)))
    return montaz_info()


@app.get("/api/montaz/list")
def montaz_list():
    out = []
    if MZ_JOBS.is_dir():
        for d in sorted((d for d in MZ_JOBS.iterdir() if d.is_dir() and MZ_ID.match(d.name)), reverse=True):
            st = _mz_status(d)
            try:
                st["title"] = json.loads((d / "title.json").read_text())
            except Exception:
                st["title"] = []
            st.pop("raport", None); st.pop("log", None)
            out.append(st)
    return out


@app.delete("/api/montaz/{jid}")
def montaz_delete(jid: str):
    d = _mz_job(jid)
    if _mz_status(d).get("state") == "working":
        return JSONResponse({"error": "Ten film właśnie się montuje – poczekaj, aż skończy."}, status_code=409)
    shutil.rmtree(d, ignore_errors=True)
    return {"ok": True}


@app.post("/api/montaz/settings")
async def montaz_settings(req: Request):
    b = await req.json()
    if re.match(r"^\d{4}-\d{2}-\d{2}$", str(b.get("start", ""))):
        kv_set("mz_start", b["start"])
    return montaz_info()


@app.api_route("/api/montaz/music", methods=["PUT", "POST"])
async def montaz_music(req: Request):
    MZ_DIR.mkdir(parents=True, exist_ok=True)
    tmp = MZ_DIR / "muzyka_tlo.part"
    n = 0
    with tmp.open("wb") as f:
        async for chunk in req.stream():
            n += len(chunk)
            if n > 40 * 1024 * 1024:
                f.close(); tmp.unlink(missing_ok=True)
                return JSONResponse({"error": "Plik muzyki za duży (max 40 MB)."}, status_code=413)
            f.write(chunk)
    tmp.replace(MZ_DIR / "muzyka_tlo.mp3")
    return {"ok": True}


@app.post("/api/montaz/new")
async def montaz_new(req: Request):
    b = await req.json()
    n = int(b.get("n") or 0)
    title = [str(x).strip()[:60] for x in (b.get("title") or []) if str(x).strip()][:4]
    if not title or n < 0 or n > 9999:
        return JSONResponse({"error": "Brak tytułu."}, status_code=400)
    jid = datetime.now(TZ).strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(2)
    day = MZ_JOBS / jid / f"dzien_{n}"
    day.mkdir(parents=True)
    (MZ_JOBS / jid / "title.json").write_text(json.dumps(title, ensure_ascii=False))
    (MZ_JOBS / jid / "status.json").write_text(json.dumps({"state": "uploading", "step": "Wysyłanie klipów…",
                                                           "date": str(b.get("date", ""))[:10], "at": time.time()}))
    _mz_cleanup(jid)
    return {"id": jid}


@app.put("/api/montaz/{jid}/file")
async def montaz_file(jid: str, req: Request, kind: str = "clip", i: int = 0, name: str = ""):
    d = _mz_job(jid)
    day = next(d.glob("dzien_*"))
    ext = Path(name).suffix.lower()
    if kind not in MZ_KIND or ext not in MZ_KIND[kind]:
        return JSONResponse({"error": "Nieobsługiwany plik: " + name[:40]}, status_code=400)
    if kind == "clip":
        fn = f"klip_{i:02d}{ext}"
    else:
        base = re.sub(r"[^a-z0-9ąćęłńóśźż-]+", "-", Path(name).stem.lower())[:60].strip("-") or f"karta-{i}"
        fn = base + ext
    tmp = day / (fn + ".part")
    with tmp.open("wb") as f:
        async for chunk in req.stream():
            f.write(chunk)
    tmp.replace(day / fn)
    return {"ok": True, "name": fn, "size": (day / fn).stat().st_size}


@app.post("/api/montaz/{jid}/start")
def montaz_start(jid: str):
    d = _mz_job(jid)
    st = _mz_status(d)
    if st.get("state") == "working":
        return st
    day = next(d.glob("dzien_*"))
    if not any(f.suffix.lower() in MZ_KIND["clip"] for f in day.iterdir()):
        return JSONResponse({"error": "Nie ma żadnego klipu."}, status_code=400)
    env = _mz_env()
    if not env.get("GROQ_API_KEY"):
        return JSONResponse({"error": "Brak klucza Groq na serwerze."}, status_code=400)
    # tytuł jako opis.txt – nowszy niż klipy, więc skrypt go użyje
    (day / "opis.txt").write_text("\n".join(json.loads((d / "title.json").read_text())) + "\n", encoding="utf-8")
    ko = day / "kolejnosc.txt"
    if ko.exists() and ko.read_text(encoding="utf-8").startswith("# RĘCZNY"):
        # karty z aplikacji zapamiętujemy osobno – cięcia i tak liczone są od nowa
        (day / "karty.json").write_text(json.dumps({r["clip"]: r["card"] for r in _mz_plan_rows(day)}))
    if ko.exists() and ko.read_text(encoding="utf-8").startswith(("# AUTO", "# RĘCZNY")):
        ko.unlink()
    (day / "raport.txt").unlink(missing_ok=True)
    if (d / "gotowe").is_dir():
        shutil.rmtree(d / "gotowe", ignore_errors=True)
    st = {k: v for k, v in st.items() if k in ("date", "src")}
    busy = MZ_JOBS.is_dir() and any(x.is_dir() and MZ_ID.match(x.name) and x.name != d.name and _mz_status(x).get("state") == "working"
                                    for x in MZ_JOBS.iterdir())
    if busy:   # jeden montaż naraz – centrum uruchomi ten z kolejki, gdy poprzedni się skończy
        st.update(state="queued", step="W kolejce – ruszy, gdy skończy się poprzedni montaż", at=time.time(), qat=time.time())
        (d / "status.json").write_text(json.dumps(st, ensure_ascii=False))
        return _mz_status(d)
    st.update(state="working", step="Start…", at=time.time())
    (d / "status.json").write_text(json.dumps(st, ensure_ascii=False))
    subprocess.Popen(["nice", "-n", "5", sys.executable, str(HERE / "montaz_job.py"), str(d)], env=env,
                     stdout=subprocess.DEVNULL, stderr=open(d / "job_err.txt", "w"), start_new_session=True)
    return _mz_status(d)


def _mz_plan_rows(day):
    import shlex
    ko = day / "kolejnosc.txt"
    rows = []
    if ko.exists():
        for line in ko.read_text(encoding="utf-8").splitlines():
            try:
                toks = shlex.split(line, comments=True)
            except ValueError:
                continue
            if not toks:
                continue
            names = [t for t in toks if "=" not in t]
            rows.append({"clip": names[0], "card": names[1] if len(names) > 1 else None,
                         "opts": [t for t in toks if "=" in t]})
    return rows


@app.get("/api/montaz/{jid}/plan")
def montaz_plan(jid: str):
    d = _mz_job(jid)
    day = next(d.glob("dzien_*"))
    try:
        tr = json.loads((day / "transkrypcja.json").read_text(encoding="utf-8"))
    except Exception:
        tr = {}
    rows = _mz_plan_rows(day)
    for r in rows:
        r["text"] = (tr.get(r["clip"], {}).get("text") or "")[:140]
    cards = sorted(f.name for f in day.iterdir() if f.suffix.lower() in MZ_KIND["card"])
    ko = day / "kolejnosc.txt"
    return {"rows": rows, "cards": cards, "manual": (day / "karty.json").exists()
            or (ko.exists() and not ko.read_text(encoding="utf-8").startswith("# AUTO"))}


@app.post("/api/montaz/{jid}/plan")
async def montaz_plan_set(jid: str, req: Request):
    import shlex
    d = _mz_job(jid)
    day = next(d.glob("dzien_*"))
    body = await req.json()
    if body.get("reset"):
        (day / "kolejnosc.txt").unlink(missing_ok=True)
        (day / "karty.json").unlink(missing_ok=True)
        return montaz_start(jid)
    want = {r.get("clip"): r.get("card") for r in body.get("rows", [])}
    cards = {f.name for f in day.iterdir() if f.suffix.lower() in MZ_KIND["card"]}
    rows = _mz_plan_rows(day)
    if not rows:
        return JSONResponse({"error": "Brak planu montażu – zmontuj film najpierw automatycznie."}, status_code=400)
    used = set()
    out = ["# RĘCZNY – karty posiłków ustawione w aplikacji", ""]
    for r in rows:
        card = want.get(r["clip"], r["card"])
        card = card if card in cards and card not in used else None
        if card:
            used.add(card)
        out.append(" ".join([shlex.quote(r["clip"])] + ([shlex.quote(card)] if card else []) + r["opts"]))
    (day / "kolejnosc.txt").write_text("\n".join(out) + "\n", encoding="utf-8")
    return montaz_start(jid)


MZ_FIX_PROMPT = """Jesteś montażystą krótkiego filmu (TikTok) z dnia jedzenia. Film składa się z klipów w podanej kolejności.
Dla każdego klipu masz transkrypcję z czasem każdego słowa (sekundy od początku ORYGINALNEGO klipu) i obecne cięcia:
od=X (zacznij od X s), do=Y (skończ na Y s), wytnij=A-B (usuń fragment A–B).
Użytkownik opisał, co poprawić. Ustal nowe cięcia TYLKO dla klipów, których dotyczy uwaga.
Zasady:
- Powtórzone zdanie/początek: zostaw OSTATNIE podejście, wytnij od początku pierwszego podejścia do ok. 0,15 s przed początkiem ostatniego.
- Cięcia stawiaj na granicach słów (z listy czasów), z zapasem ok. 0,1 s, nie w środku słowa.
- Zwracane cięcia dla klipu ZASTĘPUJĄ obecne, więc przepisz też obecne cięcia, które mają zostać.
- Nie wycinaj całego klipu, chyba że użytkownik wyraźnie każe go usunąć – wtedy ustaw "usun": true.
- Jeśli uwaga dotyczy błędnych słów w NAPISACH (np. „zamiast owszanymi ma być owsianymi”), dodaj zamianę do "napisy":
  "z" = słowo/słowa dokładnie tak, jak są w transkrypcji, "na" = poprawna wersja, "klip" = nazwa pliku klipu, którego dotyczy
  (gdy użytkownik mówi o brakującym słowie, wskaż TEN JEDEN klip, w którym ono pada). Cięć wtedy nie zmieniaj (pomiń klip w "klipy").
Odpowiedz wyłącznie JSON:
{"klipy":[{"klip":"nazwa pliku","od":liczba|null,"do":liczba|null,"wytnij":[[A,B],...],"usun":false}],"napisy":[{"z":"...","na":"...","klip":"nazwa pliku"}],"opis":"jedno zdanie po polsku co zmieniłeś"}
"""


_MZ_TASKS = set()


@app.get("/api/montaz/{jid}/napisy")
def montaz_napisy_get(jid: str):
    """Napisy dokładnie takie, jak są na filmie (po wszystkich poprawkach) – do ręcznej edycji."""
    day = next(_mz_job(jid).glob("dzien_*"))
    try:
        N = json.loads((day / "napisy_final.json").read_text(encoding="utf-8"))
    except Exception:
        return {"klipy": [], "error": "Brak napisów – zmontuj film jeszcze raz (nowa wersja zapisuje napisy)."}
    order = [r["clip"] for r in _mz_plan_rows(day)] or list(N)
    return {"klipy": [{"klip": c, "tekst": N[c]} for c in order if N.get(c)]}


@app.post("/api/montaz/{jid}/napisy")
async def montaz_napisy_set(jid: str, req: Request):
    """Ręcznie poprawione napisy → zamiany słów (z kontekstem sąsiednich słów) i montaż od nowa, cięcia bez zmian."""
    import difflib
    d = _mz_job(jid)
    day = next(d.glob("dzien_*"))
    try:
        N = json.loads((day / "napisy_final.json").read_text(encoding="utf-8"))
    except Exception:
        return JSONResponse({"error": "Brak napisów do porównania – zmontuj film jeszcze raz."}, status_code=400)
    nowe = (await req.json()).get("klipy") or {}
    subs = []
    for clip, txt in nowe.items():
        A, B = (N.get(clip) or "").split(), str(txt).split()
        if A == B:
            continue
        for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, A, B, autojunk=False).get_opcodes():
            if op == "equal":
                continue
            # kontekst: słowo przed i po – żeby zamiana trafiła tylko w to miejsce, a nie w każde „na” w filmie
            a0, a1 = max(0, i1 - 1), min(len(A), i2 + 1)
            pre, post = A[a0:i1], A[i2:a1]
            z = " ".join(pre + A[i1:i2] + post).strip()
            na = " ".join(pre + B[j1:j2] + post).strip()
            if z and z != na:
                subs.append({"z": z, "na": na, "klip": clip})   # ręczna poprawka dotyczy TYLKO tego klipu
    if not subs:
        return JSONResponse({"error": "Nie widzę zmian w napisach."}, status_code=400)
    rf = day / "napisy_reczne.json"   # pełny tekst klipu = dokładnie to, co ma być w napisach (zamiany słów bywały gubione)
    try:
        R = json.loads(rf.read_text(encoding="utf-8"))
    except Exception:
        R = {}
    for clip, txt in nowe.items():
        if (N.get(clip) or "").split() != str(txt).split():
            R[clip] = str(txt).strip()
    rf.write_text(json.dumps(R, ensure_ascii=False), encoding="utf-8")
    zf = day / "napisy_zamiany.json"
    try:
        old = json.loads(zf.read_text(encoding="utf-8"))
    except Exception:
        old = []
    if zf.exists():
        shutil.copy2(zf, day / "napisy_zamiany_przed_poprawka.json")
    klucz = lambda o: (o["z"].lower(), o.get("klip"))
    old = [o for o in old if klucz(o) not in {klucz(x) for x in subs}] + subs
    zf.write_text(json.dumps(old, ensure_ascii=False), encoding="utf-8")
    ko = day / "kolejnosc.txt"
    if ko.exists() and not ko.read_text(encoding="utf-8").startswith("# POPRAWKI"):   # cięcia zostają jak są
        ko.write_text("# POPRAWKI – ręczne napisy\n" + "\n".join(l for l in ko.read_text(encoding="utf-8").splitlines() if not l.startswith("#")) + "\n", encoding="utf-8")
    cur = _mz_status(d)
    (d / "status.json").write_text(json.dumps({k: v for k, v in cur.items() if k in ("date", "src")} | {"state": "idle"}, ensure_ascii=False))
    st = montaz_start(jid)
    if isinstance(st, dict):
        st["zmiany"] = len(subs)
    return st


@app.post("/api/montaz/{jid}/fix")
async def montaz_fix(jid: str, req: Request):
    import shlex
    d = _mz_job(jid)
    day = next(d.glob("dzien_*"))
    comment = str((await req.json()).get("comment", "")).strip()[:1500]
    if not comment:
        return JSONResponse({"error": "Wpisz, co poprawić."}, status_code=400)
    if not API_KEY:
        return JSONResponse({"error": "Brak klucza API na serwerze."}, status_code=503)
    rows = _mz_plan_rows(day)
    if not rows:
        return JSONResponse({"error": "Brak planu montażu – zmontuj film najpierw automatycznie."}, status_code=400)
    try:
        tr = json.loads((day / "transkrypcja.json").read_text(encoding="utf-8"))
    except Exception:
        tr = {}
    try:   # AI widzi napisy TAKIE, JAKIE SĄ NA FILMIE (po automatycznej poprawce), żeby zamiana „z” trafiła w to, co widać
        fx = json.loads((day / "napisy_poprawki.json").read_text(encoding="utf-8")).get("fixes") or {}
    except Exception:
        fx = {}
    parts = []
    for i, r in enumerate(rows, 1):
        t = tr.get(r["clip"], {})
        ws = [dict(w) for w in t.get("words", [])]
        for k, v in (fx.get(r["clip"]) or {}).items():
            try:
                ws[int(k)]["word"] = str(v)
            except Exception:
                pass
        words = " ".join(f'{w["word"]}[{w["start"]:.2f}-{w["end"]:.2f}]' for w in ws)
        parts.append(f"Klip {i}: {r['clip']} (długość {t.get('duration', 0):.1f} s)\nObecne cięcia: {' '.join(r['opts']) or 'brak'}\n"
                     f"Fragmenty mowy: " + " | ".join(f"[{c['start']:.2f}-{c['end']:.2f}] {c['text']}" for c in t.get("chunks", []) if not c.get("szum")) +
                     f"\nSłowa: {words or '(brak mowy)'}")
    prompt = MZ_FIX_PROMPT + "\n\n" + "\n\n".join(parts) + f"\n\nUWAGA UŻYTKOWNIKA: {comment}"
    # AI przy długich klipach myśli nawet kilka minut – robimy to w tle, a status pokazuje postęp (wcześniej centrum czekało w nieskończoność)
    st = _mz_status(d)
    if st.get("state") in ("working", "queued"):
        return st
    prev = {k: v for k, v in st.items() if k in ("date", "src")}
    (d / "status.json").write_text(json.dumps({**prev, "state": "working", "step": "AI czyta uwagi i poprawia cięcia…", "at": time.time()}, ensure_ascii=False))

    async def bg():
        try:
            res = await _mz_fix_ai(d, day, rows, tr, comment, prompt)
        except Exception as e:
            res = JSONResponse({"error": f"Błąd poprawki: {str(e)[:200]}"}, status_code=500)
        if isinstance(res, JSONResponse):
            try:
                err = json.loads(res.body).get("error", "Błąd poprawki")
            except Exception:
                err = "Błąd poprawki"
            (d / "status.json").write_text(json.dumps({**prev, "state": "error", "error": err, "at": time.time()}, ensure_ascii=False))
    t = asyncio.create_task(bg())
    _MZ_TASKS.add(t)
    t.add_done_callback(_MZ_TASKS.discard)
    return _mz_status(d)


async def _mz_fix_ai(d, day, rows, tr, comment, prompt):
    import shlex
    jid = d.name
    model = MODELS["default"]
    # 2000 tokenów nie starczało przy dłuższych klipach – odpowiedź urywała się w pół JSON-a („Nie udało się odczytać odpowiedzi AI”)
    body = {"model": model, "max_tokens": 8000, "system": "Odpowiadasz wyłącznie poprawnym JSON, bez żadnego tekstu przed ani po.",
            "messages": [{"role": "user", "content": prompt[:60000]}]}
    async with httpx.AsyncClient(timeout=300) as c:
        r = await c.post(os.environ.get("ANTHROPIC_URL", "https://api.anthropic.com/v1/messages"), json=body,
                         headers={"x-api-key": API_KEY, "anthropic-version": "2023-06-01"})
        if r.status_code == 200 and r.json().get("stop_reason") == "max_tokens":
            body["max_tokens"] = 20000
            r = await c.post(os.environ.get("ANTHROPIC_URL", "https://api.anthropic.com/v1/messages"), json=body,
                             headers={"x-api-key": API_KEY, "anthropic-version": "2023-06-01"})
    if r.status_code != 200:
        try:
            msg = r.json().get("error", {}).get("message", "")
        except Exception:
            msg = r.text[:200]
        if "credit balance" in msg.lower():
            msg = "Brak środków na koncie API Anthropic – doładuj kredyty w console.anthropic.com (Billing)."
        return JSONResponse({"error": f"AI nie odpowiedziało ({r.status_code}): {msg[:250]}"}, status_code=502)
    res = r.json()
    u = res.get("usage", {})
    pi, po = PRICES.get(model, (2.0, 10.0))
    dd = datetime.now(TZ).strftime("%Y-%m-%d")
    _con.execute("INSERT INTO ai_usage(day,n,tin,tout,cost) VALUES(?,?,?,?,?) ON CONFLICT(day) DO UPDATE SET n=n+1, tin=tin+excluded.tin, tout=tout+excluded.tout, cost=cost+excluded.cost",
                 (dd, 1, u.get("input_tokens", 0), u.get("output_tokens", 0), (u.get("input_tokens", 0) * pi + u.get("output_tokens", 0) * po) / 1e6))
    try:
        ans = _json_from("".join(b.get("text", "") for b in res.get("content", []) if b.get("type") == "text"))
    except Exception:
        print("montaż fix: zła odpowiedź AI –", res.get("stop_reason"), str(res.get("content"))[:500], flush=True)
        return JSONResponse({"error": "Nie udało się odczytać odpowiedzi AI – spróbuj jeszcze raz (szczegóły w logu serwera)."}, status_code=502)
    changes = {x.get("klip"): x for x in (ans.get("klipy") or []) if isinstance(x, dict)}
    # poprawki słów w napisach – zapamiętane dla tego dnia, montaż podmienia je w napisach
    subs = [{"z": str(x.get("z", "")).strip(), "na": str(x.get("na", "")).strip(),
             **({"klip": x["klip"]} if x.get("klip") in tr else {})} for x in (ans.get("napisy") or [])
            if isinstance(x, dict) and str(x.get("z", "")).strip() and str(x.get("na", "")).strip()]
    subs = [x for x in subs if x["z"].lower() != x["na"].lower()]
    # pewniak bez AI: fraza w cudzysłowie z uwagi („do tego pomidor luzem”) → szukamy w napisach z filmu podobnego miejsca i podmieniamy
    try:
        import difflib
        fx = json.loads((day / "napisy_poprawki.json").read_text(encoding="utf-8")).get("fixes") or {}
    except Exception:
        fx = {}
    nrm = lambda w: re.sub(r"[^\wąćęłńóśźż]", "", str(w).lower())
    for fr in re.findall(r"[„\"'“‚]([^„\"'”“‚’]{3,80})[”\"'’]", comment):
        cel = [w for w in fr.split() if nrm(w)]
        if not cel or len(cel) > 12:
            continue
        best = None
        for clip, t in tr.items():
            ws = [dict(w) for w in t.get("words", [])]
            for k, v in (fx.get(clip) or {}).items():
                try:
                    ws[int(k)]["word"] = str(v)
                except Exception:
                    pass
            W = [w["word"] for w in ws]
            for n in [len(cel), len(cel) + 1, len(cel) - 1]:   # najpierw ta sama liczba słów
                for i in range(0, max(0, len(W) - n + 1)):
                    okno = W[i:i + n]
                    a, b = " ".join(nrm(x) for x in okno), " ".join(nrm(x) for x in cel)
                    if a == b:
                        continue
                    if n < 1:
                        continue
                    r = difflib.SequenceMatcher(None, a, b).ratio() - 0.12 * abs(n - len(cel))
                    if r >= 0.6 and (not best or r > best[0]):
                        best = (r, " ".join(okno), clip)
        if best and not any(x["z"].lower() == best[1].lower() for x in subs):
            subs.append({"z": best[1], "na": " ".join(cel), "klip": best[2]})
    if subs:
        zf = day / "napisy_zamiany.json"
        try:
            old = json.loads(zf.read_text(encoding="utf-8"))
        except Exception:
            old = []
        old = [o for o in old if o["z"].lower() not in {s["z"].lower() for s in subs}] + subs
        if zf.exists():
            shutil.copy2(zf, day / "napisy_zamiany_przed_poprawka.json")
        zf.write_text(json.dumps(old, ensure_ascii=False), encoding="utf-8")
        # do stałego słownika tylko poprawki słów (bez dopisywania nowych fraz i bez tych z jednego klipu)
        _slownik_add([x for x in subs if not x.get("klip") and len(x["na"].split()) <= len(x["z"].split()) + 1])
    # nagłówek „# POPRAWKI” – przy ponownym montażu cięcia zostają (nie są liczone od nowa)
    out, changed = [f"# POPRAWKI – z uwag: {comment[:120].replace(chr(10), ' ')}", ""], len(subs)
    for r in rows:
        ch = changes.get(r["clip"])
        dur = float(tr.get(r["clip"], {}).get("duration") or 1e6)
        if ch and ch.get("usun"):
            changed += 1
            continue
        opts = r["opts"]
        if ch:
            opts = []
            num = lambda v: v is not None and isinstance(v, (int, float)) and 0 <= v <= dur
            if num(ch.get("od")) and ch["od"] > 0.05:
                opts.append(f"od={float(ch['od']):.2f}")
            if num(ch.get("do")) and ch["do"] < dur - 0.05:
                opts.append(f"do={float(ch['do']):.2f}")
            for ab in ch.get("wytnij") or []:
                try:
                    a, b = float(ab[0]), float(ab[1])
                except Exception:
                    continue
                if 0 <= a < b <= dur:
                    opts.append(f"wytnij={a:.2f}-{b:.2f}")
            changed += 1
        out.append(" ".join([shlex.quote(r["clip"])] + ([shlex.quote(r["card"])] if r["card"] else []) + opts))
    if not changed:
        return JSONResponse({"error": "AI nie znalazło nic do zmiany. Napisz dokładniej, np. który klip i co się powtarza."}, status_code=400)
    if len(out) <= 2:
        return JSONResponse({"error": "Po zmianach nie zostałby żaden klip."}, status_code=400)
    try:   # kopia cięć sprzed poprawki – „Cofnij poprawkę” w centrum je przywraca
        if (day / "kolejnosc.txt").exists():
            shutil.copy2(day / "kolejnosc.txt", day / "kolejnosc_przed_poprawka.txt")
    except Exception:
        pass
    (day / "kolejnosc.txt").write_text("\n".join(out) + "\n", encoding="utf-8")
    hist = []
    try:
        hist = json.loads((d / "uwagi.json").read_text())
    except Exception:
        pass
    hist.append({"at": datetime.now(TZ).isoformat(timespec="seconds"), "uwaga": comment, "opis": str(ans.get("opis", ""))[:300]})
    (d / "uwagi.json").write_text(json.dumps(hist, ensure_ascii=False))
    cur = _mz_status(d)
    (d / "status.json").write_text(json.dumps({k: v for k, v in cur.items() if k in ("date", "src")} | {"state": "idle"}, ensure_ascii=False))
    st = montaz_start(jid)
    if isinstance(st, dict):
        st["fix"] = hist[-1]["opis"]
    return st


@app.post("/api/montaz/{jid}/title")
async def montaz_title(jid: str, req: Request):
    d = _mz_job(jid)
    title = [str(x).strip()[:60] for x in ((await req.json()).get("title") or []) if str(x).strip()][:4]
    if title:
        (d / "title.json").write_text(json.dumps(title, ensure_ascii=False))
    return {"ok": True}


@app.get("/api/montaz/{jid}")
def montaz_get(jid: str):
    return _mz_status(_mz_job(jid))


@app.get("/api/montaz/{jid}/film")
def montaz_film(jid: str, dl: int = 0):
    d = _mz_job(jid)
    st = _mz_status(d)
    f = d / "gotowe" / str(st.get("film", ""))
    if st.get("state") != "done" or not f.is_file():
        raise HTTPException(404)
    return FileResponse(f, media_type="video/mp4", filename=f.name if dl else None)


# ---------- aktualizacja aplikacji z telefonu ----------
SRC_DIR = HERE.parent
UPD_LOG = ROOT / "update.log"
UPD_UNIT = "dz-selfupdate"


def _git(*a):
    try:
        return subprocess.run(["git", "-C", str(SRC_DIR), *a], capture_output=True, text=True, timeout=20).stdout.strip()
    except Exception:
        return ""


def _upd_running():
    try:
        return subprocess.run(["systemctl", "is-active", "--quiet", UPD_UNIT], timeout=10).returncode == 0
    except Exception:
        return False


@app.get("/api/update/status")
async def update_status():
    cur = {"sha": _git("rev-parse", "HEAD"), "msg": _git("log", "-1", "--format=%s"), "date": _git("log", "-1", "--format=%cI")}
    latest = None
    try:
        async with httpx.AsyncClient(timeout=10) as c:
            r = await c.get("https://api.github.com/repos/stnczvk/garmin-steps/commits/dziennik-app",
                            headers={"Accept": "application/vnd.github+json", "User-Agent": "dziennik"})
            if r.status_code == 200:
                j = r.json()
                latest = {"sha": j["sha"], "msg": j["commit"]["message"].split("\n")[0], "date": j["commit"]["committer"]["date"]}
    except Exception:
        pass
    tail = ""
    try:
        tail = "\n".join(UPD_LOG.read_text(errors="replace").splitlines()[-6:])
    except Exception:
        pass
    return {"current": cur, "latest": latest, "running": _upd_running(),
            "last_run": kv_get("upd_at"), "log": re.sub(r"\x1b\[[0-9;]*m", "", tail)}


@app.post("/api/update")
def update_run():
    if _upd_running():
        return {"ok": True, "text": "Aktualizacja już trwa."}
    subprocess.run(["systemctl", "reset-failed", UPD_UNIT], capture_output=True, timeout=10)
    # systemd-run: aktualizacja działa poza usługą dziennika, więc przeżyje jej restart
    r = subprocess.run(["systemd-run", "--unit", UPD_UNIT, "--collect", "/bin/bash", "-c",
                        f"/usr/local/bin/dz-update > {UPD_LOG} 2>&1 < /dev/null"], capture_output=True, text=True, timeout=20)
    if r.returncode != 0:
        return JSONResponse({"error": "Nie udało się uruchomić aktualizacji: " + (r.stderr or r.stdout)[:200]}, status_code=500)
    kv_set("upd_at", datetime.now(TZ).isoformat(timespec="seconds"))
    return {"ok": True, "text": "Aktualizacja ruszyła."}


@app.post("/api/hook/weight")
async def hook_weight(req: Request, key: str = ""):
    if not key_ok(key):
        return JSONResponse({"error": "zły klucz"}, status_code=403)
    raw = (await req.body()).decode("utf-8", "replace")
    try:
        body = json.loads(raw) if raw.strip().startswith("{") else {"kg": raw}
    except Exception:
        body = {"kg": raw}
    val = body.get("kg", body.get("value", body.get("waga", "")))
    m = re.search(r"\d+(?:[.,]\d+)?", str(val))
    kg = float(m.group(0).replace(",", ".")) if m else 0
    if not 20 <= kg <= 400:
        return JSONResponse({"error": f"Nie rozpoznałem wagi w: {str(val)[:60]}"}, status_code=400)
    kg = round(kg, 1)
    d = str(body.get("date", ""))[:10]
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", d):
        d = datetime.now(TZ).date().isoformat()
    cur = get_doc("activity/" + d) or {"steps": None, "cardio": []}
    if cur.get("bw") != kg:
        put_doc("activity/" + d, {**cur, "bw": kg, "bwSrc": "xiaomi"})
    kv_set("hook_last", json.dumps({"at": datetime.now(TZ).isoformat(timespec="seconds"), "kg": kg, "date": d}))
    return {"ok": True, "text": f"Zapisano wagę {str(kg).replace('.', ',')} kg ({d})"}


# ---------- powiadomienia (Web Push) i przypomnienia ----------
_con.execute("CREATE TABLE IF NOT EXISTS push_subs(endpoint TEXT PRIMARY KEY, sub TEXT, created REAL, agent TEXT)")
_con.execute("CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT)")
VAPID_PEM = ROOT / "vapid.pem"
DOMAIN = os.environ.get("DZ_DOMAIN", "localhost")


def kv_get(k):
    r = _con.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
    return r[0] if r else None


def kv_set(k, v):
    _con.execute("INSERT INTO kv VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, v))


def vapid_public():
    from py_vapid import Vapid02
    from cryptography.hazmat.primitives import serialization
    if not VAPID_PEM.exists():
        v = Vapid02()
        v.generate_keys()
        v.save_key(str(VAPID_PEM))
        os.chmod(VAPID_PEM, 0o600)
    v = Vapid02.from_file(str(VAPID_PEM))
    raw = v.public_key.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def send_push(title, body, tag="dziennik", url="/"):
    try:
        from pywebpush import webpush, WebPushException
    except Exception:
        return 0
    n = 0
    for ep, sub in _con.execute("SELECT endpoint, sub FROM push_subs").fetchall():
        try:
            webpush(subscription_info=json.loads(sub), data=json.dumps({"title": title, "body": body, "tag": tag, "url": url}, ensure_ascii=False),
                    vapid_private_key=str(VAPID_PEM), vapid_claims={"sub": "https://" + DOMAIN}, ttl=6 * 3600)
            n += 1
        except WebPushException as e:
            if e.response is not None and e.response.status_code in (404, 410):
                _con.execute("DELETE FROM push_subs WHERE endpoint=?", (ep,))
        except Exception:
            pass
    return n


@app.get("/api/push/key")
def push_key():
    return {"key": vapid_public()}


@app.post("/api/push/subscribe")
async def push_sub(req: Request):
    sub = await req.json()
    ep = sub.get("endpoint", "")
    if not ep.startswith("https://"):
        raise HTTPException(400, "bad subscription")
    _con.execute("INSERT INTO push_subs VALUES(?,?,?,?) ON CONFLICT(endpoint) DO UPDATE SET sub=excluded.sub",
                 (ep, json.dumps(sub), time.time(), req.headers.get("user-agent", "")[:200]))
    return {"ok": True, "devices": _con.execute("SELECT COUNT(*) FROM push_subs").fetchone()[0]}


@app.post("/api/push/unsubscribe")
async def push_unsub(req: Request):
    sub = await req.json()
    _con.execute("DELETE FROM push_subs WHERE endpoint=?", (sub.get("endpoint", ""),))
    return {"ok": True}


@app.post("/api/push/test")
def push_test():
    n = send_push("Dziennik treningowy", "✅ Powiadomienia działają. Tak będą wyglądać przypomnienia.", "test")
    return {"sent": n}


def _rem():
    return {"evening": True, "morning": True, "meals": True, **(get_doc("settings/reminders") or {})}


def _plateau_msg(today):
    t = get_doc("settings/targets") or {}
    if t.get("plateauSnooze") and t["plateauSnooze"] > today.isoformat():
        return None
    mode = (get_doc("settings/mode") or {}).get("mode", "red")
    start = today - timedelta(days=21)
    pts = []
    for p, d in _con.execute("SELECT path,data FROM docs WHERE coll='activity' AND data IS NOT NULL").fetchall():
        day = p.split("/")[1]
        v = (json.loads(d) or {}).get("bw")
        if v and start.isoformat() <= day <= today.isoformat():
            pts.append((day, float(v)))
    pts.sort()
    if len(pts) < 4 or (datetime.fromisoformat(pts[-1][0]) - datetime.fromisoformat(pts[0][0])).days < 14:
        return None
    d0 = datetime.fromisoformat(pts[0][0]) + timedelta(days=7)
    d1 = datetime.fromisoformat(pts[-1][0]) - timedelta(days=7)
    first = [v for d, v in pts if datetime.fromisoformat(d) < d0]
    last = [v for d, v in pts if datetime.fromisoformat(d) > d1]
    if not first or not last:
        return None
    a, b = sum(first) / len(first), sum(last) / len(last)
    if mode == "masa":
        stalled = b - a < 0.2
    else:
        if t.get("goalBw") and b <= float(t["goalBw"]) + 0.2:
            return None
        stalled = a - b < 0.2
    return "⚖️ Waga stoi od ~3 tygodni – zajrzyj do zakładki Jedzenie, jest propozycja zmiany." if stalled else None


def morning_check(now):
    today = now.date()
    y = (today - timedelta(days=1)).isoformat()
    r = _rem()
    parts = []
    if r.get("morning"):
        if not ((get_doc("activity/" + y) or {}).get("steps") or 0) > 0:
            parts.append("kroki z Garmina nie wczytały się za wczoraj – wpisz je ręcznie")
        if r.get("meals") and not (get_doc("food/" + y) or {}).get("items"):
            parts.append("brakuje posiłków z wczoraj")
    j = ", ".join(parts)
    msg = ("🔔 " + j[:1].upper() + j[1:] + ".") if parts else ""
    if r.get("morning") and today.isoweekday() == 1:
        pm = _plateau_msg(today)
        if pm:
            msg = (msg + " " + pm).strip()
    put_doc("settings/remindlog_morning", {"at": now.isoformat(timespec="seconds"), "result": msg or "OK"})
    if msg:
        send_push("Dziennik – poranne przypomnienie", msg, "morning")


def evening_check(now):
    r = _rem()
    msg = ""
    if r.get("evening") and r.get("meals") and not (get_doc("food/" + now.date().isoformat()) or {}).get("items"):
        msg = "🔔 Nie ma dziś jeszcze żadnego posiłku w Dzienniku – dodaj produkty albo wrzuć screen z Fitatu."
    put_doc("settings/remindlog_evening", {"at": now.isoformat(timespec="seconds"), "result": msg or "OK"})
    if msg:
        send_push("Dziennik – wieczorne przypomnienie", msg, "evening")


def workout_check():
    w = get_doc("settings/workout") or {}
    st = w.get("start")
    if not st:
        return
    mins = (time.time() * 1000 - float(st)) / 60000
    if mins > 360:
        put_doc("settings/workout", {**w, "start": None, "at": int(time.time() * 1000)})
        return
    n = int(w.get("notified") or 0)
    if (n == 0 and mins >= 100) or (n == 1 and mins >= 160):
        put_doc("settings/workout", {**w, "notified": n + 1})
        send_push("Dziennik – trening", f"🏋️ Trening trwa już {int(mins // 60)} h {int(mins % 60)} min – skończyłeś? Zapisz trening albo anuluj stoper.", "workout")


def _hm(v, default):
    try:
        a, b = str(v).split(":")
        return int(a) * 60 + int(b)
    except Exception:
        return default


def scheduler():
    while True:
        try:
            now = datetime.now(TZ)
            day = now.date().isoformat()
            r = _rem()
            nm = now.hour * 60 + now.minute
            mt, et = _hm(r.get("morningAt"), 8 * 60), _hm(r.get("eveningAt"), 21 * 60 + 30)
            if mt <= nm <= mt + 60 and kv_get("morning") != day:
                kv_set("morning", day)
                morning_check(now)
            if et <= nm <= et + 60 and kv_get("evening") != day:
                kv_set("evening", day)
                evening_check(now)
            if now.day == 1 and now.hour == 4 and kv_get("foodbuild") != now.strftime("%Y-%m"):
                kv_set("foodbuild", now.strftime("%Y-%m"))
                subprocess.Popen(["nice", "-n", "15", sys.executable, str(HERE / "food_build.py"), str(FOOD_DIR)],
                                 stdout=open(ROOT / "food_build.log", "a"), stderr=subprocess.STDOUT)
            workout_check()
            # sen: co godzinę między 7 a 13, dopóki nie ma dzisiejszej nocy (raz o 13 także odśwież dzisiejszą)
            if 7 <= now.hour <= 13 and now.minute == 25 and (not get_doc("sleep/" + day) or now.hour == 13):
                threading.Thread(target=sleep_sync, kwargs={"force_today": now.hour == 13}, daemon=True).start()
            if now.hour == 3 and kv_get("backup") != day:
                kv_set("backup", day)
                bd = ROOT / "backups"; bd.mkdir(exist_ok=True)
                _con.execute("VACUUM INTO ?", (str(bd / f"dziennik-{day}.db"),))
                for old in sorted(bd.glob("dziennik-*.db"))[:-14]:
                    old.unlink()
        except Exception as e:
            print("scheduler error", e, flush=True)
        time.sleep(60)


threading.Thread(target=scheduler, daemon=True).start()


# ---------- pliki ----------
for sub in ("food-bc", "food-sx"):
    if (FOOD_DIR / sub).is_dir():
        app.mount("/" + sub, StaticFiles(directory=FOOD_DIR / sub), name=sub)


@app.get("/{name}")
def top_file(name: str):
    if name in ("food-pl.json", "food-gen.json") and (FOOD_DIR / name).is_file():
        return FileResponse(FOOD_DIR / name)
    p = HERE / "web" / name
    if p.is_file() and p.resolve().parent == (HERE / "web").resolve():
        return FileResponse(p)
    raise HTTPException(404)


app.mount("/ocrlib", StaticFiles(directory=HERE / "web" / "ocrlib"), name="ocrlib")


@app.get("/")
def index():
    return FileResponse(HERE / "web" / "index.html")
