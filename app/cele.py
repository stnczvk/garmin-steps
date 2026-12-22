"""Cele 2027 – kafelek na Dziś: konkurs 100 dni, waga, obserwujący do celu rocznego, płatne współprace, ten tydzień.
Plan w notatce „🎯 Cele/Cele 2027”. Liczby: Statystyki (cache.json), Dziennik (waga, treningi), współprace klikane ręcznie."""
import json
import os
import sqlite3
import time
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Request

from analiza import _konta, _ts, _typ
from social import _read, _write

router = APIRouter()
TZ = ZoneInfo("Europe/Warsaw")
DZ_DB = os.path.join(os.environ.get("DZ_HOME", "/root/dziennik"), "dziennik.db")
KONKURS = date(2026, 12, 11)          # start masy / konkursu 100 dni
CELE = {"tiktok": (10000, "na Q1: 2,5 tys."), "instagram": (2000, "na Q3: 1 tys."), "youtube": (1000, "cel roczny")}
WAGA = {"start": 55.5, "konkurs": "57–58", "rok": 62.0}
WSPOL = 3


def _dz(paths):
    try:
        con = sqlite3.connect(f"file:{DZ_DB}?mode=ro", uri=True, timeout=5)
        rows = con.execute(f"SELECT path, data FROM docs WHERE path IN ({','.join('?' * len(paths))})", paths).fetchall()
        con.close()
        return {p: json.loads(d) for p, d in rows if d}
    except Exception:
        return {}


def _waga(dzis):
    dni = [(dzis - timedelta(days=i)).isoformat() for i in range(0, 21)]
    D = _dz(["activity/" + d for d in dni])
    for d in dni:
        bw = (D.get("activity/" + d) or {}).get("bw")
        if bw:
            return {"kg": float(bw), "data": d}
    return None


@router.get("/api/cele")
def api_cele():
    dzis = datetime.now(TZ).date()
    dzien = min(100, max(0, (dzis - KONKURS).days + 1))
    final = KONKURS + timedelta(days=99)
    pon = dzis - timedelta(days=dzis.weekday())
    t0 = datetime.combine(pon, datetime.min.time(), TZ).timestamp()
    plat, daily, wyz = {}, set(), 0
    for k, a in _konta():
        p = a.get("platform")
        plat[p] = plat.get(p, 0) + (a.get("followers") or 0)
        if p == "tiktok":
            for q in a.get("posts") or []:
                t = _ts(q) or 0
                if t >= t0:
                    ty = _typ(q.get("title"))
                    if ty == "Daily jedzenie":
                        daily.add(datetime.fromtimestamp(t, TZ).date())
                    elif ty == "Wyzwania od widzów":
                        wyz += 1
    tyg = [(pon + timedelta(days=i)).isoformat() for i in range(7)]
    V = _dz(["vlog/" + d for d in tyg])
    trening = sum(1 for d in tyg if (V.get("vlog/" + d) or {}).get("workout"))
    st = _read("cele.json", {})
    return {
        "konkurs": {"dzien": dzien, "zostalo": max(0, (final - dzis).days), "final": final.isoformat(),
                    "minicut": (final - timedelta(days=14)).isoformat()},
        "waga": {**WAGA, "teraz": _waga(dzis)},
        "konta": [{"platforma": p, "obs": plat.get(p, 0), "cel": c, "kamien": km} for p, (c, km) in CELE.items()],
        "wspolprace": {"n": int(st.get("wspolprace", 0)), "cel": WSPOL},
        "tydzien": {"od": tyg[0], "do": tyg[-1], "daily": len(daily), "dni": (dzis - pon).days + 1,
                    "trening": trening, "wyzwanie": wyz, "zdjecie": bool(st.get("zdjecie") == tyg[-1]),
                    "recznie": (st.get("tyg") or {}).get(tyg[-1], {})},
    }


@router.post("/api/cele")
async def api_cele_set(req: Request):
    b = await req.json()
    st = _read("cele.json", {})
    if "wspolprace" in b:
        st["wspolprace"] = max(0, min(WSPOL * 3, int(b["wspolprace"])))
    nd = datetime.now(TZ).date()
    nd = (nd + timedelta(days=6 - nd.weekday())).isoformat()   # tydzień = jego niedziela
    if "zdjecie" in b:
        st["zdjecie"] = nd if b["zdjecie"] else None
    if b.get("odhacz") in ("daily", "trening", "wyzwanie"):   # ręczne odhaczenie, gdy licznik nie złapał
        T = st.setdefault("tyg", {})
        T = {k: v for k, v in T.items() if k >= (datetime.now(TZ).date() - timedelta(days=60)).isoformat()}
        w = T.setdefault(nd, {})
        w[b["odhacz"]] = not w.get(b["odhacz"])
        st["tyg"] = T
    _write("cele.json", st)
    return api_cele()
