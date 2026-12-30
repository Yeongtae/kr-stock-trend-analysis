#!/usr/bin/env python3
"""Rank this week's 60-day moving-average breakout candidates."""

from __future__ import annotations

import argparse
import csv
import json
import sqlite3
from contextlib import closing
from pathlib import Path

if __package__:
    from .daily_report import render
else:
    from daily_report import render


ROOT = Path(__file__).resolve().parents[1]
RECOMMENDATION_MIN_COMBINED_FLOW = 5_000_000_000  # 50억원


def clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def analyze_period(con, root, run, flow_period):
    run_id = run["run_id"]
    end_date = run["week_end_trade"] or run["end_date"]
    week_start = run["week_start"]
    recent2_start = run["recent2_start"]

    members = {}
    constituent_file = root / "raw" / run_id / "constituents.json"
    if constituent_file.exists():
        run_universes = json.loads(constituent_file.read_text(encoding="utf-8"))
        for universe, rows in run_universes.items():
            for row in rows:
                members.setdefault(row["code"], []).append((universe, row["name"]))
    else:
        for row in con.execute("SELECT universe, code, name FROM universes WHERE snapshot_date <= ?",
                               (end_date,)):
            members.setdefault(row["code"], []).append((row["universe"], row["name"]))

    prices = {}
    for row in con.execute(
        "SELECT code, trade_date, open, close, volume FROM daily_prices WHERE trade_date <= ? ORDER BY code, trade_date", (end_date,)
    ):
        prices.setdefault(row["code"], []).append(dict(row))
    available_price_dates = sorted(
        {row["trade_date"] for rows in prices.values() for row in rows if row["trade_date"] <= end_date}
    )
    if len(available_price_dates) < 3:
        raise ValueError("60일선 분석에 필요한 거래일 자료가 부족합니다.")
    price_as_of = available_price_dates[-1]

    flows = {}
    for row in con.execute(
        """SELECT code, period_type, investor, net_value
           FROM investor_flows WHERE run_id = ?""",
        (run_id,),
    ):
        flows[(row["code"], row["period_type"], row["investor"])] = row["net_value"] or 0

    flow_start_date = available_price_dates[-1 if flow_period == "daily" else -3]

    universe_period_returns = {}
    for universe in ("KOSPI200", "KOSDAQ150"):
        values = []
        for code, labels in members.items():
            if not any(item[0] == universe for item in labels):
                continue
            code_rows = [r for r in prices.get(code, []) if r["trade_date"] <= end_date]
            rows = [r for r in code_rows if flow_start_date <= r["trade_date"] <= end_date]
            if not rows:
                continue
            if flow_period == "recent3":
                start_price = rows[0]["open"]
                period_return = rows[-1]["close"] / start_price - 1 if start_price else None
            else:
                prior_close = code_rows[-2]["close"] if len(code_rows) >= 2 else 0
                period_return = rows[-1]["close"] / prior_close - 1 if prior_close else None
            if period_return is not None:
                values.append(period_return)
        universe_period_returns[universe] = sum(values) / len(values) if values else 0

    candidates = []
    for code, labels in members.items():
        rows = prices.get(code, [])
        # The signal compares today's MA60 distance with three sessions ago.
        if len(rows) < 83:
            continue
        for index, row in enumerate(rows):
            if index < 79:
                continue
            closes = [r["close"] for r in rows[index - 59 : index + 1]]
            ma60 = sum(closes) / 60
            prior_ma60 = sum([r["close"] for r in rows[index - 79 : index - 19]]) / 60
            row["ma60"] = ma60
            row["slope20_pct"] = (ma60 / prior_ma60 - 1) * 100 if prior_ma60 else 0
            row["distance_pct"] = (row["close"] / ma60 - 1) * 100 if ma60 else 0

        current = rows[-1]
        if "ma60" not in current or current["trade_date"] != price_as_of:
            continue
        current_index = len(rows) - 1
        prior = rows[current_index - 1]
        week_rows = [r for r in rows if week_start <= r["trade_date"] <= end_date]
        if not week_rows:
            continue
        all_cross_dates = []
        for i in range(80, current_index + 1):
            today, yesterday = rows[i], rows[i - 1]
            if today.get("ma60") is not None and yesterday.get("ma60") is not None:
                if today["close"] > today["ma60"] and yesterday["close"] <= yesterday["ma60"]:
                    all_cross_dates.append(today["trade_date"])
        cross_date = all_cross_dates[-1] if all_cross_dates else None
        week_cross_date = next((date for date in all_cross_dates if week_start <= date <= end_date), None)
        days_since_cross = (current_index - next((i for i in range(current_index, 79, -1) if rows[i]["trade_date"] == cross_date), current_index)) if cross_date else None
        last3 = rows[max(0, current_index - 2) : current_index + 1]
        held3 = len(last3) == 3 and all(r.get("ma60") is not None and r["close"] > r["ma60"] for r in last3)
        # The user's primary filter: anything below the 60-day average is out.
        if current["close"] <= current["ma60"]:
            continue

        recent20 = rows[max(0, current_index - 19) : current_index + 1]
        recent5 = rows[max(0, current_index - 4) : current_index + 1]
        avg20_turnover = sum((r["close"] or 0) * (r["volume"] or 0) for r in recent20) / len(recent20)
        avg5_turnover = sum((r["close"] or 0) * (r["volume"] or 0) for r in recent5) / len(recent5)
        turnover_ratio = avg5_turnover / avg20_turnover if avg20_turnover else 0
        weekly_return = week_rows[-1]["close"] / week_rows[0]["open"] - 1 if week_rows[0]["open"] else 0
        today_return = current["close"] / rows[current_index - 1]["close"] - 1 if rows[current_index - 1]["close"] else 0
        if flow_period == "recent3":
            signal_rows = rows[-3:]
            signal_start = signal_rows[0]["open"] if signal_rows else 0
            signal_return = current["close"] / signal_start - 1 if signal_start else weekly_return
        else:
            signal_return = today_return
        universe = labels[0][0]
        name = labels[0][1]
        foreign_week = flows.get((code, "weekly", "foreign"), 0)
        institution_week = flows.get((code, "weekly", "institution"), 0)
        foreign_recent = flows.get((code, "recent2", "foreign"), 0)
        institution_recent = flows.get((code, "recent2", "institution"), 0)
        foreign_flow = flows.get((code, flow_period, "foreign"), 0)
        institution_flow = flows.get((code, flow_period, "institution"), 0)
        positive_count = int(foreign_flow > 0) + int(institution_flow > 0)

        distance_3d_ago = rows[current_index - 3]["distance_pct"] if current_index >= 3 else current["distance_pct"]
        distance_change_3d = current["distance_pct"] - distance_3d_ago
        recent10 = rows[max(0, current_index - 9) : current_index + 1]
        recent10_max_close = max(r["close"] for r in recent10)
        pullback_from_high_pct = (current["close"] / recent10_max_close - 1) * 100 if recent10_max_close else 0
        flow_total = foreign_flow + institution_flow
        flow_confirmation = flow_total > 0 or positive_count == 2
        volume_confirmation = turnover_ratio >= 1.0
        strong_move = (
            signal_return >= 0.05
            and distance_change_3d > 0
            and (flow_confirmation or volume_confirmation)
        ) or (
            current["distance_pct"] >= 5
            and signal_return >= 0.03
            and flow_confirmation
        )

        # A pullback is not automatically rejected. It is healthy while price
        # remains above MA60, the distance contracts gradually, and selling
        # pressure is not accelerating.
        recent_cross = days_since_cross is not None and days_since_cross <= 10
        if strong_move:
            stage = "강한 돌파 추세"
        elif recent_cross and distance_change_3d < -0.5 and current["distance_pct"] > 0.3:
            stage = "돌파 후 눌림목"
        elif recent_cross and held3:
            stage = "신규 돌파 유지"
        elif recent_cross:
            stage = "신규 돌파"
        elif current["distance_pct"] <= 2.0 and distance_change_3d >= -0.3:
            stage = "60일선 근접·재돌파 대기"
        elif distance_change_3d < -0.8 and current["distance_pct"] > 0.3:
            stage = "돌파 후 눌림목"
        elif current["distance_pct"] <= 8:
            stage = "60일선 위 추세"
        else:
            stage = "과열·추격 주의"

        if stage == "돌파 후 눌림목":
            if current["distance_pct"] >= 0.3 and turnover_ratio <= 1.1 and flow_total >= 0:
                pullback_quality = "건강한 눌림"
            elif turnover_ratio > 1.3 or (foreign_flow < 0 and institution_flow < 0):
                pullback_quality = "매도압력 확인"
            else:
                pullback_quality = "추가 확인"
        else:
            pullback_quality = ""

        stage_priority = {
            "강한 돌파 추세": 60,
            "신규 돌파 유지": 50,
            "신규 돌파": 42,
            "돌파 후 눌림목": 45,
            "60일선 근접·재돌파 대기": 40,
            "60일선 위 추세": 25,
            "과열·추격 주의": 10,
        }[stage]
        proximity_score = clamp(25 - max(current["distance_pct"], 0) * 3, 0, 25)
        flow_score = 10 if positive_count == 2 else 5 if positive_count == 1 else 0
        turnover_score = 5 if turnover_ratio >= 1.2 else 0
        relative_score = 5 if signal_return > universe_period_returns[universe] else 0
        score = stage_priority + proximity_score + flow_score + turnover_score + relative_score
        candidates.append(
            {
                "universe": universe,
                "code": code,
                "name": name,
                "score": round(score, 1),
                "stage": stage,
                "pullback_quality": pullback_quality,
                "current_close": round(current["close"], 2),
                "ma60": round(current["ma60"], 2),
                "slope20_pct": round(current["slope20_pct"], 2),
                "distance_pct": round(current["distance_pct"], 2),
                "distance_change_3d": round(distance_change_3d, 2),
                "pullback_from_high_pct": round(pullback_from_high_pct, 2),
                "cross_date": week_cross_date or "",
                "last_cross_date": cross_date or "",
                "days_since_cross": days_since_cross if days_since_cross is not None else "",
                "held3": "Y" if held3 else "N",
                "turnover_ratio": round(turnover_ratio, 2),
                "weekly_return_pct": round(weekly_return * 100, 2),
                "today_return_pct": round(today_return * 100, 2),
                "signal_return_pct": round(signal_return * 100, 2),
                "flow_period": flow_period,
                "flow_start_date": flow_start_date,
                "foreign_flow_eok": round(foreign_flow / 100_000_000, 1),
                "institution_flow_eok": round(institution_flow / 100_000_000, 1),
                "foreign_flow_value": int(foreign_flow),
                "institution_flow_value": int(institution_flow),
                "foreign_week_eok": round(foreign_week / 100_000_000, 1),
                "institution_week_eok": round(institution_week / 100_000_000, 1),
                "foreign_recent2_eok": round(foreign_recent / 100_000_000, 1),
                "institution_recent2_eok": round(institution_recent / 100_000_000, 1),
                "foreign_week_value": int(foreign_week),
                "institution_week_value": int(institution_week),
                "foreign_recent2_value": int(foreign_recent),
                "institution_recent2_value": int(institution_recent),
            }
        )

    candidates.sort(key=lambda item: (-item["score"], item["distance_pct"], -item["signal_return_pct"]))
    con.execute(
        "DELETE FROM ma60_candidate_sets WHERE run_id = ? AND flow_period = ?",
        (run_id, flow_period),
    )
    con.executemany(
        """INSERT INTO ma60_candidate_sets (
            run_id, flow_period, flow_start_date, universe, code, name,
            score, stage, pullback_quality, current_close, ma60, distance_pct,
            weekly_return_pct, signal_return_pct, today_return_pct,
            foreign_flow_value, institution_flow_value
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        [
            (
                run_id, flow_period, item["flow_start_date"], item["universe"], item["code"], item["name"],
                item["score"], item["stage"], item["pullback_quality"], item["current_close"], item["ma60"],
                item["distance_pct"], item["weekly_return_pct"], item["signal_return_pct"], item["today_return_pct"],
                item["foreign_flow_value"], item["institution_flow_value"],
            )
            for item in candidates
        ],
    )
    if flow_period == "recent3":
        con.execute("DELETE FROM ma60_candidates WHERE run_id = ?", (run_id,))
        con.executemany(
            """INSERT INTO ma60_candidates (
                run_id, universe, code, name, score, stage, pullback_quality,
                current_close, ma60, slope20_pct, distance_pct, distance_change_3d,
                pullback_from_high_pct, cross_date, last_cross_date, days_since_cross,
                held3, turnover_ratio, weekly_return_pct, today_return_pct,
                foreign_week_value, institution_week_value,
                foreign_recent2_value, institution_recent2_value
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            [
                (
                    run_id, item["universe"], item["code"], item["name"], item["score"], item["stage"],
                    item["pullback_quality"], item["current_close"], item["ma60"], item["slope20_pct"],
                    item["distance_pct"], item["distance_change_3d"], item["pullback_from_high_pct"],
                    item["cross_date"], item["last_cross_date"],
                    item["days_since_cross"] if item["days_since_cross"] != "" else None,
                    item["held3"], item["turnover_ratio"], item["weekly_return_pct"], item["today_return_pct"],
                    item["foreign_week_value"], item["institution_week_value"],
                    item["foreign_recent2_value"], item["institution_recent2_value"],
                )
                for item in candidates
            ],
        )
    rank = 0
    strong = 0
    for item in candidates:
        net = item["foreign_flow_value"] + item["institution_flow_value"]
        item["combined_flow_eok"] = round(net / 100_000_000, 1)
        item["recommendation_rank"] = ""
        if item["stage"] == "강한 돌파 추세":
            strong += 1
            if net >= RECOMMENDATION_MIN_COMBINED_FLOW:
                rank += 1
                item["recommendation_rank"] = rank
    print(f"run={run_id} price_as_of={price_as_of} flow_period={flow_period} "
          f"candidates={len(candidates)} strong={strong} recommendations={rank}")
    return candidates


# A header must be available even when neither period has any candidates.
COLUMNS = (
    "flow_period flow_start_date recommendation_rank universe code name score stage "
    "pullback_quality current_close ma60 slope20_pct distance_pct distance_change_3d "
    "pullback_from_high_pct cross_date last_cross_date days_since_cross held3 turnover_ratio "
    "weekly_return_pct today_return_pct signal_return_pct foreign_flow_eok institution_flow_eok "
    "combined_flow_eok foreign_flow_value institution_flow_value foreign_week_eok "
    "institution_week_eok foreign_recent2_eok institution_recent2_eok foreign_week_value "
    "institution_week_value foreign_recent2_value institution_recent2_value"
).split()


def publish_analysis(root, run_id, preview=False):
    with closing(sqlite3.connect(root / "stock_history.db")) as con, con:
        con.row_factory = sqlite3.Row
        con.executescript((ROOT / "schema.sql").read_text(encoding="utf-8"))
        if "today_return_pct" not in {row[1] for row in con.execute("PRAGMA table_info(ma60_candidates)")}:
            con.execute("ALTER TABLE ma60_candidates ADD COLUMN today_return_pct REAL")
        run = con.execute("SELECT * FROM runs WHERE run_id = COALESCE(?, (SELECT MAX(run_id) FROM runs))",
                          (run_id,)).fetchone()
        if not run:
            raise ValueError("분석할 run이 없습니다.")
        run_id = run["run_id"]
        periods = {key: analyze_period(con, root, run, key) for key in ("daily", "recent3")}
        flow_ranks = con.execute("SELECT * FROM flow_rankings WHERE run_id = ? ORDER BY rank",
                                 (run_id,)).fetchall()
        dates = [row[0] for row in con.execute(
            "SELECT DISTINCT trade_date FROM daily_prices WHERE trade_date <= ? ORDER BY trade_date DESC LIMIT 5",
            (run["week_end_trade"] or run["end_date"],))]
        source = root / "raw" / run_id / "constituent_source.json"
        metadata = json.loads(source.read_text(encoding="utf-8")) if source.exists() else {}
        page = render(run_id, dates, periods, flow_ranks, metadata, preview)

    report = root / "reports" / run_id / "index.html"
    export = root / "exports" / run_id / "ma60_candidates.csv"
    for path in (report, export):
        path.parent.mkdir(parents=True, exist_ok=True)
    with export.with_suffix(".tmp").open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=COLUMNS)
        writer.writeheader()
        for items in periods.values():
            writer.writerows(items)
    report.with_suffix(".tmp").write_text(page, encoding="utf-8")
    export.with_suffix(".tmp").replace(export)
    report.with_suffix(".tmp").replace(report)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="당일과 3거래일 후보 및 통합 보고서 재생성")
    parser.add_argument("--run-id")
    # Older callers may still pass these switches. Always rebuild both periods together.
    parser.add_argument("--flow-period", choices=("daily", "recent3"), help=argparse.SUPPRESS)
    parser.add_argument("--output-suffix", help=argparse.SUPPRESS)
    print(publish_analysis(ROOT, parser.parse_args().run_id))
