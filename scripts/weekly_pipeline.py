#!/usr/bin/env python3
"""Build weekly history from daily KOSPI/KOSDAQ market-cap universes.

The script intentionally uses only the Python standard library so it can run
from the bundled desktop runtime without a package installation step.
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import re
import sqlite3
import tempfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import closing
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen

if __package__:
    from .analyze_ma60 import publish_analysis
else:
    from analyze_ma60 import publish_analysis


ROOT = Path(__file__).resolve().parents[1]
SCHEMA_PATH = ROOT / "schema.sql"
UA = "Mozilla/5.0 (Codex weekly stock history)"
MARKET_CAP_UNIVERSES = {
    "KOSPI200": {"market": "KOSPI", "count": 200, "sosok": "0"},
    "KOSDAQ150": {"market": "KOSDAQ", "count": 150, "sosok": "1"},
}
MARKET_CAP_PAGE_SIZE = 100


def fetch_bytes(url: str, data: bytes | None = None, headers: dict[str, str] | None = None) -> bytes:
    req_headers = {"User-Agent": UA, "Accept": "*/*"}
    if headers:
        req_headers.update(headers)
    request = Request(url, data=data, headers=req_headers, method="POST" if data else "GET")
    with urlopen(request, timeout=45) as response:
        return response.read()


def fetch_text(url: str, data: bytes | None = None, headers: dict[str, str] | None = None) -> str:
    return fetch_bytes(url, data, headers).decode("utf-8", errors="replace")


def fetch_json(url: str, data: bytes | None = None, headers: dict[str, str] | None = None):
    return json.loads(fetch_text(url, data, headers))


def parse_num(value) -> int:
    if value is None or value == "":
        return 0
    return int(str(value).replace(",", "").replace("+", ""))


def parse_float(value) -> float:
    return float(str(value).replace(",", ""))


def parse_market_cap(value) -> int:
    normalized = str(value or "").replace(",", "").strip()
    if not normalized.isdigit():
        raise ValueError(f"시가총액 값을 읽을 수 없습니다: {value!r}")
    return int(normalized)


def validate_universe_snapshot(universes: dict[str, list[dict]], require_market_cap: bool = True) -> None:
    for universe, config in MARKET_CAP_UNIVERSES.items():
        rows = universes[universe]
        expected = config["count"]
        if len(rows) != expected:
            raise ValueError(f"{universe}: 종목 수가 {len(rows)}/{expected}입니다.")
        if [row.get("rank") for row in rows] != list(range(1, expected + 1)):
            raise ValueError(f"{universe}: 순위가 연속되지 않습니다.")
        codes = [row.get("code", "") for row in rows]
        names = [row.get("name", "") for row in rows]
        if (len(set(codes)) != expected or len(set(names)) != expected
                or any(not re.fullmatch(r"[0-9A-Z]{6}", code or "") for code in codes)
                or any(not name for name in names)):
            raise ValueError(f"{universe}: 종목 코드·이름 검증에 실패했습니다.")
        if require_market_cap:
            market_values = [parse_market_cap(row.get("market_value")) for row in rows]
            close_prices = [parse_market_cap(row.get("close_price")) for row in rows]
            if any(value <= 0 for value in market_values) or any(value <= 0 for value in close_prices):
                raise ValueError(f"{universe}: 시가총액 또는 종가가 비어 있거나 0 이하입니다.")
            if market_values != sorted(market_values, reverse=True):
                raise ValueError(f"{universe}: 시가총액 순위가 내림차순이 아닙니다.")
            snapshot_dates = {row.get("snapshot_date") for row in rows}
            if len(snapshot_dates) != 1:
                raise ValueError(f"{universe}: 스냅샷 기준일이 서로 다릅니다.")


def fetch_market_cap_universe(universe: str, end_date: dt.date) -> tuple[list[dict], dict]:
    config = MARKET_CAP_UNIVERSES[universe]
    market = config["market"]
    target_count = config["count"]
    by_code = {}
    source_order = 0
    latest_quote_date = None
    observed_statuses = set()

    # Naver pages contain up to 100 ranked shares. Fetch one extra unique row
    # so a repeated row at a page boundary cannot leave the target count short.
    for page in range(1, 6):
        url = ("https://m.stock.naver.com/api/stocks/marketValue/" + market + "?"
               + urlencode({"page": page, "pageSize": MARKET_CAP_PAGE_SIZE}))
        payload = fetch_json(url, headers={"Referer": "https://m.stock.naver.com/"})
        stocks = payload.get("stocks", [])
        if not isinstance(stocks, list) or not stocks:
            break
        for item in stocks:
            if item.get("stockEndType") != "stock":
                continue
            status = str(item.get("marketStatus", "")).upper()
            observed_statuses.add(status or "UNKNOWN")
            if status == "OPEN":
                raise RuntimeError(
                    f"{market} 시장이 열려 있어 종가 시가총액을 확정할 수 없습니다. "
                    "장 종료 후 다시 실행하세요."
                )
            code = str(item.get("itemCode", "")).strip()
            name = str(item.get("stockName", "")).strip()
            if item.get("sosok") != config["sosok"]:
                raise RuntimeError(f"{market} 응답에 다른 시장 종목이 섞였습니다: {code} {name}")
            if not re.fullmatch(r"[0-9A-Z]{6}", code) or not name:
                raise RuntimeError(f"{market} 응답의 종목 코드·이름이 올바르지 않습니다: {item!r}")
            market_value = parse_market_cap(item.get("marketValue"))
            close_price = parse_market_cap(item.get("closePrice"))
            traded_at = item.get("localTradedAt")
            try:
                quote_date = dt.datetime.fromisoformat(traded_at).date()
            except (TypeError, ValueError):
                raise RuntimeError(f"{market} 종가 기준일을 읽을 수 없습니다: {traded_at!r}")
            if quote_date > end_date:
                raise RuntimeError(
                    f"{market} 시가총액 자료 기준일({quote_date})이 실행 종료일({end_date})보다 늦습니다."
                )
            latest_quote_date = max(latest_quote_date, quote_date) if latest_quote_date else quote_date
            row = {
                "code": code,
                "name": name,
                "market_value": market_value,
                "close_price": close_price,
                "quote_date": quote_date.isoformat(),
                "source_order": source_order,
            }
            source_order += 1
            previous = by_code.get(code)
            if previous and (previous["name"] != name or previous["market_value"] != market_value):
                raise RuntimeError(f"{market} 페이지 간 중복 종목의 데이터가 다릅니다: {code}")
            if not previous:
                by_code[code] = row
        if len(by_code) >= target_count + 1:
            break

    if "UNKNOWN" in observed_statuses or not observed_statuses:
        raise RuntimeError(f"{market} 응답의 장 상태를 확인할 수 없습니다.")
    if not latest_quote_date or latest_quote_date > end_date:
        raise RuntimeError(f"{market} 종가 시가총액 기준일을 확인할 수 없습니다.")
    if len(by_code) < target_count:
        raise RuntimeError(f"{market} 시가총액 순위 종목이 부족합니다: {len(by_code)}/{target_count}")

    ranked = sorted(by_code.values(), key=lambda row: (-row["market_value"], row["source_order"]))[:target_count]
    rows = [
        {key: value for key, value in row.items() if key != "source_order"}
        | {"rank": rank, "snapshot_date": latest_quote_date.isoformat()}
        for rank, row in enumerate(ranked, 1)
    ]
    return rows, {
        "market": market,
        "source_url": "https://m.stock.naver.com/api/stocks/marketValue/" + market,
        "total_rows_received": len(by_code),
        "market_statuses": sorted(observed_statuses),
        "market_data_date": latest_quote_date.isoformat(),
    }


def write_json_atomic(path: Path, payload) -> None:
    temporary_path = path.with_suffix(path.suffix + ".tmp")
    temporary_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary_path.replace(path)


def load_constituents(end_date: dt.date, root: Path = ROOT) -> tuple[dict[str, list[dict]], dict]:
    raw_dir = root / "raw" / end_date.isoformat()
    constituents_path = raw_dir / "constituents.json"
    source_path = raw_dir / "constituent_source.json"
    if constituents_path.exists() and source_path.exists():
        try:
            cached_source = json.loads(source_path.read_text(encoding="utf-8"))
            cached_universes = json.loads(constituents_path.read_text(encoding="utf-8"))
            if (cached_source.get("kind") == "naver_market_cap"
                    and cached_source.get("request_date") == end_date.isoformat()):
                validate_universe_snapshot(cached_universes)
                market_data_date = dt.date.fromisoformat(cached_source["market_data_date"])
                if market_data_date > end_date:
                    raise ValueError("저장된 시가총액 스냅샷 기준일이 실행 종료일보다 늦습니다.")
                if any(row.get("snapshot_date") != cached_source.get("market_data_date")
                       for rows in cached_universes.values() for row in rows):
                    raise ValueError("저장된 시가총액 스냅샷 날짜가 일치하지 않습니다.")
                return cached_universes, {**cached_source, "cache_reused": True}
            if end_date < dt.date.today():
                # Preserve the saved membership for an old run. Current quotes
                # cannot reconstruct that date's market-cap ranking safely.
                if cached_source.get("kind") in {"krx", "namu", "cached", "legacy_saved_snapshot"}:
                    return cached_universes, {**cached_source, "legacy_saved_snapshot": True}
        except (AttributeError, OSError, KeyError, TypeError, ValueError, json.JSONDecodeError):
            if end_date < dt.date.today():
                raise RuntimeError(f"{end_date}에 저장된 종목 스냅샷이 손상되어 과거 유니버스를 복원할 수 없습니다.")

    if end_date < dt.date.today():
        raise RuntimeError(
            f"{end_date}의 종가 시가총액 스냅샷이 없습니다. 현재 시가총액으로 과거 상위 종목을 대신하지 않습니다."
        )
    if end_date > dt.date.today():
        raise RuntimeError("미래 날짜의 종가 시가총액 스냅샷은 만들 수 없습니다.")

    universes = {}
    universe_sources = {}
    for universe in MARKET_CAP_UNIVERSES:
        rows, source = fetch_market_cap_universe(universe, end_date)
        universes[universe] = rows
        universe_sources[universe] = source
    validate_universe_snapshot(universes)
    market_data_dates = {source["market_data_date"] for source in universe_sources.values()}
    if len(market_data_dates) != 1:
        raise RuntimeError(f"KOSPI와 KOSDAQ 시가총액 기준일이 서로 다릅니다: {sorted(market_data_dates)}")

    source = {
        "kind": "naver_market_cap",
        "request_date": end_date.isoformat(),
        "market_data_date": next(iter(market_data_dates)),
        "snapshot_dates": {universe: rows[0]["snapshot_date"] for universe, rows in universes.items()},
        "market_cap_unit": "KRW million",
        "universe_sizes": {universe: len(rows) for universe, rows in universes.items()},
        "sources": universe_sources,
        "cache_reused": False,
    }
    raw_dir.mkdir(parents=True, exist_ok=True)
    # Save the confirmed daily universe before analysis starts so a retry on
    # the same date cannot silently pick a different set of companies.
    write_json_atomic(constituents_path, universes)
    write_json_atomic(source_path, source)
    return universes, source


def fetch_price_history(code: str, start_date: dt.date, end_date: dt.date) -> tuple[str, list[dict], str | None]:
    url = (
        "https://api.finance.naver.com/siseJson.naver?"
        + urlencode(
            {
                "symbol": code,
                "requestType": "1",
                # Keep enough history for the 60-day moving average and its slope.
                # 120 calendar days covers at least 60 Korean trading sessions,
                # including holidays and occasional missing listings.
                "startTime": (start_date - dt.timedelta(days=120)).strftime("%Y%m%d"),
                "endTime": end_date.strftime("%Y%m%d"),
                "timeframe": "day",
            }
        )
    )
    try:
        # Naver's legacy endpoint is JavaScript-like rather than strict JSON:
        # the header uses single quotes and rows are valid JSON arrays.
        source = fetch_text(url)
        payload = [[], *[[date, *values.split(",")] for date, values in re.findall(r'\["(\d{8})",\s*([^\]]+)\]', source)]]
        rows = []
        for raw in payload[1:]:
            if not isinstance(raw, list) or len(raw) < 6:
                continue
            trade_date = dt.datetime.strptime(str(raw[0]), "%Y%m%d").date()
            if trade_date > end_date:
                continue
            rows.append(
                {
                    "code": code,
                    "trade_date": trade_date.isoformat(),
                    "open": parse_float(raw[1]),
                    "high": parse_float(raw[2]),
                    "low": parse_float(raw[3]),
                    "close": parse_float(raw[4]),
                    "volume": parse_num(raw[5]),
                    "source": "Naver siseJson",
                }
            )
        return code, rows, None
    except Exception as exc:
        return code, [], str(exc)


def fetch_prices(codes: list[str], start_date: dt.date, end_date: dt.date) -> tuple[dict[str, list[dict]], list[dict]]:
    prices: dict[str, list[dict]] = {}
    errors: list[dict] = []
    with ThreadPoolExecutor(max_workers=20) as executor:
        futures = [executor.submit(fetch_price_history, code, start_date, end_date) for code in codes]
        for future in as_completed(futures):
            code, rows, error = future.result()
            if error:
                errors.append({"code": code, "error": error})
            prices[code] = rows
    return prices, errors


def fetch_krx_flow(market: str, investor_code: str, start_date: dt.date, end_date: dt.date) -> dict:
    body = urlencode(
        {
            "bld": "dbms/MDC_OUT/STAT/standard/MDCSTAT02401_OUT",
            "mktId": market,
            "invstTpCd": investor_code,
            "strtDd": start_date.strftime("%Y%m%d"),
            "endDd": end_date.strftime("%Y%m%d"),
            "share": "1",
            "money": "1",
            "locale": "ko_KR",
        }
    ).encode()
    return fetch_json(
        "https://data.krx.co.kr/comm/bldAttendant/getJsonData.cmd",
        body,
        {"Referer": "https://data.krx.co.kr/contents/MDC/MDI/outerLoader/index.cmd?screenId=MDCSTAT024"},
    )


def price_period_rows(rows: list[dict], start_date: dt.date, end_date: dt.date, count: int | None = None) -> list[dict]:
    selected = [row for row in rows if start_date.isoformat() <= row["trade_date"] <= end_date.isoformat()]
    selected.sort(key=lambda row: row["trade_date"])
    return selected[-count:] if count else selected


def build_return_rows(universes, prices, period_type: str, start_date: dt.date, end_date: dt.date, count: int | None):
    results = []
    for universe, members in universes.items():
        candidates = []
        for member in members:
            rows = price_period_rows(prices.get(member["code"], []), start_date, end_date, count)
            if not rows:
                continue
            first, last = rows[0], rows[-1]
            if not first["open"]:
                continue
            candidates.append(
                {
                    "universe": universe,
                    "code": member["code"],
                    "name": member["name"],
                    "start_date": first["trade_date"],
                    "end_date": last["trade_date"],
                    "start_open": first["open"],
                    "end_close": last["close"],
                    "return_pct": (last["close"] / first["open"] - 1) * 100,
                }
            )
        for direction, ordered in (
            ("up", sorted(candidates, key=lambda row: row["return_pct"], reverse=True)),
            ("down", sorted(candidates, key=lambda row: row["return_pct"])),
        ):
            for rank, row in enumerate(ordered[:15], 1):
                results.append({"period_type": period_type, "direction": direction, "rank": rank, **row})
    return results


def build_flow_rows(flow_payload, universe, investor, member_codes, period_type: str):
    rows = []
    for item in flow_payload.get("output", []):
        code = item.get("ISU_SRT_CD")
        if code not in member_codes:
            continue
        rows.append(
            {
                "period_type": period_type,
                "universe": universe,
                "investor": investor,
                "code": code,
                "name": item.get("ISU_NM", ""),
                "sell_volume": parse_num(item.get("ASK_TRDVOL")),
                "buy_volume": parse_num(item.get("BID_TRDVOL")),
                "net_volume": parse_num(item.get("NETBID_TRDVOL")),
                "sell_value": parse_num(item.get("ASK_TRDVAL")),
                "buy_value": parse_num(item.get("BID_TRDVAL")),
                "net_value": parse_num(item.get("NETBID_TRDVAL")),
                "source": "KRX MDCSTAT02401_OUT",
            }
        )
    return rows


def flow_rankings(flow_rows):
    results = []
    groups = {}
    for row in flow_rows:
        key = (row["period_type"], row["universe"], row["investor"])
        groups.setdefault(key, []).append(row)
    for (period_type, universe, investor), rows in groups.items():
        for direction, ordered in (
            ("buy", sorted(rows, key=lambda row: row["net_value"], reverse=True)),
            ("sell", sorted(rows, key=lambda row: row["net_value"])),
        ):
            for rank, row in enumerate(ordered[:15], 1):
                results.append(
                    {
                        "period_type": period_type,
                        "universe": universe,
                        "investor": investor,
                        "direction": direction,
                        "rank": rank,
                        "code": row["code"],
                        "name": row["name"],
                        "net_value": row["net_value"],
                    }
                )
    return results


def write_csv(path: Path, rows: list[dict]):
    if not rows:
        path.write_text("", encoding="utf-8-sig")
        return
    with path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)


def create_db(db_path, run_id, generated_at, end_date, week_start, week_end_trade, recent2_start, universes, prices, returns, flows, flow_ranks, source_note):
    connection = sqlite3.connect(db_path)
    connection.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
    connection.execute("DELETE FROM return_rankings WHERE run_id = ?", (run_id,))
    connection.execute("DELETE FROM investor_flows WHERE run_id = ?", (run_id,))
    connection.execute("DELETE FROM flow_rankings WHERE run_id = ?", (run_id,))
    connection.execute("DELETE FROM ma60_candidates WHERE run_id = ?", (run_id,))
    connection.execute("DELETE FROM ma60_candidate_sets WHERE run_id = ?", (run_id,))
    connection.execute("DELETE FROM runs WHERE run_id = ?", (run_id,))
    connection.execute(
        "INSERT INTO runs VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (run_id, generated_at, end_date.isoformat(), week_start.isoformat(), week_end_trade, recent2_start, end_date.isoformat(), source_note),
    )
    for universe, members in universes.items():
        snapshot_date = members[0]["snapshot_date"]
        connection.executemany(
            "INSERT OR REPLACE INTO universes VALUES (?, ?, ?, ?, ?)",
            [(universe, snapshot_date, member["rank"], member["code"], member["name"]) for member in members],
        )
    retrieved_at = generated_at
    for code, rows in prices.items():
        connection.executemany(
            "INSERT OR REPLACE INTO daily_prices VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [(row["code"], row["trade_date"], row.get("name"), row["open"], row["high"], row["low"], row["close"], row["volume"], row["source"], retrieved_at) for row in rows],
        )
    connection.executemany(
        "INSERT INTO return_rankings VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [(run_id, row["period_type"], row["universe"], row["rank"], row["code"], row["name"], row["start_date"], row["end_date"], row["start_open"], row["end_close"], row["return_pct"], row["direction"]) for row in returns],
    )
    connection.executemany(
        "INSERT INTO investor_flows VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [(run_id, row["period_type"], row["universe"], row["investor"], row["code"], row["name"], row["sell_volume"], row["buy_volume"], row["net_volume"], row["sell_value"], row["buy_value"], row["net_value"], row["source"]) for row in flows],
    )
    connection.executemany(
        "INSERT INTO flow_rankings VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [(run_id, row["period_type"], row["universe"], row["investor"], row["direction"], row["rank"], row["code"], row["name"], row["net_value"]) for row in flow_ranks],
    )
    connection.commit()
    connection.close()


def run_pipeline(end_date, root, preview=False):
    week_start = end_date - dt.timedelta(days=end_date.weekday())
    generated_at = dt.datetime.now(dt.timezone.utc).isoformat()
    run_id = end_date.isoformat()
    raw_dir = root / "raw" / run_id
    export_dir = root / "exports" / run_id
    raw_dir.mkdir(parents=True, exist_ok=True)
    export_dir.mkdir(parents=True, exist_ok=True)

    universes, constituent_source = load_constituents(end_date, root)
    all_codes = sorted({row["code"] for row in universes["KOSPI200"] + universes["KOSDAQ150"]})
    prices, price_errors = fetch_prices(all_codes, week_start, end_date)

    all_trade_dates = sorted({row["trade_date"] for rows in prices.values() for row in rows if row["trade_date"] <= end_date.isoformat()})
    if len(all_trade_dates) < 5:
        raise RuntimeError("최근 5거래일을 확인할 가격 데이터가 부족합니다.")
    flow_end_date = dt.date.fromisoformat(all_trade_dates[-1])
    # Before the first session of a new week, use the latest trading week's
    # prices so the MA60 report still has a valid weekly window.
    week_start = flow_end_date - dt.timedelta(days=flow_end_date.weekday())
    weekly_returns = build_return_rows(universes, prices, "weekly", week_start, end_date, None)
    recent5_start_date = dt.date.fromisoformat(all_trade_dates[-5])
    recent2_start_date = dt.date.fromisoformat(all_trade_dates[-2])
    recent3_start_date = dt.date.fromisoformat(all_trade_dates[-3])
    recent2_returns = build_return_rows(universes, prices, "recent2", recent2_start_date, end_date, 2)
    recent3_returns = build_return_rows(universes, prices, "recent3", recent3_start_date, end_date, 3)
    returns = weekly_returns + recent2_returns + recent3_returns
    week_trade_dates = sorted({row["trade_date"] for rows in prices.values() for row in rows if week_start.isoformat() <= row["trade_date"] <= end_date.isoformat()})
    week_end_trade = week_trade_dates[-1] if week_trade_dates else None

    flow_payloads = {}
    flow_sources = {}
    flow_rows = []
    # Use KRX for every investor-flow period so the full universe is covered
    # consistently. The period windows are based on actual trading dates.
    krx_periods = (
        ("daily", flow_end_date, "KRX exact daily"),
        ("weekly", recent5_start_date, "KRX exact recent5"),
        ("recent2", recent2_start_date, "KRX exact recent2"),
        ("recent3", recent3_start_date, "KRX exact recent3"),
    )
    for period_type, period_start, source_label in krx_periods:
        for market, universe in (("KOSPI", "KOSPI200"), ("KOSDAQ", "KOSDAQ150")):
            member_codes = {row["code"] for row in universes[universe]}
            krx_market = "STK" if market == "KOSPI" else "KSQ"
            for investor_code, investor in (("9000", "foreign"), ("7050", "institution")):
                key = f"{period_type}_{market}_{investor}"
                payload = fetch_krx_flow(krx_market, investor_code, period_start, flow_end_date)
                flow_payloads[key] = payload
                flow_sources[key] = source_label
                flow_rows.extend(build_flow_rows(payload, universe, investor, member_codes, period_type))
    flow_ranks = flow_rankings(flow_rows)
    universe_method = ("기존 저장 지수 구성종목 스냅샷" if constituent_source.get("legacy_saved_snapshot")
                       else "종가 시가총액 상위 유니버스")
    source_note = ("모든 투자자 수급은 KRX MDCSTAT02401_OUT 기준(당일/최근5/최근2/최근3); "
                   f"Naver prices + {universe_method} ({constituent_source['kind']})")

    raw_dir.joinpath("constituents.json").write_text(json.dumps(universes, ensure_ascii=False, indent=2), encoding="utf-8")
    raw_dir.joinpath("constituent_source.json").write_text(json.dumps(constituent_source, ensure_ascii=False, indent=2), encoding="utf-8")
    raw_dir.joinpath("prices.json").write_text(json.dumps(prices, ensure_ascii=False, indent=2), encoding="utf-8")
    raw_dir.joinpath("investor_flows.json").write_text(json.dumps(flow_payloads, ensure_ascii=False, indent=2), encoding="utf-8")
    for stale_name in ("investor_flows_daum.json", "investor_flows_krx_fallback.json", "investor_flows_krx.json"):
        (raw_dir / stale_name).unlink(missing_ok=True)
    raw_dir.joinpath("investor_flow_sources.json").write_text(json.dumps(flow_sources, ensure_ascii=False, indent=2), encoding="utf-8")
    raw_dir.joinpath("errors.json").write_text(json.dumps({"price_errors": price_errors}, ensure_ascii=False, indent=2), encoding="utf-8")

    write_csv(export_dir / "return_rankings.csv", returns)
    write_csv(export_dir / "investor_flows.csv", flow_rows)
    write_csv(export_dir / "flow_rankings.csv", flow_ranks)
    create_db(root / "stock_history.db", run_id, generated_at, end_date, week_start,
              week_end_trade, recent2_start_date.isoformat(), universes, prices,
              returns, flow_rows, flow_ranks, source_note)
    page = publish_analysis(root, run_id, preview=preview)
    print(json.dumps({"run_id": run_id, "price_rows": sum(map(len, prices.values())),
                      "price_errors": len(price_errors), "return_rows": len(returns),
                      "flow_rows": len(flow_rows), "constituent_source": constituent_source,
                      "ma60_analysis": "done"}, ensure_ascii=False))
    return page


def morning_preview(end_date, root=ROOT):
    # Keep pre-open snapshots, temporary CSVs and DB writes out of the closing run.
    with tempfile.TemporaryDirectory(prefix="stock-morning-") as folder:
        scratch = Path(folder)
        db = root / "stock_history.db"
        if db.exists():
            with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as src, \
                    closing(sqlite3.connect(scratch / db.name)) as dst:
                src.backup(dst)
        page = run_pipeline(end_date, scratch, preview=True)
        target = root / ".morning" / "index.html"
        target.parent.mkdir(exist_ok=True)
        temp = target.with_suffix(".tmp")
        temp.write_bytes(page.read_bytes())
        temp.replace(target)
        return target


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--end-date", help="실행일 YYYY-MM-DD")
    parser.add_argument("--preview", action="store_true", help="오전 확인용으로 별도 실행")
    args = parser.parse_args()
    day = dt.date.fromisoformat(args.end_date) if args.end_date else dt.date.today()
    page = morning_preview(day) if args.preview else run_pipeline(day, ROOT)
    print(f"report={page}")


if __name__ == "__main__":
    main()
