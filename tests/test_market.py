from contextlib import redirect_stdout
import datetime
import io
import json
import math
from pathlib import Path
import statistics as stats
import sys
import tempfile
import unittest
from urllib.error import HTTPError
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import build
import market
import publish
import sessions
import snapshot


class Regression(unittest.TestCase):
    def setUp(self):
        # Keep simulated outages and workflow notices out of real build logs.
        self.enterContext(redirect_stdout(io.StringIO()))
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        first = datetime.date(2022, 1, 1)
        self.days = [(first + datetime.timedelta(days=i)).strftime("%Y%m%d") for i in range(510)]
        self.s = {day: 4000 + i % 37 for i, day in enumerate(self.days)}
        self.b = dict.fromkeys(self.days, 200)
        self.u = {day: 3000 + i for i, day in enumerate(self.days)}
        self.payload = snapshot.statistics(self.days, self.s, self.b, self.u)
        snapshot.assign_revision(self.payload, [])
        self.enterContext(patch.object(build, "last_session", return_value=self.days[-1]))
        self.enterContext(patch.dict("os.environ", {"GITHUB_STEP_SUMMARY": ""}))

    def test_rolling_window_and_distribution(self):
        ratios = [price / 200 for price in self.s.values()]
        zs = []
        for end in range(500, len(ratios) + 1):
            w = ratios[end - 500:end]
            zs.append((w[-1] - stats.mean(w)) / stats.pstdev(w))
        self.assertEqual(self.payload["z"], [round(z, 3) for z in zs])
        self.assertEqual(self.payload["counts"], {
            "low": sum(z <= -1.5 for z in zs), "high": sum(z >= 1 for z in zs)})

    def test_rounding_never_creates_an_event(self):
        days = self.days[:500]
        base = [100 + i % 2 for i in range(499)]
        target = -1.4996
        last = stats.mean(base) + target * stats.pstdev(base) * math.sqrt(500 / (499 - target**2))
        data = snapshot.statistics(days, dict(zip(days, base + [last])), self.b, self.u)
        self.assertEqual(data["now"]["z"], -1.5)
        self.assertEqual(data["now"]["zone"], "mid")
        self.assertEqual(data["counts"]["low"], 0)
        self.assertEqual(data["buys"], [])

    def test_newer_probe_rejects_old_or_conflicting_full_query(self):
        for value in ({}, {self.days[-1]: 7}):
            with self.assertRaises(ValueError):
                snapshot.check_probe({self.days[-1]: 8}, value, "")

    def test_tuesday_and_thursday_lag_match_full_rebuild(self):
        for date in (datetime.date(2026, 12, 15), datetime.date(2026, 12, 17)):
            days = [(date - datetime.timedelta(days=i)).strftime("%Y%m%d") for i in range(509, -1, -1)]
            s = dict(zip(days, self.s.values()))
            b = dict(zip(days, self.b.values()))
            u = dict(zip(days, self.u.values()))
            previous = snapshot.statistics(days[:-1], s, b, u)
            snapshot.assign_revision(previous, [])
            build.write_site(previous, self.root)
            probe = {d: s[d] for d in days[-26:]}
            full = {d: s[d] for d in days[:-1]}
            with patch.object(build, "stock_code", side_effect=[probe, full]), \
                 patch.object(build, "stock_sh", return_value=u), \
                 patch.object(build, "bond", return_value=b) as get_bond:
                actual = build.build(self.root, None)
            actual.pop("revision")
            self.assertEqual(actual, snapshot.statistics(days, s, b, u))
            self.assertIn(days[-1], get_bond.call_args.args[0])
            self.assertNotIn(days[-1], full)

    def test_refuse_untrusted_tail(self):
        full = dict(self.s)
        del full[self.days[-1]]
        probe = {d: self.s[d] for d in self.days[-20:]}
        bad = [
            (dict(list(probe.items())[-4:]), full),
            (probe, {k: v for k, v in full.items() if k != self.days[-3]}),
            ({k: v for k, v in probe.items() if k != self.days[-3]}, full),
            (probe | {self.days[-4]: 10}, full),
        ]
        for recent, history in bad:
            with self.assertRaises(ValueError):
                snapshot.check_probe(recent, history, self.days[-2])
        with self.assertRaises(ValueError):
            snapshot.check_probe(probe, full, self.days[-1])

    def test_large_request_discards_boundary_artifacts(self):
        ranges = []
        first = datetime.date.fromisoformat(market.HISTORY_START)
        stop = datetime.date(2026, 12, 14)
        days = [(first + datetime.timedelta(days=i)).strftime("%Y%m%d")
                for i in range((stop - first).days + 1)]
        expected = dict.fromkeys(days, 100)

        def query(code, label, start, end):
            if start == market.HISTORY_START and end == "20261214":
                raise market.TransientFetchError("timeout")
            ranges.append((start, end))
            result = {d: v for d, v in expected.items() if start <= d <= end}
            if start != market.HISTORY_START:
                result[start] = 999
            if end != "20261214":
                del result[end]
            return result

        with patch.object(market, "latest_calendar_date", return_value="20261214"), \
             patch.object(market, "_stock_range", side_effect=query):
            prices = market.stock_code("H00300")
        self.assertEqual(prices, expected)
        self.assertGreater(len(ranges), 1)

    def test_recent_query_discards_padding_including_synthetic_first_row(self):
        with patch.object(market, "_stock_range", return_value={"20261201": 1, "20261208": 42}):
            self.assertEqual(market.stock_code("H00300", start="20261208"), {"20261208": 42})
            with self.assertRaises(ValueError):
                market.stock_code("000001", start="20261209")

    def test_rollback(self):
        with self.assertRaises(ValueError):
            snapshot.check_probe(dict(list(self.s.items())[-7:]), self.s, "20990101")

    def test_missing_new_day_in_any_series(self):
        for prices in (self.s, self.b, self.u):
            with self.subTest(prices=prices[self.days[-1]]), patch.dict(prices):
                del prices[self.days[-2]]
                with self.assertRaises(ValueError):
                    snapshot.check_coverage(self.s, self.b, self.u, self.days[-3], [])

    def test_missing_old_day(self):
        del self.s[self.days[-6]]
        with self.assertRaises(ValueError):
            snapshot.check_coverage(self.s, self.b, self.u, self.days[-2],
                                    market.shanghai_from_snapshot(self.payload))

    def test_shanghai_gap_must_be_filled_from_real_quotes(self):
        partial = self.u.copy()
        del partial[self.days[-2]]
        cache = {k: v for k, v in self.u.items() if k <= self.days[-3]}
        with patch.object(market, "stock_code", side_effect=[partial, partial]):
            with self.assertRaises(ValueError):
                market.stock_sh(cache, self.days[-1], self.days)
        with patch.object(market, "stock_code", side_effect=[market.TransientFetchError(), self.u]):
            self.assertEqual(market.stock_sh(cache, self.days[-1], self.days), self.u)

    def test_bond_switches_to_complete_response(self):
        raw = {str(int(datetime.datetime.strptime(k, "%Y%m%d").replace(
            tzinfo=market.BEIJING).timestamp() * 1000)): v for k, v in self.b.items()}
        incomplete = raw.copy()
        del incomplete[list(raw)[-2]]
        responses = [(200, json.dumps({"CFZS_00": quotes})) for quotes in (incomplete, raw)]
        with patch.object(market, "call", side_effect=responses) as call:
            self.assertEqual(market.bond(set(self.days)), self.b)
            self.assertEqual(call.call_count, 2)

    def test_full_build_preserves_revision_until_correction(self):
        build.write_site(self.payload, self.root)
        with patch.object(build, "stock_code", return_value=self.s), \
             patch.object(build, "stock_sh", return_value=self.u), \
             patch.object(build, "bond", return_value=self.b):
            self.assertEqual(build.build(self.root, None), self.payload)
            self.s[self.days[-1]] += 1
            fixed = build.build(self.root, None)
        self.assertGreater(fixed["revision"], self.payload["revision"])
        self.assertEqual(fixed["updated"], self.payload["updated"])

    def test_only_late_latest_bond_can_wait(self):
        for missing in (self.days[-1], self.days[-2]):
            raw = {str(int(datetime.datetime.strptime(k, "%Y%m%d").replace(
                tzinfo=market.BEIJING).timestamp() * 1000)): v for k, v in self.b.items() if k != missing}
            with patch.object(market, "call", return_value=(200, json.dumps({"CFZS_00": raw}))), \
                 patch("market.time.sleep"), self.assertRaises(ValueError) as error:
                market.bond(set(self.days))
            self.assertEqual(isinstance(error.exception, market.PendingQuote), missing == self.days[-1])

    def test_only_late_latest_shanghai_can_wait(self):
        cache = {k: v for k, v in self.u.items() if k < self.days[-1]}
        with patch.object(market, "stock_code", return_value=cache):
            with self.assertRaises(market.PendingQuote):
                market.stock_sh(cache, self.days[-1], self.days)

    def test_wait_requires_two_confirmations_and_stops_at_final_attempt(self):
        day = self.days[-1]
        with patch.object(build, "build", side_effect=market.PendingQuote("中债", day)):
            with self.assertRaises(market.PendingQuote):
                build.run(self.root, self.root, None)
            first = self.root / "market-snapshot-ubuntu-latest"
            second = self.root / "market-snapshot-windows-latest"
            build.run(self.root, first, None, allow_pending=True, scheduled=True)
            with self.assertRaises(ValueError):
                publish.select(self.root)
            build.run(self.root, second, None, allow_pending=True, scheduled=True)
            self.assertIsNone(publish.select(self.root))
            self.assertFalse((first / "market.json").exists())
        for failure in (market.PendingQuote("中债", "20220101"), ValueError("conflict"), TimeoutError()):
            with patch.object(build, "build", side_effect=failure), self.assertRaises(type(failure)):
                build.run(self.root, self.root, None, allow_pending=True, scheduled=True)

    def test_same_day_also_rechecks_bonds_and_shanghai(self):
        build.write_site(self.payload, self.root)
        self.b[self.days[-1]] += 2
        self.u[self.days[-1]] += 1
        with patch.object(build, "baselines", return_value=[self.payload]), \
             patch.object(build, "stock_code", return_value=self.s), \
             patch.object(build, "stock_sh", return_value=self.u), \
             patch.object(build, "bond", return_value=self.b):
            actual = build.build(self.root, "https://example.invalid/", scheduled=True)
        self.assertGreater(actual["revision"], self.payload["revision"])
        self.assertNotEqual(actual["r"][-1], self.payload["r"][-1])
        self.assertNotEqual(actual["u"][-1], self.payload["u"][-1])

    def test_network_outage_defers_only_scheduled_runs(self):
        with patch.object(market, "call", side_effect=TimeoutError()), patch("market.time.sleep"):
            with self.assertRaises(market.TransientFetchError):
                market.bond(set(self.days))
        with patch.object(build, "build", side_effect=market.TransientFetchError("timeout")):
            with self.assertRaises(market.TransientFetchError):
                build.run(self.root, self.root, None)
            for runner in ("ubuntu-latest", "windows-latest"):
                path = self.root / ("market-snapshot-" + runner)
                build.run(self.root, path, None, allow_pending=True, scheduled=True)
                self.assertFalse((path / "market.json").exists())
            with patch.object(publish, "report") as report:
                self.assertIsNone(publish.select(self.root))
                report.assert_called_once()

    def test_invalid_response_never_becomes_a_network_retry(self):
        replies = [TimeoutError(), (200, b"{}"), TimeoutError(), TimeoutError()]
        with patch.object(market, "call", side_effect=replies), patch("market.time.sleep"):
            with self.assertRaises(ValueError):
                market.bond(set(self.days))
        with patch.object(build, "build", side_effect=ValueError("conflict")):
            with self.assertRaises(ValueError):
                build.run(self.root, self.root, None, scheduled=True)

    def test_published_site_unreachable(self):
        with patch("urllib.request.urlopen", side_effect=TimeoutError()), \
             self.assertRaises(market.TransientFetchError) as raised:
            build.build(self.root, "https://example.invalid/")
        self.assertIsInstance(raised.exception.__cause__, TimeoutError)
        for code in (403, 404, 429, 503):
            failure = HTTPError("https://example.invalid/", code, "test", {}, io.BytesIO())
            expected = market.TransientFetchError if code in (429, 503) else type(failure)
            with self.subTest(code=code), patch("urllib.request.urlopen", side_effect=failure), \
                 self.assertRaises(expected):
                build.build(self.root, "https://example.invalid/")

    def test_final_slot_outage_requires_verified_pair(self):
        out = self.root / "market-snapshot-ubuntu-latest"
        url = "https://example.invalid/"
        with patch.object(build, "build", side_effect=market.TransientFetchError("timeout")), \
             patch.object(build, "last_session", return_value=self.days[-1]):
            with self.assertRaises(market.TransientFetchError):
                build.run(self.root, out, url, scheduled=True)
            build.write_site(self.payload, self.root)
            with patch.object(build, "last_session", return_value="20990101"), \
                 self.assertRaises(market.TransientFetchError):
                build.run(self.root, out, url, scheduled=True)
            self.assertFalse(out.exists())
            build.run(self.root, out, url, scheduled=True)
            self.assertEqual(publish.select(self.root), Path("."))
            self.assertFalse((out / "retry.txt").exists())

    def test_post_midnight_schedule_uses_session_day(self):
        for stamp, expected in (("2026-12-25 18:37", "20261225"), ("2026-12-26 01:23", "20261225"),
                                ("2026-12-24 02:05", "20261223"), ("2026-12-28 18:39", "20261228")):
            t = datetime.datetime.fromisoformat(stamp)
            self.assertEqual(sessions.last_session(t.replace(tzinfo=market.BEIJING)), expected)

    def test_validation_rejects_incomplete_and_impossible_fields(self):
        snapshot.validate_snapshot(self.payload)
        for key, value in [("z", self.payload["z"][:-1]), ("u", []), ("r", [0]*len(self.payload["d"])),
                           ("from", None), ("revision", 0), ("buys", [[0, 2.5]]),
                           ("counts", {"low": -1, "high": 0})]:
            with self.subTest(key=key), self.assertRaises(ValueError):
                snapshot.validate_snapshot({**self.payload, key: value})

    def test_selection_rejects_conflicting_same_day(self):
        with self.assertRaises(ValueError):
            publish.select(self.root)
        first = self.root / "market-snapshot-ubuntu-latest"
        second = self.root / "market-snapshot-windows-latest"
        build.write_site(self.payload, first)
        self.assertEqual(publish.select(self.root), first)
        build.write_site(dict(self.payload, revision=99), second)
        self.assertEqual(publish.select(self.root), first)
        build.write_site(dict(self.payload, buys=[[0, -2.0]]), second)
        with self.assertRaises(ValueError):
            publish.select(self.root)

    def test_invalid_closes(self):
        for value in (None, 0, -1, True, float("inf"), "nan"):
            self.assertIsNone(market.positive_close(value))
