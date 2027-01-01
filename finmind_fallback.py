#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""期交所 403 時的免費備援：FinMind 公開 API（2027-01-01 實測）。
金鑰由環境變數 FINMIND_TOKEN 讀取（GitHub Secrets 注入，免費註冊額度
600次/小時；無金鑰退回免金鑰300次/小時）。金鑰不寫入程式碼、不印出。

實測對照（與既有官方資料逐值一致）：
  TaiwanFuturesDaily TX 2026-12-24 一般/盤後近月開高低收量 = indices/leading 既有值
  TaiwanOptionDaily TXO 2026-12-24 一般時段 Put/Call 未平倉合計 = 57700/96253（59.95%）
  TaiwanOptionDaily TXO 2026-12-23 近月最大未平倉履約價 = leading 既有值
  TaiwanFuturesDaily MTX/TMF 2026-12-24 總未平倉 = market 既有值
  TaiwanFuturesInstitutionalInvestors TX 2026-12-24 = market futInst 既有值
注意：
  - TaiwanOptionInstitutionalInvestors TXO 與官方 optContracts 合計略有差異
    （2026-12-24 自營商等欄位不同，疑週選涵蓋範圍不同），僅作備援並在
    呼叫端錯誤/來源註記揭露；官方 OpenAPI 有值時以官方為準。
  - 大額交易人 TaiwanFuturesOpenInterestLargeTraders 為 FinMind Backer
    付費資料集，免費金鑰回 400，無免費備援（fetch_large_trader 保留舊值重試）。
  - 抓不到就 raise，呼叫端保留最後真實日期，不補假點（使用者定版：不做假資料）。
  - 開高低為 0/缺值寫 None，不用收盤冒充；量為 0/缺值寫 None。
"""
import json
import os
import time
import urllib.parse
import urllib.request
from datetime import timedelta

API = "https://api.finmindtrade.com/api/v4/data"
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) stock-info-station/1.0"}


def _headers():
    h = dict(UA)
    token = os.environ.get("FINMIND_TOKEN", "").strip()
    if token:
        h["Authorization"] = f"Bearer {token}"
    return h
IDENT = {"外資": "foreign", "投信": "trust", "自營商": "dealer"}


def _get(dataset, data_id, start, end):
    q = urllib.parse.urlencode({
        "dataset": dataset, "data_id": data_id,
        "start_date": start.isoformat(), "end_date": end.isoformat()})
    last = None
    for i in range(3):
        try:
            req = urllib.request.Request(f"{API}?{q}", headers=_headers())
            with urllib.request.urlopen(req, timeout=90) as r:
                d = json.loads(r.read().decode("utf-8", errors="replace"))
            if d.get("status") != 200:
                raise ValueError(f"FinMind {dataset} status={d.get('status')} {d.get('msg')}")
            return d.get("data") or []
        except Exception as e:  # noqa: BLE001 - 記錄後重試
            last = e
            if i < 2:
                time.sleep(2 * (i + 1))
    raise last


def finmind(dataset, data_id, start, end, chunk_days=31):
    """分段抓取（選擇權日資料量大，用較小 chunk_days）。"""
    rows, cur = [], start
    while cur <= end:
        seg_end = min(cur + timedelta(days=chunk_days - 1), end)
        rows.extend(_get(dataset, data_id, cur, seg_end))
        cur = seg_end + timedelta(days=1)
        if cur <= end:
            time.sleep(0.5)
    return rows


def _ohl(v):
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    return v if v > 0 else None


def _vol(v):
    try:
        v = int(float(v))
    except (TypeError, ValueError):
        return None
    return v if v > 0 else None


def futures_near_bars(code, start, end, session="position"):
    """近月連續日K {date: [date,o,h,l,c,vol]}；session=position 一般/after_market 盤後。"""
    by_date = {}
    for r in finmind("TaiwanFuturesDaily", code, start, end):
        month = str(r.get("contract_date", "")).strip()
        if r.get("trading_session") != session or not month.isdigit():
            continue
        close = _ohl(r.get("close"))
        if close is None:
            continue
        dt = r["date"]
        prev = by_date.get(dt)
        if prev is None or month < prev[0]:
            by_date[dt] = (month, [dt, _ohl(r.get("open")), _ohl(r.get("max")),
                                   _ohl(r.get("min")), close, _vol(r.get("volume"))])
    if not by_date:
        raise ValueError(f"FinMind {code} {session} 無近月資料")
    return {dt: row for dt, (_, row) in by_date.items()}


def futures_night(code, start, end):
    """盤後（夜盤）近月 {date: {date,month,open,high,low,close,vol}}。"""
    by_date = {}
    for r in finmind("TaiwanFuturesDaily", code, start, end):
        month = str(r.get("contract_date", "")).strip()
        if r.get("trading_session") != "after_market" or not month.isdigit():
            continue
        close = _ohl(r.get("close"))
        if close is None:
            continue
        dt = r["date"]
        prev = by_date.get(dt)
        if prev is None or month < prev[0]:
            by_date[dt] = (month, {"date": dt, "month": month,
                                   "open": _ohl(r.get("open")), "high": _ohl(r.get("max")),
                                   "low": _ohl(r.get("min")), "close": close,
                                   "vol": _vol(r.get("volume"))})
    if not by_date:
        raise ValueError(f"FinMind {code} 盤後無資料")
    return {dt: row for dt, (_, row) in by_date.items()}


def futures_total_oi(code, start, end):
    """一般時段總未平倉 {date: 合計}（排除價差契約）。"""
    by_date = {}
    for r in finmind("TaiwanFuturesDaily", code, start, end):
        if r.get("trading_session") != "position" or "/" in str(r.get("contract_date", "")):
            continue
        oi = r.get("open_interest")
        if oi is None:
            continue
        by_date[r["date"]] = by_date.get(r["date"], 0) + oi
    if not by_date:
        raise ValueError(f"FinMind {code} 無總未平倉")
    return by_date


def _inst_row(long_vol, short_vol, long_amt, short_amt, oi_long, oi_short):
    # 金額單位千元 -> 百萬元（與官方 fetch_inst 一致）
    amt = None
    if long_amt is not None and short_amt is not None:
        amt = round((long_amt - short_amt) / 1000)
    return {
        "tradeNet": (long_vol - short_vol)
                    if long_vol is not None and short_vol is not None else None,
        "amountNet": amt,
        "oiLong": oi_long, "oiShort": oi_short,
        "oiNet": (oi_long - oi_short)
                 if oi_long is not None and oi_short is not None else None,
    }


def futures_inst(code, start, end):
    """期貨三大法人 {date: {foreign/trust/dealer: {...}}}。"""
    by_date = {}
    for r in finmind("TaiwanFuturesInstitutionalInvestors", code, start, end):
        key = IDENT.get(str(r.get("institutional_investors", "")).strip())
        if not key:
            continue
        by_date.setdefault(r["date"], {})[key] = _inst_row(
            r.get("long_deal_volume"), r.get("short_deal_volume"),
            r.get("long_deal_amount"), r.get("short_deal_amount"),
            r.get("long_open_interest_balance_volume"),
            r.get("short_open_interest_balance_volume"))
    by_date = {d: v for d, v in by_date.items() if len(v) == 3}
    if not by_date:
        raise ValueError(f"FinMind {code} 三大法人無資料")
    return by_date


def options_inst(code, start, end):
    """選擇權三大法人（買權+賣權合計）{date: {foreign/trust/dealer: {...}}}。"""
    agg = {}
    for r in finmind("TaiwanOptionInstitutionalInvestors", code, start, end):
        key = IDENT.get(str(r.get("institutional_investors", "")).strip())
        if not key:
            continue
        a = agg.setdefault((r["date"], key), [0, 0, 0, 0, 0, 0])
        vals = [r.get("long_deal_volume"), r.get("short_deal_volume"),
                r.get("long_deal_amount"), r.get("short_deal_amount"),
                r.get("long_open_interest_balance_volume"),
                r.get("short_open_interest_balance_volume")]
        for i, v in enumerate(vals):
            a[i] += v or 0
    by_date = {}
    for (dt, key), a in agg.items():
        by_date.setdefault(dt, {})[key] = _inst_row(*a)
    by_date = {d: v for d, v in by_date.items() if len(v) == 3}
    if not by_date:
        raise ValueError(f"FinMind {code} 選擇權三大法人無資料")
    return by_date


def putcall(start, end):
    """Put/Call 未平倉 {date: {pcRaw,pcMacro,putOI,callOI}}（一般時段全月份合計）。"""
    agg = {}
    for r in finmind("TaiwanOptionDaily", "TXO", start, end, chunk_days=7):
        if r.get("trading_session") != "position":
            continue
        oi = r.get("open_interest") or 0
        a = agg.setdefault(r["date"], {"put": 0, "call": 0})
        if r.get("call_put") in a:
            a[r["call_put"]] += oi
    out = {}
    for dt, a in agg.items():
        if a["call"] > 0:
            raw = round(a["put"] / a["call"] * 100, 2)
            out[dt] = {"pcRaw": raw, "pcMacro": round(raw - 100, 2),
                       "putOI": int(a["put"]), "callOI": int(a["call"])}
    if not out:
        raise ValueError("FinMind TXO Put/Call 無資料")
    return out


def options_max_oi(start, end):
    """近月月選最大未平倉：回傳 (latest dict, hist {date: row})。"""
    per_day = {}
    for r in finmind("TaiwanOptionDaily", "TXO", start, end, chunk_days=7):
        month = str(r.get("contract_date", "")).strip()
        if (r.get("trading_session") != "position"
                or not (len(month) == 6 and month.isdigit())):
            continue
        oi = r.get("open_interest") or 0
        strike = r.get("strike_price")
        if not oi or not strike:
            continue
        per_day.setdefault(r["date"], []).append(
            (month, float(strike), r.get("call_put"), int(oi)))
    hist, latest = {}, None
    for dt in sorted(per_day):
        cand = per_day[dt]
        month = min(c[0] for c in cand)
        calls, puts = {}, {}
        for m, strike, kind, oi in cand:
            if m != month:
                continue
            tgt = calls if kind == "call" else puts
            tgt[strike] = tgt.get(strike, 0) + oi
        if not calls or not puts:
            continue
        max_call = max(calls.items(), key=lambda x: x[1])
        max_put = max(puts.items(), key=lambda x: x[1])
        hist[dt] = {"date": dt, "month": month,
                    "callStrike": max_call[0], "callOI": max_call[1],
                    "putStrike": max_put[0], "putOI": max_put[1]}
        strikes = sorted(set(calls) | set(puts))
        latest = {**hist[dt],
                  "strikes": [[x, calls.get(x, 0), puts.get(x, 0)] for x in strikes]}
    if not hist:
        raise ValueError("FinMind TXO 最大未平倉無資料")
    return latest, hist
