#!/usr/bin/env python3
"""當日盤中走勢（5分線）全市場預抓：Yahoo chart，存 data/intraday.json.gz
前端自選股走勢小圖讀此檔（Yahoo 擋瀏覽器跨網域，故排程預抓）。
用法：python3 fetch_intraday.py [--codes 2330,2645] [--interval 0.4]
"""
import argparse, datetime, gzip, json, pathlib, time
import requests
ROOT = pathlib.Path(__file__).resolve().parent
H = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}

def fetch(code, market):
    suffix = ".TW" if market == "上市" else ".TWO"
    url = f"https://query2.finance.yahoo.com/v8/finance/chart/{code}{suffix}?interval=5m&range=1d"
    r = requests.get(url, headers=H, timeout=20)
    if r.status_code != 200:
        return None
    res = r.json()["chart"]["result"][0]
    q = res["indicators"]["quote"][0]
    pairs = [(round(c, 2), int(v or 0)) for c, v in zip(q["close"], q.get("volume") or []) if c is not None]
    closes = [c for c, v in pairs]
    if len(closes) < 2:
        return None
    return {"prev": res["meta"].get("chartPreviousClose"), "c": closes, "v": [v for c, v in pairs]}

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--codes")
    ap.add_argument("--interval", type=float, default=0.4)
    args = ap.parse_args()
    _sp = ROOT / "data/screen.json"
    screen = json.loads(_sp.read_text()) if _sp.exists() else json.loads(gzip.open(str(_sp)+".gz","rt",encoding="utf-8").read())
    stocks = screen["stocks"]
    if args.codes:
        want = set(args.codes.split(","))
        stocks = [s for s in stocks if s["code"] in want]
    out, ok, err = {}, 0, 0
    for i, s in enumerate(stocks):
        try:
            d = fetch(s["code"], s["market"])
            if d:
                out[s["code"]] = d; ok += 1
        except Exception as e:  # noqa: BLE001
            err += 1; print("ERR", s["code"], e, flush=True)
        if i % 200 == 0:
            print(f"progress {i}/{len(stocks)} ok={ok} err={err}", flush=True)
        time.sleep(args.interval)
    today = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).date().isoformat()
    payload = {"date": today, "stocks": out}
    with gzip.open(ROOT / "data/intraday.json.gz", "wt") as f:
        json.dump(payload, f, separators=(",", ":"))
    print(f"完成 ok={ok} err={err}")

if __name__ == "__main__":
    main()
