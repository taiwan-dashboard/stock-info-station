#!/usr/bin/env python3
"""大盤本益比河流圖資料：加權指數月收盤 + 大盤本益比 + 指數EPS，近5年月資料。

來源（證交所官方）：
- 指數月收盤：FMTQIK 市場成交資訊（每月最後交易日發行量加權股價指數）
- 大盤本益比：BWIBBU_d 個股日本益比表，以市值加權推算
  市場本益比 = Σ市值 / Σ(市值/個股本益比)，僅計本益比>0 者；
  市值 = 收盤價 × 股本/10（股本取 data/stocks.json 現行值，歷史月份為近似權重）。
  證交所官網已無大盤本益比彙總頁，此為官方個股資料推算；
  核對 2026-12-18：自算 18.20，Muse 本益比空間大盤值 18.21，一致。
- 指數EPS = 指數收盤 / 大盤本益比（河流帶 = EPS × 倍數）。

輸出 data/market_pe.json：{meta:{updated,source,note}, rows:[[ym,close,pe,eps],...]}
增量：已抓月份不重抓，僅最新月每次刷新（月未結束時收盤會變）。
用法：python3 fetch_market_pe.py [--months 61]
"""
import argparse, datetime, json, pathlib, time
import requests

ROOT = pathlib.Path(__file__).resolve().parent
OUT = ROOT / "data/market_pe.json"
H = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
S = requests.Session(); S.headers.update(H)

def get_json(url):
    for attempt in range(3):
        try:
            r = S.get(url, timeout=40)
            if r.status_code == 200:
                return r.json()
        except Exception:
            pass
        time.sleep(2 + attempt * 3)
    return None

def month_last_trading_day(ym):
    """FMTQIK 該月資料最後一列：回傳 (YYYYMMDD, 指數收盤)"""
    y, m = ym.split("-")
    d = get_json(f"https://www.twse.com.tw/rwd/zh/afterTrading/FMTQIK?date={y}{m}01&response=json")
    rows = (d or {}).get("data") or []
    if not rows:
        return None
    last = rows[-1]  # [日期(民國), 成交股數, 成交金額, 成交筆數, 指數, 漲跌]
    roc = last[0].split("/")
    date = f"{int(roc[0]) + 1911}{roc[1]}{roc[2]}"
    close = float(str(last[4]).replace(",", ""))
    return date, close

def market_pe(date, capital):
    """BWIBBU_d 市值加權市場本益比"""
    d = get_json(f"https://www.twse.com.tw/rwd/zh/afterTrading/BWIBBU_d?date={date}&selectType=ALL&response=json")
    num = den = 0.0; n = 0
    for row in (d or {}).get("data") or []:
        try:
            price = float(str(row[2]).replace(",", ""))
            pe = float(str(row[5]).replace(",", ""))
        except (ValueError, IndexError):
            continue
        cap = capital.get(row[0])
        if not cap or pe <= 0:
            continue
        mv = price * cap  # 市值比例量（股本億/面額10 為共同倍數，約分消去）
        num += mv; den += mv / pe; n += 1
    return (round(num / den, 2), n) if den else (None, 0)

def month_list(months):
    today = datetime.date.today()
    out = []
    y, m = today.year, today.month
    for _ in range(months):
        out.append(f"{y:04d}-{m:02d}")
        m -= 1
        if m == 0:
            y -= 1; m = 12
    return list(reversed(out))

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--months", type=int, default=61)
    args = ap.parse_args()

    stocks = json.loads((ROOT / "data/stocks.json").read_text())
    capital = {s["code"]: s.get("capital") for s in stocks["stocks"]}
    existing = {}
    if OUT.exists():
        try:
            existing = {r[0]: r for r in json.loads(OUT.read_text()).get("rows", [])}
        except Exception:
            existing = {}

    yms = month_list(args.months)
    rows = []
    for i, ym in enumerate(yms):
        is_latest = i == len(yms) - 1
        if ym in existing and not is_latest:
            rows.append(existing[ym]); continue
        got = month_last_trading_day(ym)
        time.sleep(1)
        if not got:
            print(ym, "無指數資料，跳過", flush=True)
            if ym in existing: rows.append(existing[ym])
            continue
        date, close = got
        pe, n = market_pe(date, capital)
        time.sleep(1)
        if pe is None:
            print(ym, date, "本益比抓不到，跳過", flush=True)
            if ym in existing: rows.append(existing[ym])
            continue
        eps = round(close / pe, 2)
        rows.append([ym, close, pe, eps])
        print(ym, date, "收盤", close, "大盤本益比", pe, f"({n}家)", "指數EPS", eps, flush=True)

    rows.sort(key=lambda r: r[0])
    # 週收盤白線：FMTQIK 每月日資料聚合每週最後交易日收盤，近5年畫滿
    weekly = {}
    if OUT.exists():
        try:
            for d, c in json.loads(OUT.read_text()).get("weekly", []):
                dd = datetime.date.fromisoformat(d)
                monday = dd - datetime.timedelta(days=dd.weekday())
                weekly[monday.isoformat()] = [d, c]
        except Exception:
            pass
    latest_ym = yms[-1]
    for ym in yms:
        if any(d.startswith(ym) for d in weekly) and ym != latest_ym:
            continue
        y, m = ym.split("-")
        d = get_json(f"https://www.twse.com.tw/rwd/zh/afterTrading/FMTQIK?date={y}{m}01&response=json")
        time.sleep(1)
        for row in (d or {}).get("data") or []:
            try:
                roc = row[0].split("/")
                date = datetime.date(int(roc[0]) + 1911, int(roc[1]), int(roc[2]))
                close = float(str(row[4]).replace(",", ""))
            except Exception:
                continue
            monday = date - datetime.timedelta(days=date.weekday())
            weekly[monday.isoformat()] = [date.isoformat(), close]
    weekly_rows = sorted([v for v in weekly.values() if isinstance(v, list)])
    print("週收盤", len(weekly_rows), "筆", weekly_rows[0] if weekly_rows else None, "→", weekly_rows[-1] if weekly_rows else None)
    out = {
        "meta": {
            "updated": datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
            "source": "證交所 FMTQIK（指數月收盤）+ BWIBBU_d 個股本益比市值加權推算",
            "note": "每月最後交易日；指數EPS=指數/本益比；市值權重用現行股本近似；僅計本益比>0公司",
        },
        "rows": rows,
        "weekly": weekly_rows,
    }
    OUT.write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")))
    print("完成", len(rows), "筆", rows[0] if rows else None, "→", rows[-1] if rows else None)

if __name__ == "__main__":
    main()
