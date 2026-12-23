#!/usr/bin/env python3
"""ETF精選：證交所ETF清單 + Yahoo股價/配息，算年殖利率、年化報酬、配息頻率、成立年數。
年殖利率 = 近12個月配息合計 / 最新收盤；年化報酬 = 上市以來股價年化漲幅（未含配息再投入）。
輸出 data/etf.json。"""
import datetime as dt
import json
import pathlib
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor

BASE = pathlib.Path(__file__).resolve().parent
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}


def get_json(url, timeout=30, tries=3):
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8", "ignore"))
        except Exception:
            if i == tries - 1:
                return None
            time.sleep(1.5 * (i + 1))
    return None


def etf_list():
    out, seen = [], set()
    # 上市：證交所ETF清單
    j = get_json("https://www.twse.com.tw/rwd/zh/ETF/list?response=json")
    for r in (j or {}).get("data") or []:
        code, name = r[1].strip(), r[2].strip()
        if code in seen:
            continue
        seen.add(code)
        kind = "債券型" if code.endswith(("B", "D")) else "股票型"
        idx = (r[4] or "").strip() if len(r) > 4 else ""
        out.append({"code": code, "name": name, "kind": kind, "suffix": ".TW",
                    "indexName": idx or None})
    # 上櫃：櫃買每日行情中00開頭證券（多為債券ETF）
    j = get_json("https://www.tpex.org.tw/www/zh-tw/afterTrading/dailyQuotes?response=json", tries=5)
    for t in (j or {}).get("tables", []):
        for row in t.get("data") or []:
            code = str(row[0]).strip()
            if not code.startswith("00") or code in seen:
                continue
            seen.add(code)
            kind = "債券型" if code.endswith(("B", "D")) else "股票型"
            out.append({"code": code, "name": str(row[1]).strip(),
                        "kind": kind, "suffix": ".TWO"})
    return out


def fetch_one(etf):
    sym = etf["code"] + etf.get("suffix", ".TW")
    j = get_json(f"https://query2.finance.yahoo.com/v8/finance/chart/{sym}"
                 "?range=max&interval=1mo&events=div")
    try:
        res = j["chart"]["result"][0]
        ts = res["timestamp"]
        closes = res["indicators"]["quote"][0]["close"]
        pairs = [(t, c) for t, c in zip(ts, closes) if c]
        if len(pairs) < 2:
            return None
        first_t, first_c = pairs[0]
        last_t, last_c = pairs[-1]
        years = (last_t - first_t) / (365.25 * 86400)
        cagr = ((last_c / first_c) ** (1 / years) - 1) * 100 if years > 0.3 else None
        divs = (res.get("events") or {}).get("dividends") or {}
        now = time.time()
        last_year = [v["amount"] for v in divs.values() if v["date"] > now - 365.25 * 86400]
        yield12 = sum(last_year) / last_c * 100 if last_year else 0.0
        n = len(last_year)
        freq = ("月配" if n >= 10 else "季配" if n >= 3 else
                "半年配" if n == 2 else "年配" if n == 1 else "不配息")
        meta = res.get("meta") or {}
        price = meta.get("regularMarketPrice") or last_c
        prev = meta.get("chartPreviousClose") or meta.get("previousClose")
        chg_pct = (price / prev - 1) * 100 if prev else None
        bars = []
        try:
            jd = get_json(f"https://query2.finance.yahoo.com/v8/finance/chart/{sym}?range=5y&interval=1d")
            rd = jd["chart"]["result"][0]; q = rd["indicators"]["quote"][0]
            for t, o, h, l, c, v in zip(rd["timestamp"], q["open"], q["high"], q["low"], q["close"], q["volume"]):
                if None in (o, h, l, c):
                    continue
                bars.append([dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime("%Y-%m-%d"),
                             round(o, 2), round(h, 2), round(l, 2), round(c, 2), int((v or 0) / 1000)])
            bars = bars[-750:]
        except Exception:
            bars = []
        div_list = sorted([[dt.datetime.fromtimestamp(v["date"], dt.timezone.utc).strftime("%Y-%m-%d"), round(v["amount"], 3)] for v in divs.values()])
        return {**etf, "divs": div_list, "bars": bars, "price": round(price, 2),
                "chgPct": round(chg_pct, 2) if chg_pct is not None else None,
                "yield12": round(yield12, 2), "freq": freq,
                "cagr": round(cagr, 1) if cagr is not None else None,
                "years": round(years, 1),
                "hist": [[dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime("%Y-%m"), round(c, 2)]
                         for t, c in pairs[-61:]]}
    except Exception:
        return None


def main():
    etfs = etf_list()
    print("ETF清單", len(etfs), flush=True)
    if len(etfs) < 300:
        print("清單不完整（上櫃抓取失敗），保留舊檔不覆寫"); return
    with ThreadPoolExecutor(max_workers=6) as ex:
        rows = [r for r in ex.map(fetch_one, etfs) if r]
    # 保留舊欄位（holdings/chip/expense/holders/divPay/listDate/units/indexName 等；indexName由fetch_etf_index.py補）
    try:
        old = {r["code"]: r for r in json.loads(
            (BASE / "data" / "etf.json").read_text())["rows"]}
    except Exception:
        old = {}
    for r in rows:
        for k, v in (old.get(r["code"]) or {}).items():
            r.setdefault(k, v)
    rows.sort(key=lambda r: -r["yield12"])
    out = {"updated": dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).strftime("%Y-%m-%d %H:%M"),
           "rows": rows}
    (BASE / "data" / "etf.json").write_text(json.dumps(out, ensure_ascii=False))
    print("完成", len(rows), "檔，殖利率前三：",
          [(r["code"], r["yield12"]) for r in rows[:3]])


if __name__ == "__main__":
    main()
