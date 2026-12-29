#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
股市資訊站「重點資訊」台股資料抓取（照台股資料空間規格）。

資料來源（真實抓取，不造假）：
  加權指數收盤／漲跌／成交金額：證交所 FMTQIK（逐月）
  加權指數開高低：Yahoo Finance ^TWII 日線，與證交所收盤核對，
                  收盤不一致的日子丟棄開高低（只留官方收盤）
  Put/Call 未平倉比率：期交所 dlPcRatioDown
      MacroMicro 值 = (Put/Call - 1) * 100% = 原始% - 100（負值格式，正紅負綠）
  三大法人臺指選擇權 TXO：期交所 optContractsDateDown
      交易口數淨額、契約金額淨額（官方千元 -> 百萬元）、未平倉口數淨額
  小台 MTX／微台 TMF 散戶多空比：
      總未平倉（futDataDown 一般時段各月份合計）
      減三大法人未平倉（futContractsDateDown MXF／TMF）
      散戶多空比 = (散戶多單 - 散戶空單) / 總未平倉 * 100%
      微台 TMF 自 2024-07-29 上市，此前無資料留空。

期交所下載查詢範圍上限約一個月，結束日不可為未來日，故以 28 天分段抓取。
結果合併進 data/market.json（逐日一列，保留近 3 年多）。增量模式（預設）：
先讀現有 data/market.json，只抓最後日期往前 7 天重疊區間到今天補缺口，
抓不到的欄位保留舊值；--days 為回抓上限（workflow 傳 40 亦增量）；
--full 抓滿 3 年（首次建置／修歷史缺口用）。

用法：
  python3 fetch_market.py            # 每天更新：最近 40 天合併
  python3 fetch_market.py --full     # 首次：抓滿近 3 年
  python3 fetch_market.py --days 90  # 指定回抓天數
"""
import argparse
import csv
import http.client
import io
import json
import os
import sys
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone

BASE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(BASE, "data", "market.json")
TAIPEI = timezone(timedelta(hours=8))
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) stock-info-station/1.0"}
IDENT = {"外資及陸資": "foreign", "外資": "foreign", "投信": "trust", "自營商": "dealer"}
KEEP_DAYS = 365 * 3 + 45  # 3 年圖 + MA 緩衝


def num(s):
    try:
        v = float(str(s).replace(",", "").strip())
        return v
    except (ValueError, AttributeError):
        return None


def fetch_bytes(url, timeout=60, tries=3):
    last = None
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                try:
                    return r.read()
                except http.client.IncompleteRead as e:
                    return e.partial  # 期交所 OpenAPI 常提早斷線，完整 JSON 才解析得過
        except Exception as e:  # noqa: BLE001 - 記錄後重試
            last = e
            if i + 1 < tries:
                time.sleep(1.5 * (i + 1))
    raise last


def fetch_big5_csv(url):
    text = fetch_bytes(url).decode("big5", errors="replace")
    rows = [r for r in csv.reader(io.StringIO(text)) if r and any(c.strip() for c in r)]
    # 期交所查詢失敗（範圍過長／結束日為未來）會回 HTML 錯誤頁
    if not rows or "<" in rows[0][0]:
        raise ValueError(f"TAIFEX 回傳非 CSV（查詢範圍問題？）{url[:90]}")
    return rows[1:]  # 去表頭


def chunks(start, end, size=28):
    """把 [start, end] 切成 <=size 天的分段。"""
    out = []
    cur = start
    while cur <= end:
        seg_end = min(cur + timedelta(days=size - 1), end)
        out.append((cur, seg_end))
        cur = seg_end + timedelta(days=1)
    return out


def taifex_url(endpoint, start, end, extra=""):
    q = urllib.parse.quote
    return (f"https://www.taifex.com.tw/cht/3/{endpoint}"
            f"?queryStartDate={q(start.strftime('%Y/%m/%d'))}"
            f"&queryEndDate={q(end.strftime('%Y/%m/%d'))}{extra}")


def fetch_taifex_range(endpoint, start, end, extra=""):
    """分段抓期交所 CSV，合併所有列。單段失敗記錄後跳過，不中斷全部。"""
    rows, errors = [], []
    segs = chunks(start, end)
    def one(seg):
        # 三大法人下載的結束日若為假日／未來日會回錯誤頁，逐日往前退重試
        last = None
        for back in range(5):
            seg_end = seg[1] - timedelta(days=back)
            if seg_end < seg[0]:
                break
            try:
                return fetch_big5_csv(taifex_url(endpoint, seg[0], seg_end, extra))
            except Exception as e:  # noqa: BLE001
                last = e
        raise last
    with ThreadPoolExecutor(max_workers=4) as ex:
        for seg, fut in zip(segs, [ex.submit(one, s) for s in segs]):
            try:
                rows.extend(fut.result())
            except Exception as e:  # noqa: BLE001
                errors.append(f"{endpoint} {seg[0]}~{seg[1]}: {e}")
    return rows, errors


def norm_date(s):
    s = str(s).strip()
    parts = s.split("/")
    if len(parts) == 3:
        y = int(parts[0])
        if y < 1911:
            y += 1911
        return f"{y:04d}-{int(parts[1]):02d}-{int(parts[2]):02d}"
    return s


def taifex_openapi(endpoint):
    """期交所 OpenAPI（www 已上 Cloudflare 驗證回 403，改走 openapi）。
    多數端點只回最新一日，PutCallRatio 約近 19 日；歷史靠既有合併保留。"""
    last = None
    for i in range(3):
        try:
            import requests  # urllib 對 OpenAPI chunked 回應會讀到 0 bytes
            r = requests.get(f"https://openapi.taifex.com.tw/v1/{endpoint}",
                             headers=UA, timeout=90)
            r.raise_for_status()
            raw = r.content
            return json.loads(raw.decode("utf-8", errors="replace"))
        except Exception as e:  # noqa: BLE001 - 截斷 JSON 重試
            last = e
            time.sleep(1.5 * (i + 1))
    raise last


def oa_date(s):
    s = str(s).strip()
    return f"{s[:4]}-{s[4:6]}-{s[6:8]}" if len(s) == 8 and s.isdigit() else norm_date(s)


def fetch_taiex(start, end, rows_by_date, errors):
    """證交所 FMTQIK 逐月：收盤、漲跌、成交金額（億）。"""
    cur = date(start.year, start.month, 1)
    while cur <= end:
        url = ("https://www.twse.com.tw/exchangeReport/FMTQIK?response=json&date="
               + cur.strftime("%Y%m01"))
        try:
            j = json.loads(fetch_bytes(url, timeout=30).decode("utf-8", errors="replace"))
            for row in j.get("data") or []:
                dt = norm_date(row[0])
                r = rows_by_date.setdefault(dt, {"date": dt})
                r["close"] = num(row[4])
                r["change"] = num(row[5])
                amt = num(row[2])
                r["amountYi"] = round(amt / 1e8) if amt is not None else None
        except Exception as e:  # noqa: BLE001
            errors.append(f"FMTQIK {cur:%Y-%m}: {e}")
        cur = date(cur.year + (cur.month == 12), cur.month % 12 + 1, 1)
        time.sleep(0.25)
    # Yahoo ^TWII 日線補開高低，與官方收盤核對
    try:
        j = None
        for host in ("query1", "query2"):
            try:
                p1 = int(datetime(start.year, start.month, start.day,
                                  tzinfo=TAIPEI).timestamp()) - 2 * 86400
                p2 = int(datetime(end.year, end.month, end.day,
                                  tzinfo=TAIPEI).timestamp()) + 2 * 86400
                raw = fetch_bytes(
                    f"https://{host}.finance.yahoo.com/v8/finance/chart/%5ETWII"
                    f"?period1={p1}&period2={p2}&interval=1d", timeout=30)
                j = json.loads(raw.decode())
                break
            except Exception:  # noqa: BLE001
                continue
        res = j["chart"]["result"][0]
        q = res["indicators"]["quote"][0]
        dropped = 0
        for i, ts in enumerate(res["timestamp"]):
            dt = datetime.fromtimestamp(ts, TAIPEI).strftime("%Y-%m-%d")
            r = rows_by_date.get(dt)
            if not r or q["close"][i] is None:
                continue
            if r.get("close") is not None and abs(r["close"] - q["close"][i]) > 1:
                dropped += 1
                continue
            r["open"] = round(q["open"][i], 2) if q["open"][i] is not None else None
            r["high"] = round(q["high"][i], 2) if q["high"][i] is not None else None
            r["low"] = round(q["low"][i], 2) if q["low"][i] is not None else None
        if dropped:
            errors.append(f"^TWII 收盤與證交所不一致丟棄開高低 {dropped} 天")
    except Exception as e:  # noqa: BLE001
        errors.append(f"^TWII 開高低: {e}")


def fetch_putcall(start, end, rows_by_date, errors):
    try:
        got = 0
        for c in taifex_openapi("PutCallRatio"):
            dt = oa_date(c.get("Date", ""))
            if not (start.isoformat() <= dt <= end.isoformat()):
                continue
            put_oi, call_oi = num(c.get("PutOI")), num(c.get("CallOI"))
            raw = num(c.get("PutCallOIRatio%"))
            if raw is None and put_oi is not None and call_oi:
                raw = round(put_oi / call_oi * 100, 2)
            r = rows_by_date.setdefault(dt, {"date": dt})
            r["pcRaw"] = raw
            r["pcMacro"] = round(raw - 100, 2) if raw is not None else None
            r["putOI"] = int(put_oi) if put_oi is not None else None
            r["callOI"] = int(call_oi) if call_oi is not None else None
            got += 1
        if got:
            return
        raise ValueError("PutCallRatio 無區間內資料")
    except Exception as e:  # noqa: BLE001 - OpenAPI 失敗退回舊下載（失敗保留舊值）
        errors.append(f"PutCallRatio OpenAPI: {e}")
    rows, errs = fetch_taifex_range("dlPcRatioDown", start, end)
    errors.extend(errs)
    for c in rows:
        if len(c) < 7 or not c[0][:1].isdigit():
            continue
        dt = norm_date(c[0])
        put_oi, call_oi = num(c[4]), num(c[5])
        raw = round(put_oi / call_oi * 100, 2) if put_oi is not None and call_oi else None
        r = rows_by_date.setdefault(dt, {"date": dt})
        r["pcRaw"] = raw
        r["pcMacro"] = round(raw - 100, 2) if raw is not None else None
        r["putOI"] = int(put_oi) if put_oi is not None else None
        r["callOI"] = int(call_oi) if call_oi is not None else None


INST_OA = {  # commodityId -> (OpenAPI 端點, ContractCode)
    "TXO": ("MarketDataOfMajorInstitutionalTradersDetailsOfOptionsContractsBytheDate", "臺指選擇權"),
    "TXF": ("MarketDataOfMajorInstitutionalTradersDetailsOfFuturesContractsBytheDate", "臺股期貨"),
    "MXF": ("MarketDataOfMajorInstitutionalTradersDetailsOfFuturesContractsBytheDate", "小型臺指期貨"),
    "TMF": ("MarketDataOfMajorInstitutionalTradersDetailsOfFuturesContractsBytheDate", "微型臺指期貨"),
}


def fetch_inst(endpoint, commodity, start, end, errors):
    """三大法人逐日：{date: {foreign/trust/dealer: {...}}}（OpenAPI 最新一日優先）"""
    if commodity in INST_OA:
        ep, name = INST_OA[commodity]
        try:
            by_date = {}
            for c in taifex_openapi(ep):
                if c.get("ContractCode") != name:
                    continue
                key = IDENT.get(str(c.get("Item", "")).strip())
                dt = oa_date(c.get("Date", ""))
                if not key or not (start.isoformat() <= dt <= end.isoformat()):
                    continue
                amt = num(c.get("TradingValue(Net)(Thousands)"))
                by_date.setdefault(dt, {})[key] = {
                    "tradeNet": num(c.get("TradingVolume(Net)")),
                    "amountNet": round(amt / 1000) if amt is not None else None,
                    "oiLong": num(c.get("OpenInterest(Long)")),
                    "oiShort": num(c.get("OpenInterest(Short)")),
                    "oiNet": num(c.get("OpenInterest(Net)")),
                }
            if not (by_date and all(len(v) == 3 for v in by_date.values())):
                raise ValueError(f"{name} 三大法人不齊")
            oa_by_date = by_date
        except Exception as e:  # noqa: BLE001 - 退回舊下載
            errors.append(f"{name}三大法人 OpenAPI: {e}")
    rows, errs = fetch_taifex_range(endpoint, start, end, f"&commodityId={commodity}")
    errors.extend(errs)
    by_date = dict(locals().get("oa_by_date") or {})
    for c in rows:
        if len(c) < 15 or not c[0][:1].isdigit():
            continue
        key = IDENT.get(c[2].strip())
        if not key:
            continue
        dt = norm_date(c[0])
        amt = num(c[8])
        if dt in by_date and key in by_date[dt]:
            continue
        by_date.setdefault(dt, {})[key] = {
            "tradeNet": num(c[7]),
            "amountNet": round(amt / 1000) if amt is not None else None,  # 千元->百萬元
            "oiLong": num(c[9]),
            "oiShort": num(c[11]),
            "oiNet": num(c[13]),
        }
    return by_date


def fetch_fut_total_oi(commodity, start, end, errors):
    """期貨總未平倉：一般時段、各到期月份（排除價差）合計。"""
    try:
        by_date = {}
        for c in taifex_openapi("DailyMarketReportFut"):
            if c.get("Contract") != commodity or c.get("TradingSession") != "一般":
                continue
            if "/" in str(c.get("ContractMonth(Week)", "")):
                continue
            oi = num(c.get("OpenInterest"))
            dt = oa_date(c.get("Date", ""))
            if oi is None or not (start.isoformat() <= dt <= end.isoformat()):
                continue
            by_date[dt] = by_date.get(dt, 0) + oi
        if by_date:
            return by_date
        raise ValueError(f"{commodity} 無未平倉資料")
    except Exception as e:  # noqa: BLE001 - 退回舊下載
        errors.append(f"{commodity}總未平倉 OpenAPI: {e}")
    rows, errs = fetch_taifex_range(
        "futDataDown", start, end,
        f"&down_type=1&commodity_id={commodity}&commodity_id2=")
    # futDataDown 參數順序需 down_type 在前，上面組法把日期放前面，期交所可接受
    errors.extend(errs)
    by_date = {}
    for c in rows:
        if len(c) < 18 or not c[0][:1].isdigit():
            continue
        if c[17].strip() != "一般" or "/" in c[2]:
            continue
        oi = num(c[11])
        if oi is None:
            continue
        dt = norm_date(c[0])
        by_date[dt] = by_date.get(dt, 0) + oi
    return by_date


def fetch_retail(fut_id, inst_id, key, start, end, rows_by_date, errors):
    inst = fetch_inst("futContractsDateDown", inst_id, start, end, errors)
    total_oi = fetch_fut_total_oi(fut_id, start, end, errors)
    for dt, ids in inst.items():
        total = total_oi.get(dt)
        parts = [ids[k] for k in ("foreign", "trust", "dealer") if k in ids]
        if total is None or len(parts) < 3 or not total:
            continue
        inst_long = sum(p["oiLong"] or 0 for p in parts)
        inst_short = sum(p["oiShort"] or 0 for p in parts)
        long_oi = total - inst_long
        short_oi = total - inst_short
        r = rows_by_date.setdefault(dt, {"date": dt})
        r[key] = {
            "ratio": round((long_oi - short_oi) / total * 100, 2),
            "longOI": int(long_oi),
            "shortOI": int(short_oi),
            "totalOI": int(total),
        }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--full", action="store_true", help="抓滿近 3 年（首次建置）")
    ap.add_argument("--days", type=int, default=40, help="回抓天數（每天更新預設 40）")
    ap.add_argument("--offset-days", type=int, default=0,
                    help="往前位移天數（分段回補歷史用，結束日=today-offset）")
    args = ap.parse_args()

    today = datetime.now(TAIPEI).date()
    # 期交所結束日不可為未來；用今天，假日無資料的段會回空表頭，屬正常
    end = today - timedelta(days=args.offset_days)

    existing = {}
    if os.path.exists(OUT):
        try:
            with open(OUT, encoding="utf-8") as f:
                for r in json.load(f).get("rows", []):
                    existing[r["date"]] = r
        except Exception as e:  # noqa: BLE001
            print(f"舊 market.json 讀取失敗，重新建立：{e}", file=sys.stderr)

    if args.full or not existing:
        start = end - timedelta(days=KEEP_DAYS if args.full else args.days)
    else:
        # 增量：最後日期往前重疊 7 天補缺口/修正；缺口比 --days 大時
        # 仍從最後日期抓起（不漏天），上限 KEEP_DAYS
        last = date.fromisoformat(max(existing))
        start = max(last - timedelta(days=7),
                    end - timedelta(days=KEEP_DAYS))
        # 近 14 天內有欄位缺漏（pc/inst 等未齊）時往前延伸到最早缺漏日
        for dt in sorted(existing)[-14:]:
            r = existing[dt]
            if any(r.get(k) is None for k in
                   ("close", "pcMacro", "inst", "futInst", "mtx", "tmf")):
                start = min(start, date.fromisoformat(dt))
                break
    fresh = {}
    errors = []
    print(f"抓取 {start} ~ {end} ...")
    fetch_taiex(start, end, fresh, errors)
    print(f"  加權指數 {sum(1 for r in fresh.values() if r.get('close') is not None)} 天")
    fetch_putcall(start, end, fresh, errors)
    print(f"  Put/Call {sum(1 for r in fresh.values() if r.get('pcMacro') is not None)} 天")
    inst = fetch_inst("optContractsDateDown", "TXO", start, end, errors)
    for dt, ids in inst.items():
        fresh.setdefault(dt, {"date": dt})["inst"] = ids
    print(f"  三大法人 TXO {len(inst)} 天")
    fut_inst = fetch_inst("futContractsDateDown", "TXF", start, end, errors)
    for dt, ids in fut_inst.items():
        fresh.setdefault(dt, {"date": dt})["futInst"] = ids
    print(f"  三大法人 TX期貨 {len(fut_inst)} 天")
    fetch_retail("MTX", "MXF", "mtx", start, end, fresh, errors)
    print(f"  小台散戶 {sum(1 for r in fresh.values() if r.get('mtx'))} 天")
    fetch_retail("TMF", "TMF", "tmf", start, end, fresh, errors)
    print(f"  微台散戶 {sum(1 for r in fresh.values() if r.get('tmf'))} 天")

    # 合併：新抓到的欄位覆蓋舊的，沒抓到的保留舊值（不歸零）
    for dt, r in fresh.items():
        if dt in existing:
            merged = dict(existing[dt])
            for k, v in r.items():
                if v is not None:
                    merged[k] = v
            existing[dt] = merged
        else:
            existing[dt] = r

    cutoff = (today - timedelta(days=KEEP_DAYS)).isoformat()
    rows = [existing[dt] for dt in sorted(existing) if dt >= cutoff
            and existing[dt].get("close") is not None]
    # 漲跌補算（官方漲跌缺漏時用前一日收盤差）
    for i, r in enumerate(rows):
        if r.get("change") is None and i > 0:
            r["change"] = round(r["close"] - rows[i - 1]["close"], 2)

    out = {
        "meta": {
            "updated_at": datetime.now(TAIPEI).isoformat(timespec="seconds"),
            "source": ("加權指數收盤/漲跌/成交金額：證交所 FMTQIK；開高低：Yahoo ^TWII"
                       "（與官方收盤核對）；Put/Call 與三大法人 TXO、小台 MTX／微台 TMF"
                       "散戶多空比：期交所。Put/Call MacroMicro 值=(Put/Call-1)*100%，"
                       "原始%一併保存。契約金額淨額單位百萬元。微台自 2024-07-29 起。"),
            "errors": errors[-20:],
        },
        "rows": rows,
    }
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    tmp = OUT + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, OUT)
    latest = rows[-1] if rows else {}
    print(f"完成：{len(rows)} 個交易日 {rows[0]['date']} ~ {rows[-1]['date']}")
    print(f"最新 {latest.get('date')} 加權 {latest.get('close')} "
          f"漲跌 {latest.get('change')} 成交 {latest.get('amountYi')} 億 "
          f"Put/Call {latest.get('pcMacro')}（原始 {latest.get('pcRaw')}%）")
    if errors:
        print(f"警告 {len(errors)} 項：")
        for e in errors[-10:]:
            print("  " + e)


if __name__ == "__main__":
    main()
