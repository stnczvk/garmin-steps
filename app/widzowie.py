"""Widzowie: bank wyzwań z komentarzy (Instagram, YouTube i TikTok prywatnych kont) i porównanie typów hooków po wynikach postów.
TikTok: komentarze przez yt-dlp (oficjalne API ich nie daje), tylko pod filmami z wyzwaniami, w których przybyło komentarzy."""
import json, re, threading, time, uuid

import httpx
from fastapi import APIRouter, Request

from social import _read, _write, _accounts, _ig_token, _google_access, IG, _tiktok

router = APIRouter()
_lock = threading.Lock()

# Filmy z wyzwaniami jedzeniowymi (nie codzienne „dzień N”): tylko pod nimi szukamy pomysłów od widzów
_DAILY = re.compile(r"^\s*(100 dni na masie|masa dzie|redukcja dzie|daily jedzenie|dzie[nń] \d)", re.I)
_WYZW = re.compile(r"wyzwan|challenge|cheat|zjad|zje[sś][ćc]|zjem|7 days|drwal|burger|kebab|pizza|xxl|mcdonald|kfc|pasibus|\bvs\b|odpowiada|napiszcie|przek[aą]sk|nażar|naza?r", re.I)


def _wyzwanie_post(t):
    t = t or ""
    return bool(t) and not _DAILY.search(t) and bool(_WYZW.search(t))


# ---------------------------------------------------------------- bank wyzwań z komentarzy
def _komentarze_ig(key, acc, seen):
    tok = _ig_token(key, acc)
    posty = (_read("cache.json", {}).get("accounts", {}).get(key) or {}).get("posts") or []
    out = []
    for p in [p for p in posty[:60] if _wyzwanie_post(p.get("title"))][:20]:
        try:
            r = httpx.get(f"{IG}/{p['id']}/comments", params={"fields": "id,text,like_count,username,timestamp", "access_token": tok},
                          timeout=30).json()
        except Exception:
            continue
        for c in r.get("data") or []:
            if c["id"] in seen or c.get("username") == acc.get("name", "").lstrip("@"):
                continue
            out.append({"id": c["id"], "tekst": c.get("text", ""), "lajki": c.get("like_count", 0), "autor": c.get("username"),
                        "platforma": "instagram", "post": p.get("url"), "post_tytul": p.get("title")})
    return out


def _komentarze_yt(acc, seen):
    tok = _google_access(acc)
    r = httpx.get("https://www.googleapis.com/youtube/v3/commentThreads", headers={"Authorization": f"Bearer {tok}"}, timeout=30,
                  params={"part": "snippet", "allThreadsRelatedToChannelId": acc["channel_id"], "maxResults": 100, "order": "time"}).json()
    tyt = {}
    for a in (_read("cache.json", {}).get("accounts") or {}).values():
        if a.get("platform") == "youtube":
            for p in a.get("posts") or []:
                m = re.search(r"(?:youtu\.be/|v=|shorts/)([\w-]{11})", p.get("url") or "")
                if m:
                    tyt[m.group(1)] = p.get("title")
    out = []
    for t in r.get("items") or []:
        s = t["snippet"]["topLevelComment"]["snippet"]
        vid = t["snippet"].get("videoId", "")
        if not _wyzwanie_post(tyt.get(vid)):
            continue
        if t["id"] in seen or s.get("authorChannelId", {}).get("value") == acc["channel_id"]:
            continue
        out.append({"id": t["id"], "tekst": s.get("textOriginal", ""), "lajki": s.get("likeCount", 0), "autor": s.get("authorDisplayName"),
                    "platforma": "youtube", "post": f"https://youtu.be/{vid}", "post_tytul": tyt.get(vid)})
    return out


def _komentarze_tt(key, acc, seen, bledy):
    posty = (_read("cache.json", {}).get("accounts", {}).get(key) or {}).get("posts") or []
    ile = _read("widzowie_tt.json", {})   # ile komentarzy miał film przy ostatnim sprawdzeniu – bez zmian = nie pobieramy
    ja = (acc.get("name") or "").lstrip("@").lower()
    out = []
    import yt_dlp
    opts = {"quiet": True, "no_warnings": True, "skip_download": True, "getcomments": True, "socket_timeout": 30}
    # propozycje padają też pod daily – bierzemy filmy z nowymi komentarzami, najpierw wyzwania, potem te z największym przyrostem
    kan = [p for p in posty[:40] if (p.get("comments") or 0) > ile.get(str(p.get("id")), 0)]
    kan.sort(key=lambda p: (not _wyzwanie_post(p.get("title")), -((p.get("comments") or 0) - ile.get(str(p.get("id")), 0))))
    for p in kan[:8]:
        try:
            with yt_dlp.YoutubeDL(opts) as y:
                info = y.extract_info(p["url"], download=False) or {}
        except Exception as e:
            bledy.append(f"TikTok {p.get('id')}: {str(e)[:100]}")
            continue
        kom = info.get("comments") or []
        if not kom:   # yt-dlp bez komentarzy → publiczne API strony TikToka (to samo, z którego korzysta przeglądarka)
            try:
                from social import _UA
                r = httpx.get("https://www.tiktok.com/api/comment/list/", timeout=30, headers={"User-Agent": _UA, "Referer": p["url"]},
                              params={"aweme_id": str(p.get("id")), "count": 50, "cursor": 0, "aid": 1988})
                js = r.json() if r.text.strip() else {}
                kom = [{"id": c.get("cid"), "text": c.get("text"), "like_count": c.get("digg_count"),
                        "author": (c.get("user") or {}).get("unique_id")} for c in (js.get("comments") or [])]
                if not kom:
                    bledy.append(f"TikTok {p.get('id')}: brak komentarzy (yt-dlp i API: {r.status_code}, {len(r.text)} B)")
            except Exception as e:
                bledy.append(f"TikTok {p.get('id')} API: {str(e)[:100]}")
        if kom:
            ile[str(p.get("id"))] = p.get("comments") or len(kom)
        for c in kom:
            cid = f"tt_{c.get('id')}"
            if cid in seen or str(c.get("author") or "").lstrip("@").lower() == ja or c.get("author_is_uploader"):
                continue
            out.append({"id": cid, "tekst": c.get("text") or "", "lajki": c.get("like_count") or 0, "autor": c.get("author"),
                        "platforma": "tiktok", "post": p.get("url"), "post_tytul": p.get("title")})
    _write("widzowie_tt.json", ile)
    return out


def zbierz():
    """Nowe komentarze z prywatnych kont → AI wyciąga propozycje wyzwań → bank wyzwań (z liczbą głosów i lajków)."""
    if not _read("widzowie_tt_v2.json", None):   # jednorazowo: pierwsze 192 komentarze z TikToka przepadły (za długa odpowiedź AI) – czytamy je jeszcze raz
        _write("widzowie_seen.json", [x for x in _read("widzowie_seen.json", []) if not str(x).startswith("tt_")])
        _write("widzowie_tt.json", {}); _write("widzowie_tt_v2.json", {"t": time.time()})
    seen = set(_read("widzowie_seen.json", []))
    nowe, bledy = [], []
    for key, acc in list(_accounts().items()) + _tiktok():   # TikTok jest w konfiguracji (TIKTOK_PROFILES), nie w tokens.json
        if acc.get("group", "prywatne") != "prywatne":
            continue
        try:
            if acc.get("platform") == "instagram":
                nowe += _komentarze_ig(key, acc, seen)
            elif acc.get("platform") == "youtube" and acc.get("refresh_token") and acc.get("channel_id"):
                nowe += _komentarze_yt(acc, seen)
            elif acc.get("platform") == "tiktok":
                nowe += _komentarze_tt(key, acc, seen, bledy)
        except Exception as e:
            bledy.append(f"{acc.get('name')}: {e}")
    kand = [c for c in nowe if len(c["tekst"].strip()) >= 4]
    dodane = 0
    from agency import claude, as_json, SMART
    ok_ids = [c["id"] for c in nowe if len(c["tekst"].strip()) < 4]
    for o in range(0, len(kand), 40):   # paczkami po 40 – przy 200 komentarzach odpowiedź AI się ucinała
        part = kand[o:o + 40]
        W = _read("wyzwania.json", [])
        lista = "\n".join(f"{i}. [{c['platforma']}] {c['tekst'][:200]}" for i, c in enumerate(part))
        znane = "\n".join(f"- {w['id']}: {w['wyzwanie']}" for w in W[-60:])
        p = f"""To komentarze pod filmami Bartka z wyzwaniami jedzeniowymi (163 cm, robi wyzwania jedzeniowe od widzów: duże zestawy, serie typu „7 Days z…”, cheat meale, porównania).
Wybierz TYLKO te, w których widz proponuje wyzwanie albo coś do zjedzenia/sprawdzenia w filmie (np. „zjedz 6 drwali”, „spróbuj kebaba XXL”).
Pomiń pochwały, pytania, hejt i zwykłe rozmowy.
Komentarze:
{lista}

Wyzwania już zapisane (jeśli komentarz proponuje to samo, podaj jego id w "to_samo"):
{znane or "brak"}

Zwróć TYLKO JSON: {{"wyzwania":[{{"nr":numer komentarza,"wyzwanie":"krótko, np. 6 Drwali z McDonalda","typ":"wyzwanie albo seria albo porównanie","emoji":"jedno emoji jedzenia","to_samo":"id albo null"}}]}}"""
        try:
            r = as_json(claude(p, SMART, 3000))
        except Exception as e:
            r = None
            bledy.append(f"AI: {e}")
        if not isinstance(r, dict):
            bledy.append(f"AI: nieczytelna odpowiedź (komentarze {o + 1}–{o + len(part)})")
            continue
        ok_ids += [c["id"] for c in part]
        with _lock:
            W = _read("wyzwania.json", [])
            for x in r.get("wyzwania") or []:
                try:
                    c = part[int(x["nr"])]
                except Exception:
                    continue
                gl = {"autor": c["autor"], "tekst": c["tekst"][:300], "lajki": c["lajki"], "platforma": c["platforma"], "post": c["post"],
                      "post_tytul": c.get("post_tytul"), "at": time.time()}
                w = next((w for w in W if x.get("to_samo") and w["id"] == x["to_samo"]), None)
                if w:
                    w["glosy"].append(gl)
                else:
                    W.append({"id": uuid.uuid4().hex[:8], "wyzwanie": str(x.get("wyzwanie") or c["tekst"])[:120], "status": "nowe",
                              "typ": str(x.get("typ") or "wyzwanie")[:20], "emoji": str(x.get("emoji") or "🍔")[:4],
                              "glosy": [gl], "at": time.time()})
                dodane += 1
            _write("wyzwania.json", W[-300:])
    if ok_ids:
        _write("widzowie_seen.json", (list(seen) + ok_ids)[-5000:])
    S = {"t": time.time(), "komentarzy": len(nowe), "wyzwan": dodane, "bledy": bledy}
    _write("widzowie_stan.json", S)
    return S


def _ranking(W):
    for w in W:
        w["ile"] = len(w["glosy"])
        w["lajki"] = sum(g.get("lajki") or 0 for g in w["glosy"])
        w["punkty"] = w["ile"] * 3 + w["lajki"]
        w["ocena"] = min(99, 35 + w["ile"] * 12 + w["lajki"] * 2)
    return sorted(W, key=lambda w: (w["status"] != "nowe", -w["punkty"], -w["at"]))


@router.get("/api/widzowie/wyzwania")
def api_wyzwania():
    return {"wyzwania": _ranking(_read("wyzwania.json", [])), "stan": _read("widzowie_stan.json", {})}


@router.post("/api/widzowie/wyzwania/{wid}")
async def api_wyzwanie_status(wid: str, req: Request):
    b = await req.json()
    with _lock:
        W = _read("wyzwania.json", [])
        W = [w for w in W if not (w["id"] == wid and b.get("usun"))]
        for w in W:
            if w["id"] == wid and b.get("status") in ("nowe", "bank", "zrobione", "odrzucone"):
                w["status"] = b["status"]
        _write("wyzwania.json", W)
    return {"ok": True}


@router.post("/api/widzowie/wyzwania/{wid}/bank")
def api_do_banku(wid: str):
    """Pomysł od widzów → Bank pomysłów w Planerze (bez daty), z komentarzami w notatkach."""
    import tresci
    with _lock:
        W = _read("wyzwania.json", [])
        w = next((w for w in W if w["id"] == wid), None)
        if not w:
            return {"ok": False, "error": "Nie ma takiego pomysłu."}
        if w.get("idea"):
            return {"ok": True, "idea": w["idea"]}
        notes = "Pomysł od widzów:\n" + "\n".join(f"„{g.get('tekst', '')}” – {g.get('autor', '')} ({g.get('platforma', '')})" for g in w["glosy"][:8])
        with tresci._lk:
            I = tresci._ideas()
            it = {"id": tresci.secrets.token_hex(4), "stage": "pomysl", "created": time.time(), "title": w["wyzwanie"][:200],
                  "format": "wyzwanie od widzów", "notes": notes[:4000], "hook": w.get("hook")}
            I.append(it)
            tresci._write(tresci.F, I[-300:])
        w["status"] = "bank"
        w["idea"] = it["id"]
        _write("wyzwania.json", W)
    return {"ok": True, "idea": it["id"]}


@router.post("/api/widzowie/dodaj")
async def api_dodaj(req: Request):
    """Ręcznie dopisany pomysł (np. komentarz z TikToka, którego API nie daje)."""
    b = await req.json()
    t = str(b.get("wyzwanie") or "").strip()
    if not t:
        return {"ok": False, "error": "Wpisz pomysł."}
    with _lock:
        W = _read("wyzwania.json", [])
        W.append({"id": uuid.uuid4().hex[:8], "wyzwanie": t[:120], "status": "nowe", "typ": "wyzwanie", "emoji": "🍽",
                  "glosy": [{"autor": b.get("autor") or "ręcznie", "tekst": str(b.get("komentarz") or t)[:300], "lajki": 0,
                             "platforma": b.get("platforma") or "tiktok", "post": None, "at": time.time()}], "at": time.time()})
        _write("wyzwania.json", W[-300:])
    return {"ok": True}


@router.post("/api/widzowie/zbierz")
def api_zbierz():
    return zbierz()


# ---------------------------------------------------------------- porównanie hooków
TYPY = ["dzień N / seria", "odpowiedź na komentarz", "pytanie do widza", "żart z redukcji / kontrast", "liczba / wynik",
        "historia od środka", "wzrost 163 cm", "inne"]


def hooki():
    """Posty prywatnych kont starsze niż 3 dni (max 45 dni): typ hooka (AI, raz na post) → średnie wyniki na typ."""
    acc = _read("cache.json", {}).get("accounts") or {}
    teraz = time.time()
    posty = []
    for k, a in acc.items():
        if a.get("group", "prywatne") != "prywatne":
            continue
        for p in a.get("posts") or []:
            try:
                t = time.mktime(time.strptime(p.get("date", "")[:10], "%Y-%m-%d"))
            except Exception:
                continue
            if 3 * 86400 <= teraz - t <= 45 * 86400 and p.get("title") and p.get("views") is not None:
                posty.append({**p, "platforma": a.get("platform"), "konto": a.get("name")})
    typy = _read("hooki_typy.json", {})
    brak = [p for p in posty if (p.get("url") or p["title"]) not in typy]
    if brak:
        from agency import claude, as_json, SMART
        lista = "\n".join(f"{i}. {p['title'][:160]}" for i, p in enumerate(brak[:80]))
        try:
            r = as_json(claude(f"""Przypisz każdemu początkowi opisu/hookowi filmu JEDEN typ z listy: {", ".join(TYPY)}.
{lista}
Zwróć TYLKO JSON: {{"typy":[{{"nr":0,"typ":"..."}}]}}""", SMART, 3000)) or {}
            for x in r.get("typy") or []:
                try:
                    p = brak[int(x["nr"])]
                    typy[p.get("url") or p["title"]] = x["typ"] if x.get("typ") in TYPY else "inne"
                except Exception:
                    pass
            _write("hooki_typy.json", typy)
        except Exception as e:
            print("hooki typy", e, flush=True)
    T = {}
    for p in posty:
        ty = typy.get(p.get("url") or p["title"])
        if not ty:
            continue
        g = T.setdefault(ty, {"typ": ty, "n": 0, "views": 0, "likes": 0, "comments": 0, "shares": 0, "najlepszy": None})
        v = p.get("views") or 0
        g["n"] += 1; g["views"] += v; g["likes"] += p.get("likes") or 0
        g["comments"] += p.get("comments") or 0; g["shares"] += p.get("shares") or 0
        if not g["najlepszy"] or v > g["najlepszy"]["views"]:
            g["najlepszy"] = {"title": p["title"][:80], "views": v, "url": p.get("url"), "platforma": p["platforma"]}
    out = []
    for g in T.values():
        out.append({"typ": g["typ"], "postow": g["n"], "sr_wyswietlen": round(g["views"] / g["n"]),
                    "zaangazowanie_proc": round((g["likes"] + g["comments"] * 2 + g["shares"] * 3) / max(1, g["views"]) * 100, 2),
                    "najlepszy": g["najlepszy"]})
    return sorted(out, key=lambda x: -x["sr_wyswietlen"])


@router.get("/api/widzowie/hooki")
def api_hooki():
    return {"typy": hooki()}


# ---------------------------------------------------------------- co 6 godzin
def _loop():
    time.sleep(240)
    while True:
        try:
            zbierz()
        except Exception as e:
            print("widzowie", e, flush=True)
        time.sleep(6 * 3600)


threading.Thread(target=_loop, daemon=True).start()
