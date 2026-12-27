"""Zakładka „Treści”: kalendarz miesięczny (pomysły + posty z planera + opublikowane), przeciąganie między dniami,
karty pomysłów z AI (hook, plan ujęć, CTA) i wyniki postów względem Twojej normy (mediana wyświetleń konta)."""
import os, secrets, statistics, threading, time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Request

from social import _read, _write
from planer import TZ, plan, save as plan_save, _lock as plan_lock

router = APIRouter()
F = "pomysly.json"
STAGES = ["pomysl", "nagrane", "zmontowane", "zaplanowane", "opublikowane"]
FIELDS = ("title", "day", "stage", "format", "length", "hook", "script", "cta", "caption", "notes", "pid", "hour")
_lk = threading.RLock()


def _ideas():
    return _read(F, [])


def _ts(p):
    t = (p.get("ts") or "").replace("Z", "+00:00")
    if len(t) > 5 and t[-5] in "+-" and t[-3] != ":":
        t = t[:-2] + ":" + t[-2:]
    try:
        return datetime.fromisoformat(t).timestamp()
    except Exception:
        return None


def results():
    """Opublikowane posty z kont prywatnych + ile razy lepiej/gorzej od normy konta."""
    out = []
    for k, a in (_read("cache.json", {}).get("accounts") or {}).items():
        if a.get("group") != "prywatne":
            continue
        posts = [p for p in (a.get("posts") or []) if _ts(p) and not p.get("private")]
        now = time.time()
        old = [p.get("views") or 0 for p in posts if now - _ts(p) > 2 * 86400 and p.get("views") and not p.get("scheduled")]
        med = statistics.median(old) if len(old) >= 3 else 0
        for p in posts:
            t = _ts(p)
            v = p.get("views") or 0
            out.append({"id": p["id"], "key": k, "platform": a.get("platform"), "acc": a.get("name"), "title": p.get("title") or "",
                        "t": t, "views": v, "likes": p.get("likes") or 0, "comments": p.get("comments") or 0,
                        "thumb": p.get("thumb") or "", "url": p.get("url") or "", "norm": int(med),
                        "scheduled": bool(p.get("scheduled")) or t > now,
                        "rel": round(v / med, 2) if med and t <= now else None, "fresh": now - t < 2 * 86400})
    return sorted(out, key=lambda x: -x["t"])


def _stage_from(it):
    return {"draft": "zmontowane", "approved": "zaplanowane", "publishing": "zaplanowane",
            "published": "opublikowane", "error": "zaplanowane"}.get(it.get("status"))


@router.get("/api/tresci")
def api_get(month: str = "", group: str = ""):
    try:
        m0 = datetime.strptime(month, "%Y-%m").replace(tzinfo=TZ)
    except ValueError:
        m0 = datetime.now(TZ).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    a = (m0 - timedelta(days=7)).timestamp()
    b = (m0 + timedelta(days=45)).timestamp()
    strimy = group == "strimy"   # ten sam kalendarz miesięczny dla kanału Strimy w Pigułce (zakładka Klipping → Kalendarz)
    cel = group or "prywatne"   # główny kalendarz = tylko Twoje prywatne konta (kanały faceless mają swoją zakładkę)
    P = {x["id"]: x for x in plan() if (x.get("group") or "prywatne") == cel}
    R = [] if strimy else results()
    rid = {r["id"]: r for r in R}
    posts, used = [], set()
    for x in P.values():
        if x["status"] == "skipped" or not (a <= x["when"] <= b):
            continue
        ids = [v.get("id") for v in (x.get("results") or {}).values() if v.get("ok") and v.get("id")]
        used.update(ids)
        st = [rid[i] for i in ids if i in rid]
        posts.append({"id": x["id"], "src": "plan", "t": x.get("done_at") if x["status"] == "published" else x["when"],
                      "label": x.get("label"), "status": x["status"], "kind": x.get("kind"), "platforms": x.get("platforms"),
                      "thumb": f"/api/planer/{x['id']}/thumb",
                      "video": f"/api/planer/{x['id']}/preview" if x.get("kind") == "film" else "",
                      "rel": max((s["rel"] for s in st if s["rel"]), default=None), "views": sum(s["views"] for s in st) or None,
                      "movable": x["status"] in ("draft", "approved", "error"),
                      "caption": x.get("caption") or "", "yt_title": x.get("yt_title") or "", "tiktok": x.get("tiktok") or "",
                      "step": x.get("step") or "", "n_files": len(x.get("files") or []),
                      "series": x.get("series") or "", "psrc": x.get("src") or "",
                      "file_ok": bool(x.get("kind") == "film" and x.get("file") and os.path.isfile(x["file"]))})
    for r in R:
        if r["id"] in used or not (a <= r["t"] <= b):
            continue
        posts.append({"id": r["id"], "src": "pub", "t": r["t"], "label": r["title"] or "(bez opisu)",
                      "status": "approved" if r["scheduled"] else "published", "ext": r["scheduled"],
                      "key": r["key"],
                      "platforms": [r["platform"]], "thumb": r["thumb"], "url": r["url"], "rel": r["rel"],
                      "views": r["views"], "fresh": r["fresh"],
                      "movable": r["scheduled"] and r["platform"] == "youtube"})
    I = _ideas()
    for i in I:
        if i.get("pid") in P:
            i["stage"] = _stage_from(P[i["pid"]]) or i.get("stage")
            i["pwhen"] = P[i["pid"]]["when"]
    free = [{"id": x["id"], "label": x.get("label"), "when": x["when"]} for x in P.values()
            if x["status"] in ("draft", "approved") and not any(i.get("pid") == x["id"] for i in I)]
    return {"month": m0.strftime("%Y-%m"), "ideas": I, "posts": posts, "free": free,
            "results": [r for r in R if not r["scheduled"]][:40]}


@router.post("/api/tresci/idea")
async def api_idea(req: Request):
    b = await req.json()
    with _lk:
        I = _ideas()
        it = next((i for i in I if i["id"] == b.get("id")), None)
        if not it:
            if not str(b.get("title", "")).strip():
                return {"ok": False, "error": "Wpisz tytuł."}
            it = {"id": secrets.token_hex(4), "stage": "pomysl", "created": time.time()}
            I.append(it)
        for k in FIELDS:
            if k in b:
                v = b[k]
                it[k] = (str(v)[:4000] if v is not None else None)
        if it.get("stage") not in STAGES:
            it["stage"] = "pomysl"
        _write(F, I[-300:])
    return {"ok": True, "idea": it}


@router.post("/api/tresci/idea/{iid}/delete")
def api_del(iid: str):
    with _lk:
        _write(F, [i for i in _ideas() if i["id"] != iid])
    return {"ok": True}


@router.post("/api/tresci/move")
async def api_move(req: Request):
    b = await req.json()
    day = b.get("day")  # "YYYY-MM-DD" albo null (bank pomysłów)
    if b.get("kind") == "idea":
        with _lk:
            I = _ideas()
            for i in I:
                if i["id"] == b.get("id"):
                    i["day"] = day
            _write(F, I)
        return {"ok": True}
    if not day:
        return {"ok": False, "error": "Post musi mieć dzień."}
    if b.get("kind") == "yt":
        return _move_yt(b.get("id"), day)
    with plan_lock:
        P = plan()
        it = next((x for x in P if x["id"] == b.get("id")), None)
        if not it or it["status"] not in ("draft", "approved", "error"):
            return {"ok": False, "error": "Tego posta nie da się przesunąć."}
        old = datetime.fromtimestamp(it["when"], TZ)
        y, mo, d = map(int, day.split("-"))
        new = old.replace(year=y, month=mo, day=d)
        if new.timestamp() < time.time() + 300:
            return {"ok": False, "error": "To już minęło – wybierz późniejszy dzień."}
        it["when"] = new.timestamp()
        it["zmiana"] = time.time()   # świeżo przesunięty – publikacja najwcześniej za 3 min (czas na pomyłkę)
        if it["status"] == "error":
            it["status"] = "approved"
        plan_save(P)
    return {"ok": True}


@router.post("/api/tresci/idea/{iid}/ai")
def api_ai(iid: str):
    from agency import ai_ready, claude, as_json
    if not ai_ready():
        return {"ok": False, "error": "AI niedostępne"}
    it = next((i for i in _ideas() if i["id"] == iid), None)
    if not it:
        return {"ok": False, "error": "nie ma"}
    R = [r for r in results() if r["rel"] and not r["fresh"]]
    top = sorted(R, key=lambda r: -r["rel"])[:6]
    low = sorted(R, key=lambda r: r["rel"])[:3]
    ctx = "\n".join(f"- {r['rel']}× normy ({r['platform']}): {r['title'][:90]}" for r in top) or "- brak danych"
    ctx_low = "\n".join(f"- {r['rel']}× normy ({r['platform']}): {r['title'][:90]}" for r in low) or "- brak danych"
    p = ("Jesteś strategiem krótkich filmów (Reels/Shorts/TikTok) dla Bartłomieja – polski twórca lifestyle: siłownia, "
         "jedzenie/redukcja, codzienne vlogi (seria Daily WNBF), od listopada tygodniowy vlog na YT + klipy promujące.\n"
         f"POMYSŁ: {it.get('title')}\nNOTATKI: {it.get('notes') or '-'}\nFORMAT (jeśli podany): {it.get('format') or '-'}\n\n"
         f"Jego posty, które poszły NAJLEPIEJ względem normy:\n{ctx}\nNajsłabsze:\n{ctx_low}\n\n"
         "Wyciągnij wnioski z tych danych (jakie tematy/hooki działają) i rozpisz pomysł. Zasady hooka: pierwsze 1-2 s, "
         "konkret, ciekawość albo wynik, bez „hej, dzisiaj…”. Wszystko po polsku, naturalnym językiem, bez emotek w hooku. "
         "Opis pisz jak człowiek: bez myślników (– —) jako przerywników, krótkie proste zdania.\n"
         "Zwróć TYLKO JSON: {\"hook\": \"co mówi/pokazuje w pierwszych 2 s + napis na ekranie\", "
         "\"hooks_alt\": [\"2 inne warianty hooka\"], \"script\": \"plan ujęć w punktach (5-8 linijek, każda od '- ')\", "
         "\"cta\": \"jedno zdanie CTA na koniec\", \"format\": \"np. vlog z napisami / talking head / przepis POV\", "
         "\"length\": \"sugerowana długość w s\", \"caption\": \"opis posta 2-3 zdania + 3-5 hashtagów\", "
         "\"why\": \"1 zdanie: dlaczego to powinno zadziałać, odwołaj się do jego danych\"}")
    try:
        r = as_json(claude(p, max_tokens=1400)) or {}
    except Exception as e:
        return {"ok": False, "error": str(e)[:120]}
    if not r.get("hook"):
        return {"ok": False, "error": "AI nie zwróciło wyniku – spróbuj jeszcze raz"}
    alt = r.get("hooks_alt") or []
    with _lk:
        I = _ideas()
        it = next((i for i in I if i["id"] == iid), None)
        from montaz import human
        it.update(hook=r["hook"], script=r.get("script", ""), cta=r.get("cta", ""), caption=human(r.get("caption", "")),
                  format=it.get("format") or r.get("format", ""), length=it.get("length") or str(r.get("length", "")),
                  hooks_alt=alt[:3], why=r.get("why", ""))
        _write(F, I)
    return {"ok": True, "idea": it}


def _move_yt(vid, day):
    """Film zaplanowany w YT Studio: zmiana status.publishAt (ta sama godzina, inny dzień)."""
    import httpx
    from social import _accounts, _google_access
    C = _read("cache.json", {})
    for k, a in (C.get("accounts") or {}).items():
        p = next((x for x in (a.get("posts") or []) if x.get("id") == vid), None)
        if p:
            break
    else:
        return {"ok": False, "error": "Nie znalazłem filmu – odśwież statystyki."}
    acc = _accounts().get(k)
    if not acc:
        return {"ok": False, "error": "Kanał YouTube nie jest połączony."}
    old = datetime.fromtimestamp(_ts(p), TZ)
    y, mo, d = map(int, day.split("-"))
    new = old.replace(year=y, month=mo, day=d)
    if new.timestamp() < time.time() + 900:
        return {"ok": False, "error": "To już minęło – wybierz późniejszy dzień."}
    iso = new.astimezone(ZoneInfo("UTC")).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    try:
        h = {"Authorization": f"Bearer {_google_access(acc)}"}
        api = "https://www.googleapis.com/youtube/v3/videos"
        cur = httpx.get(api, params={"part": "status", "id": vid}, headers=h, timeout=30).json().get("items", [])
        if not cur:
            return {"ok": False, "error": "YouTube nie widzi tego filmu."}
        st = cur[0]["status"]
        if st.get("privacyStatus") != "private" or not st.get("publishAt"):
            return {"ok": False, "error": "Ten film już jest opublikowany."}
        body = {"id": vid, "status": {"privacyStatus": "private", "publishAt": iso,
                                      "selfDeclaredMadeForKids": st.get("selfDeclaredMadeForKids", False),
                                      "embeddable": st.get("embeddable", True), "license": st.get("license", "youtube"),
                                      "publicStatsViewable": st.get("publicStatsViewable", True)}}
        r = httpx.put(api, params={"part": "status"}, json=body, headers=h, timeout=30)
        if r.status_code >= 300:
            return {"ok": False, "error": "YouTube: " + r.text[:160]}
    except Exception as e:
        return {"ok": False, "error": f"YouTube: {str(e)[:140]}"}
    p["ts"], p["date"] = iso, iso[:10]
    _write("cache.json", C)
    return {"ok": True}


# ---------- najlepsze godziny publikacji (z Twoich postów) ----------
_KUB = [(6, 9), (9, 11), (11, 13), (13, 15), (15, 17), (17, 19), (19, 21), (21, 24)]


def _godziny(platform=""):
    import statistics as st
    acc = _read("cache.json", {}).get("accounts") or {}
    teraz = time.time()
    P = []
    for a in acc.values():
        if a.get("group", "prywatne") != "prywatne" or a.get("platform") == "facebook":
            continue
        if platform and a.get("platform") != platform:
            continue
        posty = []
        for p in a.get("posts") or []:
            try:
                d = datetime.fromisoformat(__import__("re").sub(r"([+-]\d\d)(\d\d)$", r"\1:\2", str(p.get("ts") or "").replace("Z", "+00:00")))
                if d.tzinfo is None:
                    continue
            except Exception:
                continue
            wiek = teraz - d.timestamp()
            if 2 * 86400 <= wiek <= 120 * 86400 and p.get("views") is not None:   # świeże posty jeszcze rosną – pomijamy
                posty.append((d.astimezone(TZ), p["views"]))
        if len(posty) < 5:
            continue
        med = st.median(v for _, v in posty) or 1
        P += [(d, v / med) for d, v in posty]
    if len(P) < 8:
        return {"ok": False, "postow": len(P), "error": "Za mało postów z godziną publikacji (potrzeba co najmniej 8 starszych niż 2 dni)."}
    siatka = []
    for wd in range(7):
        rz = []
        for a, b in _KUB:
            x = [r for d, r in P if d.weekday() == wd and (a <= d.hour < b or (b == 24 and d.hour < 6 and a == 21))]
            rz.append({"n": len(x), "rel": round(st.median(x), 2) if x else None})
        siatka.append(rz)
    ogol = st.median(r for _, r in P)
    godz = {}
    for d, r in P:
        godz.setdefault(d.hour, []).append(r)
    kand = [(h, st.median(x), len(x)) for h, x in godz.items() if len(x) >= 5]
    naj = max(kand, key=lambda k: k[1]) if kand else None
    return {"ok": True, "postow": len(P), "kubelki": [f"{a}–{b if b < 24 else 24}" for a, b in _KUB], "siatka": siatka,
            "najlepsza": ({"godzina": f"{naj[0]:02d}:00", "plus": round((naj[1] / ogol - 1) * 100), "postow": naj[2], "malo": naj[2] < 10} if naj else None),
            "godziny": sorted([{"h": h, "rel": round(m, 2), "n": n} for h, m, n in kand], key=lambda k: k["h"])}


@router.get("/api/tresci/godziny")
def api_godziny(platform: str = ""):
    return _godziny(platform)


# ---------- tydzień ułożony za Ciebie: pomysły z banku → dni tygodnia w najlepsze godziny ----------
def _uloz():
    from planer import cfg
    teraz = datetime.now(TZ)
    dni = [(teraz + timedelta(days=k)).strftime("%Y-%m-%d") for k in range(1, 8)]
    I = _ideas()
    bank = [i for i in I if not i.get("day") and i.get("stage", "pomysl") == "pomysl" and str(i.get("title", "")).strip()]
    bank.sort(key=lambda i: (0 if "widz" in str(i.get("format") or "") else 1, i.get("created", 0)))
    zajete = {i["day"] for i in I if i.get("day") in dni}
    kolej = [dni[k] for k in (0, 2, 4, 1, 3, 5, 6) if dni[k] not in zajete]   # co drugi dzień, potem luki
    g = _godziny()
    best = (g.get("najlepsza") or {}).get("godzina") if g.get("ok") else None
    seria = cfg()["hours"].get("jedzenie", "17:00")
    def h(x):
        return int(x.split(":")[0])
    godz = best if best and abs(h(best) - h(seria)) >= 2 else "13:00"
    D = ["pon", "wt", "śr", "czw", "pt", "sob", "nd"]
    out = []
    for i, d in zip(bank, kolej):
        out.append({"id": i["id"], "title": i["title"], "day": d, "hour": godz, "dzien": D[datetime.strptime(d, "%Y-%m-%d").weekday()] + " " + d[8:10] + "." + d[5:7],
                    "widz": "widz" in str(i.get("format") or "")})
    return {"propozycje": out, "godzina": godz, "z_danych": bool(best), "w_banku": len(bank), "wolnych_dni": len(kolej)}


@router.get("/api/tresci/uloz-tydzien")
def api_uloz():
    return _uloz()


@router.post("/api/tresci/uloz-tydzien")
async def api_uloz_zapisz(req: Request):
    b = await req.json()
    zmiany = {x["id"]: x for x in (b.get("propozycje") or []) if x.get("id") and x.get("day")}
    with _lk:
        I = _ideas()
        n = 0
        for i in I:
            x = zmiany.get(i["id"])
            if x and not i.get("day"):
                i["day"], i["hour"] = str(x["day"])[:10], str(x.get("hour") or "")[:5]
                n += 1
        _write(F, I[-300:])
    return {"ok": True, "zapisane": n}
