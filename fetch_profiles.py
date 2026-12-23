#!/usr/bin/env python3
"""台股公司簡介：證交所/櫃買中心 OpenAPI 公司基本資料 t187ap03。
上市 https://openapi.twse.com.tw/v1/opendata/t187ap03_L
上櫃 https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap03_O
興櫃 https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap03_R
產業別名稱以 data/stocks.json 的 industry 對照（OpenAPI 只給代碼）。
經營項目抓 MOPS t05st03 主要經營業務（只補缺）；估值抓證交所 BWIBBU_ALL/櫃買 peratio。
輸出 data/profiles.json：{code:{name,market,industry,founded,listed,capitalYi,
chairman,gm,address,url,phone,spokesman}}，抓不到的市場保留舊資料。
"""
import json, os, re, html, subprocess, time, urllib.request, concurrent.futures

BASE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(BASE, "data", "profiles.json")

def get_json(url, tries=4):
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=40) as r:
                raw = r.read()
            return json.loads(raw.decode("utf-8"))
        except Exception as e:
            print("抓取失敗", url, e, flush=True)
            # 櫃買端點常截斷傳輸：搶救已收到的完整物件
            partial = getattr(e, "partial", None)
            if partial:
                text = partial.decode("utf-8", "ignore")
                cut = text.rfind("},")
                if cut > 0:
                    try:
                        salvaged = json.loads(text[:cut + 1] + "]")
                        print("搶救部分資料", len(salvaged), "筆", flush=True)
                        return salvaged
                    except Exception:
                        pass
            time.sleep(5 * (i + 1))
    return None

def fmt_date(s):
    s = (s or "").strip()
    return f"{s[:4]}/{s[4:6]}/{s[6:8]}" if len(s) == 8 and s.isdigit() else s

def clean(s):
    return (s or "").strip().strip("－-").strip()

def main():
    industry = {}
    try:
        stocks = json.load(open(os.path.join(BASE, "data", "stocks.json"), encoding="utf-8"))
        industry = {s["code"]: s.get("industry", "") for s in stocks.get("stocks", [])}
    except Exception as e:
        print("stocks.json 讀取失敗", e)
    old = {}
    if os.path.exists(OUT):
        try:
            old = json.load(open(OUT, encoding="utf-8")).get("profiles", {})
        except Exception:
            old = {}
    profiles = dict(old)
    counts = {}
    # 上市（中文欄位）
    data = get_json("https://openapi.twse.com.tw/v1/opendata/t187ap03_L")
    if data:
        counts["上市"] = len(data)
        for r in data:
            code = clean(r.get("公司代號"))
            if not code:
                continue
            cap = float(r.get("實收資本額") or 0) / 1e8
            profiles[code] = {
                "name": clean(r.get("公司名稱")), "market": "上市",
                "industry": industry.get(code, ""),
                "founded": fmt_date(r.get("成立日期")), "listed": fmt_date(r.get("上市日期")),
                "capitalYi": round(cap, 2),
                "chairman": clean(r.get("董事長")), "gm": clean(r.get("總經理")),
                "address": clean(r.get("住址")), "url": clean(r.get("網址")),
                "phone": clean(r.get("總機電話")), "spokesman": clean(r.get("發言人")),
            }
    # 上櫃/興櫃（英文欄位）
    for market, url in [("上櫃", "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap03_O"),
                        ("興櫃", "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap03_R")]:
        data = get_json(url)
        if data:
            counts[market] = len(data)
            for r in data:
                code = clean(r.get("SecuritiesCompanyCode"))
                if not code:
                    continue
                try:
                    cap = float(str(r.get("Paidin.Capital.NTDollars") or 0).replace(",", "")) / 1e8
                except ValueError:
                    cap = 0
                profiles[code] = {
                    "name": clean(r.get("CompanyName")), "market": market,
                    "industry": industry.get(code, ""),
                    "founded": fmt_date(r.get("DateOfIncorporation")),
                    "listed": fmt_date(r.get("DateOfListing")),
                    "capitalYi": round(cap, 2),
                    "chairman": clean(r.get("Chairman")), "gm": clean(r.get("GeneralManager")),
                    "address": clean(r.get("Address")), "url": clean(r.get("WebAddress")),
                    "phone": clean(r.get("Telephone")), "spokesman": clean(r.get("Spokesman")),
                }
    # 保留舊的經營項目/股數，估值每班重抓
    for code, pr in profiles.items():
        o = old.get(code, {})
        for k in ("business", "shares"):
            if o.get(k) and not pr.get(k):
                pr[k] = o[k]
    # 發行股數（市值用）：issued_shares.json
    try:
        iss = json.load(open(os.path.join(BASE, "data", "issued_shares.json"), encoding="utf-8"))
        for code, sh in iss.items():
            if code in profiles and isinstance(sh, (int, float)) and sh > 0:
                profiles[code]["shares"] = int(sh)
    except Exception as e:
        print("issued_shares 讀取失敗", e)
    # 經營項目：MOPS 公司基本資料主要經營業務，只補缺的（避免每班抓2374頁）
    missing = [c for c, pr in profiles.items() if not pr.get("business")]
    if missing:
        def fetch_business(code):
            for _ in range(2):
                try:
                    req = urllib.request.Request(
                        f"https://mopsov.twse.com.tw/mops/web/t05st03?step=1&firstin=1&co_id={code}",
                        headers={"User-Agent": "Mozilla/5.0"})
                    page = urllib.request.urlopen(req, timeout=20).read().decode("utf-8", "ignore")
                    i = page.find("主要經營業務")
                    if i < 0:
                        return code, None
                    seg = re.sub(r"\s+", " ", html.unescape(re.sub("<[^>]+>", " ", page[i:i+2500])))
                    m = re.match(r"主要經營業務\s*(.*?)\s*公司成立日期", seg)
                    return code, (m.group(1).strip() if m else None)
                except Exception:
                    pass
            return code, None
        got = 0
        with concurrent.futures.ThreadPoolExecutor(max_workers=10) as ex:
            for code, b in ex.map(fetch_business, missing):
                if b:
                    profiles[code]["business"] = b
                    got += 1
        print("經營項目補抓", got, "/", len(missing))
    # 估值：上市 BWIBBU_ALL、上櫃 tpex_mainboard_peratio_analysis（本益比/殖利率/淨值比）
    def num(x):
        try:
            v = float(str(x).replace(",", ""))
            return v if v > 0 else None
        except Exception:
            return None
    val = get_json("https://openapi.twse.com.tw/v1/exchangeReport/BWIBBU_ALL")
    if val:
        for r in val:
            pr = profiles.get(clean(r.get("Code")))
            if pr:
                pr["pe"], pr["yield"], pr["pb"] = num(r.get("PEratio")), num(r.get("DividendYield")), num(r.get("PBratio"))
                pr["valDate"] = clean(r.get("Date"))
    val = get_json("https://www.tpex.org.tw/openapi/v1/tpex_mainboard_peratio_analysis")
    if val:
        for r in val:
            pr = profiles.get(clean(r.get("SecuritiesCompanyCode")))
            if pr:
                pr["pe"], pr["yield"], pr["pb"] = num(r.get("PriceEarningRatio")), num(r.get("YieldRatio")), num(r.get("PriceBookRatio"))
                pr["valDate"] = clean(r.get("Date"))
    if len(profiles) < 1000:
        print("資料太少，保留舊檔不寫入", len(profiles))
        return
    out = {"meta": {"source": "證交所/櫃買中心 OpenAPI t187ap03 公司基本資料",
                    "counts": counts, "total": len(profiles)},
           "profiles": profiles}
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"))
    print("完成", counts, "總計", len(profiles))

if __name__ == "__main__":
    main()
