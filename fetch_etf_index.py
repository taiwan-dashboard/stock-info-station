#!/usr/bin/env python3
"""ETF追蹤指數：名稱（投信投顧公會SITCA ETF專區＋證交所ETF清單）寫入 data/etf.json indexName；
指數歷史月報酬（臺灣指數公司歷史指數值CSV報酬指數＋Yahoo主要指數）寫入 data/etf_index.json。
主動式ETF無追蹤指數，indexName=None。抓不到不造假。"""
import csv
import datetime as dt
import difflib
import html
import io
import json
import pathlib
import re
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

BASE = pathlib.Path(__file__).resolve().parent
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}


def get(url, timeout=30):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "ignore")


def get_json(url, timeout=30):
    try:
        return json.loads(get(url, timeout))
    except Exception:
        return None


def sitca_names():
    """SITCA ETF專區（上市+上櫃，含追蹤指數）；最新月份未公布時往前找。"""
    now = dt.datetime.now(dt.timezone(dt.timedelta(hours=8)))
    for back in range(0, 4):
        y, m = now.year, now.month - back
        while m <= 0:
            m += 12; y -= 1
        try:
            s = get(f"https://www.sitca.org.tw/ROC/SITCA_ETF/etf_info2.aspx?txtYM={y}{m:02d}&txtR1=0", 60)
        except Exception:
            continue
        out = {}
        for r in re.findall(r"<tr[^>]*>(.*?)</tr>", s, re.S | re.I):
            p = [re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", c))).strip()
                 for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", r, re.S | re.I)]
            if len(p) >= 9 and re.fullmatch(r"[0-9A-Z]{4,6}", p[3] or ""):
                out[p[3]] = p[8]
        if len(out) > 200:
            print(f"SITCA {y}{m:02d} 共{len(out)}檔")
            return out
    return {}


def twse_names():
    j = get_json("https://www.twse.com.tw/rwd/zh/ETF/list?response=json") or {}
    return {r[1].strip(): (r[4] or "").strip() for r in j.get("data") or []}


def norm(s):
    s = (s or "").lower()
    s = re.sub(r"\(.*?\)|（.*?）", "", s)
    for a in ("臺灣指數公司", "台灣指數公司", "上市上櫃", "factset"):
        s = s.replace(a, "")
    s = s.replace("臺灣", "台灣")
    return re.sub(r"[^0-9a-z\u4e00-\u9fff]", "", s)


def tip_index_map(cache):
    """臺灣指數公司指數清單（中文名→代碼）；中文名逐頁抓h1，快取在etf_index.json。"""
    j = get_json("https://backend.taiwanindex.com.tw/api/indexes", 60) or []
    names = dict(cache)  # code -> 中文名

    def one(x):
        try:
            s = get(f"https://www.taiwanindex.com.tw/indexes/{x['code']}", 25)
            m = re.search(r"<h1[^>]*>([^<]+)</h1>", s)
            return x["code"], (m.group(1).strip() if m else None)
        except Exception:
            return x["code"], None

    todo = [x for x in j if x["code"] not in names]
    if todo:
        print("TIP中文名補抓", len(todo), "個指數")
        with ThreadPoolExecutor(max_workers=12) as ex:
            for code, zh in ex.map(one, todo):
                if zh:
                    names[code] = zh
    out = []
    for x in j:
        out.append({"code": x["code"], "zh": names.get(x["code"]), "en": x.get("name")})
    return out, names


def match_tip(index_name, tip):
    parts = [index_name] + [a or b for a, b in
                            re.findall(r"\(([^)]+)\)|（([^）]+)）", index_name)]
    for p in parts:
        n = norm(p)
        if not n:
            continue
        for t in tip:
            if n in (norm(t["zh"]), norm(t["en"])):
                return t["code"]
    # 模糊比對（中文名）：臺灣指數公司特選… vs 官網短名
    n = norm(index_name)
    best, score = None, 0
    for t in tip:
        if not t["zh"]:
            continue
        s = difflib.SequenceMatcher(None, n, norm(t["zh"])).ratio()
        if s > score:
            best, score = t, s
    if best and score >= 0.78:
        return best["code"]
    return None


def monthly_returns(pairs):
    """[(ym, close)] -> (tr, pr) 同序列月報酬 [[ym, ret], ...] 近60個月"""
    close = {}
    for ym, c in pairs:
        if c:
            close[ym] = c
    ks = sorted(close)
    out = []
    for i in range(1, len(ks)):
        # 只算連續月份
        y0, m0 = map(int, ks[i - 1].split("-")); y1, m1 = map(int, ks[i].split("-"))
        if (y1 * 12 + m1) - (y0 * 12 + m0) == 1 and close[ks[i - 1]] > 0:
            out.append([ks[i], round(close[ks[i]] / close[ks[i - 1]] - 1, 4)])
    return out[-60:]


def tip_history(code):
    """臺灣指數公司歷史指數值CSV：報酬指數(tr)+價格指數(pr)月報酬。"""
    end = dt.date.today().isoformat()
    url = (f"https://backend.taiwanindex.com.tw/api/download/history"
           f"?lang=tw&code={urllib.parse.quote(code)}&start=2015-01-01&end={end}")
    try:
        s = get(url, 60)
    except Exception:
        return None
    rows = list(csv.reader(io.StringIO(s.lstrip("\ufeff"))))
    if len(rows) < 13:
        return None
    pr_pairs, tr_pairs = [], []
    for r in rows[1:]:
        try:
            ym = r[0].strip()[:7].replace("/", "-")
            pr_pairs.append((ym, float(r[1].replace(",", ""))))
            tr_pairs.append((ym, float(r[2].replace(",", ""))))
        except Exception:
            continue
    # CSV新到舊，月收盤取每月第一筆（最新日）-> 反轉後覆寫
    def month_close(pairs):
        d = {}
        for ym, c in pairs:
            d.setdefault(ym, c)
        return sorted(d.items())
    tr = monthly_returns(month_close(tr_pairs))
    pr = monthly_returns(month_close(pr_pairs))
    if len(tr) < 12:
        return None
    return {"code": code, "source": "臺灣指數公司報酬指數", "tr": tr, "pr": pr}


# Yahoo主要指數（價格指數；S&P500用含息TR）。關鍵字->symbol，只對明確對應者
YAHOO_INDEX = [
    (r"標普\s*500|S&P\s*500", "^SP500TR"),
    (r"NASDAQ-?100|那斯達克\s*100|納斯達克\s*100", "^NDX"),
    (r"道瓊.*工業|道瓊斯工業|Dow Jones Industrial", "^DJI"),
    (r"費城半導體", "^SOX"),
    (r"日經\s*225|Nikkei\s*225", "^N225"),
    (r"東証股價|東證股價|TOPIX", "^TOPX"),
    (r"恒生指數|恆生指數", "^HSI"),
    (r"恒生中國企業|恆生中國企業", "^HSCE"),
    (r"KOSPI", "^KS11"),
    (r"EURO\s*STOXX\s*50|歐洲\s*STOXX\s*50", "^STOXX50E"),
    (r"發行量加權股價(?!報酬|日報酬)", "^TWII"),
    (r"滬深\s*300", "000300.SS"),
    (r"上證\s*50|上証\s*50", "000016.SS"),
    (r"NIFTY", "^NSEI"),
]


def yahoo_history(index_name):
    sym = None
    for pat, s in YAHOO_INDEX:
        if re.search(pat, index_name, re.I):
            sym = s; break
    if not sym:
        return None
    j = get_json(f"https://query2.finance.yahoo.com/v8/finance/chart/"
                 f"{urllib.parse.quote(sym)}?range=6y&interval=1mo")
    try:
        res = j["chart"]["result"][0]
        pairs = []
        for t, c in zip(res["timestamp"], res["indicators"]["quote"][0]["close"]):
            if c:
                pairs.append((dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime("%Y-%m"), c))
        rets = monthly_returns(pairs)
        if len(rets) < 12:
            return None
        return {"code": sym, "source": f"Yahoo指數{sym}（價格報酬）", "tr": rets, "pr": rets}
    except Exception:
        return None


def main():
    etf_path = BASE / "data" / "etf.json"
    data = json.loads(etf_path.read_text())
    rows = data["rows"]
    sit, tw = sitca_names(), twse_names()
    for r in rows:
        v = sit.get(r["code"]) or tw.get(r["code"]) or ""
        if "未追蹤" in v or v == "不適用":
            v = ""
        r["indexName"] = v or r.get("indexName")
    have = sum(1 for r in rows if r["indexName"])
    print(f"indexName {have}/{len(rows)}（其餘主動式無追蹤指數或來源未收錄）")
    if have == 0:
        print("indexName 全空（來源失敗），不寫回 etf.json/etf_index.json"); return
    etf_path.write_text(json.dumps(data, ensure_ascii=False))

    idx_path = BASE / "data" / "etf_index.json"
    old = {}
    if idx_path.exists():
        try:
            old = json.loads(idx_path.read_text())
        except Exception:
            old = {}
    tip, tip_names = tip_index_map(old.get("tipNames") or {})
    uniq = sorted({r["indexName"] for r in rows if r["indexName"]})

    def fetch_one(name):
        code = match_tip(name, tip)
        if code:
            h = tip_history(code)
            if h:
                return name, h
        return name, yahoo_history(name)

    indices = {}
    with ThreadPoolExecutor(max_workers=8) as ex:
        for name, h in ex.map(fetch_one, uniq):
            if h:
                indices[name] = h
    covered = sum(1 for r in rows if r["indexName"] in indices)
    print(f"指數歷史 {len(indices)}/{len(uniq)} 個指數，涵蓋ETF {covered}檔")
    if not indices and old.get("indices"):
        print("指數歷史全空，保留舊 etf_index.json 不覆寫"); return
    indices = {**old.get("indices", {}), **indices}  # 缺漏保留舊指數
    out = {"updated": dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).strftime("%Y-%m-%d %H:%M"),
           "tipNames": tip_names, "indices": indices}
    idx_path.write_text(json.dumps(out, ensure_ascii=False))
    print("完成 data/etf_index.json")


if __name__ == "__main__":
    main()
