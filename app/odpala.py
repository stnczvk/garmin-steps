"""„Post odpala” (świeży post wyraźnie ponad normą → powiadomienie + karta na Dziś) i „Tydzień do tygodnia” (kafelek na Dziś)."""
import re
import statistics as st
import threading, time
from datetime import datetime, timedelta

from fastapi import APIRouter

from social import _read, _write

router = APIRouter()
RAZY = 2.5          # ile razy ponad typowy post na koncie
MIN_WYS = 500       # i co najmniej tyle wyświetleń
OKNO_H = 36         # post nie starszy niż tyle godzin


def _ts(p):
    try:
        return datetime.fromisoformat(re.sub(r"([+-]\d\d)(\d\d)$", r"\1:\2", str(p.get("ts") or "").replace("Z", "+00:00"))).timestamp()
    except Exception:
        return None


def _konta():
    return [(k, a) for k, a in (_read("cache.json", {}).get("accounts") or {}).items()
            if a.get("group", "prywatne") == "prywatne" and a.get("platform") != "facebook"]


def goraca():
    teraz, out = time.time(), []
    for k, a in _konta():
        posty = a.get("posts") or []
        stare = [p.get("views") or 0 for p in posty if (_ts(p) or teraz) < teraz - 3 * 86400]
        if len(stare) < 5:
            continue
        norma = max(1, st.median(stare))
        for p in posty:
            t = _ts(p)
            if not t or teraz - t > OKNO_H * 3600:
                continue
            v = p.get("views") or 0
            if v >= MIN_WYS and v >= RAZY * norma:
                out.append({"id": f"{k}:{p.get('id')}", "konto": a.get("name"), "platforma": a.get("platform"), "tytul": (p.get("title") or "").strip()[:90],
                            "url": p.get("url"), "thumb": p.get("thumb"), "wys": v, "razy": round(v / norma, 1), "godzin": max(1, round((teraz - t) / 3600)),
                            "komentarze": p.get("comments") or 0})
    return sorted(out, key=lambda x: -x["razy"])


@router.get("/api/odpala")
def api_odpala():
    return {"posty": goraca()}


def _v_w(pts, t, pub):
    """Wyświetlenia posta w chwili t z historii odświeżeń [[\"%Y-%m-%dT%H:%M\", v], …]."""
    if pub and t < pub:
        return 0
    best = None
    for s, v in pts:
        try:
            ts = time.mktime(time.strptime(s, "%Y-%m-%dT%H:%M"))
        except Exception:
            continue
        if ts <= t:
            best = v
        else:
            if best is None:   # śledzenie zaczęło się później – przed pierwszym punktem nie wiemy, liczymy pierwszy punkt (bez przyrostu)
                best = v if not pub or ts - pub > 86400 else 0
            break
    return best or 0


def tydzien():
    teraz = time.time()
    t7, t14 = teraz - 7 * 86400, teraz - 14 * 86400
    W = {"wys": [0, 0], "obs": [0, 0], "posty": [0, 0]}
    naj = None
    d7, d14 = (datetime.now() - timedelta(days=7)).strftime("%Y-%m-%d"), (datetime.now() - timedelta(days=14)).strftime("%Y-%m-%d")
    for k, a in _konta():
        ph = a.get("post_hist") or {}
        for p in a.get("posts") or []:
            pub = _ts(p)
            pts = ph.get(str(p.get("id"))) or ph.get(p.get("id")) or []
            if pts:
                v0, v7, v14 = _v_w(pts, teraz, pub), _v_w(pts, t7, pub), _v_w(pts, t14, pub)
                W["wys"][0] += max(0, v0 - v7); W["wys"][1] += max(0, v7 - v14)
            if pub and pub >= t7:
                W["posty"][0] += 1
                if not naj or (p.get("views") or 0) > naj["wys"]:
                    naj = {"tytul": (p.get("title") or "bez opisu").strip()[:70], "wys": p.get("views") or 0, "platforma": a.get("platform"), "url": p.get("url")}
            elif pub and pub >= t14:
                W["posty"][1] += 1
        h = sorted(a.get("history") or [], key=lambda x: x["date"])
        def f_at(d):
            x = [z["followers"] for z in h if z["date"] <= d]
            return x[-1] if x else None
        f0, f7, f14 = (h[-1]["followers"] if h else None), f_at(d7), f_at(d14)
        if f0 is not None and f7 is not None:
            W["obs"][0] += f0 - f7
            if f14 is not None:
                W["obs"][1] += f7 - f14
    pr = lambda a, b: None if not b else round((a - b) / abs(b) * 100)
    return {"wys": {"teraz": W["wys"][0], "przed": W["wys"][1], "proc": pr(*W["wys"])},
            "obs": {"teraz": W["obs"][0], "przed": W["obs"][1], "proc": pr(*W["obs"])},
            "posty": {"teraz": W["posty"][0], "przed": W["posty"][1]}, "najlepszy": naj}


@router.get("/api/tydzien")
def api_tydzien():
    return tydzien()


def _loop():
    time.sleep(180)
    from extra import push_all
    while True:
        try:
            zn = _read("odpala.json", {})
            for p in goraca():
                if p["id"] in zn or p["godzin"] > 24:
                    continue
                zn[p["id"]] = time.time()
                push_all("🚀 Post odpala", f"„{p['tytul'][:60]}” idzie {str(p['razy']).replace('.', ',')}× lepiej niż zwykle: "
                         f"{p['wys']:,} wyświetleń w {p['godzin']} h".replace(",", " ") + (f", {p['komentarze']} komentarzy" if p["komentarze"] else ""),
                         "/#home", kind="social")
            _write("odpala.json", {k: v for k, v in zn.items() if time.time() - v < 14 * 86400})
        except Exception as e:
            print("odpala", e, flush=True)
        time.sleep(1200)


threading.Thread(target=_loop, daemon=True).start()
