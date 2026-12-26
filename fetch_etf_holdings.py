#!/usr/bin/env python3
"""ETF 成分股每日更新：抓各投信官網公開 PCF/投資組合，寫入 data/etf.json
每列 holdings=[[名稱,權重%],...] 前十大、holdingsDate=資料日期。
抓不到的保留舊資料；不動其他欄位（bars/divs/chip/expense/holders 等）。
已接每日 PCF：元大、富邦、群益、中國信託、凱基、永豐、復華、第一金、統一、野村、台新、國泰。
國泰 cwapi 目前被 Akamai 403、大華銀官網連線被斷，及其他未接每日 PCF 的投信，
改用投信投顧公會 SITCA「基金投資明細-月前十大」補齊；月資料 holdingsDate 為該月月底，
只補每日抓不到且現有資料缺漏/較舊者，不覆蓋較新的每日持股。
"""
import calendar
import datetime as dt
import html as htmlmod
import json
import pathlib
import re
import time
import urllib.parse
import urllib.request
import http.cookiejar
import subprocess
import tempfile
import threading
_CTBC_LOCK = threading.Lock()
from concurrent.futures import ThreadPoolExecutor

BASE = pathlib.Path(__file__).resolve().parent
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
TODAY = dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).date()  # 台北日期（runner為UTC）
CODE_NAME = {}


def req(url, data=None, headers=None, timeout=25, opener=None):
    h = dict(UA)
    if headers:
        h.update(headers)
    body = None
    if data is not None:
        body = json.dumps(data).encode()
        h.setdefault("Content-Type", "application/json")
    r = urllib.request.Request(url, data=body, headers=h)
    op = opener or urllib.request
    try:
        with op.urlopen(r, timeout=timeout) as resp:
            return resp.read().decode("utf-8", "ignore")
    except Exception:
        # 部分投信擋 python TLS 指紋（403/IncompleteRead），改用 curl；保留呼叫端 header
        cmd = ["curl", "-s", "-m", str(timeout), "-A", h["User-Agent"]]
        for k, v in h.items():
            if k.lower() != "user-agent":
                cmd += ["-H", f"{k}: {v}"]
        if body:
            cmd += ["-d", body.decode()]
        cmd.append(url)
        out = subprocess.run(cmd, capture_output=True, timeout=timeout + 5)
        if out.returncode != 0 or not out.stdout:
            raise
        return out.stdout.decode("utf-8", "ignore")


def get_json(url, data=None, headers=None, tries=2):
    for i in range(tries):
        try:
            return json.loads(req(url, data, headers))
        except Exception:
            if i == tries - 1:
                return None
            time.sleep(1 + i)
    return None


def num(s):
    try:
        return float(str(s).replace(",", "").replace("%", "").strip())
    except Exception:
        return None


def norm_date(s):
    if not s:
        return None
    s = str(s).strip().replace("/", "-")
    if re.fullmatch(r"\d{8}", s):
        s = f"{s[:4]}-{s[4:6]}-{s[6:]}"
    return s[:10] if re.match(r"\d{4}-\d{2}-\d{2}", s) else None


def top10(pairs):
    pairs = [(n.strip(), round(w, 2)) for n, w in pairs
             if n and w is not None and w > 0 and "現金" not in n
             and "貨幣市場" not in n and "CASH" not in n.upper()]
    pairs.sort(key=lambda x: -x[1])
    return [list(p) for p in pairs[:10]] or None


# ---------- 各投信 ----------
def yuanta(code):
    j = get_json("https://etfapi.yuantaetfs.com/ectranslation/api/bridge"
                 f"?APIType=ETFAPI&FuncId=PCF%2FDaily&ticker={code}")
    if not j:
        return None
    # 回傳可能是 list 或 dict，找含 FundWeights 的節點
    nodes = j if isinstance(j, list) else [j]
    for nd in nodes:
        if isinstance(nd, dict) and nd.get("FundWeights"):
            sw = nd["FundWeights"].get("StockWeights") or []
            date = norm_date((nd.get("PCF") or {}).get("trandate"))
            h = top10([(x.get("name", ""), num(x.get("weights"))) for x in sw])
            if h:
                return h, date
    return None


def fubon(code):
    try:
        t = req(f"https://websys.fsit.com.tw/FubonETF/Trade/Assets.aspx?stkId={code}&lan=TW")
    except Exception:
        return None
    m = re.search(r"資料日期[^0-9]*(\d{4}/\d{2}/\d{2})", t)
    pairs = []
    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", t, re.S):
        cells = [htmlmod.unescape(re.sub(r"<[^>]+>", "", c)).strip()
                 for c in re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)]
        if len(cells) >= 5 and num(cells[4]) is not None and cells[1]:
            pairs.append((cells[1], num(cells[4])))
    h = top10(pairs)
    return (h, norm_date(m.group(1)) if m else None) if h else None


_capital_map = None


def capital(code):
    global _capital_map
    if _capital_map is None:
        j = get_json("https://www.capitalfund.com.tw/CFWeb/api/etf/items", {})
        _capital_map = {x["stockNo"]: x["fundNo"] for x in (j or {}).get("data") or []}
    fid = _capital_map.get(code)
    if fid is None:
        return None
    j = get_json("https://www.capitalfund.com.tw/CFWeb/api/etf/buyback", {"fundId": fid})
    d = (j or {}).get("data") or {}
    pairs = [(x.get("stocName", ""), num(x.get("weight")))
             for k in ("stocks", "bonds") for x in d.get(k) or []]
    h = top10(pairs)
    date = norm_date((d.get("pcf") or {}).get("date2") or (d.get("pcf") or {}).get("date1"))
    return (h, date) if h else None


_ctbc = {}


def ctbc(code):
    with _CTBC_LOCK:
        return _ctbc_inner(code)


def _ctbc_inner(code):
    if not _ctbc.get("map"):
        j = get_json("https://www.ctbcinvestments.com.tw/API/home/AuthToken"
                     "?token=www.ctbcinvestments.com", {"token": "www.ctbcinvestments.com"})
        tok = ((j or {}).get("Data") or {}).get("token")
        _ctbc["tok"] = tok
        mp = {}
        if tok:
            j = get_json(f"https://www.ctbcinvestments.com.tw/API/etf/ETFCNOList?token={tok}",
                         {"token": tok})
            for x in ((j or {}).get("Data") or {}).get("List") or []:
                mp[x.get("ETF_ID")] = x.get("FID")
        _ctbc["map"] = mp
    tok, fid = _ctbc.get("tok"), _ctbc["map"].get(code)
    if not tok or not fid:
        return None
    j = get_json(f"https://www.ctbcinvestments.com.tw/API/etf/ETFHoldingWeight?token={tok}",
                 {"FID": fid, "StartDate": TODAY.isoformat(), "token": tok})
    d = (j or {}).get("Data") or {}
    pairs, date = [], None
    for g in d.get("FundAssetsDetail") or []:
        if g.get("Code") in ("STOCK", "BOND"):
            pairs += [(x.get("name_", ""), num(x.get("weights_"))) for x in g.get("Data") or []]
    fa = d.get("FundAssets") or []
    if fa:
        date = norm_date(fa[0].get("資料日期"))
    h = top10(pairs)
    return (h, date) if h else None


_kgi_map = None


def kgi(code):
    global _kgi_map
    if _kgi_map is None:
        _kgi_map = {}
        try:
            t = htmlmod.unescape(req("https://www.kgifund.com.tw/Home/ETF"))
            for fid, name in re.findall(r'fundID=(J\d+)">([^<]+)</a>', t):
                _kgi_map[name.split(" (")[0].strip()] = fid
        except Exception:
            pass
    fid = _kgi_map.get(CODE_NAME.get(code, ""))
    if not fid:
        return None
    try:
        t = htmlmod.unescape(req(f"https://www.kgifund.com.tw/Fund/Detail?fundID={fid}"))
    except Exception:
        return None
    m = re.search(r"持股比重[^0-9]*(\d{4}/\d{2}/\d{2})", t)
    pairs = []
    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", t, re.S):
        cells = [re.sub(r"<[^>]+>", "", c).strip()
                 for c in re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)]
        if (len(cells) >= 4 and num(cells[3]) is not None and cells[1]
                and not cells[1].replace(".", "").isdigit()
                and (cells[1], num(cells[3])) not in pairs):
            pairs.append((cells[1], num(cells[3])))
    h = top10(pairs)
    return (h, norm_date(m.group(1)) if m else None) if h else None


def sinopac(code):
    try:
        t = htmlmod.unescape(req(f"https://sitc.sinopac.com/SinopacEtfs/Etfs/SinglePcf/{code}"))
    except Exception:
        return None
    m = re.search(r"資料日期[：:]\s*(\d{4}/\d{2}/\d{2})", t)
    pairs, seen = [], set()
    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", t, re.S):
        cells = [re.sub(r"<[^>]+>", "", c).strip()
                 for c in re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)]
        if len(cells) >= 4 and num(cells[3]) is not None and cells[1] and cells[0] not in seen:
            seen.add(cells[0])
            pairs.append((cells[1], num(cells[3])))
    h = top10(pairs)
    return (h, norm_date(m.group(1)) if m else None) if h else None


_fh_map = None


def fhtrust(code):
    global _fh_map
    if _fh_map is None:
        j = get_json("https://www.fhtrust.com.tw/api/ETFRTnav")
        _fh_map = {x["etfCode"]: x["fundID"] for x in (j or {}).get("result") or []}
    fid = _fh_map.get(code)
    if not fid:
        return None
    for back in range(0, 7):
        d = TODAY - dt.timedelta(days=back)
        j = get_json(f"https://www.fhtrust.com.tw/api/assets?fundID={fid}&qDate={d:%Y/%m/%d}")
        r = ((j or {}).get("result") or [None])[0]
        if r and r.get("detail"):
            pairs = [(x.get("stockname", ""), num(x.get("prate_addaccint")))
                     for x in r["detail"] if x.get("ftype") in ("股票", "債券")]
            h = top10(pairs)
            if h:
                return h, norm_date(r.get("dDate")) or d.isoformat()
    return None


_first_map = None


def first(code):
    global _first_map
    if _first_map is None:
        _first_map = {}
        # 官網 ETF 清單 API：d 為「ETF列JSON]|[分類JSON」串接，EC00105=代號、FundID=內部編號
        j = get_json("https://www.fsitc.com.tw/WebAPI.aspx/Get_ETFNAVDataA",
                     {"pStrETFCode": ""})
        d = (j or {}).get("d") or ""
        try:
            rows = json.loads(d.split("]|[", 1)[0] + "]") if "]|[" in d else json.loads(d)
        except Exception:
            rows = []
        for x in rows if isinstance(rows, list) else []:
            if x.get("EC00105") and x.get("FundID"):
                _first_map[str(x["EC00105"]).strip()] = str(x["FundID"]).strip()
    fid = _first_map.get(code)
    if not fid:
        return None
    j = get_json("https://www.fsitc.com.tw/WebAPI.aspx/Get_hd",
                 {"pStrFundID": fid, "pStrDate": ""})
    try:
        rows = json.loads(j["d"])
    except Exception:
        return None
    if isinstance(rows, dict):
        rows = rows.get("data") or rows.get("result") or []
    pairs, date = [], None
    for x in rows:
        group = str(x.get("group"))
        if group == "1":      # 股票：B=名稱、C=權重%
            pairs.append((x.get("B", ""), num(x.get("C"))))
        elif group == "6":    # 債券：B=名稱、E=權重%（C=面額、D=市值）
            pairs.append((x.get("B", ""), num(x.get("E"))))
        date = date or norm_date(x.get("sdate"))
    h = top10(pairs)
    return (h, date) if h else None


def taishin(code):
    # 台新官網 ETF 明細頁為伺服器端渲染，PCF 股票/債券表直接在 HTML 內
    try:
        t = req(f"https://www.tsit.com.tw/ETF/Home/ETFSeriesDetail/{code}")
    except Exception:
        return None
    m = re.search(r"(\d{4}/\d{2}/\d{2})每基數實際申購總價金", t)
    pairs = []
    for tbl in re.findall(r"<table[^>]*>(.*?)</table>", t, re.S | re.I):
        rows = []
        for row in re.findall(r"<tr[^>]*>(.*?)</tr>", tbl, re.S | re.I):
            cells = [re.sub(r"\s+", " ", htmlmod.unescape(
                re.sub(r"<[^>]+>", " ", c))).strip()
                for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", row, re.S | re.I)]
            if cells:
                rows.append(cells)
        if not rows:
            continue
        header = rows[0]
        # 只收股票表（代號/名稱/股數/持股權重）與債券表（代號/名稱/面額/市值/權重(%)）；
        # 期貨表與國家/信評配置表（名稱/比重）排除
        if header[:2] != ["代號", "名稱"] or not any("權重" in c for c in header):
            continue
        for cells in rows[1:]:
            if len(cells) >= 4 and cells[1]:
                pairs.append((cells[1], num(cells[-1])))
    h = top10(pairs)
    return (h, norm_date(m.group(1)) if m else None) if h else None


_uni_map = None


def ezmoney(code):
    global _uni_map
    cj = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))

    def fetch(fc):
        # 每執行緒獨立 cookie 檔，避免平行抓取互相覆寫
        fd, cookie_path = tempfile.mkstemp(prefix=f"ezmoney_{threading.get_ident()}_", suffix=".txt")
        try:
            import os; os.close(fd)
            out = subprocess.run(
                ["curl", "-s", "-m", "25", "-A", UA["User-Agent"],
                 "-c", cookie_path, "-b", cookie_path,
                 "-L", f"https://www.ezmoney.com.tw/ETF/Fund/Info?FundCode={fc}"],
                capture_output=True, timeout=30)
            return out.stdout.decode("utf-8", "ignore")
        except Exception:
            return ""
        finally:
            try:
                import os; os.unlink(cookie_path)
            except OSError:
                pass

    if _uni_map is None:
        _uni_map = {}
        t = htmlmod.unescape(fetch("49YTW"))
        for m in re.finditer(r'"sStockNo"\s*:\s*"([^"]+)".{0,200}?"sFundCode"\s*:\s*"([^"]+)"', t):
            _uni_map[m.group(1).strip()] = m.group(2)
        for m in re.finditer(r'"sFundCode"\s*:\s*"([^"]+)".{0,200}?"sStockNo"\s*:\s*"([^"]+)"', t):
            _uni_map.setdefault(m.group(2).strip(), m.group(1))
    fc = _uni_map.get(code)
    if not fc:
        return None
    t = fetch(fc)
    m = re.search(r'id="DataAsset"[^>]*data-content="([^"]+)"', t)
    if not m:
        m = re.search(r'DataAsset.*?(\[{.*?\}])', t, re.S)
    if not m:
        return None
    try:
        assets = json.loads(htmlmod.unescape(m.group(1)))
    except Exception:
        return None
    pairs, date = [], None
    for a in assets if isinstance(assets, list) else []:
        if a.get("AssetCode") in ("ST", "BD"):
            for x in a.get("Details") or []:
                pairs.append((x.get("DetailName", ""), num(x.get("NavRate"))))
                date = date or norm_date(x.get("TranDate"))
    h = top10(pairs)
    return (h, date) if h else None


def nomura(code):
    j = get_json("https://www.nomurafunds.com.tw/API/ETFAPI/api/Fund/GetFundAssets",
                 {"FundID": code})
    d = ((j or {}).get("Entries") or {}).get("Data") or {}
    pairs = []
    for tb in d.get("Table") or []:
        if tb.get("TableTitle") in ("股票", "債券"):
            for r in tb.get("Rows") or []:
                if len(r) >= 4:
                    pairs.append((str(r[1]), num(r[3])))
    h = top10(pairs)
    date = norm_date((d.get("FundAsset") or {}).get("NavDate"))
    return (h, date) if h else None


_cathay_map = None


_CATHAY_HEADERS = {"Referer": "https://www.cathaysite.com.tw/ETF",
                   "Origin": "https://www.cathaysite.com.tw"}


def cathay(code):
    # 官網前端 API（cwapi）；2026-12-25 實測本機被 Akamai 403，抓不到時由 SITCA 月前十大補
    global _cathay_map
    if _cathay_map is None:
        j = get_json("https://cwapi.cathaysite.com.tw/api/ETF/GetRealTimeEstimateNavList",
                     headers=_CATHAY_HEADERS)
        _cathay_map = {x["stockCode"]: x["fundCode"]
                       for x in (j or {}).get("result") or []
                       if x.get("stockCode") and x.get("fundCode")}
    fc = _cathay_map.get(code)
    if not fc:
        return None
    j = get_json("https://cwapi.cathaysite.com.tw/api/ETF/GetETFAssets"
                 f"?FundCode={fc}&status=1", headers=_CATHAY_HEADERS)
    date = norm_date(((j or {}).get("result") or {}).get("preDate")) or TODAY.isoformat()
    pairs = []
    # 股票型看 StockList、債券型看 BondList，連結型另有 ETF/FundList；期貨不收
    for endpoint in ("GetETFDetailStockList", "GetETFDetailBondList",
                     "GetETFDetailETFList", "GetETFDetailFundList"):
        j = get_json(f"https://cwapi.cathaysite.com.tw/api/ETF/{endpoint}"
                     f"?FundCode={fc}&SearchDate={date}&status=1",
                     headers=_CATHAY_HEADERS)
        for x in (j or {}).get("result") or []:
            if not isinstance(x, dict):
                continue
            name = (x.get("stockName") or x.get("bondName") or x.get("etfName")
                    or x.get("fundName") or x.get("name") or "")
            weight = num(x.get("weights") if x.get("weights") is not None
                         else x.get("weight") if x.get("weight") is not None
                         else x.get("ratio"))
            if name and weight is not None:
                pairs.append((name, weight))
    h = top10(pairs)
    return (h, date) if h else None


def _norm_fund_name(s):
    """SITCA 月前十大基金名與 etf.json fundName 對照用正規化。"""
    s = re.sub(r"\s+", "", s or "").replace("臺", "台")
    s = re.sub(r"[（(][^）)]*[）)]", "", s)          # 去配息/保證收益等括號註記
    s = re.sub(r"-(新台幣|美元|人民幣|日圓|歐元).*$", "", s)  # 去級別幣別後綴
    return s.replace("證券投資信託基金", "基金")


def _sitca_rows(s):
    out = []
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", s, re.S | re.I):
        cells = [re.sub(r"\s+", " ", htmlmod.unescape(
            re.sub(r"<[^>]+>", " ", c))).strip()
            for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", tr, re.S | re.I)]
        if cells:
            out.append(cells)
    return out


def sitca_monthly_fallback(rows, ok):
    """每日 PCF 抓不到時，用 SITCA 基金投資明細-月前十大補（官方月資料）。
    只補現有 holdings 缺漏或 holdingsDate 早於該月月底者；回傳 {code:(holdings,月底日)}。"""
    url = "https://www.sitca.org.tw/ROC/Industry/IN2629.aspx?pid=IN22601_04"
    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    try:
        with opener.open(urllib.request.Request(url, headers=UA), timeout=60) as r:
            page = r.read().decode("utf-8", "ignore")
    except Exception as e:
        print("SITCA月前十大頁面抓取失敗", e, flush=True)
        return {}
    m = re.search(r'name="ctl00\$ContentPlaceHolder1\$ddlQ_YM".*?'
                  r'<option[^>]*selected[^>]*value="(\d{6})"', page, re.S)
    if not m:
        print("SITCA月前十大找不到最新年月", flush=True)
        return {}
    ym = m.group(1)
    month_end = dt.date(int(ym[:4]), int(ym[4:]),
                        calendar.monthrange(int(ym[:4]), int(ym[4:]))[1]).isoformat()
    candidates = [r for r in rows if r["code"] not in ok and r.get("fundName")
                  and (not r.get("holdings") or not r.get("holdingsDate")
                       or r["holdingsDate"] < month_end)]
    if not candidates:
        return {}
    # 公司下拉選單：A0037 國泰投信 -> 短名「國泰」對照 etf.json manager 全名
    companies = []
    sel = re.search(r'name="ctl00\$ContentPlaceHolder1\$ddlQ_Comid1"[^>]*>(.*?)</select>',
                    page, re.S)
    for comid, label in re.findall(r'value="(A\d{4})"[^>]*>([^<]*)',
                                   sel.group(1) if sel else ""):
        short = re.sub(r"^A\d{4}\s*", "", label).replace("投信", "").strip()
        if short:
            companies.append((comid, short))

    def comid_of(manager):
        hits = [(len(short), comid) for comid, short in companies
                if manager and short in manager]
        return max(hits)[1] if hits else None

    by_comid = {}
    for r in candidates:
        comid = comid_of(r.get("manager") or "")
        if comid:
            by_comid.setdefault(comid, []).append(r)
    viewstate = {}
    for name in ("__VIEWSTATE", "__VIEWSTATEGENERATOR", "__EVENTVALIDATION"):
        mm = re.search(rf'name="{name}"[^>]*value="([^"]*)"', page)
        viewstate[name] = htmlmod.unescape(mm.group(1)) if mm else ""
    out = {}
    for comid, cand in sorted(by_comid.items()):
        data = dict(viewstate)
        data.update({
            "ctl00$ContentPlaceHolder1$ddlQ_YM": ym,
            "ctl00$ContentPlaceHolder1$rdo1": "rbComCL",
            "ctl00$ContentPlaceHolder1$ddlQ_Comid1": comid,
            "ctl00$ContentPlaceHolder1$ddlQ_Class1": "",
            "ctl00$ContentPlaceHolder1$ddlQ_Comid": comid,
            "ctl00$ContentPlaceHolder1$ddlQ_Class": "AH11",
            "ctl00$ContentPlaceHolder1$BtnExport": "匯出",
        })
        try:
            request = urllib.request.Request(
                url, data=urllib.parse.urlencode(data).encode(), headers=UA)
            with opener.open(request, timeout=180) as r:
                export_rows = _sitca_rows(r.read().decode("utf-8", "ignore"))
        except Exception as e:
            print("SITCA月前十大匯出失敗", comid, e, flush=True)
            continue
        funds, cur = {}, None
        for cells in export_rows:
            if len(cells) >= 10 and cells[1] == "1" and cells[0]:
                cur = _norm_fund_name(cells[0])
                funds[cur] = [(cells[4], num(cells[9]))]
            elif cur and len(cells) >= 9 and re.fullmatch(r"\d+", cells[0] or ""):
                funds[cur].append((cells[3], num(cells[8])))
            elif cells and cells[0] == "合計":
                cur = None
        for r in cand:
            h = top10(funds.get(_norm_fund_name(r["fundName"])) or [])
            if h:
                out[r["code"]] = (h, month_end)
    if out:
        print(f"SITCA月前十大（{ym}）補齊 {len(out)} 檔，holdingsDate={month_end}",
              flush=True)
    return out


ISSUERS = [
    ("元大", yuanta), ("富邦", fubon), ("群益", capital), ("中信", ctbc),
    ("凱基", kgi), ("永豐", sinopac), ("復華", fhtrust), ("第一金", first),
    ("統一", ezmoney), ("野村", nomura), ("國泰", cathay), ("台新", taishin),
]


def issuer_of(name):
    n = re.sub(r"^(主動|平衡|期)", "", name)
    for key, fn in ISSUERS:
        if n.startswith(key):
            return key, fn
    return None, None


def main():
    path = BASE / "data" / "etf.json"
    data = json.loads(path.read_text())
    rows = data["rows"]
    CODE_NAME.update({r["code"]: r["name"] for r in rows})

    def work(r):
        key, fn = issuer_of(r["name"])
        if not fn:
            return r["code"], key, None
        try:
            return r["code"], key, fn(r["code"])
        except Exception as e:
            print(r["code"], key, "ERR", e, flush=True)
            return r["code"], key, None

    # 先暖對照表（避免多執行緒重複抓）
    for _, fn in ISSUERS:
        try:
            fn("__warm__")
        except Exception:
            pass
    ok = {}
    with ThreadPoolExecutor(max_workers=6) as ex:
        for code, key, res in ex.map(work, rows):
            if res and res[0]:
                ok[code] = res
    # 每日 PCF 抓不到（國泰被 Akamai 擋、大華銀官網斷線、其他未接投信）以 SITCA 月前十大補
    try:
        ok.update(sitca_monthly_fallback(rows, ok))
    except Exception as e:
        print("SITCA月前十大補齊失敗，保留舊持股", e, flush=True)
    by_issuer = {}
    for r in rows:
        key, _ = issuer_of(r["name"])
        label = key or "未接每日PCF"
        by_issuer.setdefault(label, [0, 0])
        by_issuer[label][1] += 1
        if r["code"] in ok:
            new_h, new_date = ok[r["code"]]
            # 舊日期不覆寫較新的持股
            if not r.get("holdings") or not new_date or not r.get("holdingsDate") \
                    or new_date >= r["holdingsDate"]:
                r["holdings"], r["holdingsDate"] = new_h, new_date
                by_issuer[label][0] += 1
    path.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")))
    print(f"成分股更新 {len(ok)}/{len(rows)} 檔")
    for k, (a, b) in sorted(by_issuer.items(), key=lambda x: -x[1][1]):
        print(f"  {k}: {a}/{b}")


if __name__ == "__main__":
    main()
