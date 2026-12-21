"""Podsumowanie dnia o 21:00 (jedno powiadomienie): ile postów wyszło, ile wyświetleń zrobiły dzisiejsze posty,
co wychodzi jutro jako pierwsze i ile rzeczy czeka na zatwierdzenie."""
import threading, time
from datetime import datetime, timedelta

from social import _read, _write

GODZINA = 21


def _liczby(n):
    return f"{n / 1000:.1f} tys.".replace(".", ",") if n >= 1000 else str(n)


def podsumowanie():
    from planer import plan, TZ
    now = datetime.now(TZ)
    d0 = now.replace(hour=0, minute=0, second=0, microsecond=0)
    a, b, c = d0.timestamp(), (d0 + timedelta(days=1)).timestamp(), (d0 + timedelta(days=2)).timestamp()
    P = [x for x in plan() if (x.get("group") or "prywatne") == "prywatne"]
    wyszlo = [x for x in P if x.get("status") == "published" and a <= (x.get("done_at") or x.get("when") or 0) < b]
    czeka = [x for x in P if x.get("status") == "draft" and x.get("when", 0) < c]
    jutro = sorted([x for x in P if x.get("status") in ("draft", "approved") and b <= x.get("when", 0) < c], key=lambda x: x["when"])
    dzis = d0.strftime("%Y-%m-%d")
    wys = 0
    for acc in (_read("cache.json", {}).get("accounts") or {}).values():
        if acc.get("group", "prywatne") != "prywatne":
            continue
        wys += sum(p.get("views") or 0 for p in acc.get("posts") or [] if str(p.get("date", ""))[:10] == dzis)
    try:
        pom = sum(1 for w in _read("wyzwania.json", []) if w.get("status") == "nowe")
    except Exception:
        pom = 0
    cz = [f"{len(wyszlo)} {'post' if len(wyszlo) == 1 else 'posty' if 1 < len(wyszlo) < 5 else 'postów'}"]
    if wys:
        cz.append(f"{_liczby(wys)} wyświetleń")
    if jutro:
        j = jutro[0]
        cz.append(f"jutro {datetime.fromtimestamp(j['when'], TZ):%H:%M} {str(j.get('label') or '').strip()[:40]}".rstrip())
    if czeka:
        cz.append(f"{len(czeka)} do zatwierdzenia")
    if pom:
        cz.append(f"{pom} nowych pomysłów od widzów")
    return "📊 Twój dzień", " · ".join(cz), "/#home" if not czeka else "/#tresci"


def _loop():
    from extra import push_all
    from planer import TZ
    while True:
        try:
            now = datetime.now(TZ)
            st = _read("wieczor.json", {})
            if now.hour == GODZINA and st.get("dzien") != now.strftime("%Y-%m-%d"):
                t, body, url = podsumowanie()
                push_all(t, body, url, kind="inne")
                _write("wieczor.json", {"dzien": now.strftime("%Y-%m-%d"), "t": time.time(), "body": body})
        except Exception as e:
            print("wieczor", e, flush=True)
        time.sleep(300)


threading.Thread(target=_loop, daemon=True).start()
