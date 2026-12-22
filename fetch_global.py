#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
股市資訊站「重點資訊」下方「全球市場技術分析」資料抓取。

標的（依序）：美國 VIX、台灣 VIX、美元指數、新台幣、黃金、原油、銅、一年期美債。
（不含比特幣。）

資料來源（真實抓取，不造假）：
  美國 VIX／美元指數／新台幣／黃金／原油／銅：Yahoo Finance chart 日線
      ^VIX、DX-Y.NYB、TWD=X、GC=F、CL=F、HG=F，首次抓近 20 年，
      之後每天抓近 2 年合併（週線／月線與 MA240 需要長歷史）。
      指數與匯率無成交量，volume 記 0，前端不畫假量。
  台灣 VIX：期交所臺指選擇權波動率指數
      每月收盤檔 log2data/{yyyymm}new.txt 自 2026-09 起累積收盤；
      盤中檔 getVixData 僅保留當月（跨月即下架，2026-12-19 實測
      9–11 月回 HTML 錯誤頁），逐日算開高低收並合併保存，歷史逐日拉長。
      2026-09-01–11-30 的日K開高低收為台股資料空間自 2026-09-01 起
      逐日累積期交所盤中檔的結果（TW_VIX_SEED，收盤與每月收盤檔逐日
      核對一致，最高 60.60 在 11-25、最低 21.13 在 09-18）；
      只畫每月收盤會把 11-24 漲停鎖死收 26.18 畫成鋸齒深 V，
      有開高低（49.25/49.27/25.78）才是正確 K 線。
  一年期美債：美國財政部每日殖利率曲線 XML（BC_1YEAR），
      首次抓近 20 年，之後只抓今年與去年合併。無開高低收，
      前端畫殖利率線＋均線，不畫假 K。

結果合併進 data/global.json：單一標的抓取失敗保留舊資料並記錄錯誤，
不歸零、不中斷其他標的。每天排程見 .github/workflows/global.yml。

用法：
  python3 fetch_global.py          # 每天更新（合併）
  python3 fetch_global.py --full   # 強制重抓完整歷史
"""
import argparse
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone

BASE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(BASE, "data", "global.json")
TAIPEI = timezone(timedelta(hours=8))
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) stock-info-station/1.0"}
KEEP_FROM_YEARS = 20

# key, 名稱, 副標, 單位, 小數位, Yahoo 代號
YAHOO = [
    ("usVix", "美國 VIX", "S&P 500 VIX", "", 2, "^VIX"),
    ("dxy", "美元指數", "DXY", "", 2, "DX-Y.NYB"),
    ("twd", "新台幣", "USD/TWD", "", 3, "TWD=X"),
    ("btc", "比特幣", "BTC/USD", "美元", 2, "BTC-USD"),
    ("gold", "黃金", "GC=F", "美元/盎司", 2, "GC=F"),
    ("oil", "原油", "CL=F", "美元/桶", 2, "CL=F"),
    ("copper", "銅", "HG=F", "美元/磅", 3, "HG=F"),
    ("nikkei", "日經指數", "N225", "", 2, "^N225"),
    ("kospi", "韓股綜合", "KOSPI", "", 2, "^KS11"),
    ("sse", "上海綜合", "SSE", "", 2, "000001.SS"),
    ("szse", "深圳綜合", "SZSE", "", 2, "399001.SZ"),
    ("hsi", "恆生指數", "HSI", "", 2, "^HSI"),
    ("dji", "道瓊指數", "DJI", "", 2, "^DJI"),
    ("ixic", "那斯達克", "NASDAQ", "", 2, "^IXIC"),
    ("gspc", "標普500", "S&P 500", "", 2, "^GSPC"),
    ("sox", "費城半導體", "SOX", "", 2, "^SOX"),
    ("rut", "羅素2000", "RUT", "", 2, "^RUT"),
    ("nvda", "輝達", "NVDA", "美元", 2, "NVDA"),
    ("aapl", "蘋果", "AAPL", "美元", 2, "AAPL"),
    ("msft", "微軟", "MSFT", "美元", 2, "MSFT"),
    ("googl", "Alphabet", "GOOGL", "美元", 2, "GOOGL"),
    ("amzn", "亞馬遜", "AMZN", "美元", 2, "AMZN"),
    ("meta", "Meta", "META", "美元", 2, "META"),
    ("tsla", "特斯拉", "TSLA", "美元", 2, "TSLA"),
    ("e0050", "元大台灣50", "0050", "元", 2, "0050.TW"),
    ("e0056", "元大高股息", "0056", "元", 2, "0056.TW"),
    ("e00878", "國泰永續高股息", "00878", "元", 2, "00878.TW"),
    ("e00919", "群益台灣精選高息", "00919", "元", 2, "00919.TW"),
    ("e00929", "復華台灣科技優息", "00929", "元", 2, "00929.TW"),
    ("e006208", "富邦台50", "006208", "元", 2, "006208.TW"),
    ("spy", "SPDR標普500", "SPY", "美元", 2, "SPY"),
    ("qqq", "Invesco那斯達克100", "QQQ", "美元", 2, "QQQ"),
    ("voo", "Vanguard標普500", "VOO", "美元", 2, "VOO"),
    ("vti", "Vanguard全市場", "VTI", "美元", 2, "VTI"),
    ("soxx", "iShares半導體", "SOXX", "美元", 2, "SOXX"),
    ("smh", "VanEck半導體", "SMH", "美元", 2, "SMH"),
]
ORDER = ["nikkei", "kospi", "sse", "szse", "hsi",
         "usVix", "twVix", "dxy", "twd", "btc", "gold", "oil", "copper", "us2y",
         "dji", "ixic", "gspc", "sox", "rut",
         "nvda", "aapl", "msft", "googl", "amzn", "meta", "tsla",
         "e0050", "e0056", "e00878", "e00919", "e00929", "e006208", "spy", "qqq", "voo", "vti", "soxx", "smh"]
META = {
    "usVix": ("美國 VIX", "S&P 500 VIX", "", 2, "Yahoo Finance ^VIX 日線"),
    "twVix": ("台灣 VIX", "臺指選擇權波動率指數", "", 2,
              "期交所臺指選擇權波動率指數（盤中檔逐日累積日K＋每月收盤檔校正收盤）"),
    "dxy": ("美元指數", "DXY", "", 2, "Yahoo Finance DX-Y.NYB 日線"),
    "twd": ("新台幣", "USD/TWD", "", 3, "Yahoo Finance TWD=X 日線"),
    "btc": ("比特幣", "BTC/USD", "美元", 2, "Yahoo Finance BTC-USD 日線"),
    "gold": ("黃金", "GC=F", "美元/盎司", 2, "Yahoo Finance GC=F 日線"),
    "oil": ("原油", "CL=F", "美元/桶", 2, "Yahoo Finance CL=F 日線"),
    "copper": ("銅", "HG=F", "美元/磅", 3, "Yahoo Finance HG=F 日線"),
    "us2y": ("一年期美債", "美國財政部每日殖利率曲線", "%", 2,
             "美國財政部每日殖利率曲線 BC_1YEAR（殖利率線，無開高低收）"),
    "nikkei": ("日經指數", "N225", "", 2, "Yahoo Finance ^N225 日線"),
    "kospi": ("韓股綜合", "KOSPI", "", 2, "Yahoo Finance ^KS11 日線"),
    "sse": ("上海綜合", "SSE", "", 2, "Yahoo Finance 000001.SS 日線"),
    "szse": ("深圳綜合", "SZSE", "", 2, "Yahoo Finance 399001.SZ 日線"),
    "hsi": ("恆生指數", "HSI", "", 2, "Yahoo Finance ^HSI 日線"),
    "dji": ("道瓊指數", "DJI", "", 2, "Yahoo Finance ^DJI 日線"),
    "ixic": ("那斯達克", "NASDAQ", "", 2, "Yahoo Finance ^IXIC 日線"),
    "gspc": ("標普500", "S&P 500", "", 2, "Yahoo Finance ^GSPC 日線"),
    "sox": ("費城半導體", "SOX", "", 2, "Yahoo Finance ^SOX 日線"),
    "rut": ("羅素2000", "RUT", "", 2, "Yahoo Finance ^RUT 日線"),
    "nvda": ("輝達", "NVDA", "美元", 2, "Yahoo Finance NVDA 日線"),
    "aapl": ("蘋果", "AAPL", "美元", 2, "Yahoo Finance AAPL 日線"),
    "msft": ("微軟", "MSFT", "美元", 2, "Yahoo Finance MSFT 日線"),
    "googl": ("Alphabet", "GOOGL", "美元", 2, "Yahoo Finance GOOGL 日線"),
    "amzn": ("亞馬遜", "AMZN", "美元", 2, "Yahoo Finance AMZN 日線"),
    "meta": ("Meta", "META", "美元", 2, "Yahoo Finance META 日線"),
    "tsla": ("特斯拉", "TSLA", "美元", 2, "Yahoo Finance TSLA 日線"),
    "e0050": ("元大台灣50", "0050", "元", 2, "Yahoo Finance 0050.TW 日線"),
    "e0056": ("元大高股息", "0056", "元", 2, "Yahoo Finance 0056.TW 日線"),
    "e00878": ("國泰永續高股息", "00878", "元", 2, "Yahoo Finance 00878.TW 日線"),
    "e00919": ("群益台灣精選高息", "00919", "元", 2, "Yahoo Finance 00919.TW 日線"),
    "e00929": ("復華台灣科技優息", "00929", "元", 2, "Yahoo Finance 00929.TW 日線"),
    "e006208": ("富邦台50", "006208", "元", 2, "Yahoo Finance 006208.TW 日線"),
    "spy": ("SPDR標普500", "SPY", "美元", 2, "Yahoo Finance SPY 日線"),
    "qqq": ("Invesco那斯達克100", "QQQ", "美元", 2, "Yahoo Finance QQQ 日線"),
    "voo": ("Vanguard標普500", "VOO", "美元", 2, "Yahoo Finance VOO 日線"),
    "vti": ("Vanguard全市場", "VTI", "美元", 2, "Yahoo Finance VTI 日線"),
    "soxx": ("iShares半導體", "SOXX", "美元", 2, "Yahoo Finance SOXX 日線"),
    "smh": ("VanEck半導體", "SMH", "美元", 2, "Yahoo Finance SMH 日線"),
}


def fetch_bytes(url, timeout=40, tries=3, headers=None):
    last = None
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={**UA, **(headers or {})})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except Exception as e:  # noqa: BLE001 - 記錄後重試
            last = e
            if i + 1 < tries:
                time.sleep(1.5 * (i + 1))
    raise last


def r4(v):
    return None if v is None else round(float(v), 4)


def fetch_yahoo(symbol, full):
    """Yahoo 日線 -> [[date, open, high, low, close, volume], ...]（交易所當地日期）。"""
    rng = "20y" if full else "2y"
    last = None
    for host in ("query1", "query2"):
        try:
            raw = fetch_bytes(
                f"https://{host}.finance.yahoo.com/v8/finance/chart/"
                f"{urllib.parse.quote(symbol)}?range={rng}&interval=1d", timeout=40)
            j = json.loads(raw.decode())
            break
        except Exception as e:  # noqa: BLE001
            last = e
    else:
        raise last
    res = j["chart"]["result"][0]
    offset = timezone(timedelta(seconds=res["meta"].get("gmtoffset") or 0))
    q = res["indicators"]["quote"][0]
    rows = {}
    for i, ts in enumerate(res.get("timestamp") or []):
        close = q["close"][i]
        if close is None:
            continue
        dt = datetime.fromtimestamp(ts, offset).strftime("%Y-%m-%d")
        vol = (q.get("volume") or [None] * len(res["timestamp"]))[i]
        rows[dt] = [dt, r4(q["open"][i]), r4(q["high"][i]), r4(q["low"][i]),
                    r4(close), int(vol) if vol else 0]
    if not rows:
        raise ValueError(f"Yahoo {symbol} 無資料")
    return [rows[d] for d in sorted(rows)]


# 2026-09-01–11-30 台灣 VIX 日K（期交所盤中檔逐日累積，見檔頭說明）
TW_VIX_SEED = [
    ['2026-09-01', 23.98, 25.15, 23.6, 24.91, 0],
    ['2026-09-02', 25.85, 26.22, 25.41, 26.1, 0],
    ['2026-09-03', 25.74, 25.82, 24.15, 25.65, 0],
    ['2026-09-04', 24.47, 24.62, 23.9, 24, 0],
    ['2026-09-07', 24.32, 25.32, 24.27, 25, 0],
    ['2026-09-08', 25.29, 26.12, 24.78, 25.8, 0],
    ['2026-09-09', 26, 26.46, 25.65, 26.35, 0],
    ['2026-09-10', 26.68, 26.83, 25.89, 26.27, 0],
    ['2026-09-11', 27.65, 27.9, 27.36, 27.52, 0],
    ['2026-09-14', 28.67, 29.14, 27.61, 27.83, 0],
    ['2026-09-15', 27.69, 27.76, 27.01, 27.29, 0],
    ['2026-09-16', 26.86, 26.86, 23.74, 24.45, 0],
    ['2026-09-17', 25.3, 25.82, 23.85, 24.06, 0],
    ['2026-09-18', 22.83, 22.89, 21.13, 21.22, 0],
    ['2026-09-21', 22.28, 22.39, 21.52, 21.79, 0],
    ['2026-09-22', 22.08, 22.46, 21.79, 22.05, 0],
    ['2026-09-23', 22.53, 22.58, 21.62, 21.81, 0],
    ['2026-09-24', 22.39, 23.13, 22.21, 23.12, 0],
    ['2026-09-29', 24.09, 24.69, 23.43, 24.6, 0],
    ['2026-09-30', 23.62, 23.71, 22.95, 23.04, 0],
    ['2026-10-01', 22.83, 22.83, 22.21, 22.43, 0],
    ['2026-10-02', 22.83, 22.97, 21.89, 21.89, 0],
    ['2026-10-05', 23.11, 23.6, 23.03, 23.45, 0],
    ['2026-10-06', 23.48, 23.69, 23.3, 23.53, 0],
    ['2026-10-07', 23.55, 23.66, 23.21, 23.29, 0],
    ['2026-10-08', 23.59, 24.83, 23.39, 24.55, 0],
    ['2026-10-12', 25.2, 25.28, 24.37, 25.15, 0],
    ['2026-10-13', 26.5, 26.81, 25.33, 26.72, 0],
    ['2026-10-14', 26.57, 26.59, 25.83, 26.08, 0],
    ['2026-10-15', 27.93, 30.83, 27.53, 30.61, 0],
    ['2026-10-16', 29.39, 29.39, 26.25, 26.37, 0],
    ['2026-10-19', 28.95, 30.52, 28.74, 29.69, 0],
    ['2026-10-20', 30.25, 31.03, 29.79, 30.79, 0],
    ['2026-10-21', 28.87, 29.42, 27.72, 28.4, 0],
    ['2026-10-22', 29.28, 30.37, 28.2, 30.31, 0],
    ['2026-10-27', 30.8, 32.74, 29.31, 29.86, 0],
    ['2026-10-28', 28.39, 28.53, 27.34, 27.41, 0],
    ['2026-10-29', 27.6, 28.83, 27.29, 28.25, 0],
    ['2026-10-30', 27.76, 33.43, 27.76, 30.95, 0],
    ['2026-11-02', 32.47, 34.75, 31.2, 31.3, 0],
    ['2026-11-03', 32.72, 37.79, 32.54, 36.83, 0],
    ['2026-11-04', 36.41, 41.41, 35.63, 35.65, 0],
    ['2026-11-05', 36.74, 40.35, 36.32, 39.92, 0],
    ['2026-11-06', 35.3, 59.08, 35.3, 46.52, 0],
    ['2026-11-09', 45.19, 45.19, 42.97, 43.8, 0],
    ['2026-11-10', 43.95, 43.95, 39.33, 40.06, 0],
    ['2026-11-11', 38.83, 39.85, 37.89, 38.3, 0],
    ['2026-11-12', 38.12, 40.41, 36.62, 40.28, 0],
    ['2026-11-13', 39.65, 40.68, 36.63, 37.84, 0],
    ['2026-11-16', 40.83, 48.85, 40.81, 48.85, 0],
    ['2026-11-17', 49.73, 51.05, 46.78, 49.55, 0],
    ['2026-11-18', 49.37, 51.86, 45.11, 45.77, 0],
    ['2026-11-19', 46.07, 50.1, 45.95, 49.29, 0],
    ['2026-11-20', 52.09, 54.3, 52.09, 52.13, 0],
    ['2026-11-23', 50.19, 57, 50.19, 55.36, 0],
    ['2026-11-24', 49.25, 49.27, 25.78, 26.18, 0],
    ['2026-11-25', 50.64, 60.6, 50.64, 58.38, 0],
    ['2026-11-26', 54.19, 55.7, 54.13, 55.18, 0],
    ['2026-11-27', 52.86, 52.86, 51.34, 51.94, 0],
    ['2026-11-30', 50.2, 50.3, 44.2, 44.28, 0],
]


def fetch_tw_vix(existing_rows):
    """期交所台灣 VIX：種子日K（2026-09–11）＋每月收盤檔＋當月盤中檔。

    合併既有資料保留已累積的開高低；既有的僅收盤列不覆蓋種子日K。
    """
    today = datetime.now(TAIPEI).date()
    rows = {r[0]: list(r) for r in TW_VIX_SEED}
    for r in existing_rows:
        if r[1] is not None or r[0] not in rows:
            rows[r[0]] = list(r)
    # 每月收盤：首次自 2026-09 起全抓，之後抓近 4 個月補齊
    start_ym = (2026, 9) if len(rows) < 60 else None
    months = []
    y, m = today.year, today.month
    while True:
        months.append((y, m))
        if start_ym and (y, m) <= start_ym:
            break
        if not start_ym and len(months) >= 4:
            break
        m -= 1
        if m == 0:
            y, m = y - 1, 12
    for (yy, mm) in months:
        ym = f"{yy}{mm:02d}"
        try:
            text = fetch_bytes(
                f"https://www.taifex.com.tw/file/taifex/Dailydownload/vix/log2data/{ym}new.txt",
                timeout=40).decode("big5", errors="replace")
        except Exception:  # noqa: BLE001 - 單月失敗跳過，舊資料保留
            continue
        for line in text.splitlines():
            p = line.split()
            if len(p) >= 4 and re.fullmatch(r"\d{8}", p[0]):
                # 欄位：日期 時間 波動率指數（收盤） 最後1分鐘平均；收盤取 p[2]
                try:
                    close = float(p[2])
                except ValueError:
                    continue
                dt = f"{p[0][:4]}-{p[0][4:6]}-{p[0][6:]}"
                old = rows.get(dt)
                if old and old[1] is not None:
                    old[4] = close  # 已有盤中開高低，只校正收盤
                else:
                    rows[dt] = [dt, None, None, None, close, 0]
    if not rows:
        raise ValueError("期交所台灣 VIX 無資料")
    # 當月盤中檔：補齊尚無開高低的日期（每日更新只抓缺的與最新兩日校正）
    dates = sorted(d for d in rows
                   if d[:7] == today.strftime("%Y-%m")
                   and (rows[d][1] is None or d >= (today - timedelta(days=3)).isoformat()))
    def intraday(dt):
        text = fetch_bytes(
            f"https://www.taifex.com.tw/cht/7/getVixData?filesname={dt.replace('-', '')}",
            timeout=40).decode("big5", errors="replace")
        vals = []
        for line in text.splitlines():
            p = line.split()
            if len(p) >= 3 and p[0] == dt.replace("-", "") and p[1].isdigit():
                try:
                    vals.append(float(p[-1]))
                except ValueError:
                    pass
        return vals
    with ThreadPoolExecutor(max_workers=4) as ex:
        for dt, fut in zip(dates, [ex.submit(intraday, d) for d in dates]):
            try:
                vals = fut.result()
            except Exception:  # noqa: BLE001 - 單日失敗保留收盤
                continue
            if vals:
                rows[dt] = [dt, vals[0], max(vals), min(vals), vals[-1], 0]
    return [rows[d] for d in sorted(rows) if d >= "2026-09-01"]


def fetch_us2y(existing_rows, full):
    """美國財政部每日殖利率曲線 BC_1YEAR -> [[date, None,None,None, yield, 0], ...]"""
    today = datetime.now(TAIPEI).date()
    rows = {r[0]: list(r) for r in existing_rows}
    years = range(today.year - KEEP_FROM_YEARS + 1, today.year + 1) if full or len(rows) < 1000 \
        else (today.year - 1, today.year)
    for year in years:
        url = ("https://home.treasury.gov/resource-center/data-chart-center/interest-rates/"
               f"pages/xml?data=daily_treasury_yield_curve&field_tdr_date_value={year}")
        text = fetch_bytes(url, timeout=60, headers={"Accept": "application/xml"}).decode(
            "utf-8", errors="replace")
        found = 0
        for entry in text.split("<entry>")[1:]:
            dm = re.search(r"<d:NEW_DATE[^>]*>(\d{4}-\d{2}-\d{2})", entry)
            vm = re.search(r"<d:BC_1YEAR[^>]*>([\d.]+)</d:BC_1YEAR>", entry)
            if dm and vm:
                y = float(vm.group(1))
                rows[dm.group(1)] = [dm.group(1), None, None, None, y, 0]
                found += 1
        if not found:
            raise ValueError(f"財政部 {year} BC_1YEAR 無資料")
    if not rows:
        raise ValueError(f"Yahoo {symbol} 無資料")
    return [rows[d] for d in sorted(rows)]


# 2026-09-01–11-30 台灣 VIX 日K（期交所盤中檔逐日累積，見檔頭說明）
TW_VIX_SEED = [
    ['2026-09-01', 23.98, 25.15, 23.6, 24.91, 0],
    ['2026-09-02', 25.85, 26.22, 25.41, 26.1, 0],
    ['2026-09-03', 25.74, 25.82, 24.15, 25.65, 0],
    ['2026-09-04', 24.47, 24.62, 23.9, 24, 0],
    ['2026-09-07', 24.32, 25.32, 24.27, 25, 0],
    ['2026-09-08', 25.29, 26.12, 24.78, 25.8, 0],
    ['2026-09-09', 26, 26.46, 25.65, 26.35, 0],
    ['2026-09-10', 26.68, 26.83, 25.89, 26.27, 0],
    ['2026-09-11', 27.65, 27.9, 27.36, 27.52, 0],
    ['2026-09-14', 28.67, 29.14, 27.61, 27.83, 0],
    ['2026-09-15', 27.69, 27.76, 27.01, 27.29, 0],
    ['2026-09-16', 26.86, 26.86, 23.74, 24.45, 0],
    ['2026-09-17', 25.3, 25.82, 23.85, 24.06, 0],
    ['2026-09-18', 22.83, 22.89, 21.13, 21.22, 0],
    ['2026-09-21', 22.28, 22.39, 21.52, 21.79, 0],
    ['2026-09-22', 22.08, 22.46, 21.79, 22.05, 0],
    ['2026-09-23', 22.53, 22.58, 21.62, 21.81, 0],
    ['2026-09-24', 22.39, 23.13, 22.21, 23.12, 0],
    ['2026-09-29', 24.09, 24.69, 23.43, 24.6, 0],
    ['2026-09-30', 23.62, 23.71, 22.95, 23.04, 0],
    ['2026-10-01', 22.83, 22.83, 22.21, 22.43, 0],
    ['2026-10-02', 22.83, 22.97, 21.89, 21.89, 0],
    ['2026-10-05', 23.11, 23.6, 23.03, 23.45, 0],
    ['2026-10-06', 23.48, 23.69, 23.3, 23.53, 0],
    ['2026-10-07', 23.55, 23.66, 23.21, 23.29, 0],
    ['2026-10-08', 23.59, 24.83, 23.39, 24.55, 0],
    ['2026-10-12', 25.2, 25.28, 24.37, 25.15, 0],
    ['2026-10-13', 26.5, 26.81, 25.33, 26.72, 0],
    ['2026-10-14', 26.57, 26.59, 25.83, 26.08, 0],
    ['2026-10-15', 27.93, 30.83, 27.53, 30.61, 0],
    ['2026-10-16', 29.39, 29.39, 26.25, 26.37, 0],
    ['2026-10-19', 28.95, 30.52, 28.74, 29.69, 0],
    ['2026-10-20', 30.25, 31.03, 29.79, 30.79, 0],
    ['2026-10-21', 28.87, 29.42, 27.72, 28.4, 0],
    ['2026-10-22', 29.28, 30.37, 28.2, 30.31, 0],
    ['2026-10-27', 30.8, 32.74, 29.31, 29.86, 0],
    ['2026-10-28', 28.39, 28.53, 27.34, 27.41, 0],
    ['2026-10-29', 27.6, 28.83, 27.29, 28.25, 0],
    ['2026-10-30', 27.76, 33.43, 27.76, 30.95, 0],
    ['2026-11-02', 32.47, 34.75, 31.2, 31.3, 0],
    ['2026-11-03', 32.72, 37.79, 32.54, 36.83, 0],
    ['2026-11-04', 36.41, 41.41, 35.63, 35.65, 0],
    ['2026-11-05', 36.74, 40.35, 36.32, 39.92, 0],
    ['2026-11-06', 35.3, 59.08, 35.3, 46.52, 0],
    ['2026-11-09', 45.19, 45.19, 42.97, 43.8, 0],
    ['2026-11-10', 43.95, 43.95, 39.33, 40.06, 0],
    ['2026-11-11', 38.83, 39.85, 37.89, 38.3, 0],
    ['2026-11-12', 38.12, 40.41, 36.62, 40.28, 0],
    ['2026-11-13', 39.65, 40.68, 36.63, 37.84, 0],
    ['2026-11-16', 40.83, 48.85, 40.81, 48.85, 0],
    ['2026-11-17', 49.73, 51.05, 46.78, 49.55, 0],
    ['2026-11-18', 49.37, 51.86, 45.11, 45.77, 0],
    ['2026-11-19', 46.07, 50.1, 45.95, 49.29, 0],
    ['2026-11-20', 52.09, 54.3, 52.09, 52.13, 0],
    ['2026-11-23', 50.19, 57, 50.19, 55.36, 0],
    ['2026-11-24', 49.25, 49.27, 25.78, 26.18, 0],
    ['2026-11-25', 50.64, 60.6, 50.64, 58.38, 0],
    ['2026-11-26', 54.19, 55.7, 54.13, 55.18, 0],
    ['2026-11-27', 52.86, 52.86, 51.34, 51.94, 0],
    ['2026-11-30', 50.2, 50.3, 44.2, 44.28, 0],
]


def fetch_tw_vix(existing_rows):
    """期交所台灣 VIX：種子日K（2026-09–11）＋每月收盤檔＋當月盤中檔。

    合併既有資料保留已累積的開高低；既有的僅收盤列不覆蓋種子日K。
    """
    today = datetime.now(TAIPEI).date()
    rows = {r[0]: list(r) for r in TW_VIX_SEED}
    for r in existing_rows:
        if r[1] is not None or r[0] not in rows:
            rows[r[0]] = list(r)
    # 每月收盤：首次自 2026-09 起全抓，之後抓近 4 個月補齊
    start_ym = (2026, 9) if len(rows) < 60 else None
    months = []
    y, m = today.year, today.month
    while True:
        months.append((y, m))
        if start_ym and (y, m) <= start_ym:
            break
        if not start_ym and len(months) >= 4:
            break
        m -= 1
        if m == 0:
            y, m = y - 1, 12
    for (yy, mm) in months:
        ym = f"{yy}{mm:02d}"
        try:
            text = fetch_bytes(
                f"https://www.taifex.com.tw/file/taifex/Dailydownload/vix/log2data/{ym}new.txt",
                timeout=40).decode("big5", errors="replace")
        except Exception:  # noqa: BLE001 - 單月失敗跳過，舊資料保留
            continue
        for line in text.splitlines():
            p = line.split()
            if len(p) >= 4 and re.fullmatch(r"\d{8}", p[0]):
                # 欄位：日期 時間 波動率指數（收盤） 最後1分鐘平均；收盤取 p[2]
                try:
                    close = float(p[2])
                except ValueError:
                    continue
                dt = f"{p[0][:4]}-{p[0][4:6]}-{p[0][6:]}"
                old = rows.get(dt)
                if old and old[1] is not None:
                    old[4] = close  # 已有盤中開高低，只校正收盤
                else:
                    rows[dt] = [dt, None, None, None, close, 0]
    if not rows:
        raise ValueError("期交所台灣 VIX 無資料")
    # 當月盤中檔：補齊尚無開高低的日期（每日更新只抓缺的與最新兩日校正）
    dates = sorted(d for d in rows
                   if d[:7] == today.strftime("%Y-%m")
                   and (rows[d][1] is None or d >= (today - timedelta(days=3)).isoformat()))
    def intraday(dt):
        text = fetch_bytes(
            f"https://www.taifex.com.tw/cht/7/getVixData?filesname={dt.replace('-', '')}",
            timeout=40).decode("big5", errors="replace")
        vals = []
        for line in text.splitlines():
            p = line.split()
            if len(p) >= 3 and p[0] == dt.replace("-", "") and p[1].isdigit():
                try:
                    vals.append(float(p[-1]))
                except ValueError:
                    pass
        return vals
    with ThreadPoolExecutor(max_workers=4) as ex:
        for dt, fut in zip(dates, [ex.submit(intraday, d) for d in dates]):
            try:
                vals = fut.result()
            except Exception:  # noqa: BLE001 - 單日失敗保留收盤
                continue
            if vals:
                rows[dt] = [dt, vals[0], max(vals), min(vals), vals[-1], 0]
    return [rows[d] for d in sorted(rows) if d >= "2026-09-01"]


def fetch_us2y(existing_rows, full):
    """美國財政部每日殖利率曲線 BC_1YEAR -> [[date, None,None,None, yield, 0], ...]"""
    today = datetime.now(TAIPEI).date()
    rows = {r[0]: list(r) for r in existing_rows}
    years = range(today.year - KEEP_FROM_YEARS + 1, today.year + 1) if full or len(rows) < 1000 \
        else (today.year - 1, today.year)
    for year in years:
        url = ("https://home.treasury.gov/resource-center/data-chart-center/interest-rates/"
               f"pages/xml?data=daily_treasury_yield_curve&field_tdr_date_value={year}")
        text = fetch_bytes(url, timeout=60, headers={"Accept": "application/xml"}).decode(
            "utf-8", errors="replace")
        found = 0
        for entry in text.split("<entry>")[1:]:
            dm = re.search(r"<d:NEW_DATE[^>]*>(\d{4}-\d{2}-\d{2})", entry)
            vm = re.search(r"<d:BC_1YEAR[^>]*>([\d.]+)</d:BC_1YEAR>", entry)
            if dm and vm:
                y = float(vm.group(1))
                rows[dm.group(1)] = [dm.group(1), None, None, None, y, 0]
                found += 1
        if not found:
            raise ValueError(f"財政部 {year} BC_1YEAR 無資料")
        # 美國實質利率（財政部實質殖利率曲線僅5年起，取TC_5YEAR）併入第7欄
        try:
            rurl = ("https://home.treasury.gov/resource-center/data-chart-center/interest-rates/"
                    f"pages/xml?data=daily_treasury_real_yield_curve&field_tdr_date_value={year}")
            rtext = fetch_bytes(rurl, timeout=60, headers={"Accept": "application/xml"}).decode(
                "utf-8", errors="replace")
            for entry in rtext.split("<entry>")[1:]:
                dm = re.search(r"<d:NEW_DATE[^>]*>(\d{4}-\d{2}-\d{2})", entry)
                vm = re.search(r"<d:TC_5YEAR[^>]*>([\d.]+)</d:TC_5YEAR>", entry)
                if dm and vm and dm.group(1) in rows:
                    r = rows[dm.group(1)]
                    while len(r) < 7:
                        r.append(None)
                    r[6] = float(vm.group(1))
        except Exception:  # noqa: BLE001 - 實質利率抓不到不影響名目殖利率
            pass
    if not rows:
        raise ValueError("財政部 BC_1YEAR 無資料")
    # 美國實質利率（財政部實質殖利率曲線僅5年起，取TC_5YEAR）併入第7欄
    real_years = range(today.year - KEEP_FROM_YEARS + 1, today.year + 1) \
        if sum(1 for r in rows.values() if len(r) > 6 and r[6] is not None) < 1000 else years
    for year in real_years:
        try:
            rurl = ("https://home.treasury.gov/resource-center/data-chart-center/interest-rates/"
                    f"pages/xml?data=daily_treasury_real_yield_curve&field_tdr_date_value={year}")
            rtext = fetch_bytes(rurl, timeout=60, headers={"Accept": "application/xml"}).decode(
                "utf-8", errors="replace")
            for entry in rtext.split("<entry>")[1:]:
                dm = re.search(r"<d:NEW_DATE[^>]*>(\d{4}-\d{2}-\d{2})", entry)
                vm = re.search(r"<d:TC_5YEAR[^>]*>([\d.]+)</d:TC_5YEAR>", entry)
                if dm and vm and dm.group(1) in rows:
                    r = rows[dm.group(1)]
                    while len(r) < 7:
                        r.append(None)
                    r[6] = float(vm.group(1))
        except Exception:  # noqa: BLE001 - 實質利率抓不到不影響名目殖利率
            pass
    # 聯邦基金目標利率區間（紐約聯準銀行EFFR API targetRateFrom/To）併入第8/9欄
    try:
        targets = {}
        y0 = today.year - KEEP_FROM_YEARS + 1
        for yy in range(y0, today.year + 1, 2):
            url = ("https://markets.newyorkfed.org/api/rates/unsecured/effr/search.json"
                   f"?startDate={yy}-01-01&endDate={min(yy + 1, today.year)}-12-31&type=rate")
            data = json.loads(fetch_bytes(url, timeout=60).decode("utf-8", errors="replace"))
            for rr in data.get("refRates", []):
                if rr.get("targetRateFrom") is not None:
                    targets[rr["effectiveDate"]] = (float(rr["targetRateFrom"]),
                                                    float(rr.get("targetRateTo") or rr["targetRateFrom"]))
        if targets:
            tdates = sorted(targets)
            import bisect
            for d in sorted(rows):
                i = bisect.bisect_right(tdates, d) - 1
                if i < 0:
                    continue
                r = rows[d]
                while len(r) < 9:
                    r.append(None)
                r[7], r[8] = targets[tdates[i]]
    except Exception:  # noqa: BLE001 - 目標利率抓不到不影響殖利率
        pass
    return [rows[d] for d in sorted(rows)]


def merge_rows(old, new):
    by_date = {r[0]: list(r) for r in old}
    for r in new:
        by_date[r[0]] = list(r)
    cutoff = (datetime.now(TAIPEI).date() - timedelta(days=365 * KEEP_FROM_YEARS + 60)).isoformat()
    return [by_date[d] for d in sorted(by_date) if d >= cutoff]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--full", action="store_true", help="強制重抓完整歷史（首次建置）")
    args = ap.parse_args()

    existing = {}
    if os.path.exists(OUT):
        try:
            with open(OUT, encoding="utf-8") as f:
                for inst in json.load(f).get("instruments", []):
                    existing[inst["key"]] = inst.get("rows", [])
        except Exception as e:  # noqa: BLE001
            print(f"舊 global.json 讀取失敗，重新建立：{e}", file=sys.stderr)

    errors = []
    fresh = {}

    def job_yahoo(item):
        key, _name, _sub, _unit, _dec, symbol = item
        full = args.full or len(existing.get(key, [])) < 1000
        return key, fetch_yahoo(symbol, full)

    with ThreadPoolExecutor(max_workers=4) as ex:
        futs = {ex.submit(job_yahoo, item): item[0] for item in YAHOO}
        futs[ex.submit(lambda: ("twVix", fetch_tw_vix(existing.get("twVix", []))))] = "twVix"
        futs[ex.submit(lambda: ("us2y", fetch_us2y(
            existing.get("us2y", []), args.full)))] = "us2y"
        for fut, key in futs.items():
            try:
                k, rows = fut.result()
                fresh[k] = merge_rows(existing.get(k, []), rows)
            except Exception as e:  # noqa: BLE001 - 單一標的失敗保留舊資料
                errors.append(f"{key}: {e}")
                fresh[key] = existing.get(key, [])

    instruments = []
    for key in ORDER:
        name, sub, unit, decimals, source = META[key]
        rows = fresh.get(key, [])
        instruments.append({
            "key": key, "name": name, "sub": sub, "unit": unit,
            "decimals": decimals, "source": source, "rows": rows,
        })
        if rows:
            last, prev = rows[-1], rows[-2] if len(rows) > 1 else None
            chg = (last[4] - prev[4]) if prev else None
            print(f"{name} {last[0]} 收 {last[4]}"
                  + (f" 漲跌 {chg:+.2f}" if chg is not None else "")
                  + f"（{len(rows)} 根，{rows[0][0]} 起）")
        else:
            print(f"{name} 無資料")

    out = {
        "meta": {
            "updated_at": datetime.now(TAIPEI).isoformat(timespec="seconds"),
            "source": ("美國VIX/美元指數/新台幣/黃金/原油/銅：Yahoo Finance 日線；"
                       "台灣VIX：期交所臺指選擇權波動率指數，自 2026-09-01 起"
                       "盤中檔逐日累積日K開高低收、每月收盤檔校正收盤；"
                       "一年期美債：美國財政部每日"
                       "殖利率曲線 BC_1YEAR，殖利率線不畫假K。"),
            "errors": errors[-20:],
        },
        "instruments": instruments,
    }
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    tmp = OUT + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, OUT)
    print(f"完成：{OUT}（{os.path.getsize(OUT) // 1024} KB）")
    if errors:
        print(f"警告 {len(errors)} 項（已保留舊資料）：")
        for e in errors:
            print("  " + e)
    if not any(inst["rows"] for inst in instruments):
        sys.exit(1)


if __name__ == "__main__":
    main()
