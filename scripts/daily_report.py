"""Render a single, offline stock report. All sections work without JavaScript."""
from collections import defaultdict
from html import escape

MARKETS = {"KOSPI200": "코스피", "KOSDAQ150": "코스닥"}
SIDES = {"foreign": "외국인", "institution": "기관"}
PERIODS = {"daily": "당일", "recent3": "3거래일", "weekly": "5거래일"}
CSS = """
*{box-sizing:border-box}body{margin:0;background:#f3f6f8;color:#152b3d;font:15px/1.5 system-ui,-apple-system,sans-serif;font-variant-numeric:tabular-nums;word-break:keep-all}
main{max-width:1120px;padding:32px 24px;margin:auto}header{padding:26px 30px;background:#112e40;color:white;border-radius:18px}
header p{margin:0;color:#c3d8e2}header small{color:#84dfcd;font-weight:700;letter-spacing:.08em}
h1{font-size:30px;margin:6px 0}h2{font-size:21px;margin:30px 0 4px}h3{font-size:16px;margin:0}
a{color:inherit;text-decoration:none}nav,.stats,.tabs{display:flex;gap:8px;flex-wrap:wrap}
nav{margin:16px 0}nav a,.tabs label{background:white;padding:7px 16px;border:1px solid #d8e0e5;border-radius:22px;font-weight:650;cursor:pointer}
a:hover,.tabs label:hover{text-decoration:underline}.stats{margin-top:20px}.stats a{flex:1;border-left:2px solid #58c8b4;padding-left:15px}
.stats b{display:block;font-size:26px}.note,footer{font-size:13px;color:#546a79;margin:5px 0 13px}
.box,details,article{border:1px solid #dde5ea;background:white;border-radius:13px;margin:10px 0;overflow:hidden}
summary{padding:15px 18px;font-weight:700;cursor:pointer}details[open]>summary{background:#e4edf2}
.scroll{overflow:auto}table{border-collapse:collapse;width:100%;font-size:14px;white-space:nowrap}
th,td{padding:9px 13px;text-align:right;border-bottom:1px solid #edf1f3}th{font-size:12px;color:#526776;background:#f7f9fb}
tr:last-child td{border-bottom:0}th:first-child,td:first-child{position:sticky;left:0;text-align:left;background:white;font-weight:650}
th:first-child{background:#f7f9fb}td small{font-weight:400;color:#667b89;margin-left:7px}
td em{font-style:normal;color:#09665b;font-size:11px;background:#d9f4ea;margin-left:6px;padding:3px 5px;border-radius:5px}
.pos{color:#077568}.neg{color:#b63840}.tabs{margin:16px 0}.choice{position:absolute;opacity:0;width:1px;height:1px}
.choice:focus-visible + label{outline:3px solid #307bbd}.choice:checked + label{background:#174760;color:white;border-color:#174760}
.panel{display:none;flex-basis:100%;min-width:0}.grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px}
article{margin:0;padding:15px}article h3{border-bottom:1px solid #e3ebee;padding-bottom:10px}
article h3 span{float:right}.bar{display:grid;grid-template-columns:20px minmax(0,1fr) 28% 82px;gap:7px;align-items:center;padding:4px 0;font-size:13px}
.bar small{color:#698092}.bar span{overflow-wrap:anywhere;word-break:normal}.bar b{text-align:right}.bar i{height:6px;border-radius:3px;background:currentColor}
footer{border-top:1px solid #d4dfe6;padding:16px 0;line-height:1.8}.empty{padding:10px 18px}
@media(max-width:680px){main{padding:14px 11px}header{padding:20px 15px}h1{font-size:23px}.stats a{padding-left:8px;font-size:13px}
.stats b{font-size:22px}.grid{grid-template-columns:1fr}nav a,.tabs label{padding:7px 12px;font-size:14px}td small{display:block;margin:0}
th,td{padding:8px}td:first-child{white-space:normal;min-width:100px;max-width:140px;overflow-wrap:anywhere}article{padding:12px}.bar{grid-template-columns:16px minmax(0,1fr) 18% 76px}}
@media print{body{background:white}main{padding:0}nav,.tabs label,.choice{display:none}article{break-inside:avoid}.panel{display:block}.scroll{overflow:visible}table{font-size:9px}td,th{padding:4px}}
""" + "".join(f"#{p}:checked ~ .{p}{{display:block}}" for p in PERIODS)


def signed(value):
    color = "pos" if value > 0 else "neg" if value < 0 else ""
    return f'<td class="{color}">{value:+,.1f}</td>'


def table(labels, rows):
    if not rows:
        return '<p class="empty">해당 종목이 없습니다.</p>'
    head = "".join(f"<th>{s}</th>" for s in labels.split())
    return (f'<div class="scroll" tabindex="0"><table><thead><tr>{head}</tr></thead>'
            f'<tbody>{"".join(rows)}</tbody></table></div>')


def stock(row):
    return f'{escape(row["name"])}<small>{escape(row["code"])}</small>'


def overlap_table(day, three, common):
    rows = []
    for code in day:
        if code not in common:
            continue
        d, t = day[code], three[code]
        rows.append(f'<tr><td>{stock(d)}</td><td>{d["recommendation_rank"]}</td>'
                    f'<td>{t["recommendation_rank"]}</td>{signed(d["combined_flow_eok"])}'
                    f'{signed(t["combined_flow_eok"])}<td>{d["score"]} / {t["score"]}</td></tr>')
    return table("종목 당일순위 3일순위 당일합산 3일합산 점수(당일/3일)", rows)


def candidate_table(items, common):
    rows = []
    for r in items:
        tag = '<em>공통</em>' if r["code"] in common else ""
        rows.append(
            f'<tr><td>{stock(r)}{tag}</td><td>{r["recommendation_rank"] or "—"}</td>'
            f'<td>{r["score"]}</td>{signed(r["combined_flow_eok"])}'
            f'{signed(r["foreign_flow_eok"])}{signed(r["institution_flow_eok"])}'
            f'<td>{r["signal_return_pct"]:+.2f}</td><td>{r["distance_pct"]:+.2f}</td>'
            f'<td>{r["distance_change_3d"]:+.2f}</td><td>{r["cross_date"] or "—"}</td>'
            f'<td>{r["turnover_ratio"]}</td><td>{r["weekly_return_pct"]:+.2f}</td>'
            f'<td>{escape(r["stage"])}</td><td>{MARKETS.get(r["universe"], "—")}</td>'
            f'<td>{escape(r["pullback_quality"] or "—")}</td><td>{r["held3"]}</td>'
            f'<td>{r["today_return_pct"]:+.2f}</td></tr>')
    return table("종목 추천순위 점수 합산 외국인 기관 기간(%) 이격(%) 이격변화(%p) 돌파일 대금비(배) 주간(%) 단계 시장 눌림목 3일유지 당일(%)", rows)


def flow_panels(flow_ranks, dates):
    groups = defaultdict(list)
    for r in flow_ranks:
        groups[r["period_type"], r["universe"], r["investor"], r["direction"]].append(r)
    controls, panels = [], []
    for (period, label), length in zip(PERIODS.items(), (1, 3, 5)):
        checked = " checked" if period == "daily" else ""
        controls.append(f'<input class="choice" type="radio" name="window" id="{period}"{checked}>'
                        f'<label for="{period}">{label}</label>')
        span = dates[0] if length == 1 else f"{dates[length-1]} ~ {dates[0]}"
        cards = []
        for market, name in MARKETS.items():
            for investor, who in SIDES.items():
                for side, title, color in (("buy", "순매수", "pos"), ("sell", "순매도", "neg")):
                    rows = [r for r in groups[period, market, investor, side]
                            if (r["net_value"] > 0 if side == "buy" else r["net_value"] < 0)]
                    scale = max((abs(r["net_value"]) for r in rows), default=1)
                    bars = []
                    for i, r in enumerate(rows, 1):
                        value = r["net_value"]
                        bars.append(f'<div class="bar"><small>{i}</small><span>{escape(r["name"])}</span>'
                                    f'<i class="{color}" style="width:{abs(value)/scale:.2%}"></i>'
                                    f'<b class="{color}">{value/1e8:+,.1f}</b></div>')
                    cards.append(f'<article><h3>{name} · {who}<span class="{color}">{title}</span></h3>'
                                 f'{"".join(bars) or "표시할 수급 자료 없음"}</article>')
        panels.append(f'<section class="panel {period}"><p class="note">{label}　{span} · 억 원</p>'
                      f'<div class="grid">{"".join(cards)}</div></section>')
    return '<div class="tabs">' + "".join(controls + panels) + '</div>'


def render(run_id, dates, periods, flow_ranks, metadata, preview=False):
    if len(dates) < 5:
        raise ValueError("수급 구간을 표시할 5거래일이 필요합니다.")
    day, three = ({r["code"]: r for r in periods[p] if r["recommendation_rank"]}
                  for p in ("daily", "recent3"))
    common = day.keys() & three.keys()
    lists = []
    for key, picks in (("daily", day), ("recent3", three)):
        items = periods[key]
        strong = sum(r["stage"] == "강한 돌파 추세" for r in items)
        lists.append(f'<details id="list-{key}"><summary>{PERIODS[key]} 추천 {len(picks)}종목</summary>'
                     f'{candidate_table(picks.values(), common)}</details>')
        lists.append(f'<details><summary>{PERIODS[key]} 후보 상위 20 · 전체 {len(items)}종목 중 강한 돌파 {strong}종목</summary>'
                     f'{candidate_table(items[:20], common)}</details>')
    basis = "오전 예비 분석" if preview else "국내 증시"
    universe = ("시가총액 상위 코스피 200 · 코스닥 150" if metadata.get("kind") == "naver_market_cap"
                else "저장된 구성종목")
    asof = escape(metadata.get("market_data_date") or "확인 필요")
    if any("PREOPEN" in x.get("market_statuses", []) for x in metadata.get("sources", {}).values()):
        universe += " · 장 시작 전 구성"
    return f"""<!doctype html>
<html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{basis} 수급과 추천종목 · {run_id}</title><style>{CSS}</style></head><body><main>
<header><small>{basis}　/　{run_id}</small><h1>수급과 추천종목</h1>
<p>가격·수급 기준 {dates[0]}　·　{universe}</p>
<div class="stats"><a href="#picks">당일 추천<b>{len(day)}</b></a><a href="#picks">3거래일 추천<b>{len(three)}</b></a>
<a href="#common">공통 추천<b>{len(common)}</b></a></div></header>
<nav><a href="#common">공통 추천</a><a href="#picks">추천·후보</a><a href="#flows">순매수·순매도</a></nav>
<h2 id="common">두 기간에 모두 오른 종목</h2><p class="note">당일 추천 순위순 · 외국인과 기관의 합산 순매수액(억 원) · 3거래일 {dates[2]} ~ {dates[0]}</p>
<div class="box">{overlap_table(day, three, common)}</div>
<h2 id="picks">추천종목과 60일선 후보</h2>
<p class="note">강한 돌파 추세 중 외국인·기관 합산 순매수 50억 원 이상을 추천합니다. 수급 단위는 억 원입니다. 표를 옆으로 밀면 세부 지표를 볼 수 있습니다.</p>
{"".join(lists)}
<h2 id="flows">투자자별 순매수·순매도 상위 15종목</h2>
{flow_panels(flow_ranks, dates)}
<footer>구성종목 기준일 {asof} · 수급 KRX · 가격 네이버 금융<br>순매수는 +, 순매도는 −로 표시합니다. 막대 길이는 각 표의 최대 금액 기준입니다.</footer>
</main></body></html>"""
