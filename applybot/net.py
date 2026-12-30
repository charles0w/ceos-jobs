"""Reading JSON from job sites: compressed, only when it changed, and never more than fits."""
from __future__ import annotations

import base64
import http.client
import json
import threading
import time
import urllib.error
import urllib.request
import zlib
from urllib.parse import unquote, urljoin, urlsplit

AGENT = {"User-Agent": "applybot/0.1 (personal job search)", "Accept-Encoding": "gzip"}
MAX_BYTES = 200_000_000  # the feed is 14 MB and the largest board seen is 15 MB
MAX_SECONDS = 120
TROUBLE = (OSError, http.client.HTTPException)


class BadReply(OSError):
    """The site answered with something we cannot use."""


class _Open(threading.local):
    """One open connection per site and thread. Reusing it halves the time of a small request."""
    def __init__(self):
        self.to = {}


_open = _Open()


def _connect(scheme: str, netloc: str):
    if conn := _open.to.get((scheme, netloc)):
        return conn, True
    kind = http.client.HTTPSConnection if scheme == "https" else http.client.HTTPConnection
    proxy = None if urllib.request.proxy_bypass(netloc) else urllib.request.getproxies().get(scheme)
    if proxy and scheme == "https":
        at = urlsplit(proxy if "://" in proxy else f"http://{proxy}")
        conn = kind(at.hostname, at.port or 80, timeout=40)
        login = base64.b64encode(unquote(f"{at.username}:{at.password or ''}").encode()).decode()
        conn.set_tunnel(netloc, headers={"Proxy-Authorization": f"Basic {login}"} if at.username else {})
    else:
        conn = kind(netloc, timeout=40)
    _open.to[scheme, netloc] = conn
    return conn, False


def _drop(scheme: str, netloc: str) -> None:
    if conn := _open.to.pop((scheme, netloc), None):
        conn.close()


def get(url: str, etag: str | None, limit: int = MAX_BYTES) -> tuple[int, http.client.HTTPMessage, bytes]:
    """One GET, without following redirects."""
    at = urlsplit(url)
    path = (at.path or "/") + (f"?{at.query}" if at.query else "")
    headers = dict(AGENT, **({"If-None-Match": etag} if etag else {}))
    while True:
        conn, reused = _connect(at.scheme, at.netloc)
        try:
            conn.request("GET", path, headers=headers)
            res = conn.getresponse()
            body, size, stop = [], 0, time.monotonic() + MAX_SECONDS
            unzip = zlib.decompressobj(31) if res.headers.get("Content-Encoding") == "gzip" else None
            while piece := res.read1(1 << 16):
                piece = unzip.decompress(piece, limit + 1) if unzip else piece
                body.append(piece)
                size += len(piece)
                if size > limit or time.monotonic() > stop:
                    raise BadReply(f"{at.netloc} sent too much or took too long")
            if (res.length or 0) > 0 or (unzip and body and not unzip.eof):
                raise BadReply(f"{at.netloc} stopped halfway")
            if res.will_close:
                _drop(at.scheme, at.netloc)
            return res.status, res.headers, b"".join(body)
        except zlib.error as err:
            _drop(at.scheme, at.netloc)
            raise BadReply(f"{at.netloc}: {err}") from err
        except (ConnectionError, http.client.HTTPException):
            _drop(at.scheme, at.netloc)
            if not reused:  # an idle connection the site had closed gets one fresh try
                raise
        except BaseException:
            _drop(at.scheme, at.netloc)
            raise


def fetch(url: str, etag: str | None = None) -> tuple[object | None, str | None]:
    """GET JSON. Returns (None, etag) when nothing changed since last time."""
    for _ in range(4):
        status, headers, body = get(url, etag)
        if status == 304:
            return None, etag
        if status in (301, 302, 303, 307, 308) and headers.get("Location"):
            url = urljoin(url, headers["Location"])
            continue
        if status != 200:
            raise urllib.error.HTTPError(url, status, http.client.responses.get(status, "error"), headers, None)
        try:
            return json.loads(body), headers.get("ETag")
        except ValueError:
            break
    raise BadReply(f"{urlsplit(url).netloc} did not send a job list")
