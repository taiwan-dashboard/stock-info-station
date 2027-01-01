#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""台指期貨十大交易人多空：期交所大額交易人未沖銷部位（largeTraderFutDown）。

取商品 TX、到期月份 999999（所有契約）、交易人類別 0（全部交易人）：
前十大交易人買方/賣方口數，淨額 = 買方 - 賣方（紅多綠空）。
增量模式（預設）：讀現有 data/large_trader.json，只抓最後日期往前 7 天
重疊區間到今天；--full 回抓近 200 天。失敗保留舊檔不覆寫。
備援查證（2027-01-01）：期交所 OpenAPI/www 皆 403；FinMind
TaiwanFuturesOpenInterestLargeTraders 為 Backer 付費資料集（免金鑰回 400），
鉅亨/Yahoo 無十大交易人資料。無免費備援時停在最後真實日期並標 stale，
下一班自動重試並補抓缺口段，不補假點。
"""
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
OUT = os.path.join(BASE, "data", "large_trader.json")
TAIPEI = timezone(timedelta(hours=8))
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) stock-info-station/1.0"}
URL = "https://www.taifex.com.tw/cht/3/largeTraderFutDown"  # 舊下載，www 已上 Cloudflare 回 403
OPENAPI = "https://openapi.taifex.com.tw/v1/OpenInterestOfLargeTradersFutures"
KEEP_DAYS = 365 * 3 + 45


def fetch_openapi():
    """OpenAPI 最新一日：TX、SettlementMonth 999912（所有契約）、TypeOfTraders 0。"""
    last = None
    for i in range(3):
        try:
            import requests  # urllib 對 OpenAPI chunked 回應會讀到 0 bytes
            r = requests.get(OPENAPI, headers=UA, timeout=90)
            r.raise_for_status()
            raw = r.content
            rows = {}
            for c in json.loads(raw.decode("utf-8", errors="replace")):
                if (c.get("Contract") != "TX" or str(c.get("SettlementMonth")) != "999912"
                        or str(c.get("TypeOfTraders")) != "0"):
                    continue
                d = str(c.get("Date", ""))
                dt = f"{d[:4]}-{d[4:6]}-{d[6:8]}" if len(d) == 8 else d
                buy, sell = int(c["Top10Buy"]), int(c["Top10Sell"])
                rows[dt] = {"date": dt, "long": buy, "short": sell,
                            "net": buy - sell, "oi": int(c["OIOfMarket"])}
            if rows:
                return rows
            raise ValueError("OpenInterestOfLargeTradersFutures 無 TX 所有契約資料")
        except Exception as e:  # noqa: BLE001 - 截斷 JSON 重試
            last = e
            time.sleep(1.5 * (i + 1))
    raise last


def fetch_chunk(start, end, tries=6):
    data = urllib.parse.urlencode({
        "queryStartDate": start.strftime("%Y/%m/%d"),
        "queryEndDate": end.strftime("%Y/%m/%d"),
    }).encode()
    best = {}
    last = None
    for i in range(tries):
        try:
            req = urllib.request.Request(URL, data=data, headers=UA)
            with urllib.request.urlopen(req, timeout=90) as r:
                try:
                    raw = r.read()
                except http.client.IncompleteRead as e:
                    raw = e.partial  # 期交所常提早斷線，已收到的部分仍可解析
            text = raw.decode("big5", errors="replace")
        except Exception as e:  # noqa: BLE001 - 記錄後重試
            last = e
            time.sleep(1.5 * (i + 1))
            continue
        rows = {}
        for r in csv.reader(io.StringIO(text)):
            if len(r) < 10 or r[1].strip() != "TX" or r[3].strip() != "999999" or r[4].strip() != "0":
                continue
            try:
                d = r[0].strip().replace("/", "-")
                buy, sell, oi = int(r[7]), int(r[8]), int(r[9])
            except ValueError:
                continue
            rows[d] = {"date": d, "long": buy, "short": sell, "net": buy - sell, "oi": oi}
        if len(rows) > len(best):
            best = rows
        # 段尾前 1 天內有資料視為完整（段尾可能是假日/今天未公布）
        if best and max(best) >= (end - timedelta(days=1)).isoformat():
            break
        time.sleep(1)
    if not best and last:
        raise last
    return best


def save(merged, today):
    cutoff = (today - timedelta(days=KEEP_DAYS)).isoformat()
    rows = [merged[d] for d in sorted(merged) if d >= cutoff]
    if not rows:
        return rows
    out = {"updated": datetime.now(TAIPEI).isoformat(timespec="seconds"),
           "source": "期交所大額交易人未沖銷部位（臺股期貨所有契約）",
           "last_date": rows[-1]["date"],
           # 超過 4 天沒新資料視為停更（假日連假除外由前端依日期判斷），不補假點
           "stale": rows[-1]["date"] < (today - timedelta(days=4)).isoformat(),
           "rows": rows}
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"))
    return rows


def main():
    full = "--full" in sys.argv
    today = datetime.now(TAIPEI).date()
    old = {}
    if os.path.exists(OUT):
        try:
            for r in json.load(open(OUT, encoding="utf-8")).get("rows", []):
                old[r["date"]] = r
        except Exception as e:  # noqa: BLE001
            print(f"舊檔讀取失敗，視為無舊資料：{e}")
    if full or not old:
        start = today - timedelta(days=200)
    else:
        start = date.fromisoformat(max(old)) - timedelta(days=7)
    chunks = []
    s = start
    while s <= today:
        e = min(s + timedelta(days=6), today)
        chunks.append((s, e))
        s = e + timedelta(days=1)
    print(f"抓取 {start} ~ {today}，共 {len(chunks)} 段")
    merged = dict(old)
    oa_ok = False
    try:
        merged.update(fetch_openapi())
        oa_ok = True
        save(merged, today)
        print(f"十大交易人(OpenAPI) 最新 {max(merged)}")
    except Exception as e:  # noqa: BLE001 - 退回舊下載
        print(f"十大交易人 OpenAPI 失敗，退回 largeTraderFutDown：{e}")
    if oa_ok and not full and old:
        # OpenAPI 只回最新一日：與舊檔之間有缺口（403 停更後恢復）時，
        # 仍逐段試舊下載補缺口（少重試避免 hammer 403），補不到保留缺口下一班再試
        gap_start = date.fromisoformat(max(old)) + timedelta(days=1)
        gap_end = date.fromisoformat(max(merged)) - timedelta(days=1)
        chunks = []
        s = gap_start
        while s <= gap_end:
            e = min(s + timedelta(days=6), gap_end)
            chunks.append((s, e))
            s = e + timedelta(days=1)
        if chunks:
            print(f"十大交易人缺口 {gap_start}~{gap_end}，試舊下載補洞")
    for c in chunks:  # 期交所平行抓取易斷線，逐段抓、單段失敗保留舊資料續跑
        try:
            rows = {}
            for _ in range(5):
                rows = fetch_chunk(*c, tries=2 if oa_ok else 6)
                # 截斷時 TX 列（檔尾）會缺段尾日期，重抓
                if rows and max(rows) >= (c[1] - timedelta(days=3)).isoformat():
                    break
            merged.update(rows)
            save(merged, today)
        except Exception as e:  # noqa: BLE001
            print(f"段 {c[0]}~{c[1]} 失敗，保留舊資料：{e}", flush=True)
    rows = save(merged, today)
    if not rows:
        print("無資料，保留舊檔")
        return 1
    print(f"共 {len(rows)} 天，最新 {rows[-1]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
