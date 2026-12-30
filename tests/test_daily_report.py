"""Offline replay of a complete legacy run, including the morning preview."""
import csv
import datetime as dt
import io
import json
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import weekly_pipeline as pipeline
from daily_report import render

DAY = "2026-12-29"


def rows(path):
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


class DailyReportTest(unittest.TestCase):
    def test_preview_and_close(self):
        raw = ROOT / "raw" / DAY
        prices, flows, universe, source = [
            json.loads((raw / (name + ".json")).read_text(encoding="utf-8"))
            for name in ("prices", "investor_flows", "constituents", "constituent_source")
        ]
        days = sorted({row["trade_date"] for history in prices.values() for row in history})

        def fetch(market, investor, start, end):
            period = {-1: "daily", -2: "recent2", -3: "recent3", -5: "weekly"}[
                days.index(start.isoformat()) - len(days)]
            market = {"STK": "KOSPI", "KSQ": "KOSDAQ"}[market]
            side = {"9000": "foreign", "7050": "institution"}[investor]
            return flows[f"{period}_{market}_{side}"]

        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()), \
                patch.object(pipeline, "load_constituents", return_value=(universe, source)), \
                patch.object(pipeline, "fetch_prices", return_value=(prices, [])), \
                patch.object(pipeline, "fetch_krx_flow", side_effect=fetch):
            root = Path(tmp)
            db = root / "stock_history.db"
            shutil.copyfile(ROOT / db.name, db)
            stamp = db.stat().st_mtime_ns
            day = dt.date.fromisoformat(DAY)
            preview = pipeline.morning_preview(day, root)
            self.assertIn("오전 예비 분석", preview.read_text(encoding="utf-8"))
            self.assertEqual(db.stat().st_mtime_ns, stamp)
            self.assertEqual({x.name for x in root.iterdir()}, {".morning", db.name})

            page = pipeline.run_pipeline(day, root)
            html = page.read_text(encoding="utf-8")
            self.assertEqual(html.count('<article>'), 24)
            self.assertEqual(html.count('class="bar"'), 360)
            self.assertIn("공통 추천<b>14</b>", html)
            self.assertEqual(list((root / "reports" / DAY).iterdir()), [page])
            export = root / "exports" / DAY
            files = {"flow_rankings.csv", "return_rankings.csv", "investor_flows.csv"}
            self.assertEqual({p.name for p in export.iterdir()}, files | {"ma60_candidates.csv"})
            for name in files:
                self.assertEqual(rows(export / name), rows(ROOT / "exports" / DAY / name))
            merged = rows(export / "ma60_candidates.csv")
            for period, suffix in (("daily", "_today"), ("recent3", "")):
                selected = [r for r in merged if r["flow_period"] == period]
                for prefix, subset in (
                    ("ma60_candidates", selected),
                    ("ma60_strong_breakouts", [r for r in selected if r["stage"] == "강한 돌파 추세"]),
                    ("recommended_stocks", [r for r in selected if r["recommendation_rank"]]),
                ):
                    old = rows(ROOT / "reports" / DAY / (prefix + suffix + ".csv"))
                    self.assertEqual(len(subset), len(old))
                    for before, after in zip(old, subset):
                        self.assertEqual(before, {k: after[k] for k in before})
            self.assertEqual(pipeline.publish_analysis(root, DAY).read_text(encoding="utf-8"), html)

    def test_empty(self):
        page = render(DAY, [DAY] * 5, {"daily": [], "recent3": []}, [], {})
        self.assertIn("공통 추천<b>0</b>", page)
        self.assertIn("해당 종목이 없습니다", page)
        self.assertIn("표시할 수급 자료 없음", page)
