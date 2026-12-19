"""Tiny urllib wrapper: cookies, gzip, retries. No third-party dependencies."""

import gzip
import http.cookiejar
import time
import urllib.error
import urllib.request

from .. import config


class Client:
    def __init__(self, user_agent: str = config.USER_AGENT, timeout: int = config.HTTP_TIMEOUT):
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))
        self.user_agent = user_agent
        self.timeout = timeout

    def get(self, url: str, headers: dict | None = None, retries: int = 3) -> bytes:
        req_headers = {
            "User-Agent": self.user_agent,
            "Accept": "application/json, text/html;q=0.9, */*;q=0.8",
            "Accept-Encoding": "gzip",
        }
        req_headers.update(headers or {})
        last_error: Exception | None = None
        for attempt in range(retries):
            try:
                req = urllib.request.Request(url, headers=req_headers)
                with self.opener.open(req, timeout=self.timeout) as resp:
                    body = resp.read()
                    if resp.headers.get("Content-Encoding") == "gzip" or body[:2] == b"\x1f\x8b":
                        body = gzip.decompress(body)
                    return body
            except urllib.error.HTTPError as exc:
                last_error = exc
                if exc.code in (400, 401, 403, 404):
                    break
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                last_error = exc
            time.sleep(2 * (attempt + 1))
        raise RuntimeError(f"GET {url} failed: {last_error}")
