"""Analizy do Statystyk: krzywa posta na tle normy, ten sam film na kilku platformach, rekordy i odznaki, co działa wg typu treści."""
import re, statistics as st, threading, time
from datetime import datetime, timedelta

from fastapi import APIRouter

from social import _read, _write

router = APIRouter()
PLAT = ("tiktok", "instagram", "youtube")


def _ts(p):
    try:
        return datetime.fromisoformat(re.sub(r"([+-]\d\d)(\d\d)$", r"\1:\2", str(p.get("ts") or "").replace("Z", "+00:00"))).timestamp()
    except Exception:
        return None


def _konta():
    return [(k, a) for k, a in (_read("cache.json", {}).get("accounts") or {}).items()
            if a.get("group", "prywatne") == "prywatne" and a.get("platform") in PLAT]


def _pkt(pts, pub):
    """Historia odświeżeń → [(godzin od publikacji, wyświetlenia)]."""
    out = []
    for s, v in pts or []:
        try:
            t = time.mktime(time.strptime(s, "%Y-%m-%dT%H:%M"))
        except Exception:
            continue
        if t >= pub:
            out.append(((t - pub) / 3600, v or 0))
    return out


def _w(pk, h):
    """Wyświetlenia w godzinie h (interpolacja liniowa, od 0 w chwili publikacji)."""
    prev = (0.0, 0)
    for x, v in pk:
        if x >= h:
            if x == prev[0]:
                return v
            return prev[1] + (v - prev[1]) * (h - prev[0]) / (x - prev[0])
        prev = (x, v)
    return None   # brak danych tak daleko


# ---------------------------------------------------------------- 1. krzywa na tle normy
GODZ = [1, 2, 3, 4, 6, 8, 10, 12, 16, 20, 24, 30, 36, 48]


@router.get("/api/analiza/krzywa")
def api_krzywa(key: str, id: str):
    acc = (_read("cache.json", {}).get("accounts") or {}).get(key) or {}
    ph = acc.get("post_hist") or {}
    posty = {str(p.get("id")): p for p in acc.get("posts") or []}
    p = posty.get(str(id))
    if not p or not _ts(p):
        return {"ok": False, "error": "Brak godziny publikacji tego posta."}
    pub = _ts(p)
    ten = _pkt(ph.get(str(id)), pub)
    if len(ten) < 2:
        return {"ok": False, "error": "Za mało pomiarów tego posta (śledzenie zaczęło się po publikacji)."}
    inne = []
    for pid, q in posty.items():
        t = _ts(q)
        if pid == str(id) or not t:
            continue
        pk = _pkt(ph.get(pid), t)
        if len(pk) >= 3 and pk[0][0] <= 6:   # tylko posty śledzone od pierwszych godzin
            inne.append(pk)
    norma = []
    for h in GODZ:
        x = [v for v in (_w(pk, h) for pk in inne) if v is not None]
        if len(x) >= 3:
            norma.append([h, round(st.median(x))])
    teraz_h = ten[-1][0]
    n_t = next((v for h, v in reversed(norma) if h <= max(1, teraz_h)), None)
    return {"ok": True, "post": [[round(h, 2), v] for h, v in ten if h <= 48], "norma": norma, "postow_w_normie": len(inne),
            "razy": round(ten[-1][1] / n_t, 1) if n_t and teraz_h <= 48 else None}


# ---------------------------------------------------------------- 2. ten sam film na kilku platformach
_DZ = re.compile(r"dzie[nń]\s*(\d+)", re.I)


def _slowa(t):
    return [w for w in re.findall(r"[a-ząćęłńóśźż0-9]+", (t or "").lower()) if len(w) > 2][:6]


def filmy_platformy():
    P = {pl: [] for pl in PLAT}
    for k, a in _konta():
        for p in a.get("posts") or []:
            t = _ts(p)
            if t and p.get("views") is not None and time.time() - t > 2 * 86400:
                P[a["platform"]].append({"t": t, "title": p.get("title") or "", "views": p["views"], "url": p.get("url"), "thumb": p.get("thumb")})
    baza = P["tiktok"] or P["instagram"]
    grupy = []
    for b in baza:
        g, d_b, s_b = {("tiktok" if baza is P["tiktok"] else "instagram"): b}, _DZ.search(b["title"]), set(_slowa(b["title"]))
        for pl in PLAT:
            if pl in g:
                continue
            best = None
            for q in P[pl]:
                if abs(q["t"] - b["t"]) > 18 * 3600:
                    continue
                d_q = _DZ.search(q["title"])
                zgod = (d_b and d_q and d_b.group(1) == d_q.group(1)) or len(s_b & set(_slowa(q["title"]))) >= 2
                if zgod and (not best or abs(q["t"] - b["t"]) < abs(best["t"] - b["t"])):
                    best = q
            if best:
                g[pl] = best
        if len(g) >= 2:
            grupy.append(g)
    return grupy


def _typ(t):
    t = (t or "").lower()
    if re.search(r"vlog", t):
        return "Vlog"
    if re.search(r"cheat", t):
        return "Cheat meal"
    if re.search(r"odpowiada|wyzwan|challenge|\bvs\b|za \d+ os|7 days|nażar|zjem|zjadłbyś|napiszcie|@", t):
        return "Wyzwania od widzów"
    if _DZ.search(t) or re.search(r"daily|redukcj|na masie|co jem|zjadłem w ciągu", t):
        return "Daily jedzenie"
    return "Inne"


@router.get("/api/analiza/platformy")
def api_platformy():
    G = filmy_platformy()
    lista = []
    for g in sorted(G, key=lambda g: -max(x["t"] for x in g.values()))[:12]:
        any_ = next(iter(g.values()))
        lista.append({"tytul": any_["title"][:80], "data": datetime.fromtimestamp(any_["t"]).strftime("%d.%m"), "typ": _typ(any_["title"]),
                      "plat": {pl: {"views": x["views"], "url": x["url"]} for pl, x in g.items()}})
    # wnioski: średni udział platform wg typu treści
    sr = {}
    for g in G:
        tot = sum(x["views"] for x in g.values()) or 1
        ty = _typ(next(iter(g.values()))["title"])
        for pl in PLAT:
            if pl in g:
                sr.setdefault(ty, {}).setdefault(pl, []).append(g[pl]["views"] / tot)
    wn = []
    for ty, d in sr.items():
        n = max(len(v) for v in d.values())
        if n < 3:
            continue
        sz = {pl: round(st.mean(v) * 100) for pl, v in d.items() if len(v) >= 3}
        if sz:
            top = max(sz, key=sz.get)
            wn.append({"typ": ty, "udzial": sz, "najlepiej": top, "filmow": n})
    return {"filmy": lista, "wnioski": sorted(wn, key=lambda w: -w["filmow"])}


# ---------------------------------------------------------------- 5. co działa: typ treści
@router.get("/api/analiza/typy")
def api_typy():
    R = {}
    for k, a in _konta():
        posty = [p for p in a.get("posts") or [] if p.get("views") is not None and _ts(p) and time.time() - _ts(p) > 2 * 86400]
        if len(posty) < 5:
            continue
        med = st.median(p["views"] for p in posty) or 1
        for p in posty:
            R.setdefault(_typ(p.get("title")), {}).setdefault(a["platform"], []).append(p["views"] / med)
    out = []
    for ty, d in R.items():
        wsz = [x for v in d.values() for x in v]
        if len(wsz) < 2:
            continue
        out.append({"typ": ty, "razy": round(st.median(wsz), 2), "postow": len(wsz),
                    "platformy": {pl: {"razy": round(st.median(v), 2), "postow": len(v)} for pl, v in d.items()}})
    return {"typy": sorted(out, key=lambda x: -x["razy"])}


# ---------------------------------------------------------------- 4. rekordy i odznaki
PROGI = [100, 250, 500, 1000, 2000, 5000, 10000, 25000, 50000, 100000]


def rekordy():
    posty, dni = [], set()
    obs_tydz, obs_suma, obs_hist = 0, 0, {}
    for k, a in _konta():
        for p in a.get("posts") or []:
            t = _ts(p)
            if t:
                dni.add(datetime.fromtimestamp(t).date())
            if p.get("views") is not None:
                posty.append({"views": p["views"], "tytul": (p.get("title") or "")[:70], "url": p.get("url"), "platforma": a["platform"]})
        obs_suma += a.get("followers") or 0
        for h in a.get("history") or []:
            obs_hist[h["date"]] = obs_hist.get(h["date"], 0) + (h.get("followers") or 0)
    naj = max(posty, key=lambda p: p["views"]) if posty else None
    # seria: kolejne dni z co najmniej jednym postem (licząc do dziś albo wczoraj)
    seria, d = 0, datetime.now().date()
    if d not in dni:
        d -= timedelta(days=1)
    while d in dni:
        seria += 1
        d -= timedelta(days=1)
    najd, d = 0, None
    run = 0
    for x in sorted(dni):
        run = run + 1 if d and x - d == timedelta(days=1) else 1
        najd, d = max(najd, run), x
    # najlepszy tydzień obserwujących (suma kont, z historii dziennej)
    daty = sorted(obs_hist)
    for i, x in enumerate(daty):
        y = (datetime.strptime(x, "%Y-%m-%d") - timedelta(days=7)).strftime("%Y-%m-%d")
        prev = [obs_hist[z] for z in daty[:i] if z <= y]
        if prev:
            obs_tydz = max(obs_tydz, obs_hist[x] - prev[-1])
    nast = next((p for p in PROGI if p > obs_suma), None)
    return {"najwiecej": naj, "seria": seria, "najdluzsza_seria": najd, "najlepszy_tydzien": obs_tydz,
            "obserwujacy": obs_suma, "nastepny_prog": nast, "brakuje": (nast - obs_suma) if nast else None,
            "zdobyte_progi": [p for p in PROGI if p <= obs_suma]}


@router.get("/api/analiza/rekordy")
def api_rekordy():
    r = rekordy()
    r["stare"] = _read("rekordy.json", {})
    return r


def _loop():
    """Nowy rekord → powiadomienie (raz)."""
    time.sleep(300)
    from extra import push_all
    while True:
        try:
            r, S = rekordy(), _read("rekordy.json", {})
            if S:
                n = r.get("najwiecej") or {}
                # rekord tylko, gdy pobił go INNY film – ten sam rekordowy post, który dalej zbiera wyświetlenia, nie daje nowego powiadomienia
                if n.get("views", 0) > S.get("najwiecej", 0) and S.get("najwiecej") and S.get("najwiecej_url") and n.get("url") != S["najwiecej_url"]:
                    push_all("🏆 Nowy rekord wyświetleń", f"„{n['tytul'][:60]}”: {n['views']:,} wyświetleń".replace(",", " "), "/#stats", kind="social")
                if r["najlepszy_tydzien"] > S.get("najlepszy_tydzien", 0) and S.get("najlepszy_tydzien") is not None \
                        and time.time() - S.get("tydzien_push", 0) > 7 * 86400:   # rosnący wciąż ten sam tydzień = jedno powiadomienie
                    S["tydzien_push"] = time.time()
                    push_all("📈 Najlepszy tydzień obserwujących", f"+{r['najlepszy_tydzien']} w 7 dni", "/#stats", kind="social")
                for p in r["zdobyte_progi"]:
                    if p not in (S.get("progi") or []):
                        push_all("🎯 Nowy próg obserwujących", f"Masz już ponad {p:,} obserwujących na wszystkich kontach".replace(",", " "), "/#stats", kind="social")
                if r["seria"] > S.get("seria_max", 0) and r["seria"] >= 7:
                    push_all("🔥 Najdłuższa seria", f"{r['seria']} dni z rzędu z nowym filmem", "/#stats", kind="social")
            nv = (r.get("najwiecej") or {}).get("views", 0)
            _write("rekordy.json", {"najwiecej": max(nv, S.get("najwiecej", 0)),
                                    "najwiecej_url": (r.get("najwiecej") or {}).get("url") if nv >= S.get("najwiecej", 0) else S.get("najwiecej_url"),
                                    "tydzien_push": S.get("tydzien_push", 0),
                                    "najlepszy_tydzien": max(r["najlepszy_tydzien"], S.get("najlepszy_tydzien", 0)),
                                    "progi": sorted(set((S.get("progi") or []) + r["zdobyte_progi"])),
                                    "seria_max": max(r["seria"], S.get("seria_max", 0)), "t": time.time()})
        except Exception as e:
            print("rekordy", e, flush=True)
        time.sleep(3600)


threading.Thread(target=_loop, daemon=True).start()
