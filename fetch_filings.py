#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
股市資訊站：每天追蹤最新季報申報 -> data/filings.json

申報日期來源（實測 2026-12-19）：
- 證交所／櫃買中心 OpenAPI 財務報表彙總（t187ap06）只給已申報清單，
  「出表日期」是彙總表產生日期，不是申報日期，不採用。
- 真實申報日期 = 公開資訊觀測站電子文件查詢（doc.twse.com.tw
  t57sb01，mtype=A 財務報告書）的「上傳日期」：取該季中文版
  合併（AI1）／個別（AI2）財報最早上傳日；英文版（AIA/AIB）上傳較晚，
  不可當申報日。2026-12-19 逐家核對季報通知空間 12/18 的 8 家：
  中文版申報日都在 11 月（3Q26 法定期限 2026-11-16），大學光 3218
  中文版 2026-11-12、英文版 2026-12-18；光罩/長榮/台驊/中鴻/信邦
  英文版同為 12/18，但大宇英文版 12/17、華邦電 12/15，空間的 12/18
  連英文版上傳日都不完全吻合，不能當季報申報/公布日期採用。金控須 POST check2858=Y 才會回本體而非子公司清單。
- 逐家抓取並快取在 data/filing_dates.json（依季別），每天只補缺漏；
  抓不到的 filing_date 為 null，前端顯示「—」，不造假。
- 每天比對前一天 filings.json 判定新申報（new_today）。
- 只保留最新一季：偵測到更新的季別時自動切換，舊季清單整批換掉。
- 公司名稱／市場／產業優先用 data/stocks.json 對照，缺漏才用 OpenAPI 名稱。

有新季報就做新柱狀圖：
- 偵測到新申報（或已申報但 stocks.json 還缺最新一季）時，逐家向
  公開資訊觀測站抓資產負債表（合約負債流動＋非流動、股本合計），
  合併進 data/stocks.json 的 history 並重算 latest（QoQ/YoY/佔股本），
  前端彈窗柱狀圖自動多一根新季柱。逐家抓完逐家存檔，限流間隔可調；
  抓失敗的公司隔天排程會因「已申報但缺最新季」自動重抓，不會漏。

用法：
  python3 fetch_filings.py            # 追蹤新季報＋補新柱狀圖
  python3 fetch_filings.py --dry-run  # 只抓不寫檔，印統計
  python3 fetch_filings.py --interval 4 --limit-chart 50
"""
import argparse
import concurrent.futures
import json
import re
import urllib.parse
import urllib.request
import os
import sys
import time
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fetch_mops import (BS_TYPES, TPEX, TWSE, build_stock, http_get_json,
                        load_existing, mops_balance_sheet, parse_bs_result,
                        parse_q_label, q_from_index, q_index, q_label)

TAIPEI = timezone(timedelta(hours=8))
BASE = os.path.dirname(os.path.abspath(__file__))
OUTPUT = os.path.join(BASE, "data", "filings.json")
STOCKS = os.path.join(BASE, "data", "stocks.json")

# (url, 市場, 代號欄位, 名稱欄位, 年度欄位, 季別欄位)
SOURCES = []
for _t in BS_TYPES:
    SOURCES.append((f"{TWSE}/opendata/t187ap06_L_{_t}", "上市",
                    "公司代號", "公司名稱", "年度", "季別"))
    SOURCES.append((f"{TPEX}/mopsfin_t187ap06_O_{_t}", "上櫃",
                    "SecuritiesCompanyCode", "CompanyName", "Year", "Season"))
    # 興櫃在 TPEx OpenAPI 的代碼是 U（t187ap03_R 是基本資料，財報彙總用 U）
    SOURCES.append((f"{TPEX}/mopsfin_t187ap06_U_{_t}", "興櫃",
                    "SecuritiesCompanyCode", "CompanyName", "年度", "季別"))


def load_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def fetch_filed():
    """回傳 {code: {market, name, quarter_idx}} 與成功來源數。"""
    filed = {}
    ok = 0
    for url, market, code_key, name_key, year_key, season_key in SOURCES:
        try:
            rows = http_get_json(url, retries=4)
        except Exception as e:  # noqa: BLE001 - 單一產業別失敗不擋全體
            print(f"  [警告] 抓取失敗 {url}: {e}", file=sys.stderr)
            continue
        if not isinstance(rows, list) or not rows:
            continue
        ok += 1
        for r in rows:
            code = str(r.get(code_key) or "").strip()
            if not code:
                continue
            try:
                idx = q_index(int(r.get(year_key)), int(r.get(season_key)))
            except (TypeError, ValueError):
                continue
            prev = filed.get(code)
            if prev is None or idx > prev["quarter_idx"]:
                filed[code] = {"market": market,
                               "name": str(r.get(name_key) or "").strip(),
                               "quarter_idx": idx}
    return filed, ok



DOC_URL = "https://doc.twse.com.tw/server-java/t57sb01"
DATE_CACHE = os.path.join(BASE, "data", "filing_dates.json")


def fetch_filing_date(code, roc_year, season, retries=3):
    """MOPS 電子文件上傳日期（中文版 AI1/AI2 最早一筆）-> 'YYYY-MM-DD' 或 None。"""
    prefix = f"{roc_year + 1911}{season:02d}_{code}_"
    data = urllib.parse.urlencode({
        "check2858": "Y", "co_id": code, "colorchg": "1",
        "year": str(roc_year), "step": "1", "seamon": "", "mtype": "A",
    }).encode()
    last = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(
                DOC_URL, data=data,
                headers={"User-Agent": "Mozilla/5.0 (compatible; stock-info-station/1.0)"})
            html = urllib.request.urlopen(req, timeout=25).read().decode("big5", "ignore")
            break
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(1.5 * (attempt + 1))
    else:
        raise RuntimeError(f"電子文件查詢失敗 {code}: {last}")
    dates = []
    for row in re.findall(r"<tr>(.*?)</tr>", html, re.S):
        cells = [re.sub(r"<[^>]+>", "", c).strip()
                 for c in re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)]
        if len(cells) < 10:
            continue
        fname, uploaded = cells[7], cells[9]
        if not fname.startswith(prefix):
            continue
        if fname.endswith(("_AIA.pdf", "_AIB.pdf")):  # 英文版上傳較晚，不是申報日
            continue
        m = re.match(r"(\d+)/(\d+)/(\d+)", uploaded)
        if m:
            y, mo, d = (int(x) for x in m.groups())
            dates.append(f"{y + 1911:04d}-{mo:02d}-{d:02d}")
    return min(dates) if dates else None


def fill_filing_dates(filings, quarter, roc_year, season, workers=8):
    """補齊 filings 的 filing_date（快取 data/filing_dates.json，逐批存檔）。"""
    cache_all = load_json(DATE_CACHE) or {}
    cache = cache_all.setdefault(quarter, {})
    todo = [f for f in filings if not f.get("filing_date") and f["code"] not in cache]
    for f in filings:
        if not f.get("filing_date") and cache.get(f["code"]):
            f["filing_date"] = cache[f["code"]]
    if todo:
        print(f"抓申報日期 {len(todo)} 家（電子文件上傳日期，{workers} 路）…")
        done = 0
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as ex:
            futs = {ex.submit(fetch_filing_date, f["code"], roc_year, season): f
                    for f in todo}
            for fut in concurrent.futures.as_completed(futs):
                f = futs[fut]
                try:
                    date = fut.result()
                except Exception as e:  # noqa: BLE001 - 單家失敗隔天重抓
                    print(f"  [警告] {f['code']} 申報日期抓取失敗: {e}", file=sys.stderr)
                    date = None
                if date:
                    f["filing_date"] = date
                    cache[f["code"]] = date
                done += 1
                if done % 200 == 0:
                    print(f"  申報日期進度 {done}/{len(todo)}")
                    tmp = DATE_CACHE + ".tmp"
                    with open(tmp, "w", encoding="utf-8") as fh:
                        json.dump(cache_all, fh, ensure_ascii=False, indent=1)
                    os.replace(tmp, DATE_CACHE)
        tmp = DATE_CACHE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(cache_all, fh, ensure_ascii=False, indent=1)
        os.replace(tmp, DATE_CACHE)
    return sum(1 for f in filings if f.get("filing_date"))


def merge_new_filing_charts(codes, latest_idx, stocks_path, interval=2.0):
    """新申報公司逐家抓 MOPS 最新季，合併進 stocks.json history（新柱狀圖）。

    回傳 (updated, failed)：updated 為成功補進最新季的代號，
    failed 為 {code: 原因}。逐家存檔，中斷不歸零；隔天會自動重抓缺漏。
    """
    updated, failed = [], {}
    if not codes:
        return updated, failed
    data = load_json(stocks_path)
    if not data or not data.get("stocks"):
        return updated, {c: "stocks.json 不存在或無資料" for c in codes}
    by_code = {st["code"]: st for st in data["stocks"]}
    histories = load_existing(stocks_path)
    roc_year, season = q_from_index(latest_idx)
    quarter = q_label(roc_year, season)
    for i, code in enumerate(codes):
        st = by_code.get(code)
        if st is None:
            failed[code] = "stocks.json 無此公司"
            continue
        try:
            result = mops_balance_sheet(code, roc_year, season, interval=interval)
        except Exception as e:  # noqa: BLE001 - 單家失敗不擋其他家
            failed[code] = str(e)
            print(f"  [警告] {code} MOPS 抓取失敗，隔天重抓: {e}", file=sys.stderr)
        else:
            points = parse_bs_result(result) if result else {}
            if latest_idx not in points:
                failed[code] = f"MOPS 查無 {quarter} 資產負債表"
                print(f"  [警告] {code} MOPS 查無 {quarter}，隔天重抓", file=sys.stderr)
            else:
                hist = histories.setdefault(code, {})
                hist.update(points)  # 當季＋去年底＋去年同季一併合併
                info = {"name": st["name"], "market": st["market"],
                        "industry": st.get("industry")}
                price = (st.get("price"), st.get("change"), st.get("change_pct"))
                by_code[code] = build_stock(code, info, hist, price)
                data["stocks"] = [by_code[c] for c in sorted(by_code)]
                meta = data.setdefault("meta", {})
                meta["updated_at"] = datetime.now(TAIPEI).isoformat(timespec="seconds")
                cur = parse_q_label(meta.get("latest_quarter"))
                if cur is None or q_index(*cur) < latest_idx:
                    meta["latest_quarter"] = quarter
                tmp = stocks_path + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(data, f, ensure_ascii=False, indent=1)
                os.replace(tmp, stocks_path)
                updated.append(code)
                print(f"  新柱狀圖 {st['name']} {code} {quarter} "
                      f"合約負債 {points[latest_idx].get('cl')} 億")
        if interval and i < len(codes) - 1:
            time.sleep(interval)
    return updated, failed


def main():
    ap = argparse.ArgumentParser(description="每天追蹤最新季報申報")
    ap.add_argument("--dry-run", action="store_true", help="只抓不寫檔")
    ap.add_argument("--output", default=OUTPUT, help="filings.json 路徑（模擬測試用副本）")
    ap.add_argument("--stocks", default=STOCKS, help="stocks.json 路徑（模擬測試用副本）")
    ap.add_argument("--interval", type=float, default=2.0,
                    help="逐家抓 MOPS 的間隔秒數（限流）")
    ap.add_argument("--limit-chart", type=int, default=0,
                    help="本次最多補幾家新柱狀圖（0=不限，其餘隔天續補）")
    ap.add_argument("--workers", type=int, default=8, help="抓申報日期平行路數")
    ap.add_argument("--no-chart-update", action="store_true",
                    help="只追蹤申報清單，不補柱狀圖")
    args = ap.parse_args()

    now = datetime.now(TAIPEI)
    today = now.strftime("%Y-%m-%d")

    filed, ok_sources = fetch_filed()
    if not filed:
        print("錯誤：所有來源都抓不到，不更新 filings.json（保留舊檔）", file=sys.stderr)
        return 1
    latest_idx = max(v["quarter_idx"] for v in filed.values())
    roc_year, season = latest_idx // 4, latest_idx % 4 + 1
    quarter = q_label(roc_year, season)
    current = {c: v for c, v in filed.items() if v["quarter_idx"] == latest_idx}
    print(f"來源成功 {ok_sources}/{len(SOURCES)}，最新一季 {quarter}，已申報 {len(current)} 家")
    if ok_sources < len(SOURCES) * 0.5:
        print("來源成功率過低，中止保留舊檔", file=sys.stderr); return 1

    # 公司對照（市場／產業／名稱以 stocks.json 為準）
    directory = {}
    stocks = load_json(args.stocks) or {}
    for s in stocks.get("stocks", []):
        directory[s["code"]] = s

    prev = load_json(args.output) or {}
    prev_meta = prev.get("meta", {})
    prev_by_code = {f["code"]: f for f in prev.get("filings", [])}
    same_quarter = prev_meta.get("latest_quarter") == quarter
    first_build = not prev_by_code
    if prev_by_code and not same_quarter and len(current) < 50:
        print(f"新季 {quarter} 僅 {len(current)} 家（<50），不整批切換，保留舊季清單", file=sys.stderr)
        return 0

    filings = []
    new_today = []
    for code, v in current.items():
        info = directory.get(code, {})
        old = prev_by_code.get(code) if same_quarter else None
        if old:
            filing_date = old.get("filing_date")
            first_seen = old.get("first_seen")
        elif first_build:
            filing_date = None  # 稍後由電子文件上傳日期補齊
            first_seen = today
        else:
            filing_date = None  # 稍後由電子文件上傳日期補齊
            first_seen = today
            new_today.append(code)
        filings.append({
            "code": code,
            "name": info.get("name") or v["name"],
            "market": info.get("market") or v["market"],
            "industry": info.get("industry"),
            "quarter": quarter,
            "filing_date": filing_date,
            "first_seen": first_seen,
        })

    if not args.dry_run:
        covered = fill_filing_dates(filings, quarter, roc_year, season,
                                    workers=args.workers)
        print(f"申報日期覆蓋 {covered}/{len(filings)} 家")
    if same_quarter and prev_by_code and len(filings) < len(prev_by_code) * 0.5:
        have = {f["code"] for f in filings}
        merged = [f for c, f in prev_by_code.items() if c not in have]
        print(f"本季清單異常縮減 {len(filings)}/{len(prev_by_code)}，合併舊清單 {len(merged)} 家")
        filings += merged
    # 排序：申報日期新到舊、無日期在後，同組依代號
    filings.sort(key=lambda f: (f["filing_date"] is None,
                                -(int(f["filing_date"].replace("-", "")) if f["filing_date"] else 0),
                                f["code"]))
    market_counts = {}
    for f in filings:
        market_counts[f["market"]] = market_counts.get(f["market"], 0) + 1

    # 有新季報做新柱狀圖：新申報 + 已申報但 stocks.json 缺最新一季（重抓補漏）
    chart_updated, chart_failed = [], {}
    if not args.no_chart_update and not args.dry_run:
        missing = [c for c in current
                   if (directory.get(c, {}).get("latest") or {}).get("quarter") != quarter]
        candidates = sorted(set(new_today) | set(missing))
        if args.limit_chart:
            candidates = candidates[:args.limit_chart]
        if candidates:
            print(f"補新柱狀圖 {len(candidates)} 家（MOPS 間隔 {args.interval}s）…")
            chart_updated, chart_failed = merge_new_filing_charts(
                candidates, latest_idx, args.stocks, interval=args.interval)
            print(f"新柱狀圖完成 {len(chart_updated)} 家，失敗 {len(chart_failed)} 家（隔天重抓）")

    out = {
        "meta": {
            "updated_at": now.isoformat(timespec="seconds"),
            "latest_quarter": quarter,
            "source": "TWSE / TPEx OpenAPI 財務報表彙總（t187ap06）每日比對＋MOPS 電子文件上傳日期",
            "date_note": "filing_date 為 MOPS 電子文件（t57sb01）中文版（AI1/AI2）財報上傳日期，即季報申報日；英文版（AIA/AIB，12 月上傳）與出表日期都不是申報日，不採用；抓不到者為 null",
            "total_count": len(filings),
            "market_counts": market_counts,
            "new_today_count": len(new_today),
            "new_today": sorted(new_today),
            "chart_updated": sorted(chart_updated),
            "chart_failed": chart_failed,
        },
        "filings": filings,
    }
    print(f"市場分布 {market_counts}，今日新申報 {len(new_today)} 家"
          f"{'（初次建檔，日期未記錄）' if first_build else ''}")
    if new_today:
        print("新申報：" + "、".join(
            f"{directory.get(c, {}).get('name', '')}{c}" for c in sorted(new_today)[:30]))
    if args.dry_run:
        print("--dry-run：不寫檔")
        return 0
    os.makedirs(os.path.dirname(os.path.abspath(args.output)), exist_ok=True)
    tmp = args.output + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    os.replace(tmp, args.output)
    print(f"已寫入 {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
