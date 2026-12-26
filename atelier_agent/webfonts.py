"""Inline Google/Bunny web fonts so the offline renderer lays text out with the faces visitors will see."""

from __future__ import annotations

import base64
import hashlib
import html as _html
import os
import re
import tempfile
import time
import urllib.parse
import urllib.request
from pathlib import Path

CSS_HOSTS = {"fonts.googleapis.com", "fonts.bunny.net"}
FILE_HOSTS = {"fonts.gstatic.com", "fonts.bunny.net"}
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0 Safari/537.36"
MAX_CSS = 512 * 1024
MAX_FILE = 400 * 1024
MAX_TOTAL = 1200 * 1024
MAX_FILES = 12
# The screenshot tool gives the whole render 20 seconds, so a slow font host must not use it up.
FETCH_BUDGET_SECONDS = 8.0
_LINK = re.compile(r"<link\b[^>]*>", re.I)
_HREF = re.compile(r"""\bhref\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))""", re.I)
_FACE = re.compile(r"(?:/\*\s*([\w\-\[\]]+)\s*\*/\s*)?(@font-face\s*\{[^}]*\})", re.I)
_SRC = re.compile(r"""url\(\s*["']?(https?:[^"')]+|[^"')]+\.woff2[^"')]*)["']?\s*\)\s*format\(\s*["']?woff2""", re.I)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


_opener = urllib.request.build_opener(_NoRedirect)
_cache = Path(tempfile.gettempdir()) / f"atelier-webfonts-{os.getuid()}"


def _cache_usable() -> bool:
    try:
        _cache.mkdir(mode=0o700, exist_ok=True)
        return not _cache.is_symlink() and _cache.stat().st_uid == os.getuid()
    except OSError:
        return False


def _get(url: str, hosts: set[str], limit: int, deadline: float) -> bytes:
    p = urllib.parse.urlsplit(url)
    if p.scheme != "https" or p.hostname not in hosts or p.port not in (None, 443):
        raise ValueError("font host not allowed")
    cached = _cache_usable()
    f = _cache / hashlib.sha256(url.encode()).hexdigest()
    if cached and f.is_file():
        return f.read_bytes()
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise ValueError("font fetch budget used up")
    with _opener.open(urllib.request.Request(url, headers={"User-Agent": UA}), timeout=min(4.0, remaining)) as r:
        data = r.read(limit + 1)
    if len(data) > limit:
        raise ValueError("font response too large")
    if cached:
        try:
            tmp = f.with_suffix(f".{os.getpid()}")
            tmp.write_bytes(data)
            tmp.replace(f)
        except OSError:
            pass
    return data


def inline_web_fonts(markup: str) -> tuple[str, list[str]]:
    """Swap font stylesheet links for inline @font-face rules. Returns (markup, families loaded)."""
    total = count = 0
    deadline = time.monotonic() + FETCH_BUDGET_SECONDS
    families: list[str] = []

    def swap(m: re.Match[str]) -> str:
        nonlocal total, count
        tag = m.group(0)
        h = _HREF.search(tag)
        url = _html.unescape(next((g for g in h.groups() if g), "")) if h else ""
        if url.startswith("//"):
            url = "https:" + url
        if "stylesheet" not in tag.lower() or urllib.parse.urlsplit(url).hostname not in CSS_HOSTS:
            return tag
        out = []
        try:
            css = _get(url, CSS_HOSTS, MAX_CSS, deadline).decode("utf-8", "replace")
            for subset, face in _FACE.findall(css):
                src = _SRC.search(face)
                if (subset and subset != "latin") or not src or count >= MAX_FILES:
                    continue
                file_url = urllib.parse.urljoin(url, src.group(1))
                data = _get(file_url, FILE_HOSTS, MAX_FILE, deadline)
                if total + len(data) > MAX_TOTAL:
                    break
                total += len(data)
                count += 1
                uri = f"src:url(data:font/woff2;base64,{base64.b64encode(data).decode()}) format('woff2')"
                face = re.sub(r"src\s*:[^;}]*", lambda _m: uri, face, flags=re.I)
                face = re.sub(r"unicode-range\s*:[^;}]*;?", "", face, flags=re.I)
                out.append(face)
                fam = re.search(r"""font-family\s*:\s*["']?([^"';}]+)""", face, re.I)
                if fam and fam.group(1).strip() not in families:
                    families.append(fam.group(1).strip())
        except (OSError, ValueError):
            pass
        return f"<style>{''.join(out)}</style>" if out else tag

    return _LINK.sub(swap, markup), families
