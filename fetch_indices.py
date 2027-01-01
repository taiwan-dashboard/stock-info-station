#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
股市DNA「櫃買指數／台股期貨」日K抓取。

資料來源（官方）：
  櫃買指數開高低收：櫃買中心 indexInfo/inx 月查詢（逐月抓近3年多）
  櫃買成交金額（億元）：櫃買中心 afterTrading/tradingIndex
      「日成交量值指數」月查詢（金額仟元換算億元，逐月抓近3年多）
  台股期貨（臺股期貨 TX 近月連續）：期交所 futDataDown 一般時段，
      每日取到期月份最小（近月）契約的開高低收與成交量（口）；
      查詢範圍上限約一個月，以28天分段抓取。

結果寫入 data/indices.json：
  {"otc":{"name":"櫃買指數","rows":[[date,o,h,l,c,amountYi],...]},
   "tx":{"name":"台股期貨","rows":[[date,o,h,l,c,volume],...]}}
保留近3年+45天（MA緩衝）。重跑合併更新，不覆寫已抓金額。
增量模式（預設）：先讀現有 data/indices.json，只抓最後日期往前 7 天
重疊區間到今天（補缺口與金額），抓不到保留舊資料；--full 全量重抓。

用法：python3 fetch_indices.py [--full]
"""
import argparse
import csv
import io
import json
import os
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone

BASE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(BASE, "data", "indices.json")
TAIPEI = timezone(timedelta(hours=8))
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) stock-info-station/1.0"}
KEEP_DAYS = 365 * 3 + 45

try:
    import finmind_fallback as fm  # 期交所 403 備援（免金鑰，見該檔實測註記）
except ImportError:
    fm = None


def fetch_bytes(url, timeout=60, tries=3):
    # requests 對期交所較穩（urllib 常被中斷連線），無則退回 urllib
    try:
        import requests
    except ImportError:
        requests = None
    last = None
    for i in range(tries):
        try:
            if requests is not None:
                r = requests.get(url, headers=UA, timeout=timeout)
                r.raise_for_status()
                return r.content
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except Exception as e:  # noqa: BLE001 - 記錄後重試
            last = e
            if i + 1 < tries:
                time.sleep(1.5 * (i + 1))
    raise last


def num(s):
    try:
        return float(str(s).replace(",", "").strip())
    except (ValueError, AttributeError):
        return None


def fetch_otc(start, end):
    """櫃買指數：逐月查詢開高低收。"""
    months = []
    y, m = start.year, start.month
    while (y, m) <= (end.year, end.month):
        months.append((y, m))
        m += 1
        if m > 12:
            y, m = y + 1, 1

    def one(ym):
        url = f"https://www.tpex.org.tw/www/zh-tw/indexInfo/inx?date={ym[0]}/{ym[1]:02d}/01"
        d = json.loads(fetch_bytes(url).decode("utf-8"))
        rows = []
        for r in d["tables"][0]["data"]:
            dt = r[0].replace("/", "-")
            o, h, l, c = num(r[1]), num(r[2]), num(r[3]), num(r[4])
            if None not in (o, h, l, c):
                rows.append([dt, o, h, l, c, None])
        return rows

    out = {}
    with ThreadPoolExecutor(max_workers=4) as ex:
        for rows in ex.map(one, months):
            for r in rows:
                out[r[0]] = r

    def amount_one(ym):
        url = ("https://www.tpex.org.tw/www/zh-tw/afterTrading/tradingIndex"
               f"?date={ym[0]}/{ym[1]:02d}/01&id=&response=json")
        try:
            d = json.loads(fetch_bytes(url, tries=5).decode("utf-8"))
        except Exception as e:  # noqa: BLE001 - 單月失敗不拖垮全批
            print(f"櫃買金額 {ym[0]}/{ym[1]:02d} 抓取失敗：{e}")
            return []
        rows = []
        for r in d["tables"][0]["data"]:
            y, m, dd = r[0].split("/")  # 民國年，如 115/12/18
            dt = f"{int(y) + 1911}-{m}-{dd}"
            amt = num(r[2])  # 金額（仟元）
            if amt:
                rows.append((dt, round(amt / 1e5, 2)))  # 仟元 -> 億元
        return rows

    try:
        with ThreadPoolExecutor(max_workers=2) as ex:
            for rows in ex.map(amount_one, months):
                for dt, amt in rows:
                    if dt in out:
                        out[dt][5] = amt
    except Exception as e:  # noqa: BLE001
        print(f"櫃買成交金額抓取失敗（金額留空）：{e}")
    return out


def taifex_openapi(endpoint):
    """期交所 OpenAPI（www 已上 Cloudflare 驗證回 403）；只回最新一日。"""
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


def fetch_tx_openapi(start, end):
    by_date = {}
    for c in taifex_openapi("DailyMarketReportFut"):
        if c.get("Contract") != "TX" or c.get("TradingSession") != "一般":
            continue
        month = str(c.get("ContractMonth(Week)", "")).strip()
        if not month.isdigit():
            continue
        o, h, l = num(c.get("Open")), num(c.get("High")), num(c.get("Low"))
        close, vol = num(c.get("Last")), num(c.get("Volume"))
        d = str(c.get("Date", ""))
        dt = f"{d[:4]}-{d[4:6]}-{d[6:8]}" if len(d) == 8 else d
        if None in (o, h, l, close) or not (start.isoformat() <= dt <= end.isoformat()):
            continue
        prev = by_date.get(dt)
        if prev is None or month < prev[0]:  # 近月＝到期月份最小
            by_date[dt] = (month, [dt, o, h, l, close,
                                   int(vol) if vol is not None else None])
    return {dt: r for dt, (_, r) in by_date.items()}


def fetch_tx(start, end):
    """臺股期貨 TX 近月連續：OpenAPI 最新一日優先，失敗退回 futDataDown 分段。"""
    out = {}
    try:
        out = fetch_tx_openapi(start, end)
    except Exception as e:  # noqa: BLE001 - 退 FinMind 再退舊抓法
        print(f"台股期貨 OpenAPI 失敗：{e}")
    if fm is not None:
        try:
            for dt, row in fm.futures_near_bars("TX", start, end).items():
                out.setdefault(dt, row)  # 官方有值不覆蓋；FinMind 補區間缺口
        except Exception as e:  # noqa: BLE001
            print(f"台股期貨 FinMind 失敗：{e}")
    if out and max(out) >= (end - timedelta(days=3)).isoformat():
        return out
    if out:
        print(f"台股期貨僅到 {max(out)}，再試 futDataDown 補 {end}")
    segs = []
    cur = start
    while cur <= end:
        seg_end = min(cur + timedelta(days=27), end)
        segs.append((cur, seg_end))
        cur = seg_end + timedelta(days=1)
    q = urllib.parse.quote

    def one(seg):
        # 結束日為假日／未來日時往前退重試
        last = None
        for back in range(5):
            seg_end = seg[1] - timedelta(days=back)
            if seg_end < seg[0]:
                break
            url = ("https://www.taifex.com.tw/cht/3/futDataDown"
                   f"?queryStartDate={q(seg[0].strftime('%Y/%m/%d'))}"
                   f"&queryEndDate={q(seg_end.strftime('%Y/%m/%d'))}"
                   "&down_type=1&commodity_id=TX&commodity_id2=")
            try:
                text = fetch_bytes(url).decode("big5", errors="replace")
                rows = [r for r in csv.reader(io.StringIO(text))
                        if r and any(c.strip() for c in r)]
                if not rows or "<" in rows[0][0]:
                    raise ValueError("TAIFEX 回傳非 CSV")
                return rows[1:]
            except Exception as e:  # noqa: BLE001
                last = e
        raise last

    by_date = {}
    with ThreadPoolExecutor(max_workers=4) as ex:
        for rows in ex.map(one, segs):
            for c in rows:
                if len(c) < 18 or not c[0][:1].isdigit():
                    continue
                if c[17].strip() != "一般" or "/" in c[2]:
                    continue
                month = c[2].strip()
                if not month.isdigit():
                    continue
                o, h, l, close, vol = num(c[3]), num(c[4]), num(c[5]), num(c[6]), num(c[9])
                if None in (o, h, l, close):
                    continue
                dt = c[0].replace("/", "-")
                prev = by_date.get(dt)
                if prev is None or month < prev[0]:  # 近月＝到期月份最小
                    by_date[dt] = (month, [dt, o, h, l, close,
                                           int(vol) if vol is not None else None])
    for dt, (_, r) in by_date.items():
        out.setdefault(dt, r)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--full", action="store_true", help="全量重抓近3年（預設增量只補缺口）")
    args = ap.parse_args()
    today = datetime.now(TAIPEI).date()
    keep_start = today - timedelta(days=KEEP_DAYS)
    old = {}
    if os.path.exists(OUT):
        try:
            with open(OUT, encoding="utf-8") as f:
                old = json.load(f)
        except Exception as e:  # noqa: BLE001 - 舊檔壞掉才全量重建
            print(f"舊 indices.json 讀取失敗，改全量抓取：{e}")

    result = {}
    for key, name, fetcher in (("otc", "櫃買指數", fetch_otc),
                               ("tx", "台股期貨", fetch_tx)):
        merged = {r[0]: r for r in old.get(key, {}).get("rows", [])}
        if args.full or not merged:
            start = keep_start
        else:
            # 增量：最後日期往前重疊 7 天（補金額/修正），缺口再大也涵蓋到今天；
            # 近 60 天內有金額缺漏時再往前延伸到最早缺漏日
            start = date.fromisoformat(max(merged)) - timedelta(days=7)
            recent_missing = [dt for dt in sorted(merged)[-60:]
                              if merged[dt][5] is None]
            if recent_missing:
                start = min(start, date.fromisoformat(recent_missing[0]))
            start = max(start, keep_start)
        print(f"{name} 抓取 {start} ~ {today}（{'全量' if args.full or not merged else '增量'}）")
        try:
            fresh = fetcher(start, today)
        except Exception as e:  # noqa: BLE001 - 單一來源被擋保留舊資料，下一班再補
            print(f"{name} 抓取失敗，保留舊資料 {len(merged)} 筆：{e}")
            fresh = {}
        for dt, r in fresh.items():
            if r[5] is None and dt in merged and merged[dt][5] is not None:
                r[5] = merged[dt][5]  # 保留先前抓到的金額
            merged[dt] = r
        rows = [merged[dt] for dt in sorted(merged)
                if dt >= keep_start.isoformat()]
        result[key] = {"name": name, "rows": rows}
        if rows:
            print(f"{name}: {len(rows)} 筆，{rows[0][0]} ~ {rows[-1][0]}，"
                  f"最新 {rows[-1]}")
        else:
            print(f"{name}: 無資料")

    tmp = OUT + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, OUT)
    print(f"已寫入 {OUT}")


if __name__ == "__main__":
    main()
