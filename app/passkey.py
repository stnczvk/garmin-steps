"""Logowanie Face ID / Touch ID / odciskiem (passkey, WebAuthn) – zamiast wpisywania hasła na telefonie.
Rejestracja tylko z zalogowanej sesji. Klucz publiczny (P-256, ES256) zapisany w passkeys.json; prywatny zostaje w telefonie."""
import base64, hashlib, json, secrets, struct, time

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.exceptions import InvalidSignature
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from social import _read, _write

router = APIRouter()
_CH = {}   # challenge -> (cel, czas)


def b64u(b):
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def unb64u(s):
    s = str(s or "")
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _cbor(b, i=0):
    """Minimalny dekoder CBOR (tylko to, czego potrzebuje WebAuthn: liczby, bajty, tekst, tablice, mapy)."""
    ib = b[i]; mt, ai = ib >> 5, ib & 31; i += 1
    if ai < 24:
        v = ai
    elif ai == 24:
        v = b[i]; i += 1
    elif ai == 25:
        v = struct.unpack(">H", b[i:i + 2])[0]; i += 2
    elif ai == 26:
        v = struct.unpack(">I", b[i:i + 4])[0]; i += 4
    elif ai == 27:
        v = struct.unpack(">Q", b[i:i + 8])[0]; i += 8
    else:
        raise ValueError("CBOR: nieobsługiwana długość")
    if mt == 0:
        return v, i
    if mt == 1:
        return -1 - v, i
    if mt == 2:
        return b[i:i + v], i + v
    if mt == 3:
        return b[i:i + v].decode(), i + v
    if mt == 4:
        out = []
        for _ in range(v):
            x, i = _cbor(b, i); out.append(x)
        return out, i
    if mt == 5:
        out = {}
        for _ in range(v):
            k, i = _cbor(b, i); x, i = _cbor(b, i); out[k] = x
        return out, i
    if mt == 7:
        return {20: False, 21: True, 22: None}.get(ai), i
    raise ValueError("CBOR: nieobsługiwany typ")


def _host(req):
    return (req.headers.get("x-forwarded-host") or req.headers.get("host") or "").split(":")[0]


def _new(cel):
    for k in [k for k, (_, t) in _CH.items() if time.time() - t > 300]:
        _CH.pop(k, None)
    c = secrets.token_bytes(32)
    _CH[b64u(c)] = (cel, time.time())
    return b64u(c)


def _client(req, cdj, typ, cel):
    c = json.loads(cdj)
    if c.get("type") != typ:
        raise ValueError("zły typ")
    ch = _CH.pop(c.get("challenge", ""), None)
    if not ch or ch[0] != cel or time.time() - ch[1] > 300:
        raise ValueError("wyzwanie wygasło – spróbuj jeszcze raz")
    if c.get("origin") != "https://" + _host(req):
        raise ValueError("zły adres strony")


@router.post("/api/passkey/register/start")
def reg_start(req: Request):
    K = _read("passkeys.json", [])
    return {"challenge": _new("reg"), "rp": {"id": _host(req), "name": "Centrum"},
            "user": {"id": b64u(b"centrum-owner"), "name": "centrum", "displayName": "Centrum"},
            "exclude": [k["id"] for k in K]}


@router.post("/api/passkey/register/finish")
async def reg_finish(req: Request):
    b = await req.json()
    try:
        cdj = unb64u(b["clientDataJSON"])
        _client(req, cdj, "webauthn.create", "reg")
        att, _ = _cbor(unb64u(b["attestationObject"]))
        ad = att["authData"]
        if ad[:32] != hashlib.sha256(_host(req).encode()).digest():
            raise ValueError("zła domena")
        if not ad[32] & 0x40:
            raise ValueError("brak klucza w odpowiedzi")
        ln = struct.unpack(">H", ad[53:55])[0]
        cid = ad[55:55 + ln]
        key, _ = _cbor(ad, 55 + ln)
        if key.get(3) != -7 or key.get(-1) != 1:
            raise ValueError("ten rodzaj klucza nie jest obsługiwany")
        K = [k for k in _read("passkeys.json", []) if k["id"] != b64u(cid)]
        K.append({"id": b64u(cid), "x": b64u(key[-2]), "y": b64u(key[-3]), "count": struct.unpack(">I", ad[33:37])[0],
                  "name": str(b.get("name") or "urządzenie")[:40], "at": time.time()})
        _write("passkeys.json", K[-10:])
        return {"ok": True, "ile": len(K)}
    except Exception as e:
        return JSONResponse({"ok": False, "error": str(e)[:160]}, status_code=400)


@router.post("/api/passkey/login/start")
def login_start(req: Request):
    K = _read("passkeys.json", [])
    if not K:
        return {"ok": False}
    return {"ok": True, "challenge": _new("login"), "rpId": _host(req), "allow": [k["id"] for k in K]}


@router.post("/api/passkey/login/finish")
async def login_finish(req: Request):
    from server import COOKIE, _db
    b = await req.json()
    try:
        K = _read("passkeys.json", [])
        k = next((k for k in K if k["id"] == b.get("id")), None)
        if not k:
            raise ValueError("nieznany klucz")
        cdj, ad, sig = unb64u(b["clientDataJSON"]), unb64u(b["authenticatorData"]), unb64u(b["signature"])
        _client(req, cdj, "webauthn.get", "login")
        if ad[:32] != hashlib.sha256(_host(req).encode()).digest():
            raise ValueError("zła domena")
        if not ad[32] & 0x01:
            raise ValueError("brak potwierdzenia użytkownika")
        pub = ec.EllipticCurvePublicNumbers(int.from_bytes(unb64u(k["x"]), "big"), int.from_bytes(unb64u(k["y"]), "big"), ec.SECP256R1()).public_key()
        pub.verify(sig, ad + hashlib.sha256(cdj).digest(), ec.ECDSA(hashes.SHA256()))
        cnt = struct.unpack(">I", ad[33:37])[0]
        if cnt and k.get("count") and cnt <= k["count"]:
            raise ValueError("klucz użyty ponownie – zaloguj się hasłem")
        k["count"], k["last"] = cnt, time.time()
        _write("passkeys.json", K)
    except InvalidSignature:
        return JSONResponse({"ok": False, "error": "podpis się nie zgadza"}, status_code=401)
    except Exception as e:
        return JSONResponse({"ok": False, "error": str(e)[:160]}, status_code=401)
    tok = secrets.token_urlsafe(32)
    _db("INSERT INTO sessions VALUES(?,?)", (tok, time.time()))
    r = JSONResponse({"ok": True})
    r.set_cookie(COOKIE, tok, max_age=400 * 86400, httponly=True, secure=True, samesite="lax")
    return r


@router.get("/api/passkey/list")
def lista():
    return {"klucze": [{"id": k["id"][:8], "name": k.get("name"), "at": k.get("at"), "last": k.get("last")} for k in _read("passkeys.json", [])]}
