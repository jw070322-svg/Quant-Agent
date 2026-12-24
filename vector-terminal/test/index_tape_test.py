import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import serve_dashboard as feed


class IndexTapeTest(unittest.TestCase):
    def test_quote(self):
        meta = dict(symbol="^DJI", instrumentType="INDEX", regularMarketPrice=101,
                    chartPreviousClose=100, regularMarketTime=1000)
        quote = feed.read_quote("^DJI", meta)
        self.assertAlmostEqual(quote["changePct"], 1)
        self.assertEqual(quote["timestamp"], 1000)
        meta.pop("chartPreviousClose")
        self.assertIsNone(feed.read_quote("^DJI", meta)["changePct"])
        for invalid in [dict(regularMarketPrice=None), dict(regularMarketTime=0),
                        dict(symbol="DIA"), dict(instrumentType="ETF")]:
            with self.assertRaises(ValueError):
                feed.read_quote("^DJI", {**meta, **invalid})

    def test_offline_is_cached(self):
        with patch.object(feed, "urlopen", side_effect=TimeoutError) as request:
            results = feed.snapshot()
            self.assertEqual([row["symbol"] for row in results], list(feed.SYMBOLS))
            self.assertTrue(all(row.get("error") for row in results))
            self.assertEqual(results, feed.snapshot())
            self.assertEqual(request.call_count, 3)

    def test_equities(self):
        meta = dict(symbol="NVDA", instrumentType="EQUITY", regularMarketPrice=105,
                    chartPreviousClose=100, regularMarketTime=1000,
                    currentTradingPeriod={"regular": {"start": 900, "end": 1100}})
        row = feed.read_quote("NVDA", meta)
        self.assertEqual(row["previousClose"], 100)
        self.assertEqual(row["timestamp"], 1000)
        self.assertEqual((row["opening"], row["closing"]), (900, 1100))
        with self.assertRaises(ValueError):
            feed.read_quote("NVDA", {**meta, "instrumentType": "INDEX"})
        with patch.object(feed, "fetch", side_effect=lambda symbol: {"symbol": symbol}) as fetch:
            self.assertEqual([row["symbol"] for row in feed.snapshot(feed.EQUITIES)], list(feed.EQUITIES))
            self.assertEqual(len(feed.snapshot(feed.EQUITIES)), len(feed.EQUITIES))
            self.assertEqual(fetch.call_count, len(feed.EQUITIES))

    def test_display_status(self):
        command = """const {indexQuoteStatus:s}=require('./src/index-tape.js');
        const q={price:101,timestamp:1000,opening:800,closing:2000};
        console.log(JSON.stringify([s(q,1001),s(q,1300),s(q,2200),s(q,950),s({},0),
          s({error:'Unavailable'},1000)]));"""

        output = subprocess.check_output(["node", "-e", command], cwd=ROOT)
        self.assertEqual(json.loads(output)[:4], ["Recent","Stale","Last session","Check clock"])
        self.assertEqual(json.loads(output)[4:], ["Unavailable", "Unavailable"])


if __name__ == "__main__":
    unittest.main()
