"""Offline tests for exchange dates, cached updates and the publication gate."""
from contextlib import chdir, redirect_stdout
import datetime as dt
import http.client
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import build
import history
import market
import publish
import sessions
import snapshot

URL = "https://example.invalid/"


class TradingCalendar(unittest.TestCase):
    def test_closures_weekends_and_actual_close(self):
        for stamp, expected in (
            ("2026-10-07 18:30", "20260930"), ("2026-10-08 14:59", "20260930"),
            ("2026-10-08 15:00", "20261008"), ("2026-10-10 18:30", "20261009"),
            ("2026-12-27 23:00", "20261225"), ("2027-01-04 14:59", "20261231"),
            ("2027-02-14 16:00", "20270204"), ("2027-06-09 21:00", "20270608"),
        ):
            now = dt.datetime.fromisoformat(stamp).replace(tzinfo=market.BEIJING)
            with self.subTest(stamp=stamp):
                self.assertEqual(sessions.last_session(now.astimezone(dt.timezone.utc)), expected)

    def test_exchange_month_rejects_partial_or_inconsistent_days(self):
        dates = sessions.month_dates(2028, 2)
        rows = [{"jyrq": d.isoformat(), "jybz": str(int(d.weekday() < 5))} for d in dates]
        body = json.dumps({"data": rows})
        with patch.object(sessions, "call", side_effect=[TimeoutError(), (200, body)]) as request:
            self.addCleanup(sessions.sessions.cache_clear)
            actual = sessions.sessions(2028, 2)
            self.assertIn(dates[-1], actual)
            self.assertEqual(sessions.sessions(2028, 2), actual)
            self.assertEqual(request.call_count, 2)
        for invalid in (rows[:-1], rows[::-1], [dict(d, jybz="1") for d in rows],
                        [dict(d, jybz="0") for d in rows], [dict(d, jybz="?") for d in rows]):
            with self.assertRaises(ValueError):
                sessions.parse_sessions(json.dumps({"data": invalid}), 2028, 2)

    def test_stale_quotes_and_silent_gaps(self):
        target = "20261228"
        with self.assertRaises(market.PendingQuote):
            sessions.verify_new_days("20261225", target, {"20261225": 10})
        for records in ([target], ["20261225", "20261226", target], ["20261225", "20261229"]):
            with self.assertRaises(ValueError):
                sessions.verify_new_days("20261224", target, dict.fromkeys(records, 10))
        sessions.verify_new_days("20261224", target, {"20261225": 10, target: 20})


class Pipeline(unittest.TestCase):
    def setUp(self):
        self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(patch.dict("os.environ", {"GITHUB_STEP_SUMMARY": ""}))
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(chdir(folder))
        self.root = Path(".")
        self.a, self.b = (Path("_candidates", "market-snapshot-" + os)
                          for os in ("ubuntu-latest", "windows-latest"))
        self.cache = Path("_quotes/series.json")
        day = dt.date(2026, 12, 25)
        self.days = [(day - dt.timedelta(days=i)).strftime("%Y%m%d") for i in range(539, -1, -1)]
        self.stocks = {d: 4100 + i % 57 for i, d in enumerate(self.days)}
        self.bonds = dict.fromkeys(self.days, 200)
        self.sh = {d: 3200 + i % 13 for i, d in enumerate(self.days)}
        self.data = snapshot.statistics(self.days, self.stocks, self.bonds, self.sh)
        snapshot.assign_revision(self.data, [])
        build.write_site(self.data, self.root)
        self.target = self.days[-1]
        self.clock = self.enterContext(patch.object(build, "last_session", return_value=self.target))

    def save_cache(self):
        history.save(self.cache, self.days, self.stocks, self.bonds, self.sh)

    def test_wait_for_this_attempts_package_after_upload_lag(self):
        entries = [{"id": 7, "name": "github-pages-2", "expired": False, "size_in_bytes": 1024}]
        def listing(items):
            return io.BytesIO(json.dumps({"artifacts": items}).encode())

        env = {"GITHUB_TOKEN": "test", "PAGES_PACKAGE": "github-pages-2",
               "GITHUB_REPOSITORY": "sample/repo", "GITHUB_RUN_ID": "89"}
        replies = [listing([]), TimeoutError(), listing([dict(entries[0], id=6)]), listing(entries)]
        with patch.dict("os.environ", env), patch("publish.time.sleep") as sleep, \
             patch.object(publish, "urlopen", side_effect=replies) as fetch:
            publish.wait_for_artifact("7")
            self.assertEqual(fetch.call_count, 4)
            self.assertEqual(sleep.call_count, 4)
            self.assertEqual(fetch.call_args.args[0].full_url,
                             "https://api.github.com/repos/sample/repo/actions/runs/89/artifacts")

    def test_never_deploy_missing_expired_or_wrong_package(self):
        item = {"id": 7, "name": "github-pages-2", "expired": False, "size_in_bytes": 1024}
        with self.assertRaises(ValueError):
            publish.wait_for_artifact("")
        env = {"GITHUB_TOKEN": "test", "PAGES_PACKAGE": "github-pages-2",
               "GITHUB_REPOSITORY": "sample/repo", "GITHUB_RUN_ID": "89"}
        for items in ([], [item, item], [dict(item, name="github-pages-1")],
                      [dict(item, size_in_bytes=0)], [dict(item, expired=True)]):
            def reply(*args, **kwargs):
                return io.BytesIO(json.dumps({"artifacts": items}).encode())
            with patch.dict("os.environ", env), patch("publish.time.sleep"), \
                 patch.object(publish, "urlopen", side_effect=reply), self.assertRaises(RuntimeError):
                publish.wait_for_artifact("7")

    def test_wrong_or_missing_official_index_code_is_rejected(self):
        for code in ("000001", None, ""):
            row = {"tradeDate": self.target, "close": 4000, "indexCode": code}
            with patch.object(market, "call", return_value=(200, json.dumps({"data": [row]}))), \
                 self.assertRaisesRegex(ValueError, "指数代码"):
                market._stock_range("H00300", "", "20261201", self.target)

    def test_bare_snapshot_cannot_replace_the_web_page(self):
        (self.root / "index.html").write_bytes(b"var D = " + (self.root / "market.json").read_bytes())
        with self.assertRaisesRegex(ValueError, "网页不完整"):
            publish.paired(self.root)

    def test_a_lost_low_entry_fails_even_when_other_events_remain(self):
        z = [0] * len(self.data["z"])
        z[:5] = [-2, -1.5, -1.8, 0, -2.1]
        data = dict(self.data, z=z, counts={"low": 4, "high": 0},
                    buys=[[0, -2], [4, -2.1]], now=dict(self.data["now"], z=0, zone="mid"))
        snapshot.validate_snapshot(data)
        for change in ({"buys": data["buys"][:-1]}, {"counts": {"low": 3, "high": 0}},
                       {"updated": self.target}, {"now": dict(data["now"], mu=-1)}):
            with self.assertRaises(ValueError):
                snapshot.validate_snapshot(data | change)
        # A rounded -1.500 between two lows may also be the first day outside.
        data.update(buys=[[0, -2], [2, -1.8], [4, -2.1]], counts={"low": 3, "high": 0})
        snapshot.validate_snapshot(data)

    def test_cached_monday_matches_complete_recalculation(self):
        self.save_cache()
        monday = "20261228"
        self.clock.return_value = monday
        self.stocks[monday], self.bonds[monday], self.sh[monday] = 4160, 201, 3220
        dates = self.days + [monday]
        recent = [{day: series[day] for day in dates[-21:]} for series in (self.stocks, self.sh)]
        with patch.object(build, "stock_code", side_effect=recent) as request, \
             patch.object(build, "bond", return_value=self.bonds), \
             patch.object(build, "stock_sh", side_effect=AssertionError("redundant download")):
            build.run(self.root, self.a, None, scheduled=True, cache=self.cache)
        self.assertEqual(request.call_count, 2)
        data = publish.paired(self.a)
        self.assertGreater(data.pop("revision"), self.data["revision"])
        self.assertEqual(data, snapshot.statistics(dates, self.stocks, self.bonds, self.sh))

    def test_cache_corruption_or_nonmatching_overlap_never_replaces_history(self):
        self.save_cache()
        self.assertIsNotNone(history.restore(self.cache, [self.data]))
        rows = json.loads(self.cache.read_bytes())
        rows[20][1] = 9876
        self.cache.write_text(json.dumps(rows))
        self.assertIsNone(history.restore(self.cache, [self.data]))
        self.cache.write_bytes(b"{")
        self.assertIsNone(history.restore(self.cache, [self.data]))
        tail = dict(list(self.stocks.items())[-6:])
        self.assertIsNone(history.combine(self.stocks, tail | {self.target: 1}, self.target))
        del tail[self.days[-4]]
        self.assertIsNone(history.combine(self.stocks, tail, self.target))

    def test_two_outages_or_stale_feeds_wait_early_but_fail_at_final(self):
        self.clock.return_value = "20261228"
        for failure in (market.TransientFetchError("timeout"), market.PendingQuote("stock", "20261228")):
            for early in (True, False):
                with self.subTest(failure=str(failure), early=early), \
                     patch.object(build, "build", side_effect=failure):
                    for folder in (self.a, self.b):
                        for marker in folder.glob("*.txt"):
                            marker.unlink()
                        build.run(self.root, folder, URL, scheduled=True, allow_pending=early, runner=True)
                    if early:
                        self.assertFalse(publish.prepare(URL, allow_pending=True))
                    with self.assertRaises(ValueError):
                        publish.prepare(URL)
                    self.assertFalse(publish.SITE.exists())

    def test_stale_official_equity_returns_pending_without_fetching_other_series(self):
        self.clock.return_value = "20261228"
        with patch.object(build, "stock_code", return_value=self.stocks), \
             patch.object(build, "bond", side_effect=AssertionError("already stale")):
            build.run(self.root, self.a, None, True, True, runner=True)
        self.assertEqual((self.a / "pending.txt").read_text(), "20261228")

    def test_already_published_day_must_pass_both_public_files(self):
        with patch.object(build, "build", side_effect=market.TransientFetchError("timeout")):
            for folder in (self.a, self.b):
                build.run(self.root, folder, URL, scheduled=True, runner=True)
        with patch.object(publish, "verify", return_value=False), self.assertRaises(ValueError):
            publish.prepare(URL)
        with patch.object(publish, "urlopen", side_effect=[
            io.BytesIO(Path("index.html").read_bytes()), io.BytesIO(Path("market.json").read_bytes())
        ]) as read:
            self.assertFalse(publish.prepare(URL))
            self.assertEqual(read.call_count, 2)
        with patch.object(publish, "urlopen", side_effect=[
            io.BytesIO(Path("index.html").read_bytes()), io.BytesIO(b"{}")
        ]):
            self.assertFalse(publish.verify(URL, 1, self.root))

    def test_one_unavailable_runner_can_use_other_verified_copy(self):
        with patch.object(build, "build", side_effect=market.TransientFetchError("timeout")):
            build.run(self.root, self.a, URL, runner=True)
        build.write_site(self.data, self.b)
        with patch.object(publish, "verify", return_value=False):
            self.assertTrue(publish.prepare(URL))
        self.assertEqual({p.name for p in publish.SITE.iterdir()}, set(publish.FILES))

    def test_current_does_not_hide_newer_target_or_bad_report(self):
        self.a.mkdir(parents=True)
        self.b.mkdir()
        (self.a / "current.txt").write_text(self.target)
        for target in ("20261228", "bad", "20261330", "calendar"):
            (self.b / "pending.txt").write_text(target)
            with self.assertRaises(ValueError):
                publish.prepare(URL, allow_pending=True)

    def test_invalid_data_cannot_use_network_fallback(self):
        for exc in (ValueError("conflicting prices"), market.PendingQuote("past", "20261224")):
            with patch.object(build, "build", side_effect=exc), self.assertRaises(ValueError):
                build.run(self.root, self.a, URL, True, True, runner=True)
        self.assertFalse(self.a.exists())

    def test_local_and_public_baselines_reject_same_revision_conflict(self):
        changed = dict(self.data, s=[1] + self.data["s"][1:])
        with patch.object(snapshot, "read_public", side_effect=[
            Path("index.html").read_text(encoding="utf-8"), json.dumps(changed)
        ]), self.assertRaises(ValueError):
            snapshot.baselines(self.root, URL)

    def test_reject_incomplete_or_mixed_artifacts(self):
        build.write_site(self.data, self.a)
        with self.assertRaises(ValueError):
            publish.prepare(URL)
        build.write_site(self.data, self.b)
        (self.b / "unexpected.txt").touch()
        with self.assertRaises(ValueError):
            publish.prepare(URL)
        (self.b / "unexpected.txt").unlink()
        (self.b / "market.json").write_text("{}")
        with self.assertRaises(ValueError):
            publish.prepare(URL)

    def test_truncated_http_is_retriable(self):
        with patch("urllib.request.urlopen", side_effect=http.client.IncompleteRead(b"part")):
            for read in (lambda: market.call(URL), lambda: snapshot.read_public(URL, "index.html")):
                with self.assertRaises(market.TransientFetchError):
                    read()

    def test_delayed_bond_and_timeout_can_wait_together(self):
        stamps = {str(int(dt.datetime.fromisoformat(day).replace(tzinfo=market.BEIJING).timestamp()*1000)): 200
                  for day in self.days[:-1]}
        delayed = (200, json.dumps({"CFZS_00": stamps}))
        with patch.object(market, "call", side_effect=[delayed, TimeoutError()] * 2), \
             patch("market.time.sleep"), self.assertRaises(market.PendingQuote):
            market.bond(set(self.days))
