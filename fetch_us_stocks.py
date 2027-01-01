#!/usr/bin/env python3
"""美股行情下方科技股/台股ADR清單 -> data/us_stocks.json（Yahoo日線近3個月）。"""
import datetime as dt
import json
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent
TECH = [
    ("AAPL","蘋果"),("ADBE","Adobe"),("ADI","亞德諾"),("AMAT","應用材料"),("AMD","超微半導體"),
    ("AMGN","安進"),("AMZN","亞馬遜"),("ASML","艾司摩爾控股"),("AVGO","博通"),("BABA","阿里巴巴集團"),
    ("BIDU","百度"),("BILI","Bilibili"),("CHTR","Charter Communications"),("CMCSA","康卡斯特"),
    ("CRM","Salesforce"),("CRUS","凌雲邏輯"),("CSCO","思科系統"),("DXC","DXC Technology"),
    ("GILD","吉利德科學"),("GLW","康寧"),("GOOGL","Alphabet"),("HPE","慧與科技"),("HPQ","惠普"),
    ("IBM","國際商業機器"),("INTC","英特爾"),("IQ","iQIYI"),("JD","京東"),("JKS","Jinko"),
    ("KLAC","科磊"),("KLIC","Kulicke and Soffa"),("LRCX","科林研發"),("LSCC","萊迪思半導體"),
    ("META","Meta"),("MRVL","邁威爾科技"),("MSFT","微軟"),("MU","美光科技"),("NCTY","第九城市"),
    ("NFLX","Netflix"),("NTAP","網路設備"),("NTES","網易"),("NVDA","輝達"),("ORCL","甲骨文"),
    ("PDD","PDD"),("PYPL","PayPal"),("QCOM","高通"),("SWKS","思佳訊半導體"),("T","AT&T"),
    ("TSLA","特斯拉"),("TXN","德州儀器"),("VIPS","唯品會控股"),("VZ","威遜通訊"),("WB","微博"),
]
ADR = [
    ("APWC","亞太電線電纜"),("ASX","日月光"),("CHT","中華電信"),("GIGM","和信超媒體"),
    ("HIMX","奇景"),("IMOS","南茂科技"),("LEDS","SemiLEDS"),("SIMO","慧榮"),
    ("TSM","台積電"),("UMC","聯電"),
]

def fetch(item):
    code, name = item
    url = f"https://query2.finance.yahoo.com/v8/finance/chart/{code}?range=5y&interval=1d"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            d = json.load(r)
        res = d["chart"]["result"][0]
        q = res["indicators"]["quote"][0]
        ts = res["timestamp"]
        # 開高低缺值/0寫None不用收盤冒充，量缺值/0寫None（不做假資料）
        bars = [[dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime("%Y-%m-%d"),
                 round(o,2) if o else None, round(h,2) if h else None,
                 round(l,2) if l else None, round(c,2),
                 int(v) if v else None]
                for t,o,h,l,c,v in zip(ts,q["open"],q["high"],q["low"],q["close"],q["volume"])
                if c]
        closes = [b[4] for b in bars]
        if len(closes) < 2:
            return None
        price, prev = closes[-1], closes[-2]
        return {"code": code, "name": name, "price": round(price, 2),
                "chg": round(price - prev, 2), "chgPct": round((price/prev - 1) * 100, 2),
                "bars": bars,
                "exchange": res["meta"].get("fullExchangeName",""),
                "hi52": res["meta"].get("fiftyTwoWeekHigh"),
                "lo52": res["meta"].get("fiftyTwoWeekLow")}
    except Exception as e:
        print(code, "失敗", e)
        return None

def main():
    out = {}
    for key, lst in (("tech", TECH), ("adr", ADR)):
        with ThreadPoolExecutor(max_workers=8) as ex:
            rows = [r for r in ex.map(fetch, lst) if r]
        rows.sort(key=lambda r: r["code"])
        out[key] = rows
        print(key, len(rows), "/", len(lst))
    if len(out["tech"]) < 30 or len(out["adr"]) < 5:
        print("資料不完整，保留舊檔不覆寫")
        return
    out["updated"] = dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).strftime("%Y-%m-%d %H:%M")
    (ROOT / "data" / "us_stocks.json").write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    print("完成", out["updated"])

if __name__ == "__main__":
    main()
