"""HTTP client and Understat fetching: retries, Retry-After, no hammering."""

import contextlib
import email.utils
import gzip
import http.server
import io
import json
import os
import tempfile
import threading
import unittest
import urllib.request
from unittest import mock

from xgelo import __main__ as cli
from xgelo import config, db
from xgelo.sources import MatchRow, store_matches, understat
from xgelo.sources import openligadb
from xgelo.sources.http import Client, FetchError, retry_after
from tests import synthetic


class _Handler(http.server.BaseHTTPRequestHandler):
    # path -> list of (status, headers, body); the last entry repeats
    script: dict = {}
    hits: dict = {}

    def do_GET(self):
        self.hits[self.path] = self.hits.get(self.path, 0) + 1
        answers = self.script.get(self.path, [(404, {}, b"")])
        status, headers, body = answers[min(self.hits[self.path], len(answers)) - 1]
        self.send_response(status)
        for key, value in headers.items():
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def setUpModule():
    global SERVER, BASE
    SERVER = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=SERVER.serve_forever, daemon=True).start()
    BASE = f"http://127.0.0.1:{SERVER.server_address[1]}"


def tearDownModule():
    SERVER.shutdown()
    SERVER.server_close()


def direct_client(**kwargs) -> Client:
    """A Client that talks to the local test server directly, whatever proxy the
    machine has configured."""
    client = Client(**kwargs)
    client.opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}), urllib.request.HTTPCookieProcessor(client.jar))
    return client


class ClientTest(unittest.TestCase):
    def setUp(self):
        _Handler.script, _Handler.hits = {}, {}
        self.waits = []
        self.base = BASE
        self.client = direct_client(sleep=self.waits.append)

    def test_gzip_body_is_decoded(self):
        _Handler.script["/z"] = [(200, {"Content-Encoding": "gzip"}, gzip.compress(b'{"ok": 1}'))]
        self.assertEqual(json.loads(self.client.get(self.base + "/z")), {"ok": 1})
        self.assertEqual(self.waits, [])

    def test_retry_after_is_honoured(self):
        _Handler.script["/busy"] = [(429, {"Retry-After": "7"}, b""), (200, {}, b"da")]
        self.assertEqual(self.client.get(self.base + "/busy"), b"da")
        self.assertEqual(self.waits, [7.0])
        self.assertEqual(_Handler.hits["/busy"], 2)

    def test_short_retry_after_keeps_the_normal_backoff(self):
        _Handler.script["/busy"] = [(503, {"Retry-After": "0"}, b""), (200, {}, b"da")]
        self.assertEqual(self.client.get(self.base + "/busy"), b"da")
        self.assertEqual(self.waits, [2.0])

    def test_long_retry_after_gives_up_at_once(self):
        _Handler.script["/busy"] = [(429, {"Retry-After": "3600"}, b"")]
        with self.assertRaises(FetchError) as ctx:
            self.client.get(self.base + "/busy")
        self.assertEqual(ctx.exception.status, 429)
        self.assertEqual(_Handler.hits["/busy"], 1)
        self.assertEqual(self.waits, [])

    def test_permanent_error_is_not_retried(self):
        with self.assertRaises(FetchError) as ctx:
            self.client.get(self.base + "/fehlt")
        self.assertEqual(ctx.exception.status, 404)
        self.assertIsInstance(ctx.exception, RuntimeError)   # callers catch RuntimeError
        self.assertEqual(_Handler.hits["/fehlt"], 1)
        self.assertEqual(self.waits, [])

    def test_no_wait_after_the_last_attempt(self):
        _Handler.script["/kaputt"] = [(500, {}, b"")]
        with self.assertRaises(FetchError) as ctx:
            self.client.get(self.base + "/kaputt", retries=3)
        self.assertEqual(ctx.exception.status, 500)
        self.assertEqual(_Handler.hits["/kaputt"], 3)
        self.assertEqual(self.waits, [2.0, 4.0])

    def test_broken_gzip_becomes_fetch_error(self):
        good = gzip.compress(b"x" * 1000)
        corrupt = good[:10] + bytes(c ^ 0x55 for c in good[10:-8]) + good[-8:]
        for path, body in (("/halb", good[:20]), ("/defekt", corrupt)):
            _Handler.script[path] = [(200, {}, body)]
            with self.subTest(path), self.assertRaises(FetchError) as ctx:
                self.client.get(self.base + path, retries=2)
            self.assertIsNone(ctx.exception.status)
            self.assertEqual(_Handler.hits[path], 2)

    def test_unreachable_host_becomes_fetch_error(self):
        probe = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        free = probe.server_address[1]
        probe.server_close()   # nothing listens on `free` any more
        with self.assertRaises(FetchError) as ctx:
            self.client.get(f"http://127.0.0.1:{free}/", retries=2)
        self.assertIsNone(ctx.exception.status)
        self.assertEqual(self.waits, [2.0])


class RetryAfterTest(unittest.TestCase):
    def test_parsing(self):
        now = 1_800_000_000.0
        self.assertEqual(retry_after("120"), 120.0)
        self.assertEqual(retry_after(" 5 "), 5.0)
        self.assertAlmostEqual(retry_after(email.utils.formatdate(now + 30, usegmt=True), now), 30.0)
        self.assertEqual(retry_after(email.utils.formatdate(now - 30, usegmt=True), now), 0.0)
        for bad in (None, "", "bald", "-5", "1.5"):
            self.assertIsNone(retry_after(bad), bad)


class FakeClient:
    """Stands in for Client: answers by URL fragment, records every URL."""

    def __init__(self, answers):
        self.answers, self.urls, self.primed = answers, [], set()

    def get(self, url, headers=None, retries=3):
        self.urls.append(url)
        for fragment, answer in self.answers.items():
            if fragment in url:
                if isinstance(answer, Exception):
                    raise answer
                return answer
        raise FetchError(url, None, 404)


DATES = [{"id": "1", "isResult": True, "datetime": "2020-09-18 20:30:00",
          "h": {"title": "Bayern Munich"}, "a": {"title": "Schalke 04"},
          "xG": {"h": "3.1", "a": "0.4"}, "goals": {"h": "8", "a": "0"}}]


class UnderstatFetchTest(unittest.TestCase):
    def test_rate_limit_skips_the_page_fallback(self):
        client = FakeClient({"getLeagueData": FetchError("x", None, 429), "/league/": b""})
        with self.assertRaises(FetchError):
            understat.fetch_season(2020, client)
        self.assertFalse(any("/league/" in u for u in client.urls), client.urls)

    def test_missing_endpoint_still_falls_back_to_the_page(self):
        page = "<script>var datesData = JSON.parse('" + json.dumps(DATES).replace('"', '\\x22') + "');</script>"
        client = FakeClient({"getLeagueData": FetchError("x", None, 404), "/league/": page.encode()})
        self.assertEqual(understat.fetch_season(2020, client)[0]["id"], "1")

    def test_start_page_only_once_per_run(self):
        client = FakeClient({"getLeagueData": json.dumps({"dates": DATES}).encode(), "understat.com/": b""})
        understat.fetch_season(2020, client)
        understat.fetch_season(2021, client)
        self.assertEqual(client.urls.count(understat.BASE + "/"), 1)

    def test_import_stops_when_asked_to_slow_down(self):
        calls, log = [], []

        def fake(season, client):
            calls.append(season)
            if season == 2016:
                raise FetchError("x", None, 429)
            return DATES

        with mock.patch.object(understat, "fetch_season", side_effect=fake):
            rows, failed = understat.import_seasons([2015, 2016, 2017, 2018], log=log.append,
                                                    pause=0, client=FakeClient({}))
        self.assertEqual(calls, [2015, 2016])
        self.assertEqual(failed, [2016, 2017, 2018])
        self.assertEqual(len(rows), 1)
        self.assertTrue(any("Pause" in line and "nächsten Lauf" in line for line in log), log)

    def test_import_stops_after_two_failures(self):
        log = []
        with mock.patch.object(understat, "fetch_season", side_effect=FetchError("x", None, None)):
            rows, failed = understat.import_seasons([2015, 2016, 2017], log=log.append,
                                                    pause=0, client=FakeClient({}))
        self.assertEqual((rows, failed), ([], [2015, 2016, 2017]))
        self.assertTrue(any("Zwei Saisons in Folge" in line for line in log), log)


class UpdateSeasonsTest(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")
        db.init(self.conn)

    def tearDown(self):
        self.conn.close()

    def add(self, *seasons):
        store_matches(self.conn, [MatchRow(f"t:{s}", s, f"{s}-09-01 15:30:00", "Bayern Munich",
                                           "Schalke 04", True, 1.2, 0.8, 1, 0, "test")
                                  for s in seasons])

    def test_current_season_first_then_gaps(self):
        self.add(2014, 2015, 2017, 2019)
        with mock.patch.object(config, "FIRST_SEASON", 2014):
            self.assertEqual(cli.update_seasons(self.conn, 2019, 12), [2019, 2016, 2018])
            self.assertEqual(cli.update_seasons(self.conn, 2019, 7), [2019, 2018, 2016])

    def test_complete_database_needs_only_the_current_season(self):
        self.add(*range(2014, 2020))
        with mock.patch.object(config, "FIRST_SEASON", 2014):
            self.assertEqual(cli.update_seasons(self.conn, 2019, 3), [2019])

    def test_no_attempt_before_understat_has_data(self):
        self.add(2014)
        with mock.patch.object(config, "FIRST_SEASON", 2010):
            self.assertEqual(cli.update_seasons(self.conn, 2016, 3), [2016, 2015])


class UpdateCommandTest(unittest.TestCase):
    """`xgelo update` against a local stand-in for Understat: the first import breaks
    off when the site asks for a pause, the next normal run completes it."""

    def setUp(self):
        _Handler.script, _Handler.hits = {}, {}
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "u.sqlite")
        by_season: dict = {}
        for n, r in enumerate(synthetic.all_rows(2016)):
            by_season.setdefault(r.season, []).append({
                "id": str(10000 + n), "isResult": r.is_result, "datetime": r.kickoff,
                "h": {"title": r.home_name}, "a": {"title": r.away_name},
                "xG": {"h": str(r.xg_home), "a": str(r.xg_away)},
                "goals": {"h": str(r.goals_home), "a": str(r.goals_away)}})
        for season, dates in by_season.items():
            ok = (200, {"Content-Type": "application/json"}, json.dumps({"dates": dates}).encode())
            _Handler.script[f"/getLeagueData/Bundesliga/{season}"] = [ok]
        _Handler.script["/"] = [(200, {}, b"")]
        # 2015/16: "too many requests, come back in an hour", then fine
        busy = (429, {"Retry-After": "3600"}, b"")
        _Handler.script["/getLeagueData/Bundesliga/2015"].insert(0, busy)

    def tearDown(self):
        self.tmp.cleanup()

    def update(self):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(understat, "BASE", BASE), \
                mock.patch.object(understat, "Client", direct_client), \
                mock.patch.object(understat, "time", mock.Mock()), \
                mock.patch.object(openligadb, "fetch_second_division_table", side_effect=RuntimeError("offline")), \
                mock.patch.object(cli, "current_season", return_value=2016), \
                mock.patch.object(config, "FIRST_SEASON", 2014), \
                mock.patch.object(config, "USE_WAYBACK", False), \
                mock.patch.object(config, "USE_OPENLIGADB_FIXTURES", False), \
                mock.patch.object(config, "USE_XGSCORE", False), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["--db", self.path, "update"])
        conn = db.connect(self.path, readonly=True)
        try:
            seasons = [r[0] for r in conn.execute("SELECT DISTINCT season FROM matches ORDER BY 1")]
        finally:
            conn.close()
        return code, seasons, out.getvalue() + err.getvalue()

    def test_broken_off_first_import_completes_on_the_next_run(self):
        code, seasons, text = self.update()
        self.assertEqual((code, seasons), (1, [2014]))
        self.assertIn("Understat bittet um eine Pause (HTTP 429)", text)
        self.assertIn("Nicht geladen: 2015/16, 2016/17", text)
        self.assertNotIn("/getLeagueData/Bundesliga/2016", _Handler.hits)   # halted, not tried
        self.assertNotIn("/league/Bundesliga/2015", _Handler.hits)          # no fallback while busy

        code, seasons, text = self.update()
        self.assertEqual((code, seasons), (0, [2014, 2015, 2016]))
        self.assertEqual(_Handler.hits["/getLeagueData/Bundesliga/2015"], 2)
        self.assertEqual(_Handler.hits["/getLeagueData/Bundesliga/2014"], 1)   # complete seasons stay
        self.assertEqual(_Handler.hits["/"], 2)                                # start page once per run


if __name__ == "__main__":
    unittest.main()
