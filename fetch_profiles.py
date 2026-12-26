#!/usr/bin/env python3
"""台股公司簡介：證交所/櫃買中心 OpenAPI 公司基本資料 t187ap03。
上市 https://openapi.twse.com.tw/v1/opendata/t187ap03_L
上櫃 https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap03_O
興櫃 https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap03_R
產業別名稱以 data/stocks.json 的 industry 對照（OpenAPI 只給代碼）。
stocks.json 有、t187ap03 卻沒有的公司（如已下市/終止興櫃但 App 仍引用者），
改抓 MOPS t05st03 公司基本資料補齊，之後靠舊檔保留。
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

def roc_date(m):
    return f"{int(m.group(1)) + 1911}/{m.group(2)}/{m.group(3)}" if m else ""

def fetch_mops_profile(code, info):
    """t187ap03 查無（已下市/終止興櫃等）時，抓 MOPS 公司基本資料補一筆。"""
    for _ in range(2):
        try:
            req = urllib.request.Request(
                f"https://mopsov.twse.com.tw/mops/web/t05st03?step=1&firstin=1&co_id={code}",
                headers={"User-Agent": "Mozilla/5.0"})
            page = urllib.request.urlopen(req, timeout=25).read().decode("utf-8", "ignore")
            text = re.sub(r"\s+", " ", html.unescape(re.sub("<[^>]+>", " ", page)))
            i = text.find(f"股票代號 {code}")
            if i >= 0:
                text = text[i:]
            def field(pattern):
                m = re.search(pattern, text)
                return clean(m.group(1)) if m else ""
            name = field(r"公司名稱\s+(.+?)\s+總機")
            if not name:
                continue
            dates = {}
            for label in ("上市日期", "上櫃日期", "興櫃日期", "公開發行日期"):
                dates[label] = roc_date(re.search(
                    rf"{label}\s*(\d{{2,3}})/(\d{{2}})/(\d{{2}})", text))
            market = info.get("market", "")
            listed = (dates.get(market + "日期") or dates.get("上市日期")
                      or dates.get("上櫃日期") or dates.get("興櫃日期")
                      or dates.get("公開發行日期") or "")
            cap_m = re.search(r"實收資本額\s*([\d,]+)元", text)
            cap = float(cap_m.group(1).replace(",", "")) / 1e8 if cap_m else 0
            profile = {
                "name": name, "market": market,
                "industry": info.get("industry", ""),
                "founded": roc_date(re.search(
                    r"公司成立日期\s*(\d{2,3})/(\d{2})/(\d{2})", text)),
                "listed": listed, "capitalYi": round(cap, 2),
                "chairman": field(r"董事長\s+(.+?)\s+總經理"),
                "gm": field(r"總經理\s+(.+?)\s+發言人"),
                "address": field(r"地址\s+(.+?)\s+董事長"),
                "url": field(r"公司網址\s+(\S+)"),
                "phone": field(r"總機\s+([0-9\-]+)\s+地址"),
                "spokesman": field(r"發言人\s+(.+?)\s+發言人職稱"),
            }
            business = field(r"主要經營業務\s+(.+?)\s+公司成立日期")
            if business:
                profile["business"] = business
            shares_m = re.search(r"已發行普通股數或 TDR原股發行股數\s*([\d,]+)股", text)
            if shares_m:
                profile["shares"] = int(shares_m.group(1).replace(",", ""))
            return code, profile
        except Exception:
            pass
    return code, None

def main():
    industry, stock_info = {}, {}
    try:
        stocks = json.load(open(os.path.join(BASE, "data", "stocks.json"), encoding="utf-8"))
        stock_info = {s["code"]: s for s in stocks.get("stocks", [])}
        industry = {code: s.get("industry", "") for code, s in stock_info.items()}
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
    # stocks.json 有、t187ap03 沒有（已下市/終止興櫃但 App 仍引用，如 2314/6639）：
    # 抓 MOPS 公司基本資料補齊；補進舊檔後，之後每班靠 profiles=dict(old) 保留
    missing_codes = [c for c in stock_info if c not in profiles]
    if missing_codes:
        added = 0
        with concurrent.futures.ThreadPoolExecutor(max_workers=10) as ex:
            for code, profile in ex.map(
                    lambda c: fetch_mops_profile(c, stock_info[c]), missing_codes):
                if profile:
                    profiles[code] = profile
                    added += 1
        counts["MOPS補抓"] = added
        print("MOPS基本資料補抓", added, "/", len(missing_codes), missing_codes, flush=True)
    # 保留舊的經營項目/股數，估值每班重抓
    for code, pr in profiles.items():
        o = old.get(code, {})
        for k in ("business", "shares", "pe", "yield", "pb", "valDate"):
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
                for k, v in (("pe", num(r.get("PEratio"))), ("yield", num(r.get("DividendYield"))),
                             ("pb", num(r.get("PBratio")))):
                    if v is not None: pr[k] = v  # 抓不到不清舊值
                if clean(r.get("Date")): pr["valDate"] = clean(r.get("Date"))
    val = get_json("https://www.tpex.org.tw/openapi/v1/tpex_mainboard_peratio_analysis")
    if val:
        for r in val:
            pr = profiles.get(clean(r.get("SecuritiesCompanyCode")))
            if pr:
                for k, v in (("pe", num(r.get("PriceEarningRatio"))), ("yield", num(r.get("YieldRatio"))),
                             ("pb", num(r.get("PriceBookRatio")))):
                    if v is not None: pr[k] = v
                if clean(r.get("Date")): pr["valDate"] = clean(r.get("Date"))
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
