#!/usr/bin/env python3
"""ETF 成分股每日更新：抓各投信官網公開 PCF/投資組合，寫入 data/etf.json
每列 holdings=[[名稱,權重%],...] 前十大、holdingsDate=資料日期。
抓不到的保留舊資料；不動其他欄位（bars/divs/chip/expense/holders 等）。
已接：元大、富邦、群益、中國信託、凱基、永豐、復華、第一金、統一、野村、國泰(常被擋)。
未接：兆豐(Akamai擋)、台新、玉山、大華銀、聯博、安聯、摩根、貝萊德、富蘭克林、街口、聯邦、華南等。
"""
import datetime as dt
import html as htmlmod
import json
import pathlib
import re
import time
import urllib.request
import http.cookiejar
import subprocess
import threading
_CTBC_LOCK = threading.Lock()
from concurrent.futures import ThreadPoolExecutor

BASE = pathlib.Path(__file__).resolve().parent
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
TODAY = dt.date.today()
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
        # 部分投信擋 python TLS 指紋（403/IncompleteRead），改用 curl
        cmd = ["curl", "-s", "-m", str(timeout), "-A", h["User-Agent"],
               "-H", "Content-Type: application/json"]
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
             if n and w is not None and w > 0 and "現金" not in n and "CASH" not in n.upper()]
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
        for url in ("https://www.fsitc.com.tw/", "https://www.fsitc.com.tw/Fund/ETF.aspx"):
            try:
                t = htmlmod.unescape(req(url))
            except Exception:
                continue
            for fid, c in re.findall(r"FundDetail\.aspx\?ID=([A-Za-z0-9]+)[^<]{0,300}?(\d{4,6}[A-Z]?)", t):
                _first_map.setdefault(c, fid)
            for c, fid in re.findall(r"(\d{4,6}[A-Z]?)[^<]{0,300}?FundDetail\.aspx\?ID=([A-Za-z0-9]+)", t):
                _first_map.setdefault(c, fid)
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
        if str(x.get("group")) == "1":
            pairs.append((x.get("B", ""), num(x.get("C"))))
        date = date or norm_date(x.get("sdate"))
    h = top10(pairs)
    return (h, date) if h else None


_uni_map = None


def ezmoney(code):
    global _uni_map
    cj = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))

    def fetch(fc):
        try:
            out = subprocess.run(
                ["curl", "-s", "-m", "25", "-A", UA["User-Agent"],
                 "-c", "/tmp/ezmoney_cookies.txt", "-b", "/tmp/ezmoney_cookies.txt",
                 "-L", f"https://www.ezmoney.com.tw/ETF/Fund/Info?FundCode={fc}"],
                capture_output=True, timeout=30)
            return out.stdout.decode("utf-8", "ignore")
        except Exception:
            return ""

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


def cathay(code):
    global _cathay_map
    if _cathay_map is None:
        j = get_json("https://cwapi.cathaysite.com.tw/api/ETF/GetRealTimeEstimateNavList")
        _cathay_map = {x["stockCode"]: x["fundCode"]
                       for x in (j or {}).get("result") or []}
    fc = _cathay_map.get(code)
    if not fc:
        return None
    j = get_json("https://cwapi.cathaysite.com.tw/api/ETF/GetETFAssets"
                 f"?FundCode={fc}&status=1")
    date = norm_date(((j or {}).get("result") or {}).get("preDate")) or TODAY.isoformat()
    j = get_json("https://cwapi.cathaysite.com.tw/api/ETF/GetETFDetailStockList"
                 f"?FundCode={fc}&SearchDate={date}&status=1")
    pairs = [(x.get("stockName", ""), num(x.get("weights")))
             for x in (j or {}).get("result") or []]
    h = top10(pairs)
    return (h, date) if h else None


ISSUERS = [
    ("元大", yuanta), ("富邦", fubon), ("群益", capital), ("中信", ctbc),
    ("凱基", kgi), ("永豐", sinopac), ("復華", fhtrust), ("第一金", first),
    ("統一", ezmoney), ("野村", nomura), ("國泰", cathay),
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
    by_issuer = {}
    for r in rows:
        key, _ = issuer_of(r["name"])
        by_issuer.setdefault(key or "未接", [0, 0])
        by_issuer[key or "未接"][1] += 1
        if r["code"] in ok:
            r["holdings"], r["holdingsDate"] = ok[r["code"]]
            by_issuer[key][0] += 1
    path.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")))
    print(f"成分股更新 {len(ok)}/{len(rows)} 檔")
    for k, (a, b) in sorted(by_issuer.items(), key=lambda x: -x[1][1]):
        print(f"  {k}: {a}/{b}")


if __name__ == "__main__":
    main()
