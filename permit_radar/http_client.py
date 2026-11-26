"""A small, polite HTTP session built on the standard library only.

Deliberately dependency-free so the scraper runs anywhere Python does,
including a bare GitHub Actions runner, with no pip install step.

Behaviour that matters for scraping a county portal:
  * one request per second by default, enforced globally on the session
  * a real cookie jar, because eTRAKiT hands out an ASP.NET session and two
    WAF cookies on first contact and 503s every request made without them
  * an honest User-Agent naming the project and a contact address
  * retries with backoff on transient errors only, never on a block
  * hard stop on CAPTCHA or login walls
"""

from __future__ import annotations

import gzip
import http.cookiejar
import io
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib

from . import USER_AGENT
from .errors import BlockedError

# Markers that mean "this response is a challenge, not data". Checked against
# response bodies; any hit aborts the run instead of triggering a retry.
_CAPTCHA_MARKERS = (
    "g-recaptcha",
    "grecaptcha.render",
    "hcaptcha",
    "Are you a robot",
    "unusual traffic",
    "Access Denied",
    "Request Rejected",
)

# Status codes worth retrying. 503 is included because the portal returns it
# for a cold session, which a retry after the warm-up GET resolves.
_RETRY_STATUS = frozenset({429, 500, 502, 503, 504})


class Response:
    """A fetched document plus the request identity that produced it."""

    __slots__ = ("url", "status", "body", "from_cache", "request_body")

    def __init__(self, url, status, body, request_body=None, from_cache=False):
        self.url = url
        self.status = status
        self.body = body
        self.request_body = request_body
        self.from_cache = from_cache

    @property
    def text(self):
        return self.body

    def __repr__(self):
        tag = " (cached)" if self.from_cache else ""
        return f"<Response {self.status} {self.url} {len(self.body)}b{tag}>"


def _decode(raw, headers):
    encoding = (headers.get("Content-Encoding") or "").lower()
    if encoding == "gzip":
        raw = gzip.GzipFile(fileobj=io.BytesIO(raw)).read()
    elif encoding == "deflate":
        raw = zlib.decompress(raw, -zlib.MAX_WBITS)

    charset = "utf-8"
    ctype = headers.get("Content-Type") or ""
    match = re.search(r"charset=([\w-]+)", ctype, re.I)
    if match:
        charset = match.group(1)
    return raw.decode(charset, "replace")


class Session:
    """Rate-limited HTTP session with an optional response cache."""

    def __init__(self, cache=None, rate_limit=1.0, timeout=60, max_retries=3,
                 user_agent=USER_AGENT, log=None):
        self.cache = cache
        self.rate_limit = rate_limit
        self.timeout = timeout
        self.max_retries = max_retries
        self.user_agent = user_agent
        self.log = log or (lambda msg: None)

        self._jar = http.cookiejar.CookieJar()
        self._opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self._jar)
        )
        self._last_request_at = 0.0
        self._warmed = set()

    # -- politeness ---------------------------------------------------------

    def _throttle(self):
        if self.rate_limit <= 0:
            return
        wait = self._last_request_at + self.rate_limit - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        self._last_request_at = time.monotonic()

    def warm_up(self, url):
        """Establish session + WAF cookies for an origin.

        eTRAKiT returns 503 for any request made before these cookies exist,
        so every source calls this once before doing real work.
        """
        parts = urllib.parse.urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        if origin in self._warmed:
            return
        self._warmed.add(origin)
        self.log(f"warm-up {url}")
        self._request("GET", url, cache=False)

    # -- public API ---------------------------------------------------------

    def get(self, url, cache=True):
        return self._request("GET", url, cache=cache)

    def post_form(self, url, fields, cache=True, referer=None, guard_chars=None):
        body = urllib.parse.urlencode(fields).encode()
        headers = {"Content-Type": "application/x-www-form-urlencoded"}
        if referer:
            headers["Referer"] = referer
        return self._request("POST", url, body=body, headers=headers, cache=cache,
                             guard_chars=guard_chars)

    def post_json(self, url, json_body, cache=True):
        headers = {"Content-Type": "application/json; charset=utf-8"}
        return self._request(
            "POST", url, body=json_body.encode(), headers=headers, cache=cache
        )

    def forget(self, method, url, body=None):
        """Drop a cached response so a bad page is never served again."""
        if self.cache is not None:
            if isinstance(body, str):
                body = body.encode()
            self.cache.delete(self.cache.key(method, url, body))

    # -- engine -------------------------------------------------------------

    def _request(self, method, url, body=None, headers=None, cache=True,
                 guard_chars=None):
        """``guard_chars``: check only the start of the response for a block
        page. For large data files, where a business named "Access Denied
        Security" further down must not stop the run."""
        cache_key = None
        if cache and self.cache is not None:
            cache_key = self.cache.key(method, url, body)
            hit = self.cache.get(cache_key)
            if hit is not None:
                return Response(url, 200, hit, request_body=body, from_cache=True)

        text = self._fetch_with_retries(method, url, body, headers)
        self._guard(text[:guard_chars] if guard_chars else text, url)

        if cache_key is not None:
            self.cache.put(cache_key, text, url=url, method=method, body=body)
        return Response(url, 200, text, request_body=body)

    def _fetch_with_retries(self, method, url, body, headers):
        last_error = None
        for attempt in range(1, self.max_retries + 1):
            self._throttle()
            request = urllib.request.Request(url, data=body, method=method)
            request.add_header("User-Agent", self.user_agent)
            request.add_header("Accept-Encoding", "gzip, deflate")
            for name, value in (headers or {}).items():
                request.add_header(name, value)

            try:
                with self._opener.open(request, timeout=self.timeout) as response:
                    return _decode(response.read(), response.headers)
            except urllib.error.HTTPError as exc:
                last_error = exc
                # Read the body: a block often arrives dressed as a 403/503.
                try:
                    payload = _decode(exc.read(), exc.headers)
                except Exception:
                    payload = ""
                if payload:
                    self._guard(payload, url)
                if exc.code not in _RETRY_STATUS:
                    raise
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                last_error = exc

            if attempt < self.max_retries:
                backoff = 2.0 ** attempt
                self.log(f"retry {attempt}/{self.max_retries - 1} in {backoff:.0f}s: {url}")
                time.sleep(backoff)

        raise last_error

    @staticmethod
    def _guard(text, url):
        """Abort the run if the response is a challenge rather than data.

        Working around a CAPTCHA or login wall is out of scope by design; the
        operator gets told instead so they can choose a fallback.
        """
        lowered = text.lower()
        for marker in _CAPTCHA_MARKERS:
            if marker.lower() in lowered:
                raise BlockedError(
                    f"Challenge or block detected at {url} (matched {marker!r}). "
                    "Stopping rather than attempting to bypass it."
                )
