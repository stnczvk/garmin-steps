"""Zapytania do Claude'a: gdy model nie przyjmie wyłączenia „myślenia” (400), ponów bez tego ustawienia.
Wystarczy `import ai_fix` – podmienia urllib.request.urlopen tylko dla api.anthropic.com."""
import json, urllib.error, urllib.request

_orig = urllib.request.urlopen


def _urlopen(req, *a, **kw):
    try:
        return _orig(req, *a, **kw)
    except urllib.error.HTTPError as e:
        url = getattr(req, "full_url", str(req))
        data = getattr(req, "data", None)
        if e.code != 400 or "anthropic" not in url or not data:
            raise
        try:
            body = json.loads(data.decode())
        except Exception:
            raise e
        if "thinking" not in body:
            raise
        body.pop("thinking")
        nr = urllib.request.Request(url, data=json.dumps(body).encode(), headers=dict(req.header_items()), method=req.get_method())
        return _orig(nr, *a, **kw)


if getattr(urllib.request.urlopen, "__name__", "") != "_urlopen":
    urllib.request.urlopen = _urlopen
