#!/usr/bin/env python3
"""ETF精選：證交所ETF清單 + Yahoo股價/配息，算年殖利率、年化報酬、配息頻率、成立年數。
年殖利率 = 近12個月配息合計 / 最新收盤；年化報酬 = 上市以來股價年化漲幅（未含配息再投入）。
輸出 data/etf.json。"""
import datetime as dt
import html
import http.cookiejar
import json
import pathlib
import re
import time
import urllib.parse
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
        listed = re.search(r"(\d{4})\.(\d{2})\.(\d{2})", r[0] or "")
        out.append({"code": code, "name": name, "kind": kind, "suffix": ".TW",
                    "indexName": idx or None,
                    "manager": (r[3] or "").strip() or None,
                    "listDate": "".join(listed.groups()) if listed else None})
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
                 "?range=20y&interval=1mo&events=div")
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
        prev = meta.get("regularMarketPreviousClose") or meta.get("previousClose")
        chg_pct = (price / prev - 1) * 100 if prev else None
        bars = []
        try:
            jd = get_json(f"https://query2.finance.yahoo.com/v8/finance/chart/{sym}?range=5y&interval=1d")
            rd = jd["chart"]["result"][0]; q = rd["indicators"]["quote"][0]
            for t, o, h, l, c, v in zip(rd["timestamp"], q["open"], q["high"], q["low"], q["close"], q["volume"]):
                if not c:
                    continue  # 無真實收盤不造假點；開高低/量缺值寫None不用收盤/0冒充
                bars.append([dt.datetime.fromtimestamp(t, dt.timezone(dt.timedelta(hours=8))).strftime("%Y-%m-%d"),
                             round(o, 2) if o else None, round(h, 2) if h else None,
                             round(l, 2) if l else None, round(c, 2),
                             int(v / 1000) if v else None])
            bars = bars[-750:]
        except Exception:
            bars = []
        div_list = sorted([[dt.datetime.fromtimestamp(v["date"], dt.timezone(dt.timedelta(hours=8))).strftime("%Y-%m-%d"), round(v["amount"], 3)] for v in divs.values()])
        return {**etf, "divs": div_list, "bars": bars, "price": round(price, 2),
                "chgPct": round(chg_pct, 2) if chg_pct is not None else None,
                "yield12": round(yield12, 2), "freq": freq,
                "cagr": round(cagr, 1) if cagr is not None else None,
                "years": round(years, 1),
                # 月K時間戳是台北時間月初，用UTC轉會標成上個月（2026-12-24發現hist標籤慢一個月）
                "hist": [[dt.datetime.fromtimestamp(t, dt.timezone(dt.timedelta(hours=8))).strftime("%Y-%m"), round(c, 2)]
                         for t, c in pairs[-121:]]}
    except Exception:
        return None


FUND_TYPES = {
    "AH11": "國內投資指數股票型_股票型", "AH12": "國內投資指數股票型_債券型",
    "AH13": "國內投資指數股票型_槓桿型/反向型", "AH14": "國內投資指數股票型_其他",
    "AH15": "國內投資指數股票型_平衡型", "AH21": "跨國投資指數股票型_股票型",
    "AH22": "跨國投資指數股票型_債券型", "AH23": "跨國投資指數股票型_槓桿型/反向型_股票",
    "AH24": "跨國投資指數股票型_槓桿型/反向型_債券",
    "AH25": "跨國投資指數股票型_不動產證券化/其他", "AH26": "跨國投資指數股票型_平衡型",
    "AL11": "國內投資主動式交易所交易基金_股票型",
    "AL12": "國內投資主動式交易所交易基金_債券型",
    "AL19": "國內投資主動式交易所交易基金_其他",
    "AL21": "跨國投資主動式交易所交易基金_股票型",
    "AL22": "跨國投資主動式交易所交易基金_債券型",
    "AL29": "跨國投資主動式交易所交易基金_其他",
}
BASIC_FIELDS = ("assetsYi", "inceptionDate", "expense", "holders", "divFreq",
                "fundType", "indexCurrency", "fundName", "manager", "custodian",
                "basicMonth")


def get_text(url, timeout=60):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "ignore")


def table_rows(s):
    out = []
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", s, re.S | re.I):
        cells = [re.sub(r"\s+", " ", html.unescape(
            re.sub(r"<[^>]+>", " ", c))).strip()
            for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", tr, re.S | re.I)]
        if cells:
            out.append(cells)
    return out


def clean_fund_name(name):
    name = re.sub(r"\s*[（(]本基金.*$", "", name or "").strip()
    name = re.sub(r"\s*[（(]基金之.*$", "", name).strip()
    if name.endswith("ETF基金"):
        name = name[:-2] + "證券投資信託基金"
    return name or None


def div_freq(text):
    m = re.search(r"(月配|季配|半年配|年配|雙月配|不分配|不配息)", text or "")
    if not m:
        return None
    return "不配息" if m.group(1) in ("不分配", "不配息") else m.group(1)


def index_currency(index_name):
    # 只認指數名稱明寫的幣別，不用投資地區推測，避免造假。
    if re.search(r"美元|\bUSD\b", index_name or "", re.I):
        return "USD"
    if re.search(r"日圓|日幣|\bJPY\b", index_name or "", re.I):
        return "JPY"
    if re.search(r"人民幣|\bCNY\b|\bCNH\b", index_name or "", re.I):
        return "CNY"
    if re.search(r"歐元|\bEUR\b", index_name or "", re.I):
        return "EUR"
    return None


def sitca_monthly(page, code_idx):
    """SITCA ETF專區月表；最新月未公布往前找，回傳 (yyyymm, {code: row})。"""
    now = dt.datetime.now(dt.timezone(dt.timedelta(hours=8)))
    for back in range(5):
        y, m = now.year, now.month - back
        while m <= 0:
            m += 12; y -= 1
        ym = f"{y}{m:02d}"
        try:
            rows = table_rows(get_text(
                f"https://www.sitca.org.tw/ROC/SITCA_ETF/{page}?txtYM={ym}&txtR1=0"))
        except Exception:
            continue
        out = {r[code_idx]: r for r in rows
               if len(r) > code_idx and re.fullmatch(r"[0-9A-Z]{4,6}", r[code_idx] or "")}
        if len(out) > 200:
            return ym, out
    return None, {}


def sitca_export(page, pid, fields):
    """SITCA 境內基金明細匯出（ASP.NET postback），回傳表格列。"""
    url = f"https://www.sitca.org.tw/ROC/Industry/{page}?pid={pid}"
    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    with opener.open(urllib.request.Request(url, headers=UA), timeout=60) as r:
        s = r.read().decode("utf-8", "ignore")
    data = {}
    for name in ("__VIEWSTATE", "__VIEWSTATEGENERATOR", "__EVENTVALIDATION"):
        m = re.search(rf'name="{name}"[^>]*value="([^"]*)"', s)
        data[name] = html.unescape(m.group(1)) if m else ""
    data.update(fields)
    data["ctl00$ContentPlaceHolder1$BtnExport"] = "匯出"
    req = urllib.request.Request(url, data=urllib.parse.urlencode(data).encode(),
                                 headers=UA)
    with opener.open(req, timeout=180) as r:
        return table_rows(r.read().decode("utf-8", "ignore"))


def manager_names():
    """SITCA 會員名錄：會員代碼 -> 投信公司全名。"""
    try:
        s = get_text("https://www.sitca.org.tw/ROC/MemData/MD2001N.aspx?PGMID=AS0701")
    except Exception:
        return {}
    text = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s)))
    return {code: name for code, name in re.findall(
        r"(A\d{4})\s+([^\s]+證券投資信託股份有限公司)", text)}


def _by_fund_id(mapping, fund_id):
    """以基金統編查表；級別基金基本資料統編帶 A/B 後綴（如 00687B=42482726A），
    費用表只列母基金統編（42482726），精確查不到時退回母基金。"""
    if fund_id in mapping:
        return mapping[fund_id]
    if fund_id and re.search(r"[A-Z]$", fund_id):
        return mapping.get(fund_id[:-1])
    return None


def enrich_basic(rows, old):
    """補 ETF 基本資料（SITCA ETF專區/基金基本資料表/各項費用比率＋證交所清單）。
    月資料同月已齊就跳過重抓；任一來源失敗保留舊值，抓不到不造假。"""
    ym, info = sitca_monthly("etf_info2.aspx", 3)
    if not ym:
        print("SITCA ETF基本資料抓取失敗，保留舊欄位"); return
    have = sum(1 for r in rows if (old.get(r["code"]) or {}).get("basicMonth") == ym
               and (old.get(r["code"]) or {}).get("custodian"))
    # 已有同月基本資料與保管銀行卻缺內扣費用者（如級別基金統編對照漏接）仍重抓補齊
    missing_expense = [r["code"] for r in rows
                       if (old.get(r["code"]) or {}).get("basicMonth") == ym
                       and (old.get(r["code"]) or {}).get("custodian")
                       and (old.get(r["code"]) or {}).get("expense") is None]
    if have > 300 and not missing_expense:
        print(f"ETF基本資料已是 {ym}（{have}檔），跳過重抓"); return
    if missing_expense:
        print(f"ETF基本資料 {ym} 缺內扣費用 {missing_expense}，重抓補齊")
    _, statement = sitca_monthly("etf_statement2.aspx", 2)
    managers = manager_names()
    standard, custodian, expense = {}, {}, {}
    try:
        for r in sitca_export("IN2105.aspx", "IN2212_02", {
                "ctl00$ContentPlaceHolder1$ddlQ_YYYYMM": ym,
                "ctl00$ContentPlaceHolder1$ddlQ_Column": "1",
                "ctl00$ContentPlaceHolder1$ddlQ_Comid": "",
                "ctl00$ContentPlaceHolder1$ddlQ_FundNo": "",
                "ctl00$ContentPlaceHolder1$txtQ_KeyWord": ""}):
            if len(r) > 16 and re.fullmatch(r"[0-9A-Z]{4,6}", r[3] or ""):
                standard[r[3]] = r
        fee_rows = sitca_export("IN2105.aspx", "IN2212_02", {
            "ctl00$ContentPlaceHolder1$ddlQ_YYYYMM": ym,
            "ctl00$ContentPlaceHolder1$ddlQ_Column": "2",
            "ctl00$ContentPlaceHolder1$ddlQ_Comid": "",
            "ctl00$ContentPlaceHolder1$ddlQ_FundNo": "",
            "ctl00$ContentPlaceHolder1$txtQ_KeyWord": ""})
        cust_by_id = {r[1]: r[9] for r in fee_rows if len(r) > 9 and r[9]}
        custodian = {code: _by_fund_id(cust_by_id, r[1])
                     for code, r in standard.items()}
    except Exception as e:
        print("SITCA基金基本資料表抓取失敗，保管銀行保留舊值", e)
    try:
        fee = sitca_export("IN2211.aspx", "IN2222_01", {
            "ctl00$ContentPlaceHolder1$ddlQ_Y": ym[:4],
            "ctl00$ContentPlaceHolder1$ddlQ_M": str(int(ym[4:])),
            "ctl00$ContentPlaceHolder1$ddlQ_Comid": "",
            "ctl00$ContentPlaceHolder1$ddlQ_Fund": ""})
        exp_by_id = {}
        for r in fee:
            if len(r) > 17:
                m = re.fullmatch(r"([\d.]+)%", r[-1] or "")
                if m:  # 最新月合計費用比率年化 = 內扣費用
                    exp_by_id[r[1]] = round(float(m.group(1)) * 12, 2)
        expense = {code: _by_fund_id(exp_by_id, r[1])
                   for code, r in standard.items()}
    except Exception as e:
        print("SITCA各項費用比率抓取失敗，內扣費用保留舊值", e)

    def num(v):
        try:
            return float(str(v).replace(",", ""))
        except Exception:
            return None

    for r in rows:
        code = r["code"]
        i, st, sd = info.get(code), statement.get(code), standard.get(code)
        if i:
            r["manager"] = managers.get(i[1]) or r.get("manager") or i[2]
            r["fundName"] = clean_fund_name(i[5])
            if re.fullmatch(r"\d{8}", i[6] or ""):
                r["inceptionDate"] = f"{i[6][:4]}-{i[6][4:6]}-{i[6][6:]}"
            r["fundType"] = i[7].split("_", 1)[-1] if "_" in i[7] else i[7]
            r["divFreq"] = div_freq(i[9]) or r.get("divFreq")
            if i[8] and "未追蹤" not in i[8]:
                r["indexName"] = r.get("indexName") or i[8]
        if st:
            assets = num(st[8]); holders = num(st[16]); units = num(st[13])
            if assets:
                r["assetsYi"] = round(assets / 1e8, 2)
            if holders is not None:
                r["holders"] = int(holders)
            if units:
                r["units"] = int(units)
            r["fundName"] = r.get("fundName") or clean_fund_name(st[5])
            r["divFreq"] = r.get("divFreq") or div_freq(st[6])
        if sd:
            r["fundType"] = FUND_TYPES.get(sd[0], r.get("fundType"))
            r["manager"] = managers.get(sd[9]) or r.get("manager")
            r["fundName"] = r.get("fundName") or clean_fund_name(sd[4])
            if re.fullmatch(r"\d{8}", sd[11] or ""):
                r["inceptionDate"] = f"{sd[11][:4]}-{sd[11][4:6]}-{sd[11][6:]}"
            r["divFreq"] = r.get("divFreq") or div_freq(sd[6])
        if custodian.get(code):
            r["custodian"] = custodian[code]
        if expense.get(code) is not None:
            r["expense"] = expense[code]
        r["indexCurrency"] = index_currency(r.get("indexName"))
        if i or st or sd:
            r["basicMonth"] = ym
    for f in BASIC_FIELDS:
        print(f, sum(1 for r in rows if r.get(f) not in (None, "")), "/", len(rows))


def _num(v):
    try:
        return float(str(v).replace(",", ""))
    except Exception:
        return None


def _prices_on(day):
    """官方收盤價：證交所 MI_INDEX（上市）＋櫃買 dailyQuotes（上櫃），回傳 {code: close}。"""
    out = {}
    j = get_json("https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX"
                 f"?date={day:%Y%m%d}&type=ALLBUT0999&response=json", timeout=60, tries=2)
    for t in (j or {}).get("tables", []):
        if "每日收盤行情" in (t.get("title") or ""):
            for row in t.get("data") or []:
                v = _num(row[8]) if len(row) > 8 else None
                if v:
                    out[str(row[0]).strip()] = v
    # 櫃買回應常 IncompleteRead，取 partial 後以 regex 撈列（代號,名稱,收盤,...）
    import http.client
    for _ in range(2):
        try:
            req = urllib.request.Request(
                "https://www.tpex.org.tw/www/zh-tw/afterTrading/dailyQuotes"
                f"?date={day:%Y/%m/%d}&response=json", headers=UA)
            try:
                with urllib.request.urlopen(req, timeout=60) as r:
                    b = r.read()
            except http.client.IncompleteRead as e:
                b = e.partial
            s = b.decode("utf-8", "ignore")
            if f'"date":"{day:%Y%m%d}"' not in s.replace(" ", ""):
                break  # 櫃買回傳非查詢日（假日/未公布），不用昨日價充數
            for code, close in re.findall(
                    r'\["([0-9A-Z]{4,6})","[^"]*","([\d,]+\.?\d*)"', s):
                v = _num(close)
                if v and code not in out:
                    out[code] = v
            if out:
                break
        except Exception:
            time.sleep(1.5)
    return out


def _nav_on(day):
    """SITCA 境內基金每日淨值匯出，回傳 {證券代號: 淨值}（僅 ETF 類型 AH/AL）。
    投信淨值陸續公布，SITCA 當晚常只有部分檔（實測 2026-12-31 隔日
    晚間僅 121 檔、12-30 有 360 檔）：已公布的列是真實淨值照收，
    不因不足 200 檔整批丟棄（舊門檻使 230 檔晚一天且已公布的也沒更新）；
    缺的檔由 enrich_nav 涵蓋率 <90% 判斷下一班自動重抓補齊。
    匯出截斷會在 sitca_export 拋錯走重試，解析到的完整列才會進 out。"""
    best = {}
    for i in range(3):
        try:
            rows = sitca_export("IN2106.aspx", "IN2221_01", {
                "ctl00$ContentPlaceHolder1$txtQ_Date": f"{day:%Y%m%d}",
                "ctl00$ContentPlaceHolder1$ddlQ_Comid": ""})
        except Exception:
            rows = []
        out = {}
        for r in rows:
            if len(r) > 7 and (r[0] or "").startswith(("AH", "AL")) \
                    and re.fullmatch(r"[0-9A-Z]{4,6}", r[3] or ""):
                v = _num(r[7])
                if v:
                    out[r[3]] = v
        if len(out) > len(best):
            best = out
        if len(best) >= 200:
            return best
        if i < 2:
            time.sleep(2 * (i + 1))
    return best


def enrich_nav(rows, old):
    """折溢價歷史 navHist=[[日期,股價,淨值],...] 近70個交易日。
    淨值=SITCA每日淨值，股價=證交所/櫃買官方收盤；只補缺的日期（增量），
    失敗保留舊值，抓不到不造假。"""
    today = dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).date()
    have = {r["code"]: {x[0]: x for x in (old.get(r["code"]) or {}).get("navHist") or []}
            for r in rows}
    weekdays = [today - dt.timedelta(days=i) for i in range(100)
                if (today - dt.timedelta(days=i)).weekday() < 5]
    # 日期只要有少數 ETF 有資料不算補齊；涵蓋率未達九成就要重抓，避免部分失敗後永遠卡舊日期
    want = {d for d in weekdays
            if sum(d.isoformat() in v for v in have.values()) < len(rows) * 0.9}
    # 涵蓋率已達九成但個別 ETF 缺該日（冷門ETF無成交、收盤欄「---」被丟，
    # 如00870B停在12/21）也要重抓，否則缺口永遠補不回；每批最多補最近25個缺口日，
    # 補不回的日期（淨值未公布）只佔少數名額，其餘逐批往舊補。
    gap_days = []
    for d in weekdays:  # 新到舊
        iso = d.isoformat()
        if d in want:
            continue
        if any(have[r["code"]] and min(have[r["code"]]) <= iso
               and iso not in have[r["code"]]
               and (r.get("bars") or [[]])[-1][0] >= iso
               for r in rows):
            gap_days.append(d)
    want = sorted(want | set(gap_days[:25]))
    # 先抓官方收盤確認交易日（無行情=假日，不抓淨值避免拿到前一日值）
    prices = {}
    if want:
        with ThreadPoolExecutor(max_workers=6) as ex:
            for d, p in zip(want, ex.map(_prices_on, want)):
                if len(p) > 100:
                    prices[d] = p
    trading = sorted(prices)
    navs = {}
    if trading:
        # SITCA 匯出併發太高易截斷，淨值抓取降為3路（價格抓取維持6路）
        with ThreadPoolExecutor(max_workers=3) as ex:
            for d, nv in zip(trading, ex.map(_nav_on, trading)):
                if nv:
                    navs[d] = nv
    codes = {r["code"] for r in rows}
    # 不做假資料：淨值缺不退回前值、股價缺不退回 bars/navHist 前值。
    # 無成交日官方收盤為「---」撈不到時，該日不寫 navHist（停在最後真實日，
    # 下一班重抓；如 00870B 零成交日），不用前收盤冒充當日股價算折溢價。
    for d in trading:
        iso = d.isoformat()
        for code in codes & set(navs.get(d, {})):
            px = prices[d].get(code)
            if px:
                have[code][iso] = [iso, px, navs[d][code]]
    for r in rows:
        hist = [have[r["code"]][k] for k in sorted(have[r["code"]])][-70:]
        if hist:
            r["navHist"] = hist
    cov = sum(1 for r in rows if r.get("navHist"))
    full = sum(1 for r in rows if len(r.get("navHist") or []) >= 60)
    latest = max((r["navHist"][-1][0] for r in rows if r.get("navHist")),
                 default=None)
    at_latest = sum(1 for r in rows
                    if r.get("navHist") and r["navHist"][-1][0] == latest)
    print(f"折溢價 navHist 涵蓋 {cov}/{len(rows)} 檔（≥60筆 {full} 檔），"
          f"最新淨值日 {latest} 已到 {at_latest} 檔、晚於該日 "
          f"{cov - at_latest} 檔（SITCA 未公布者下一班自動重抓），"
          f"本次補 {len(trading)} 個交易日")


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
            if r.get(k) in (None, []) and v:
                r[k] = v
    # 失敗ETF保留舊列；完整度門檻：新抓成功率<80%且舊檔較完整則不覆寫
    have = {r["code"] for r in rows}
    missing_old = [old[c] for c in have.symmetric_difference(old) if c in old and c not in have]
    if old and len(rows) < len(old) * 0.8:
        print(f"ETF抓取完整度不足 {len(rows)}/{len(old)}，保留舊檔不覆寫"); return
    if missing_old:
        print(f"失敗ETF保留舊列 {len(missing_old)} 檔")
        rows += missing_old
    try:
        enrich_basic(rows, old)
    except Exception as e:
        print("ETF基本資料補抓失敗，保留舊欄位", e)
    try:
        enrich_nav(rows, old)
    except Exception as e:
        print("ETF折溢價補抓失敗，保留舊欄位", e)
    if not rows: raise SystemExit(1)
    rows.sort(key=lambda r: -r["yield12"])
    out = {"updated": dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).strftime("%Y-%m-%d %H:%M"),
           "rows": rows}
    (BASE / "data" / "etf.json").write_text(json.dumps(out, ensure_ascii=False))
    print("完成", len(rows), "檔，殖利率前三：",
          [(r["code"], r["yield12"]) for r in rows[:3]])


if __name__ == "__main__":
    main()
