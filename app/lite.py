"""Lekkie kopie filmów do oglądania w centrum (540x960, mały bitrate) – oryginał 1080p/wysoki bitrate lagował przy odtwarzaniu.
Pobieranie i publikacja zawsze biorą oryginał."""
import hashlib, os, subprocess, threading
from pathlib import Path

DIR = Path(os.environ.get("SOCIAL_HOME", "/root/social")) / "podglady"
_lock, _busy = threading.Lock(), set()


def _dst(src):
    st = os.stat(src)
    return DIR / (hashlib.sha1(f"{src}|{st.st_mtime_ns}|{st.st_size}|v2".encode()).hexdigest()[:16] + ".mp4")


def _build(src, dst):
    try:
        with _lock:   # jedna kopia naraz, niski priorytet – nie przeszkadza montażom
            if dst.exists():
                return
            DIR.mkdir(parents=True, exist_ok=True)
            tmp = dst.with_suffix(".part.mp4")
            r = subprocess.run(["nice", "-n", "15", "ffmpeg", "-y", "-v", "error", "-i", str(src),
                                "-vf", "scale='if(gt(iw,ih),-2,720)':'if(gt(iw,ih),720,-2)':flags=lanczos", "-c:v", "libx264", "-preset", "veryfast", "-crf", "22",
                                "-maxrate", "5000k", "-bufsize", "10000k", "-pix_fmt", "yuv420p",
                                "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart", str(tmp)],
                               capture_output=True, timeout=1800)
            if r.returncode == 0:
                tmp.replace(dst)
                for old in sorted(DIR.glob("*.mp4"), key=lambda p: p.stat().st_mtime)[:-25]:   # trzymamy ostatnie 25
                    old.unlink(missing_ok=True)
            else:
                tmp.unlink(missing_ok=True)
    finally:
        _busy.discard(str(src))


def lite(src):
    """Ścieżka do lekkiej kopii, jeśli gotowa; inaczej oryginał (a kopia robi się w tle)."""
    try:
        if os.path.getsize(src) < 15 * 1024 * 1024:
            return src
        dst = _dst(src)
        if dst.exists():
            return str(dst)
        if str(src) not in _busy:
            _busy.add(str(src))
            threading.Thread(target=_build, args=(src, dst), daemon=True).start()
    except Exception:
        pass
    return src


def stream(src, req):
    """Film do odtwarzacza bez „zawieszania się”: kopia lekka robi się w tle, a gdy w połowie oglądania stawała się gotowa,
    kolejne kawałki filmu (zapytania Range) przychodziły już z INNEGO pliku – odtwarzacz stawał i trzeba było restartować.
    Teraz pierwsze zapytanie przekierowuje na adres z konkretną wersją pliku (?lv=…) i cały seans idzie z jednego pliku."""
    from fastapi.responses import FileResponse, RedirectResponse
    from urllib.parse import urlencode
    src = str(src)
    lv = req.query_params.get("lv")
    if lv is None:
        cur = lite(src)
        q = dict(req.query_params)
        q["lv"] = "o" if cur == src else Path(cur).stem
        return RedirectResponse(req.url.path + "?" + urlencode(q), status_code=302, headers={"Cache-Control": "no-store"})
    if lv != "o":
        p = DIR / (os.path.basename(lv) + ".mp4")
        if p.is_file():
            return FileResponse(str(p), media_type="video/mp4", headers={"Cache-Control": "private, max-age=3600"})
    return FileResponse(src, media_type="video/mp4", headers={"Cache-Control": "no-cache"})
