"""Tiny urllib wrapper: cookies, gzip, retries. No third-party dependencies."""

import email.utils
import gzip
import http.client
import http.cookiejar
import time
import urllib.error
import urllib.request
import zlib
from datetime import timezone

from .. import config

# Answers that a retry will not change.
PERMANENT = frozenset({400, 401, 403, 404, 410})
# "Too many requests" / "unavailable": the server may say how long to wait.
BACKOFF = frozenset({429, 503})
# Longest Retry-After the client waits for. A server that asks for more is left
# alone for this run; the timer tries again a few hours later.
MAX_RETRY_AFTER = 120.0


class FetchError(RuntimeError):
    """A GET that failed for good. `status` is the last HTTP status, None for
    network errors."""

    def __init__(self, url: str, error: Exception | None, status: int | None = None):
        super().__init__(f"GET {url} failed: {error}")
        self.status = status


def retry_after(value: str | None, now: float | None = None) -> float | None:
    """Seconds asked for by a Retry-After header (delta-seconds or HTTP date)."""
    value = (value or "").strip()
    if not value:
        return None
    if value.isdigit():
        return float(value)
    try:
        when = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError):
        return None
    if when is None:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return max(0.0, when.timestamp() - (time.time() if now is None else now))


class Client:
    def __init__(self, user_agent: str = config.USER_AGENT, timeout: int = config.HTTP_TIMEOUT,
                 sleep=time.sleep):
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))
        self.user_agent = user_agent
        self.timeout = timeout
        self.sleep = sleep
        self.headers: dict = {}         # of the last answer, lower-case names
        self.primed: set[str] = set()   # sites whose start page was fetched (cookies)

    def get(self, url: str, headers: dict | None = None, retries: int = 3) -> bytes:
        req_headers = {
            "User-Agent": self.user_agent,
            "Accept": "application/json, text/html;q=0.9, */*;q=0.8",
            "Accept-Encoding": "gzip",
        }
        req_headers.update(headers or {})
        last_error: Exception | None = None
        status: int | None = None
        for attempt in range(retries):
            wait = 2.0 * (attempt + 1)
            try:
                req = urllib.request.Request(url, headers=req_headers)
                with self.opener.open(req, timeout=self.timeout) as resp:
                    body = resp.read()
                    self.headers = {k.lower(): v for k, v in resp.headers.items()}
                    if resp.headers.get("Content-Encoding") == "gzip" or body[:2] == b"\x1f\x8b":
                        body = gzip.decompress(body)
                    return body
            except urllib.error.HTTPError as exc:
                last_error, status = exc, exc.code
                asked = retry_after(exc.headers.get("Retry-After")) if exc.headers else None
                exc.close()
                if exc.code in PERMANENT:
                    break
                if exc.code in BACKOFF and asked is not None:
                    if asked > MAX_RETRY_AFTER:
                        break
                    wait = max(wait, asked)
            except (urllib.error.URLError, http.client.HTTPException, EOFError, OSError,
                    zlib.error) as exc:
                # URLError: no connection. HTTPException: e.g. a body cut short
                # (IncompleteRead). EOFError/zlib.error: truncated or corrupt gzip.
                # OSError: timeouts, resets.
                last_error, status = exc, None
            if attempt + 1 < retries:
                self.sleep(wait)
        raise FetchError(url, last_error, status)
