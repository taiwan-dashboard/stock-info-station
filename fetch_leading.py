#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""領先指標 -> data/leading.json（可重跑、增量合併、單項失敗保留舊資料）。

1. ADR 溢價：Yahoo ADR 收盤 × USD/TWD ÷ 換股率 vs 台股收盤。
   雙掛牌 5 檔（換股率：台積電5、聯電5、日月光投控2、中華電10、南茂20）；
   其餘 5 檔無台股對照，溢價顯示 --，不造假。台積電折溢價歷史一併輸出。
2. 台指期夜盤：期交所 futDataDown 盤後時段近月契約（日期為次一交易日標籤）。
3. 選擇權最大未平倉：期交所 optDataDown 一般時段，近月月選 TXO
   買權最大未平倉履約價（壓力）／賣權最大（支撐）與各履約價未平倉分布。
4. 銅金比：Yahoo HG=F 銅（美元/磅）×1000 ÷ GC=F 黃金（美元/盎司）。
5. 殖利率曲線：美國財政部每日殖利率曲線各年期＋10年-2年利差歷史。

用法：python3 fetch_leading.py [--full]
"""
import argparse
import csv
import http.client
import zipfile
import io
import json
import os
import re
import time
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone

BASE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(BASE, "data", "leading.json")
TAIPEI = timezone(timedelta(hours=8))
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) stock-info-station/1.0"}

try:
    import finmind_fallback as fm  # 期交所 403 備援（免金鑰，見該檔實測註記）
except ImportError:
    fm = None

# ADR代號, 名稱, 台股代號(None=無台股對照), 換股率(1 ADR = 幾股台股)
ADR = [
    ("APWC", "亞太電線電纜", None, None),
    ("ASX", "日月光投控", "3711", 2),
    ("CHT", "中華電信", "2412", 10),
    ("GIGM", "和信超媒體", None, None),
    ("HIMX", "奇景", None, None),
    ("IMOS", "南茂科技", "8150", 20),
    ("LEDS", "SemiLEDS", None, None),
    ("SIMO", "慧榮", None, None),
    ("TSM", "台積電", "2330", 5),
    ("UMC", "聯電", "2303", 5),
]
TENORS = [("BC_1MONTH", "1月", 1 / 12), ("BC_2MONTH", "2月", 2 / 12),
          ("BC_3MONTH", "3月", 0.25), ("BC_4MONTH", "4月", 4 / 12),
          ("BC_6MONTH", "6月", 0.5), ("BC_1YEAR", "1年", 1),
          ("BC_2YEAR", "2年", 2), ("BC_3YEAR", "3年", 3),
          ("BC_5YEAR", "5年", 5), ("BC_7YEAR", "7年", 7),
          ("BC_10YEAR", "10年", 10), ("BC_20YEAR", "20年", 20),
          ("BC_30YEAR", "30年", 30)]


def fetch_bytes(url, timeout=60, tries=4, headers=None):
    last = None
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={**UA, **(headers or {})})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                try:
                    raw = r.read()
                except http.client.IncompleteRead as e:
                    raw = e.partial  # 期交所常提早斷線，已收到的部分仍可解析
            if len(raw) > 200:
                return raw
            last = ValueError(f"回應太短 {len(raw)} bytes")
        except Exception as e:  # noqa: BLE001 - 記錄後重試
            last = e
        if i + 1 < tries:
            time.sleep(1.5 * (i + 1))
    raise last


def yahoo_closes(symbol, rng="5y", adj=False):
    """Yahoo 日線收盤 -> {date: close}；adj=True 用還原收盤 adjclose（除息不跳空）"""
    url = (f"https://query2.finance.yahoo.com/v8/finance/chart/"
           f"{urllib.parse.quote(symbol)}?range={rng}&interval=1d")
    d = json.loads(fetch_bytes(url, timeout=40).decode("utf-8", errors="replace"))
    res = d["chart"]["result"][0]
    closes = None
    if adj:
        try:
            closes = res["indicators"]["adjclose"][0]["adjclose"]
        except Exception:
            closes = None
    if not closes:
        closes = res["indicators"]["quote"][0]["close"]
    out = {}
    for t, c in zip(res["timestamp"], closes):
        if c:
            out[datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d")] = round(c, 4)
    if not out:
        raise ValueError(f"Yahoo {symbol} 無資料")
    return out


def last_on_or_before(series, dt):
    cand = [d for d in series if d <= dt]
    if not cand:
        return None, None
    d = max(cand)
    return d, series[d]


def merge_rows(old_rows, new_rows, cap=750):
    """新資料太短（Yahoo回短資料）時依日期合併舊歷史，不覆寫750根。"""
    if old_rows and len(new_rows) < max(100, len(old_rows) * 0.5):
        merged = {r[0]: r for r in old_rows}
        merged.update({r[0]: r for r in new_rows})
        return [merged[d] for d in sorted(merged)][-cap:]
    return new_rows or old_rows


def fetch_adr(old):
    try:
        fx = yahoo_closes("TWD=X")
    except Exception as e:
        print(f"匯率抓取失敗，保留舊ADR：{e}")
        return old.get("adr", []), old.get("tsmHist", [])
    old_rows = {r.get("code"): r for r in old.get("adr", [])}
    rows, tsm_hist = [], []
    for code, name, tw, ratio in ADR:
        try:
            adr = yahoo_closes(code)
        except Exception as e:  # 單檔失敗保留舊列，不整組停更
            print(f"ADR {code} 失敗保留舊列：{e}")
            if code in old_rows:
                rows.append(old_rows[code])
            continue
        adr_date = max(adr)
        row = {"code": code, "name": name, "tw": tw, "ratio": ratio,
               "adrDate": adr_date, "adrClose": adr[adr_date],
               "converted": None, "twClose": None, "twDate": None,
               "fx": None, "premium": None}
        if tw and ratio:
            try:
                tws = yahoo_closes(f"{tw}.TW")
            except Exception as e:
                print(f"ADR {code} 台股價失敗，溢價留空：{e}")
                tws = {}
            tw_date, tw_close = last_on_or_before(tws, adr_date)
            fx_date, fx_v = last_on_or_before(fx, adr_date)
            if tw_close and fx_v:
                conv = adr[adr_date] * fx_v / ratio
                row.update(converted=round(conv, 2), twClose=tw_close,
                           twDate=tw_date, fx=fx_v,
                           premium=round((conv / tw_close - 1) * 100, 2))
            if code == "TSM":
                for d in sorted(set(adr) & set(tws)):
                    _, fx_v = last_on_or_before(fx, d)
                    if fx_v:
                        tsm_hist.append([d, round((adr[d] * fx_v / ratio / tws[d] - 1) * 100, 2),
                                         round(adr[d] * fx_v / ratio, 2), tws[d]])
                tsm_hist = tsm_hist[-750:]
        rows.append(row)
        print(f"ADR {code} {adr_date} {row['adrClose']} 溢價 {row['premium']}")
    tsm_hist = merge_rows(old.get("tsmHist", []), tsm_hist)
    return rows, tsm_hist


def taifex_csv(endpoint, start, end, commodity):
    q = urllib.parse.quote
    url = (f"https://www.taifex.com.tw/cht/3/{endpoint}"
           f"?queryStartDate={q(start.strftime('%Y/%m/%d'))}"
           f"&queryEndDate={q(end.strftime('%Y/%m/%d'))}"
           f"&down_type=1&commodity_id={commodity}&commodity_id2=")
    # 期交所常提早斷線回截斷檔：抓兩次取較長的一份
    texts = []
    for _ in range(2):
        try:
            texts.append(fetch_bytes(url, timeout=90).decode("big5", errors="replace"))
        except Exception:
            if not texts:
                raise
        if texts and texts[-1].endswith("\n") and len(texts[-1]) > 5000:
            break
        time.sleep(0.8)
    text = max(texts, key=len)
    rows = [r for r in csv.reader(io.StringIO(text)) if r and any(c.strip() for c in r)]
    if not rows or "<" in rows[0][0]:
        raise ValueError(f"TAIFEX {endpoint} 回傳非 CSV")
    return rows[1:]


def num(s):
    try:
        return float(str(s).replace(",", "").strip())
    except (ValueError, AttributeError):
        return None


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


def oa_date(s):
    s = str(s).strip()
    return f"{s[:4]}-{s[4:6]}-{s[6:8]}" if len(s) == 8 and s.isdigit() else s


def fetch_night(old, full):
    today = datetime.now(TAIPEI).date()
    merged = {r["date"]: r for r in old.get("night", [])}
    start = today - timedelta(days=400 if full or not merged else 21)
    segs = []
    cur = start
    while cur <= today:
        segs.append((cur, min(cur + timedelta(days=27), today)))
        cur += timedelta(days=28)
    try:  # OpenAPI 盤後時段最新一日；歷史靠 merged 保留
        best = None
        for c in taifex_openapi("DailyMarketReportFut"):
            if c.get("Contract") != "TX" or c.get("TradingSession") != "盤後":
                continue
            month = str(c.get("ContractMonth(Week)", "")).strip()
            o, h, l = num(c.get("Open")), num(c.get("High")), num(c.get("Low"))
            close, vol = num(c.get("Last")), num(c.get("Volume"))
            if not month.isdigit() or None in (o, h, l, close):
                continue
            if best is None or month < best[0]:
                best = (month, {"date": oa_date(c.get("Date", "")), "month": month,
                                "open": o, "high": h, "low": l, "close": close,
                                "vol": int(vol) if vol is not None else None})
        if best and best[1]["date"]:
            merged[best[1]["date"]] = best[1]
        else:
            raise ValueError("DailyMarketReportFut 無盤後 TX 資料")
    except Exception as e:  # noqa: BLE001 - 退 FinMind 再退舊分段抓法
        print(f"夜盤 OpenAPI 失敗：{e}")
    if fm is not None:
        try:
            for dt, row in fm.futures_night("TX", start, today).items():
                merged.setdefault(dt, row)  # 官方有值不覆蓋，補區間缺口
        except Exception as e:  # noqa: BLE001
            print(f"夜盤 FinMind 失敗：{e}")
    if merged and max(merged) >= (today - timedelta(days=3)).isoformat():
        cutoff = (today - timedelta(days=400)).isoformat()
        out = [merged[d] for d in sorted(merged) if d >= cutoff]
        print(f"夜盤 {len(out)} 筆，最新 {out[-1]['date']} 收 {out[-1]['close']}")
        return out
    print("夜盤官方/FinMind 未到最新，退回 futDataDown")
    for cur, seg_end in reversed(segs):  # 最近一段先抓，確保最新夜盤先到手
        try:
            rows = taifex_csv("futDataDown", cur, seg_end, "TX")
        except Exception as e:  # noqa: BLE001 - 失敗切小段重試一次
            print(f"夜盤 {cur}~{seg_end} 抓取失敗，切小段重試：{e}")
            rows = []
            sub = cur
            while sub <= seg_end:
                sub_end = min(sub + timedelta(days=6), seg_end)
                try:
                    rows += taifex_csv("futDataDown", sub, sub_end, "TX")
                except Exception as e2:  # noqa: BLE001
                    print(f"夜盤 {sub}~{sub_end} 仍失敗，保留舊資料：{e2}")
                sub = sub_end + timedelta(days=1)
                time.sleep(0.8)
        dates_in = [c[0].replace("/", "-") for c in rows if c and c[0][:1].isdigit()]
        if seg_end >= today - timedelta(days=3) and (not dates_in or max(dates_in) < (seg_end - timedelta(days=3)).isoformat()):
            sub = max(cur, seg_end - timedelta(days=13))
            while sub <= seg_end:
                sub_end = min(sub + timedelta(days=6), seg_end)
                try:
                    rows += taifex_csv("futDataDown", sub, sub_end, "TX")
                except Exception as e:  # noqa: BLE001
                    print(f"夜盤補段 {sub}~{sub_end} 失敗：{e}")
                sub = sub_end + timedelta(days=1)
                time.sleep(0.8)
        by_date = {}
        for c in rows:
            if len(c) < 18 or c[17].strip() != "盤後" or "/" in c[2]:
                continue
            month = c[2].strip()
            o, h, l, close, vol = num(c[3]), num(c[4]), num(c[5]), num(c[6]), num(c[9])
            if not month.isdigit() or None in (o, h, l, close):
                continue
            dt = c[0].replace("/", "-")
            prev = by_date.get(dt)
            if prev is None or month < prev[0]:  # 近月
                by_date[dt] = (month, {"date": dt, "month": month, "open": o,
                                       "high": h, "low": l, "close": close,
                                       "vol": int(vol) if vol is not None else None})
        for dt, (_, r) in by_date.items():
            merged[dt] = r
        time.sleep(0.8)
    cutoff = (today - timedelta(days=400)).isoformat()
    out = [merged[d] for d in sorted(merged) if d >= cutoff]
    if out:
        print(f"夜盤 {len(out)} 筆，最新 {out[-1]['date']} 收 {out[-1]['close']}")
    return out


def fetch_options(old):
    """近月月選 TXO 最大未平倉履約價；逐日往前找最近有資料的交易日。"""
    today = datetime.now(TAIPEI).date()
    hist = {r["date"]: r for r in old.get("optHist", [])}
    latest = old.get("options")
    try:  # OpenAPI 一般時段最新一日，近月月選（6 碼月份最小者）
        cand, day_s = [], ""
        for c in taifex_openapi("DailyMarketReportOpt"):
            if c.get("Contract") != "TXO" or c.get("TradingSession") != "一般":
                continue
            month = str(c.get("ContractMonth(Week)", "")).strip()
            strike, oi = num(c.get("StrikePrice")), num(c.get("OpenInterest"))
            if not (len(month) == 6 and month.isdigit()) or not strike or not oi:
                continue
            cand.append((month, strike, str(c.get("CallPut", "")).strip(), int(oi)))
            day_s = oa_date(c.get("Date", ""))
        if cand and day_s:
            month = min(c[0] for c in cand)
            calls, puts = {}, {}
            for m, strike, kind, oi in cand:
                if m != month:
                    continue
                tgt = calls if kind == "買權" else puts
                tgt[strike] = tgt.get(strike, 0) + oi
            if calls and puts:
                max_call = max(calls.items(), key=lambda x: x[1])
                max_put = max(puts.items(), key=lambda x: x[1])
                hist[day_s] = {"date": day_s, "month": month,
                               "callStrike": max_call[0], "callOI": max_call[1],
                               "putStrike": max_put[0], "putOI": max_put[1]}
                if latest is None or day_s >= latest["date"]:
                    strikes = sorted(set(calls) | set(puts))
                    latest = {"date": day_s, "month": month,
                              "callStrike": max_call[0], "callOI": max_call[1],
                              "putStrike": max_put[0], "putOI": max_put[1],
                              "strikes": [[x, calls.get(x, 0), puts.get(x, 0)]
                                          for x in strikes]}
                print(f"選擇權(OpenAPI) {day_s} {month} 買權最大 {max_call} 賣權最大 {max_put}")
        else:
            raise ValueError("DailyMarketReportOpt 無 TXO 月選資料")
    except Exception as e:  # noqa: BLE001 - 退 FinMind 再退舊逐日抓法
        print(f"選擇權 OpenAPI 失敗：{e}")
    if fm is not None:
        try:
            fm_start = today - timedelta(days=21)
            if hist:
                fm_start = min(fm_start,
                               date.fromisoformat(max(hist)) - timedelta(days=3))
            fm_latest, fm_hist = fm.options_max_oi(fm_start, today)
            for dt, row in fm_hist.items():
                hist.setdefault(dt, row)  # 官方有值不覆蓋，補缺口日
            if latest is None or fm_latest["date"] > latest["date"]:
                latest = fm_latest
        except Exception as e:  # noqa: BLE001
            print(f"選擇權 FinMind 失敗：{e}")
    if latest and latest["date"] >= (today - timedelta(days=3)).isoformat():
        cutoff = (today - timedelta(days=400)).isoformat()
        return latest, [hist[d] for d in sorted(hist) if d >= cutoff]
    print("選擇權官方/FinMind 未到最新，退回 optDataDown")
    for back in range(0, 8):
        day = today - timedelta(days=back)
        if day.weekday() >= 5:
            continue
        try:
            rows = taifex_csv("optDataDown", day, day, "TXO")
        except Exception as e:  # noqa: BLE001
            print(f"選擇權 {day} 抓取失敗：{e}")
            continue
        # 一般時段、月選（到期月份 6 碼數字）、未平倉 > 0
        cand = []
        for c in rows:
            if len(c) < 21 or c[17].strip() != "一般":
                continue
            month = c[2].strip()
            strike, oi = num(c[3]), num(c[11])
            if not (len(month) == 6 and month.isdigit()) or not strike or not oi:
                continue
            cand.append((month, strike, c[4].strip(), int(oi), c[20].strip()))
        if not cand:
            continue
        months = sorted({c[0] for c in cand if c[4] >= day.strftime("%Y%m%d")})
        if not months:
            continue
        month = months[0]
        calls, puts = {}, {}
        for m, strike, kind, oi, _exp in cand:
            if m != month:
                continue
            (calls if kind == "買權" else puts)[strike] = \
                (calls if kind == "買權" else puts).get(strike, 0) + oi
        if not calls or not puts:
            continue
        max_call = max(calls.items(), key=lambda x: x[1])
        max_put = max(puts.items(), key=lambda x: x[1])
        dt = day.isoformat()
        hist[dt] = {"date": dt, "month": month,
                    "callStrike": max_call[0], "callOI": max_call[1],
                    "putStrike": max_put[0], "putOI": max_put[1]}
        if latest is None or dt >= latest["date"]:
            strikes = sorted(set(calls) | set(puts))
            latest = {"date": dt, "month": month,
                      "callStrike": max_call[0], "callOI": max_call[1],
                      "putStrike": max_put[0], "putOI": max_put[1],
                      "strikes": [[s, calls.get(s, 0), puts.get(s, 0)] for s in strikes]}
        print(f"選擇權 {dt} {month} 買權最大 {max_call} 賣權最大 {max_put}")
        if back >= 2 and len(hist) >= 3:
            break  # 已有近幾日歷史就停，減少期交所負擔
    cutoff = (today - timedelta(days=400)).isoformat()
    return latest, [hist[d] for d in sorted(hist) if d >= cutoff]


def fetch_copper_gold(old):
    copper = yahoo_closes("HG=F")
    gold = yahoo_closes("GC=F")
    rows = []
    for d in sorted(set(copper) & set(gold)):
        rows.append([d, round(copper[d] * 1000 / gold[d], 3), copper[d], gold[d]])
    rows = rows[-1250:]
    if rows:
        print(f"銅金比 {len(rows)} 筆，最新 {rows[-1][0]} {rows[-1][1]}")
    return merge_rows(old.get("copperGold", []), rows, cap=1250)


def fetch_ratio(old, key, num_sym, den_sym, dec=4):
    a, b = yahoo_closes(num_sym, adj=True), yahoo_closes(den_sym, adj=True)  # 還原收盤，配息不假尖峰
    rows = [[d, round(a[d] / b[d], dec), a[d], b[d]]
            for d in sorted(set(a) & set(b))][-750:]
    if rows:
        print(f"{key} {len(rows)} 筆，最新 {rows[-1][0]} {rows[-1][1]}")
    return merge_rows(old.get(key, []), rows)


def fetch_ewt_div(old):
    ewt, tsm = yahoo_closes("EWT", adj=True), yahoo_closes("TSM", adj=True)
    dates = sorted(set(ewt) & set(tsm))
    rows = []
    for i in range(1, len(dates)):
        d, p = dates[i], dates[i - 1]
        ep = (ewt[d] / ewt[p] - 1) * 100
        tp = (tsm[d] / tsm[p] - 1) * 100
        rows.append([d, round(ep - tp, 2), round(ep, 2), round(tp, 2)])
    rows = rows[-750:]
    if rows:
        print(f"EWT背離 {len(rows)} 筆，最新 {rows[-1]}")
    return merge_rows(old.get("ewtDiv", []), rows)


def yahoo_bars(symbol, rng="5y"):
    url = (f"https://query2.finance.yahoo.com/v8/finance/chart/"
           f"{urllib.parse.quote(symbol)}?range={rng}&interval=1d")
    d = json.loads(fetch_bytes(url, timeout=40).decode("utf-8", errors="replace"))
    res = d["chart"]["result"][0]
    q = res["indicators"]["quote"][0]
    rows = []
    for i, t in enumerate(res["timestamp"]):
        o, h, l, c = q["open"][i], q["high"][i], q["low"][i], q["close"][i]
        if c is None and i == len(res["timestamp"]) - 1:
            c = (res.get("meta") or {}).get("regularMarketPrice")  # Yahoo最後一根收盤空值，用即時價補
        if c is None or c == 0:
            continue  # 無真實收盤不造假點
        # 開高低缺值/0 寫 None，不用收盤冒充（不做假資料）；量缺值/0 寫 None
        clean = lambda v: round(v, 2) if v else None  # noqa: E731
        vol = q["volume"][i]
        dt = datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d")
        rows.append([dt, clean(o), clean(h), clean(l), round(c, 2),
                     int(vol) if vol else None])
    if not rows:
        raise ValueError(f"Yahoo {symbol} 無K線")
    return rows[-750:]


def sanitize_bars(rows, futures=False):
    """清掉已存假值：開高低 0->None、量 0->None、收盤 0/None 整列移除。
    Yahoo 期貨（=F）最新一根量常直接複製前一日（2026-12-31 NQ/YM/ES 實測
    與 12-30 完全相同），偵測到與前一根相同就寫 None，不複製不估算；
    下一班 Yahoo 給真實量後合併覆蓋。"""
    out = []
    for r in rows or []:
        if len(r) < 6 or not r[4]:
            continue
        out.append([r[0]] + [v if v else None for v in r[1:4]]
                   + [r[4], int(r[5]) if r[5] else None])
    if futures and len(out) >= 2 and out[-1][5] is not None \
            and out[-1][5] == out[-2][5]:
        out[-1][5] = None
    return out


def fetch_idx_bars(old):
    syms = {"nq": "NQ=F", "ym": "YM=F", "es": "ES=F", "nikkei": "^N225",
            "kospi": "^KS11", "sse": "000001.SS", "szse": "399001.SZ", "hsi": "^HSI"}
    out = dict(old.get("idxBars") or {})
    for key, sym in syms.items():
        try:
            out[key] = merge_rows(out.get(key) or [], yahoo_bars(sym))
            print(f"K線 {key} {len(out[key])} 筆 最新 {out[key][-1][0]}")
        except Exception as e:  # noqa: BLE001 - 單項失敗保留舊資料
            print(f"K線 {key} 失敗保留舊資料：{e}")
        out[key] = sanitize_bars(out.get(key), futures=sym.endswith("=F"))
    return out


def fetch_yield_curve(old):
    today = datetime.now(TAIPEI).date()
    by_date = {}
    for year in (today.year - 4, today.year - 3, today.year - 2,
                 today.year - 1, today.year):
        url = ("https://home.treasury.gov/resource-center/data-chart-center/interest-rates/"
               f"pages/xml?data=daily_treasury_yield_curve&field_tdr_date_value={year}")
        try:
            text = fetch_bytes(url, timeout=60,
                               headers={"Accept": "application/xml"}).decode("utf-8", errors="replace")
        except Exception as e:  # 單年失敗不整組停更
            print(f"殖利率 {year} 年抓取失敗跳過：{e}")
            continue
        for entry in text.split("<entry>")[1:]:
            dm = re.search(r"<d:NEW_DATE[^>]*>(\d{4}-\d{2}-\d{2})", entry)
            if not dm:
                continue
            vals = {}
            for key, _label, _yrs in TENORS:
                vm = re.search(rf"<d:{key}[^>]*>([\d.]+)</d:{key}>", entry)
                if vm:
                    vals[key] = float(vm.group(1))
            if vals:
                by_date[dm.group(1)] = vals
    if not by_date:
        raise ValueError("財政部殖利率曲線無資料")
    if len(by_date) < 100 and old.get("yieldCurve"):
        print("殖利率資料太短，保留舊曲線")
        return old["yieldCurve"]
    dates = sorted(by_date)
    latest_date = dates[-1]
    year_ago = max([d for d in dates
                    if d <= (date.fromisoformat(latest_date) - timedelta(days=365)).isoformat()],
                   default=dates[0])
    spread = [[d, round(by_date[d]["BC_10YEAR"] - by_date[d]["BC_2YEAR"], 3),
               by_date[d]["BC_10YEAR"], by_date[d]["BC_2YEAR"]]
              for d in dates
              if "BC_10YEAR" in by_date[d] and "BC_2YEAR" in by_date[d]][-750:]
    curve = {"date": latest_date, "yearAgoDate": year_ago,
             "tenors": [[label, yrs, by_date[latest_date].get(key),
                         by_date[year_ago].get(key)] for key, label, yrs in TENORS],
             "spreadHist": spread}
    print(f"殖利率曲線 {latest_date} 10年 {by_date[latest_date].get('BC_10YEAR')} "
          f"2年 {by_date[latest_date].get('BC_2YEAR')} 利差 {spread[-1][1] if spread else None}")
    return curve



def fetch_tw_leading(old):
    """國發會景氣指標（data.gov.tw 資料集6099 ZIP，月更新）。
    列：[年月,領先綜合,不含趨勢,外銷訂單動向,M1B百萬元,股價指數,受僱員工淨進入率%,
    建築物開工千㎡,名目半導體設備進口百萬元,燈號,分數,製造業營業氣候測驗點(ZIP未提供=None)]"""
    meta = json.loads(fetch_bytes("https://data.gov.tw/api/v2/rest/dataset/6099",
                                  timeout=40).decode("utf-8", errors="replace"))
    url = meta["result"]["distribution"][0]["resourceDownloadUrl"]
    z = zipfile.ZipFile(io.BytesIO(fetch_bytes(url, timeout=60)))
    def read_csv(name):
        text = z.read(name).decode("utf-8-sig", errors="replace")
        return list(csv.DictReader(io.StringIO(text)))
    comp = {r["Date"]: r for r in read_csv("領先指標構成項目.csv")}
    light = {r["Date"]: r for r in read_csv("景氣指標與燈號.csv")}
    def col(r, prefix):
        for k, v in r.items():
            if k.startswith(prefix):
                return num(v)
        return None
    rows = []
    for ym in sorted(set(comp) & set(light)):
        if len(ym) != 6 or not ym.isdigit():
            continue
        c, l = comp[ym], light[ym]
        rows.append([f"{ym[:4]}-{ym[4:]}",
                     col(l, "領先指標綜合指數"), col(l, "領先指標不含趨勢指數"),
                     col(c, "外銷訂單動向指數"), col(c, "貨幣總計數M1B"),
                     col(c, "股價指數"), col(c, "工業及服務業受僱員工淨進入率"),
                     col(c, "建築物開工樓地板面積"), col(c, "名目半導體設備進口"),
                     (l.get("景氣對策信號") or "").strip() or None,
                     col(l, "景氣對策信號綜合分數"), None])
    rows = [r for r in rows if r[1] is not None][-240:]
    if len(rows) < 24:
        raise ValueError(f"國發會領先指標筆數太少 {len(rows)}")
    print(f"台灣領先指標 {len(rows)} 筆，最新 {rows[-1]}")
    return rows


def fred_csv(code, start="2016-01-01"):
    """FRED 免金鑰 csv -> [[date,val]]；本機IP曾被tar pit，短逾時失敗保留舊值。"""
    url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={code}&cosd={start}"
    text = fetch_bytes(url, timeout=25, tries=2).decode("utf-8", errors="replace")
    rows = []
    for r in csv.reader(io.StringIO(text)):
        if len(r) >= 2 and len(r[0]) == 10 and r[0][4] == "-":
            v = num(r[1])
            if v is not None:
                rows.append([r[0], v])
    if len(rows) < 12:
        raise ValueError(f"FRED {code} 筆數太少 {len(rows)}")
    return rows[-240:]


def bls_hours():
    today = datetime.now(TAIPEI).date()
    url = ("https://api.bls.gov/publicAPI/v2/timeseries/data/CES3000000002"
           f"?startyear={today.year - 9}&endyear={today.year}")
    d = json.loads(fetch_bytes(url, timeout=40).decode("utf-8", errors="replace"))
    rows = []
    for r in d["Results"]["series"][0]["data"]:
        if r["period"].startswith("M") and r["period"] != "M13":
            v = num(r["value"])
            if v is not None:
                rows.append([f"{r['year']}-{r['period'][1:]}-01", v])
    rows.sort()
    if len(rows) < 24:
        raise ValueError("BLS 工時筆數太少")
    return rows


def michigan_ics():
    text = fetch_bytes("https://www.sca.isr.umich.edu/files/tbmics.csv",
                       timeout=40).decode("utf-8", errors="replace")
    months = {m: i + 1 for i, m in enumerate(
        ["January", "February", "March", "April", "May", "June", "July",
         "August", "September", "October", "November", "December"])}
    rows = []
    for r in csv.reader(io.StringIO(text)):
        if len(r) >= 3 and r[0] in months and r[1].isdigit():
            v = num(r[2])
            if v is not None:
                rows.append([f"{r[1]}-{months[r[0]]:02d}-01", v])
    rows.sort()
    if len(rows) < 24:
        raise ValueError("密大信心筆數太少")
    return rows[-240:]


def sp500_monthly():
    url = ("https://query2.finance.yahoo.com/v8/finance/chart/%5EGSPC"
           "?range=10y&interval=1mo")
    d = json.loads(fetch_bytes(url, timeout=40).decode("utf-8", errors="replace"))
    res = d["chart"]["result"][0]
    rows = []
    for t, c in zip(res["timestamp"], res["indicators"]["quote"][0]["close"]):
        if c:
            dt = datetime.fromtimestamp(t, timezone.utc)
            rows.append([dt.strftime("%Y-%m-01"), round(c, 2)])
    # 最後一筆為當月即時值，日期標當月
    if len(rows) < 24:
        raise ValueError("S&P500 筆數太少")
    return rows


def spread_10y_ff():
    """10年期公債殖利率月均（財政部）- 有效聯邦基金利率月均（紐約聯準）。"""
    today = datetime.now(TAIPEI).date()
    t10 = {}
    for year in range(today.year - 9, today.year + 1):
        url = ("https://home.treasury.gov/resource-center/data-chart-center/interest-rates/"
               f"pages/xml?data=daily_treasury_yield_curve&field_tdr_date_value={year}")
        try:
            text = fetch_bytes(url, timeout=60,
                               headers={"Accept": "application/xml"}).decode("utf-8", errors="replace")
        except Exception as e:  # noqa: BLE001
            print(f"利差財政部 {year} 失敗跳過：{e}")
            continue
        for entry in text.split("<entry>")[1:]:
            dm = re.search(r"<d:NEW_DATE[^>]*>(\d{4}-\d{2})-\d{2}", entry)
            vm = re.search(r"<d:BC_10YEAR[^>]*>([\d.]+)</d:BC_10YEAR>", entry)
            if dm and vm:
                t10.setdefault(dm.group(1), []).append(float(vm.group(1)))
    effr_url = ("https://markets.newyorkfed.org/api/rates/unsecured/effr/search.json"
                f"?startDate={today.year - 9}-01-01&endDate={today.isoformat()}")
    d = json.loads(fetch_bytes(effr_url, timeout=60).decode("utf-8", errors="replace"))
    ff = {}
    for r in d.get("refRates", []):
        ff.setdefault(r["effectiveDate"][:7], []).append(float(r["percentRate"]))
    rows = []
    for ym in sorted(set(t10) & set(ff)):
        rows.append([ym + "-01",
                     round(sum(t10[ym]) / len(t10[ym]) - sum(ff[ym]) / len(ff[ym]), 3)])
    if len(rows) < 24:
        raise ValueError(f"利差筆數太少 {len(rows)}")
    return rows



def fetch_yield_lines(old):
    """五線：EFFR + 美債3月/2年/10年/30年日殖利率（財政部XML+紐約聯準）。"""
    today = datetime.now(TAIPEI).date()
    treas = {}
    for year in range(today.year - 4, today.year + 1):
        url = ("https://home.treasury.gov/resource-center/data-chart-center/interest-rates/"
               f"pages/xml?data=daily_treasury_yield_curve&field_tdr_date_value={year}")
        try:
            text = fetch_bytes(url, timeout=60, headers={"Accept": "application/xml"}).decode("utf-8", errors="replace")
        except Exception as e:
            print(f"五線財政部 {year} 失敗跳過：{e}"); continue
        for entry in text.split("<entry>")[1:]:
            dm = re.search(r"<d:NEW_DATE[^>]*>(\d{4}-\d{2}-\d{2})", entry)
            if not dm: continue
            vals = []
            for tag in ("BC_3MONTH", "BC_2YEAR", "BC_10YEAR", "BC_30YEAR"):
                vm = re.search(rf"<d:{tag}[^>]*>([\d.]+)</d:{tag}>", entry)
                vals.append(float(vm.group(1)) if vm else None)
            if any(v is not None for v in vals):
                treas[dm.group(1)] = vals
    effr_url = ("https://markets.newyorkfed.org/api/rates/unsecured/effr/search.json"
                f"?startDate={today.year - 4}-01-01&endDate={today.isoformat()}")
    d = json.loads(fetch_bytes(effr_url, timeout=60).decode("utf-8", errors="replace"))
    effr = {r["effectiveDate"]: float(r["percentRate"]) for r in d.get("refRates", [])}
    rows, last_effr = [], None
    for date in sorted(treas):
        # EFFR 落後數日，往前找最近值
        cand = [v for k, v in effr.items() if k <= date]
        if cand: last_effr = effr[max(k for k in effr if k <= date)]
        rows.append([date, last_effr] + treas[date])
    rows = [r for r in rows if r[1] is not None]
    if len(rows) < 100:
        raise ValueError(f"五線筆數太少 {len(rows)}")
    print(f"五線 {len(rows)} 筆，最新 {rows[-1]}")
    return rows

def fetch_us_lei(old):
    """美國 LEI 10 項構成；ISM新訂單/領先信用指數無公開程式來源，留空顯示--。"""
    out = dict(old.get("usLeiItems") or {})
    jobs = (("hours", bls_hours),
            ("claims", lambda: fred_csv("IC4WSA")),
            ("ordersConsumer", lambda: fred_csv("ACOGNO")),
            ("ordersCapital", lambda: fred_csv("NEWORDER")),
            ("permits", lambda: fred_csv("PERMIT")),
            ("sp500", sp500_monthly),
            ("spread", spread_10y_ff),
            ("consumer", michigan_ics))
    for key, fn in jobs:
        try:
            out[key] = fn()
            print(f"美國LEI {key} {len(out[key])} 筆，最新 {out[key][-1]}")
        except Exception as e:  # noqa: BLE001 - 單項失敗保留舊值
            print(f"美國LEI {key} 失敗保留舊值：{e}")
            out.setdefault(key, [])
    out.setdefault("ism", [])
    out.setdefault("credit", [])
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--full", action="store_true", help="夜盤全量回抓近400天")
    args = ap.parse_args()
    old = {}
    if os.path.exists(OUT):
        try:
            with open(OUT, encoding="utf-8") as f:
                old = json.load(f)
        except Exception as e:  # noqa: BLE001
            print(f"舊 leading.json 讀取失敗，改全量重建：{e}")
    out = dict(old)
    errors = []
    for key, fn in (("adr", lambda: fetch_adr(old)),
                    ("night", lambda: fetch_night(old, args.full)),
                    ("options", lambda: fetch_options(old)),
                    ("copperGold", lambda: fetch_copper_gold(old)),
                    ("ewtDiv", lambda: fetch_ewt_div(old)),
                    ("hygLqd", lambda: fetch_ratio(old, "hygLqd", "HYG", "LQD")),
                    ("idxBars", lambda: fetch_idx_bars(old)),
                    ("yieldCurve", lambda: fetch_yield_curve(old)),
                    ("twLeading", lambda: fetch_tw_leading(old)),
                    ("usLeiItems", lambda: fetch_us_lei(old)),
                    ("yieldLines", lambda: fetch_yield_lines(old))):
        try:
            val = fn()
            if key == "adr":
                out["adr"], out["tsmHist"] = val
            elif key == "options":
                out["options"], out["optHist"] = val
            elif val:
                out[key] = val
        except Exception as e:  # noqa: BLE001 - 單項失敗保留舊資料
            errors.append(f"{key}: {e}")
            print(f"{key} 抓取失敗，保留舊資料：{e}")
    if not out.get("adr") and not out.get("night"):
        print("主要資料皆無，保留舊檔不覆寫")
        raise SystemExit(1)
    if len(errors) < 10:  # 全失敗不更新updated，避免假裝剛更新
        out["updated"] = datetime.now(TAIPEI).isoformat(timespec="seconds")
    out["source"] = ("ADR/匯率/銅/金：Yahoo Finance 日線；夜盤/選擇權未平倉：期交所；"
                     "殖利率曲線：美國財政部每日殖利率曲線；台灣領先指標：國發會開放資料；美國LEI構成：BLS/FRED/Yahoo/密大/紐約聯準")
    out["errors"] = errors
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"))
    print("完成", out.get("updated"), "錯誤", errors)
    if len(errors)>=10: raise SystemExit(1)


if __name__ == "__main__":
    main()
