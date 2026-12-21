"""Media kit – publiczna strona /kit dla marek: liczby z kont prywatnych (same się aktualizują) + opis i formy współpracy edytowane w centrum."""
import statistics as st
import time
from datetime import date, timedelta

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse

from social import _read, _write
from odpala import _konta, _ts

router = APIRouter()
DOM = {"nazwa": "Łysy z siłowni",
       "opis": "163 cm wzrostu, 100 dni na masie i wyzwania jedzeniowe od widzów. Codziennie pokazuję wszystko, co zjadam, z kaloriami.",
       "tagi": "🍔 jedzenie, 🏋️ siłownia, 📍 Lublin, 🇵🇱 po polsku",
       "formy": "🍔 Wyzwanie z produktem | Film „163 cm vs …” z Waszym jedzeniem, oznaczenie i link w opisie.\n"
                "📸 Karuzela + relacja | Posiłek z kartą kalorii w karuzeli dnia i relacja z oznaczeniem.\n"
                "🎥 Wzmianka w daily | Produkt w codziennym filmie z serii 100 dni na masie.",
       "kontakt": "", "wlaczony": True}


def ustawienia():
    return {**DOM, **_read("kit.json", {})}


@router.get("/api/kit")
def api_kit_get():
    return ustawienia()


@router.post("/api/kit")
async def api_kit_set(req: Request):
    b = await req.json()
    u = {k: (bool(b[k]) if k == "wlaczony" else str(b[k])[:1500]) for k in DOM if k in b}
    _write("kit.json", {**_read("kit.json", {}), **u})
    return ustawienia()


def _obs_7d(a):
    h = a.get("history") or []
    if not h:
        return 0
    cut = (date.today() - timedelta(days=7)).isoformat()
    stare = [x for x in h if x["date"] <= cut]
    return (a.get("followers") or 0) - (stare[-1] if stare else h[0])["followers"]


@router.get("/api/pub/kit")
def api_pub_kit():
    u = ustawienia()
    if not u.get("wlaczony"):
        return {"wylaczony": True}
    teraz = time.time()
    plat, wszystkie, w28, w28p = {}, [], 0, 0
    obs, obs7 = 0, 0
    for k, a in _konta():
        p = a.get("platform")
        f = a.get("followers") or 0
        obs += f
        obs7 += _obs_7d(a)
        x = plat.setdefault(p, {"platforma": p, "obs": 0, "wys28": 0, "url": ""})
        x["obs"] += f
        posty = a.get("posts") or []
        if not x["url"] and posty:
            x["url"] = {"instagram": f"https://instagram.com/{a.get('name', '').lstrip('@')}",
                        "tiktok": f"https://www.tiktok.com/@{a.get('handle', '')}"}.get(p, posty[0].get("url", ""))
        for q in posty:
            t, v = _ts(q) or 0, q.get("views") or 0
            if teraz - t <= 28 * 86400:
                x["wys28"] += v; w28 += v
            elif teraz - t <= 56 * 86400:
                w28p += v
            wszystkie.append({"t": t, "wys": v, "tytul": (q.get("title") or "").strip()[:60], "thumb": q.get("thumb") or "",
                              "url": q.get("url") or "", "platforma": p})
    ost = [q["wys"] for q in sorted(wszystkie, key=lambda q: -q["t"])[:30]]
    top = sorted([q for q in wszystkie if q["thumb"]], key=lambda q: -q["wys"])[:4]
    formy = []
    for l in u["formy"].splitlines():
        if l.strip():
            a, _, b = l.partition("|")
            formy.append({"tytul": a.strip(), "opis": b.strip()})
    return {"nazwa": u["nazwa"], "opis": u["opis"], "tagi": [t.strip() for t in u["tagi"].split(",") if t.strip()],
            "formy": formy, "kontakt": u["kontakt"],
            "obs": obs, "obs7": obs7, "wys28": w28, "wys28_proc": round((w28 - w28p) / w28p * 100) if w28p else None,
            "srednia": round(st.mean(ost)) if ost else 0, "mediana": round(st.median(ost)) if ost else 0,
            "rekord": max([q["wys"] for q in wszystkie] or [0]),
            "platformy": sorted(plat.values(), key=lambda x: -x["obs"]),
            "top": [{k: q[k] for k in ("wys", "tytul", "thumb", "url", "platforma")} for q in top],
            "zdjecie": top[0]["thumb"] if top else "", "teraz": int(teraz * 1000)}
