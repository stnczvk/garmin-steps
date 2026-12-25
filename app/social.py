"""Centrum social mediów: statystyki YouTube, Instagrama i TikToka w jednym miejscu.

Konta podpina się na stronie głównej aplikacji (klucze wkleja się tam, logowanie przez Google / Instagram).
Dane trzymane w ROOT/social: config.json (klucze), tokens.json (połączone konta), cache.json (ostatnie statystyki).
"""
import json, os, re, secrets, threading, time, urllib.parse
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, RedirectResponse

ROOT = Path(os.environ.get("SOCIAL_HOME", "/root/social"))
DIR = ROOT / "dane"
DIR.mkdir(parents=True, exist_ok=True)
router = APIRouter()
_lock = threading.Lock()
_states = {}          # state OAuth -> (dostawca, grupa, czas)

CFG_KEYS = ["GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "IG_APP_ID", "IG_APP_SECRET", "FB_APP_ID", "FB_APP_SECRET", "APIFY_TOKEN", "TIKTOK_PROFILES", "TIKTOK_CLIENT_KEY", "TIKTOK_CLIENT_SECRET"]
SECRET_KEYS = {"GOOGLE_CLIENT_SECRET", "IG_APP_SECRET", "FB_APP_SECRET", "APIFY_TOKEN", "TIKTOK_CLIENT_SECRET"}
GROUPS = {"prywatne": "Prywatne", "osiedle": "Osiedle Tłumaczy", "teoria": "Teoria w 30 sekund", "rekrutacja": "Rekrutacja bez Stresu"}
OFF = {"strimy", "pozaskala", "zdrowie", "historia"}   # kanały wstrzymane (11.2026) – konta zostają w tokens.json, ale centrum ich nie używa   # Strimy w Pigułce usunięte (11.2026)


def _read(name, default):
    p = DIR / name
    try:
        return json.loads(p.read_text())
    except Exception:
        return default


def _write(name, data):
    p = DIR / name
    import threading
    tmp = p.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")   # osobny plik na wątek – równoległe zapisy się nie gryzą
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1))
    os.chmod(tmp, 0o600)
    tmp.replace(p)


def cfg(k):
    return _read("config.json", {}).get(k) or os.environ.get(k, "")


def base_url(req: Request):
    dom = os.environ.get("SOCIAL_DOMAIN")
    return f"https://{dom}" if dom else str(req.base_url).rstrip("/")


# ---------------------------------------------------------------- ustawienia
@router.get("/api/social/config")
def get_config():
    c = _read("config.json", {})
    out = {k: ("••••" + c[k][-4:] if k in SECRET_KEYS and c.get(k) else c.get(k, "")) for k in CFG_KEYS}
    out["set"] = {k: bool(c.get(k)) for k in CFG_KEYS}
    out["groups"] = GROUPS
    return out


@router.post("/api/social/config")
async def set_config(req: Request):
    body = await req.json()
    with _lock:
        c = _read("config.json", {})
        for k in CFG_KEYS:
            v = (body.get(k) or "").strip()
            if v and not v.startswith("••••"):
                c[k] = v
            elif k in body and body[k] == "":
                c.pop(k, None)
        _write("config.json", c)
    return {"ok": True}


@router.get("/api/social/redirects")
def redirects(req: Request):
    b = base_url(req)
    return {"google": f"{b}/api/social/google/callback", "instagram": f"{b}/api/social/instagram/callback",
            "tiktok": f"{b}/api/tiktok/callback"}


# ---------------------------------------------------------------- konta
def _accounts():
    return {k: a for k, a in _read("tokens.json", {}).items() if a.get("group") not in OFF}


def _usun_strimy():
    """Jednorazowo: konta kanału Strimy w Pigułce (projekt wyłączony) znikają z tokenów i statystyk."""
    try:
        with _lock:
            t = _read("tokens.json", {})
            out = [k for k, a in t.items() if a.get("group") == "strimy"]
            g = _read("groups.json", {})
            out += [k for k, v in g.items() if v == "strimy"]
            if not out:
                return
            _write("tokens.json", {k: a for k, a in t.items() if k not in out})   # TikTok zostaje w groups.json jako „strimy” = ukryty
            c = _read("cache.json", {})
            for k in out:
                c.get("accounts", {}).pop(k, None)
            _write("cache.json", c)
        print("social: usunięte konta Strimy w Pigułce:", out, flush=True)
    except Exception as e:
        print("social: usuwanie Strimy:", e, flush=True)


def _save_account(key, acc):
    with _lock:
        t = _read("tokens.json", {})
        t[key] = {**t.get(key, {}), **acc}
        _write("tokens.json", t)


def _tiktok():
    """TIKTOK_PROFILES: „nick” albo „nowy=stary” po zmianie nicku – klucz (historia, statystyki, cele) zostaje po starym."""
    g = _read("groups.json", {})
    out = []
    for x in [x.strip().lstrip("@") for x in cfg("TIKTOK_PROFILES").split(",") if x.strip()]:
        h, _, stary = x.partition("=")
        h = h.strip().lstrip("@"); k = "tt:" + (stary.strip().lstrip("@") or h)
        if g.get(k) != "strimy":
            out.append((k, {"platform": "tiktok", "name": "@" + h, "group": g.get(k, "prywatne"), "handle": h}))
    return out


@router.get("/api/social/accounts")
def accounts():
    allacc = list(_accounts().items()) + _tiktok()
    return [{"key": k, "platform": a["platform"], "name": a.get("name", ""), "group": a.get("group", "prywatne")}
            for k, a in allacc]


@router.post("/api/social/accounts/{key}")
async def account_update(key: str, req: Request):
    body = await req.json()
    is_tt = key in dict(_tiktok())
    if key not in _accounts() and not is_tt:
        return JSONResponse({"error": "brak konta"}, status_code=404)
    if body.get("remove"):
        with _lock:
            t = _read("tokens.json", {}); t.pop(key, None); _write("tokens.json", t)
            c = _read("cache.json", {}); c.get("accounts", {}).pop(key, None); _write("cache.json", c)
        return {"ok": True}
    if body.get("group") in GROUPS:
        with _lock:
            if is_tt:
                g = _read("groups.json", {}); g[key] = body["group"]; _write("groups.json", g)
            else:
                t = _read("tokens.json", {}); t[key]["group"] = body["group"]; _write("tokens.json", t)
            c = _read("cache.json", {})          # od razu widać zmianę, bez czekania na odświeżenie
            if key in c.get("accounts", {}):
                c["accounts"][key]["group"] = body["group"]; _write("cache.json", c)
    return {"ok": True}


def _new_state(provider, group):
    s = secrets.token_urlsafe(24)
    now = time.time()
    for k in [k for k, v in _states.items() if now - v[2] > 900]:
        _states.pop(k, None)
    _states[s] = (provider, group if group in GROUPS else "prywatne", now)
    return s


# ---- Google / YouTube
# youtube.force-ssl – Agencja (Inbox) odpowiada na komentarze (zgoda użytkownika 2026-10-14)
G_SCOPES = "https://www.googleapis.com/auth/youtube.readonly https://www.googleapis.com/auth/yt-analytics.readonly https://www.googleapis.com/auth/youtube.force-ssl"


@router.get("/api/social/google/connect")
def google_connect(req: Request, group: str = "pozaskala"):
    if not cfg("GOOGLE_CLIENT_ID"):
        return RedirectResponse("/?blad=" + urllib.parse.quote("Najpierw wklej Google Client ID i Secret w ustawieniach."))
    q = {"client_id": cfg("GOOGLE_CLIENT_ID"), "redirect_uri": f"{base_url(req)}/api/social/google/callback",
         "response_type": "code", "scope": G_SCOPES, "access_type": "offline", "prompt": "consent select_account",
         "state": _new_state("google", group)}
    return RedirectResponse("https://accounts.google.com/o/oauth2/v2/auth?" + urllib.parse.urlencode(q))


@router.get("/api/social/google/callback")
def google_callback(req: Request, code: str = "", state: str = "", error: str = ""):
    st = _states.pop(state, None)
    if error or not code or not st:
        return RedirectResponse("/?blad=" + urllib.parse.quote(error or "logowanie przerwane"))
    r = httpx.post("https://oauth2.googleapis.com/token", data={
        "code": code, "client_id": cfg("GOOGLE_CLIENT_ID"), "client_secret": cfg("GOOGLE_CLIENT_SECRET"),
        "redirect_uri": f"{base_url(req)}/api/social/google/callback", "grant_type": "authorization_code"}, timeout=30)
    tok = r.json()
    if "refresh_token" not in tok:
        return RedirectResponse("/?blad=" + urllib.parse.quote("Google nie oddał tokenu: " + str(tok)[:150]))
    ch = httpx.get("https://www.googleapis.com/youtube/v3/channels", params={"part": "snippet", "mine": "true"},
                   headers={"Authorization": f"Bearer {tok['access_token']}"}, timeout=30).json()
    items = ch.get("items") or []
    if not items:
        return RedirectResponse("/?blad=" + urllib.parse.quote("To konto Google nie ma kanału YouTube – wybierz konto kanału."))
    c = items[0]
    _save_account("yt:" + c["id"], {"platform": "youtube", "name": c["snippet"]["title"], "group": st[1],
                                     "refresh_token": tok["refresh_token"], "channel_id": c["id"]})
    threading.Thread(target=refresh_all, daemon=True).start()
    return RedirectResponse("/?ok=youtube")


def _hx(method, url, **kw):
    """Zapytanie z ponowieniem przy zerwanym połączeniu ([Errno 104] itp.)."""
    for attempt in range(4):
        try:
            return httpx.request(method, url, **kw)
        except httpx.TransportError:
            if attempt == 3:
                from agency import _curl
                return _curl(method, url, **kw)
            time.sleep(2 * (attempt + 1))


def _google_access(acc):
    r = _hx("POST", "https://oauth2.googleapis.com/token", data={
        "client_id": cfg("GOOGLE_CLIENT_ID"), "client_secret": cfg("GOOGLE_CLIENT_SECRET"),
        "refresh_token": acc["refresh_token"], "grant_type": "refresh_token"}, timeout=30).json()
    if "access_token" not in r:
        raise RuntimeError("Google: połącz kanał ponownie (" + r.get("error", "?") + ")")
    return r["access_token"]


def _iso_dur(s):
    m = re.fullmatch(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", s or "")
    if not m:
        return None
    d, h, mi, se = (int(x or 0) for x in m.groups())
    return d * 86400 + h * 3600 + mi * 60 + se


def fetch_youtube(acc):
    h = {"Authorization": f"Bearer {_google_access(acc)}"}
    api = "https://www.googleapis.com/youtube/v3"
    ch = httpx.get(f"{api}/channels", params={"part": "snippet,statistics,contentDetails", "id": acc["channel_id"]},
                   headers=h, timeout=30).json()["items"][0]
    stats = ch["statistics"]
    uploads = ch["contentDetails"]["relatedPlaylists"]["uploads"]
    pl = httpx.get(f"{api}/playlistItems", params={"part": "contentDetails", "playlistId": uploads, "maxResults": 25},
                   headers=h, timeout=30).json()
    ids = [i["contentDetails"]["videoId"] for i in pl.get("items", [])]
    posts = []
    if ids:
        vids = httpx.get(f"{api}/videos", params={"part": "snippet,statistics,contentDetails,status", "id": ",".join(ids)},
                         headers=h, timeout=30).json().get("items", [])
        for v in vids:
            s = v.get("statistics", {})
            st = v.get("status") or {}
            # film zaplanowany w YT Studio: publishedAt = moment wgrania, prawdziwa data publikacji jest w status.publishAt
            sched = st.get("privacyStatus") == "private" and bool(st.get("publishAt"))
            ts = st["publishAt"] if sched else v["snippet"]["publishedAt"]
            posts.append({"id": v["id"], "title": v["snippet"]["title"], "date": ts[:10],
                          "ts": ts, "scheduled": sched, "private": st.get("privacyStatus") == "private" and not sched, "dur": _iso_dur(v.get("contentDetails", {}).get("duration", "")),
                          "url": f"https://youtu.be/{v['id']}",
                          "thumb": (v["snippet"].get("thumbnails", {}).get("medium") or {}).get("url", ""),
                          "views": int(s.get("viewCount", 0)), "likes": int(s.get("likeCount", 0)),
                          "comments": int(s.get("commentCount", 0))})
    end = date.today()
    start = end - timedelta(days=27)
    daily = []
    try:
        rep = httpx.get("https://youtubeanalytics.googleapis.com/v2/reports", params={
            "ids": "channel==MINE", "startDate": start.isoformat(), "endDate": end.isoformat(),
            "metrics": "views,estimatedMinutesWatched,subscribersGained,subscribersLost", "dimensions": "day", "sort": "day"},
            headers=h, timeout=30).json()
        daily = [{"date": r[0], "views": r[1], "minutes": r[2], "subs": r[3] - r[4]} for r in rep.get("rows", [])]
    except Exception:
        pass
    return {"nazwa": ch["snippet"].get("title"), "followers": int(stats.get("subscriberCount", 0)), "followers_label": "subskrypcje",
            "total_views": int(stats.get("viewCount", 0)), "media_count": int(stats.get("videoCount", 0)),
            "views_28d": sum(d["views"] for d in daily) if daily else None,
            "minutes_28d": sum(d["minutes"] for d in daily) if daily else None,
            "followers_28d": sum(d["subs"] for d in daily) if daily else None,
            "daily": daily, "posts": posts}


# ---- Instagram (Instagram API z logowaniem przez Instagram – konta firmowe i twórcy)
IG_SCOPES = "instagram_business_basic,instagram_business_manage_insights,instagram_business_manage_comments,instagram_business_content_publish"
IG = "https://graph.instagram.com"


@router.get("/api/social/instagram/connect")
def ig_connect(req: Request, group: str = "prywatne"):
    if not cfg("IG_APP_ID"):
        return RedirectResponse("/?blad=" + urllib.parse.quote("Najpierw wklej Instagram App ID i Secret w ustawieniach."))
    q = {"client_id": cfg("IG_APP_ID"), "redirect_uri": f"{base_url(req)}/api/social/instagram/callback",
         "response_type": "code", "scope": IG_SCOPES, "state": _new_state("instagram", group), "force_reauth": "true"}
    return RedirectResponse("https://www.instagram.com/oauth/authorize?" + urllib.parse.urlencode(q))


@router.get("/api/social/instagram/callback")
def ig_callback(req: Request, code: str = "", state: str = "", error: str = "", error_description: str = ""):
    st = _states.pop(state, None)
    if error or not code or not st:
        return RedirectResponse("/?blad=" + urllib.parse.quote(error_description or error or "logowanie przerwane"))
    code = code.split("#")[0]
    short = httpx.post("https://api.instagram.com/oauth/access_token", data={
        "client_id": cfg("IG_APP_ID"), "client_secret": cfg("IG_APP_SECRET"), "grant_type": "authorization_code",
        "redirect_uri": f"{base_url(req)}/api/social/instagram/callback", "code": code}, timeout=30).json()
    if "access_token" not in short:
        return RedirectResponse("/?blad=" + urllib.parse.quote("Instagram: " + str(short)[:200]))
    long = httpx.get(f"{IG}/access_token", params={"grant_type": "ig_exchange_token", "client_secret": cfg("IG_APP_SECRET"),
                                                  "access_token": short["access_token"]}, timeout=30).json()
    tok = long.get("access_token", short["access_token"])
    me = httpx.get(f"{IG}/me", params={"fields": "user_id,username", "access_token": tok}, timeout=30).json()
    if "username" not in me:
        return RedirectResponse("/?blad=" + urllib.parse.quote("Instagram: " + str(me)[:200]))
    _save_account("ig:" + str(me.get("user_id") or me.get("id")), {
        "platform": "instagram", "name": "@" + me["username"], "group": st[1], "token": tok,
        "token_at": time.time()})
    threading.Thread(target=refresh_all, daemon=True).start()
    return RedirectResponse("/?ok=instagram")


FB = "https://graph.facebook.com/v21.0"
FB_SCOPES = "pages_show_list,pages_read_engagement,pages_manage_posts,business_management"


@router.get("/api/social/facebook/connect")
def fb_connect(req: Request, group: str = "prywatne"):
    if not cfg("FB_APP_ID"):
        return RedirectResponse("/?blad=" + urllib.parse.quote("Najpierw wklej Facebook App ID i Secret w ustawieniach."))
    q = {"client_id": cfg("FB_APP_ID"), "redirect_uri": f"{base_url(req)}/api/social/facebook/callback",
         "response_type": "code", "scope": FB_SCOPES, "state": _new_state("facebook", group), "auth_type": "rerequest"}
    return RedirectResponse("https://www.facebook.com/v21.0/dialog/oauth?" + urllib.parse.urlencode(q))


@router.get("/api/social/facebook/callback")
def fb_callback(req: Request, code: str = "", state: str = "", error: str = "", error_description: str = ""):
    st = _states.pop(state, None)
    if error or not code or not st:
        return RedirectResponse("/?blad=" + urllib.parse.quote(error_description or error or "logowanie przerwane"))
    short = httpx.get(f"{FB}/oauth/access_token", params={"client_id": cfg("FB_APP_ID"), "client_secret": cfg("FB_APP_SECRET"),
                      "redirect_uri": f"{base_url(req)}/api/social/facebook/callback", "code": code}, timeout=30).json()
    if "access_token" not in short:
        return RedirectResponse("/?blad=" + urllib.parse.quote("Facebook: " + str(short)[:200]))
    long = httpx.get(f"{FB}/oauth/access_token", params={"grant_type": "fb_exchange_token", "client_id": cfg("FB_APP_ID"),
                     "client_secret": cfg("FB_APP_SECRET"), "fb_exchange_token": short["access_token"]}, timeout=30).json()
    utok = long.get("access_token", short["access_token"])
    pages = httpx.get(f"{FB}/me/accounts", params={"fields": "id,name,access_token", "limit": 50, "access_token": utok}, timeout=30).json()
    L = pages.get("data") or []
    if not L:   # strona w portfolio biznesowym – szukamy przez firmy
        try:
            bz = httpx.get(f"{FB}/me/businesses", params={"fields": "owned_pages{id,name,access_token},client_pages{id,name,access_token}",
                           "access_token": utok}, timeout=30).json()
            for b in bz.get("data") or []:
                for kk in ("owned_pages", "client_pages"):
                    L += [p for p in (b.get(kk) or {}).get("data", []) if p.get("access_token")]
        except Exception:
            pass
    if not L:
        try:
            perms = httpx.get(f"{FB}/me/permissions", params={"access_token": utok}, timeout=30).json().get("data") or []
            ok = ", ".join(p["permission"] for p in perms if p.get("status") == "granted")
            no = ", ".join(p["permission"] for p in perms if p.get("status") != "granted")
        except Exception:
            ok = no = "?"
        try:
            kto = httpx.get(f"{FB}/me", params={"fields": "id,name", "access_token": utok}, timeout=30).json().get("name", "?")
        except Exception:
            kto = "?"
        return RedirectResponse("/?blad=" + urllib.parse.quote(f"Facebook nie dał dostępu do żadnej strony (zalogowany jako: {kto}). Przyznane: {ok or 'brak'}. Odrzucone: {no or 'brak'}. "
                                "Połącz jeszcze raz i na ekranie zgód kliknij Edytuj dostęp, zaznacz swoją stronę."))
    for p in L:   # token strony z długiego tokenu użytkownika nie wygasa
        _save_account("fb:" + str(p["id"]), {"platform": "facebook", "name": p["name"], "group": st[1], "token": p["access_token"],
                                            "token_at": time.time()})
    threading.Thread(target=refresh_all, daemon=True).start()
    return RedirectResponse("/?ok=facebook")


def fetch_facebook(a):
    tok = a["token"]
    me = httpx.get(f"{FB}/me", params={"fields": "id,name,followers_count,fan_count", "access_token": tok}, timeout=30).json()
    if "id" not in me:
        raise RuntimeError("Facebook: " + str((me.get("error") or {}).get("message") or me)[:160] + " – połącz stronę ponownie")
    raw = httpx.get(f"{FB}/me/published_posts", params={
        "fields": "id,message,created_time,permalink_url,full_picture,shares,reactions.summary(total_count).limit(0),"
                  "comments.summary(total_count).limit(0),attachments{media_type,target{id}}",
        "limit": 25, "access_token": tok}, timeout=30).json().get("data", [])
    posts = []
    for m in raw:
        att = ((m.get("attachments") or {}).get("data") or [{}])[0]
        typ = (att.get("media_type") or "").lower()
        views = 0
        if "video" in typ and (att.get("target") or {}).get("id"):
            vid = att["target"]["id"]
            for met in ("blue_reels_play_count", "total_video_views"):
                try:
                    r = httpx.get(f"{FB}/{vid}/video_insights", params={"metric": met, "access_token": tok}, timeout=20).json()
                    v = ((r.get("data") or [{}])[0].get("values") or [{}])[0].get("value")
                    if v:
                        views = int(v)
                        break
                except Exception:
                    pass
        if not views:   # bez danych o wyświetleniach – choć interakcje, żeby post nie wisiał na zerze
            try:
                r = httpx.get(f"{FB}/{m['id']}/insights", params={"metric": "post_impressions_unique", "access_token": tok}, timeout=20).json()
                views = int(((r.get("data") or [{}])[0].get("values") or [{}])[0].get("value") or 0)
            except Exception:
                pass
        ts = m.get("created_time", "")
        posts.append({"id": m["id"], "title": (m.get("message") or "").split("\n")[0][:90], "date": ts[:10], "ts": ts,
                      "url": m.get("permalink_url", ""), "thumb": m.get("full_picture", ""),
                      "type": "REELS" if "video" in typ else ("CAROUSEL_ALBUM" if "album" in typ else "IMAGE"),
                      "views": views, "likes": ((m.get("reactions") or {}).get("summary") or {}).get("total_count", 0),
                      "comments": ((m.get("comments") or {}).get("summary") or {}).get("total_count", 0),
                      "shares": (m.get("shares") or {}).get("count", 0)})
    cut = (date.today() - timedelta(days=28)).isoformat()
    return {"nazwa": me.get("name"), "followers": me.get("followers_count") or me.get("fan_count") or 0, "followers_label": "obserwujący",
            "media_count": len(posts), "views_28d": sum(p["views"] for p in posts if p["date"] >= cut), "daily": [], "posts": posts}


def _ig_token(key, acc):
    # token ważny 60 dni – odświeżamy, gdy ma ponad 20 dni
    if time.time() - acc.get("token_at", 0) > 20 * 86400:
        r = _hx("GET", f"{IG}/refresh_access_token", params={"grant_type": "ig_refresh_token", "access_token": acc["token"]},
                      timeout=30).json()
        if "access_token" in r:
            acc["token"], acc["token_at"] = r["access_token"], time.time()
            _save_account(key, {"token": acc["token"], "token_at": acc["token_at"]})
    return acc["token"]


def _ig_insights(mid, tok):
    for metrics in ("views,reach,saved,shares", "reach,saved,shares", "reach"):
        r = httpx.get(f"{IG}/{mid}/insights", params={"metric": metrics, "access_token": tok}, timeout=30).json()
        if "data" in r:
            return {m["name"]: (m.get("values") or [{}])[0].get("value", 0) for m in r["data"]}
    return {}


def fetch_instagram(key, acc):
    tok = _ig_token(key, acc)
    me = httpx.get(f"{IG}/me", params={"fields": "username,followers_count,media_count", "access_token": tok},
                   timeout=30).json()
    if "error" in me:
        raise RuntimeError("Instagram: " + me["error"].get("message", "błąd") + " – połącz konto ponownie")
    media = httpx.get(f"{IG}/me/media", params={
        "fields": "id,caption,media_type,media_product_type,permalink,timestamp,like_count,comments_count,thumbnail_url,media_url",
        "limit": 25, "access_token": tok}, timeout=30).json().get("data", [])
    posts = []
    for m in media:
        ins = _ig_insights(m["id"], tok)
        posts.append({"id": m["id"], "title": (m.get("caption") or "").split("\n")[0][:90],
                      "date": m.get("timestamp", "")[:10], "ts": m.get("timestamp", ""), "url": m.get("permalink", ""),
                      "thumb": m.get("thumbnail_url") or (m.get("media_url") if m.get("media_type") == "IMAGE" else ""),
                      "type": m.get("media_product_type") or m.get("media_type"),
                      "views": ins.get("views") or ins.get("reach") or 0, "reach": ins.get("reach"),
                      "likes": m.get("like_count", 0), "comments": m.get("comments_count", 0),
                      "saved": ins.get("saved"), "shares": ins.get("shares")})
    cut = (date.today() - timedelta(days=28)).isoformat()
    return {"nazwa": "@" + me["username"] if me.get("username") else None, "followers": me.get("followers_count", 0), "followers_label": "obserwujący",
            "media_count": me.get("media_count", 0),
            "views_28d": sum(p["views"] for p in posts if p["date"] >= cut), "daily": [], "posts": posts}


# ---- TikTok: Apify (jeśli jest token i kredyty), a bez niego darmowo – strona profilu + yt-dlp
def fetch_tiktok(handle):
    try:                       # połączone konto TikTok (oficjalne API) – najdokładniejsze
        import tiktok_pub
        r = tiktok_pub.stats(handle)
        if r:
            return r
    except Exception as e:
        print("tiktok api stats", e, flush=True)
    if cfg("APIFY_TOKEN"):
        try:
            return fetch_tiktok_apify(handle)
        except Exception as e:
            apify_err = str(e)
        try:
            return fetch_tiktok_free(handle)
        except Exception as e:
            raise RuntimeError(f"{apify_err}; darmowa metoda też nie zadziałała: {e}")
    return fetch_tiktok_free(handle)


_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
       "Chrome/129.0.0.0 Safari/537.36")


def fetch_tiktok_free(handle):
    """Bez Apify: liczby profilu z publicznej strony TikToka, lista filmów przez yt-dlp."""
    stats, err, sec = {}, "", ""
    try:
        r = httpx.get(f"https://www.tiktok.com/@{handle}", headers={"User-Agent": _UA, "Accept-Language": "en-US,en;q=0.9"},
                      timeout=30, follow_redirects=True)
        m = re.search(r'<script id="__UNIVERSAL_DATA_FOR_REHYDRATION__"[^>]*>(.*?)</script>', r.text, re.S)
        if m:
            ui = json.loads(m.group(1)).get("__DEFAULT_SCOPE__", {}).get("webapp.user-detail", {}).get("userInfo", {})
            stats = ui.get("statsV2") or ui.get("stats") or {}
            sec = (ui.get("user") or {}).get("secUid", "")
        if not stats:
            err = f"strona profilu bez danych (HTTP {r.status_code})"
    except Exception as e:
        err = f"strona profilu: {e}"
    posts = []
    try:
        import yt_dlp
        class _Q:  # yt-dlp bez wypisywania błędów na konsolę – i tak zbieramy je niżej
            debug = info = warning = staticmethod(lambda *a, **k: None)
            error = staticmethod(lambda m, *a, **k: _errs.append(str(m)))
        _errs = []
        opts = {"quiet": True, "no_warnings": True, "logger": _Q(), "skip_download": True, "playlistend": 25, "ignoreerrors": True,
                "http_headers": {"User-Agent": _UA}}
        with yt_dlp.YoutubeDL(opts) as y:
            # secUid ze strony profilu omija najczęstszy błąd yt-dlp („Unable to extract secondary user ID")
            info = y.extract_info(f"tiktokuser:{sec}" if sec else f"https://www.tiktok.com/@{handle}", download=False) or {}
        if not info.get("entries") and _errs:
            raise RuntimeError(_errs[-1].replace("ERROR: ", "")[:120])
        for i in [x for x in (info.get("entries") or []) if x][:25]:
            ts = datetime.fromtimestamp(i["timestamp"], timezone.utc).isoformat() if i.get("timestamp") else ""
            posts.append({"id": str(i.get("id")), "title": (i.get("description") or i.get("title") or "")[:90],
                          "date": ts[:10], "ts": ts, "dur": i.get("duration"),
                          "url": i.get("webpage_url") or f"https://www.tiktok.com/@{handle}/video/{i.get('id')}",
                          "thumb": i.get("thumbnail") or "", "views": i.get("view_count") or 0,
                          "likes": i.get("like_count") or 0, "comments": i.get("comment_count") or 0,
                          "shares": i.get("repost_count") or 0, "saved": i.get("save_count")})
            if not stats and i.get("channel_follower_count"):
                stats = {"followerCount": i["channel_follower_count"]}
    except Exception as e:
        err = (err + "; " if err else "") + f"lista filmów: {str(e)[:120]}"
    if not stats and not posts:
        raise RuntimeError(f"TikTok (darmowo): {err or 'brak danych – profil prywatny albo TikTok zablokował serwer'}")
    cut = (date.today() - timedelta(days=28)).isoformat()
    return {"followers": int(stats.get("followerCount") or 0), "followers_label": "obserwujący",
            "media_count": int(stats.get("videoCount") or len(posts)),
            "views_28d": sum(p["views"] for p in posts if p["date"] >= cut), "daily": [], "posts": posts,
            "source": "free"}


def fetch_tiktok_apify(handle):
    tok = cfg("APIFY_TOKEN")
    r = httpx.post("https://api.apify.com/v2/acts/clockworks~tiktok-scraper/run-sync-get-dataset-items",
                   params={"token": tok, "timeout": 240},
                   json={"profiles": [handle], "resultsPerPage": 25, "shouldDownloadVideos": False,
                         "shouldDownloadCovers": False, "shouldDownloadSubtitles": False}, timeout=300)
    items = r.json() if r.status_code < 300 else []
    if not isinstance(items, list) or not items:
        why = {401: "zły token Apify – wklej nowy w ustawieniach", 402: "skończyły się darmowe kredyty Apify w tym miesiącu",
               403: "Apify odmówił dostępu – sprawdź token", 429: "limit zapytań Apify – spróbuje później"}.get(r.status_code)
        if not why:
            try:
                why = (r.json().get("error") or {}).get("message", "")[:120] if r.status_code >= 300 else "profil bez filmów albo prywatny"
            except Exception:
                why = f"kod {r.status_code}"
        raise RuntimeError(f"TikTok/Apify: {why}")
    author = items[0].get("authorMeta", {})
    posts = [{"id": str(i.get("id")), "title": (i.get("text") or "")[:90], "date": (i.get("createTimeISO") or "")[:10],
              "ts": i.get("createTimeISO") or "", "dur": (i.get("videoMeta") or {}).get("duration"),
              "url": i.get("webVideoUrl", ""), "thumb": (i.get("videoMeta") or {}).get("coverUrl", ""),
              "views": i.get("playCount", 0), "likes": i.get("diggCount", 0), "comments": i.get("commentCount", 0),
              "shares": i.get("shareCount", 0), "saved": i.get("collectCount")} for i in items]
    cut = (date.today() - timedelta(days=28)).isoformat()
    return {"followers": author.get("fans", 0), "followers_label": "obserwujący", "media_count": author.get("video", 0),
            "views_28d": sum(p["views"] for p in posts if p["date"] >= cut), "daily": [], "posts": posts}


# ---------------------------------------------------------------- odświeżanie
_running = threading.Event()


def refresh_all(tiktok=True):
    if _running.is_set():
        return
    _running.set()
    try:
        cache = _read("cache.json", {})
        out = cache.get("accounts", {})
        todo = [(k, a) for k, a in _accounts().items()]
        if tiktok:
            todo += _tiktok()
        for k, a in todo:
            try:
                if a["platform"] == "youtube":
                    d = fetch_youtube(a)
                elif a["platform"] == "instagram":
                    d = fetch_instagram(k, a)
                elif a["platform"] == "facebook":
                    d = fetch_facebook(a)
                else:
                    d = fetch_tiktok(a["handle"])
                prev = out.get(k, {})
                hist = prev.get("history", [])
                today = date.today().isoformat()
                hist = [h for h in hist if h["date"] != today] + [{"date": today, "followers": d.get("followers", 0)}]
                if a["platform"] == "youtube" and d.get("daily"):
                    # wstecz z dziennych przyrostów subskrypcji (YouTube Analytics) – wykres obserwujących od razu ma 28 dni
                    have, run, back = {h["date"] for h in hist}, d.get("followers", 0), []
                    for x in sorted(d["daily"], key=lambda x: x["date"], reverse=True):
                        if x["date"] < today and x["date"] not in have:
                            back.append({"date": x["date"], "followers": run})
                        run -= x.get("subs", 0)
                    hist = sorted(hist + back, key=lambda h: h["date"])
                # historia wyświetleń każdego posta (z kolejnych odświeżeń) – do wykresu w podglądzie posta
                ph_old, ph = prev.get("post_hist", {}), {}
                stamp = time.strftime("%Y-%m-%dT%H:%M")
                cut72 = time.strftime("%Y-%m-%dT%H:%M", time.localtime(time.time() - 72 * 3600))
                for p in d.get("posts", []):
                    pts = [x for x in ph_old.get(p["id"], []) if x[0][:13] != stamp[:13]] + [[stamp, p.get("views") or 0]]
                    # ostatnie 72 h – każde odświeżenie; starsze – jeden punkt na dzień (ostatni)
                    old, recent = {}, []
                    for x in pts:
                        if x[0] < cut72:
                            old[x[0][:10]] = x
                        else:
                            recent.append(x)
                    ph[p["id"]] = (sorted(old.values()) + recent)[-300:]
                d["post_hist"] = ph
                nz = d.pop("nazwa", None)   # zmiana nazwy/nicku na platformie → aktualizujemy ją w Centrum
                if nz and nz != a.get("name") and k in _accounts():
                    with _lock:
                        t = _read("tokens.json", {})
                        if k in t:
                            t[k]["name"] = nz; _write("tokens.json", t)
                    a = {**a, "name": nz}
                out[k] = {**d, "platform": a["platform"], "name": a.get("name"), "group": a.get("group", "prywatne"),
                          "updated": time.time(), "error": None, "history": hist[-400:]}
            except Exception as e:
                out.setdefault(k, {"platform": a["platform"], "name": a.get("name"), "group": a.get("group", "prywatne"),
                                   "posts": [], "daily": []})
                out[k]["error"] = str(e)[:300]
        live = set(_accounts()) | {k for k, _ in _tiktok()}
        out = {k: v for k, v in out.items() if k in live}
        _write("cache.json", {"accounts": out, "updated": time.time()})
        from extra import after_refresh
        after_refresh(out)
    finally:
        _running.clear()


_post_cache = {}


@router.get("/api/social/post")
def post_details(key: str, id: str):
    """Szczegóły jednego posta. YouTube: statystyki z YouTube Analytics (czas oglądania, % obejrzenia, wykres dzienny)."""
    acc = _accounts().get(key)
    if not acc or acc.get("platform") != "youtube":
        return {"extra": None}
    ck = (key, id)
    if ck in _post_cache and time.time() - _post_cache[ck][0] < 3600:
        return _post_cache[ck][1]
    try:
        h = {"Authorization": f"Bearer {_google_access(acc)}"}
        v = httpx.get("https://www.googleapis.com/youtube/v3/videos", params={"part": "snippet,contentDetails", "id": id},
                      headers=h, timeout=30).json().get("items", [{}])[0]
        pub = (v.get("snippet", {}).get("publishedAt") or date.today().isoformat())[:10]
        end = date.today().isoformat()
        base = {"ids": "channel==MINE", "startDate": pub, "endDate": end, "filters": f"video=={id}"}
        url = "https://youtubeanalytics.googleapis.com/v2/reports"
        tot = httpx.get(url, params={**base, "metrics": "views,estimatedMinutesWatched,averageViewDuration,averageViewPercentage,subscribersGained,shares"},
                        headers=h, timeout=30).json()
        row = (tot.get("rows") or [[0, 0, 0, 0, 0, 0]])[0]
        day = httpx.get(url, params={**base, "metrics": "views", "dimensions": "day", "sort": "day"}, headers=h, timeout=30).json()
        out = {"extra": {"minutes": row[1], "avg_duration": row[2], "avg_percent": row[3], "subs": row[4], "shares": row[5],
                         "duration": v.get("contentDetails", {}).get("duration", ""),
                         "daily": [{"date": r[0], "views": r[1]} for r in day.get("rows", [])][-400:]}}
    except Exception as e:
        out = {"extra": None, "error": str(e)[:200]}
    _post_cache[ck] = (time.time(), out)
    return out


@router.get("/api/social/summary")
def summary():
    c = _read("cache.json", {})
    c["accounts"] = {k: a for k, a in (c.get("accounts") or {}).items() if a.get("group", "prywatne") not in OFF}
    c["refreshing"] = _running.is_set()
    c["groups"] = GROUPS
    return c


@router.post("/api/social/refresh")
def refresh():
    if not _running.is_set():
        threading.Thread(target=refresh_all, daemon=True).start()
    return {"ok": True}


def _scheduler():
    # co godzinę YouTube, Instagram i TikTok (darmowa metoda); z płatnym Apify TikTok raz na 6 h, żeby nie palić kredytów
    time.sleep(120)
    n = 0
    while True:
        try:
            refresh_all(tiktok=(not cfg("APIFY_TOKEN") or n % 6 == 0))
        except Exception as e:
            print("social refresh error", e, flush=True)
        n += 1
        time.sleep(3600)


threading.Thread(target=_scheduler, daemon=True).start()


_usun_strimy()
