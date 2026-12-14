import datetime
import json
import math
from pathlib import Path
import statistics as stats
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import build
import market
import publish
import snapshot


class Regression(unittest.TestCase):
    def setUp(self):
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
            snapshot.check_probe({}, self.s, "20990101")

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

    def test_full_build_ignores_legacy_and_preserves_revision(self):
        (self.root / "data.json").write_text("invalid")
        build.write_site(self.payload, self.root)
        with patch.object(build, "stock_code", return_value=self.s), \
             patch.object(build, "stock_sh", return_value=self.u), \
             patch.object(build, "bond", return_value=self.b):
            self.assertEqual(build.build(self.root, None), self.payload)
            self.s[self.days[-1]] += 1
            fixed = build.build(self.root, None)
        self.assertGreater(fixed["revision"], self.payload["revision"])
        self.assertEqual(fixed["updated"], self.payload["updated"])
        self.assertNotIn("data.json", (self.root / "index.html").read_text(encoding="utf-8"))

    def test_published_site_unreachable(self):
        with patch("urllib.request.urlopen", side_effect=TimeoutError()), self.assertRaises(TimeoutError):
            build.build(self.root, "https://example.invalid/")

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
