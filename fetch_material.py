#!/usr/bin/env python3
"""重大訊息：證交所 OpenAPI 上市公司每日重大訊息 + 櫃買中心上櫃公司每日重大訊息
-> data/material.json（公開來源，可重跑；與舊資料合併累積近21天，
任一來源失敗保留舊資料，兩邊都失敗不覆寫）。分類依主旨關鍵字。"""
import json, re, sys, time
from datetime import datetime, timezone, timedelta
from pathlib import Path
import requests

OUT = Path(__file__).parent / "data" / "material.json"
S = requests.Session(); S.headers.update({"User-Agent": "Mozilla/5.0"})

CATS = [
    ("停牌", re.compile(r"停牌|暫停交易|停止買賣|恢復交易|終止上市|終止上櫃|下市|下櫃")),
    ("庫藏股", re.compile(r"庫藏股|買回本公司|買回.*股份")),
    ("增資減資", re.compile(r"現金增資|增資|減資|私募|發行新股|資本額變更|股本變更")),
    ("董監異動", re.compile(
        r"董監|董事(長)?[^，。]{0,12}(辭任|解任|異動|改選|補選|就任|推選|委任|變動)"
        r"|監察人[^，。]{0,12}(辭任|解任|異動|改選|補選|就任|變動)"
        r"|(總經理|經理人|財務主管|會計主管|發言人)[^，。]{0,12}(異動|辭任|聘任|委任|變動|解任)")),
    ("季報年報", re.compile(
        r"財務報告|財務報表|財報|年報|季報|自結|損益|每股盈餘|營業收入|合併營收|營收公告|獲利")),
]

def classify(title):
    t = title or ""
    # 資金貸與／背書保證只是提到最近期財報淨值，不是財報公布
    if re.search(r"資金貸與|背書保證", t):
        return "其他"
    if re.search(r"薪酬委員|薪資報酬委員|審計委員", t):
        return "其他"
    for name, pat in CATS:
        if pat.search(title or ""):
            return name
    return "其他"

def roc_date(s):
    s = (s or "").strip()
    if re.fullmatch(r"\d{7}", s):
        return f"{int(s[:3])+1911:04d}-{s[3:5]}-{s[5:7]}"
    return None

def roc_time(s):
    s = (s or "").strip().zfill(6)
    if re.fullmatch(r"\d{6}", s):
        return f"{s[:2]}:{s[2:4]}:{s[4:6]}"
    return s

def get_json(url):
    last = None
    for i in range(3):
        try:
            r = S.get(url, timeout=60)
            r.raise_for_status()
            return r.json()
        except Exception as e:
            last = e
            time.sleep(3 * (i + 1))
    raise last

def fetch_twse():
    j = get_json("https://openapi.twse.com.tw/v1/opendata/t187ap04_L")
    rows = []
    for r in j:
        d = roc_date(r.get("發言日期"))
        title = (r.get("主旨 ") or r.get("主旨") or "").strip()
        if not d or not title:
            continue
        rows.append({"date": d, "time": roc_time(r.get("發言時間")),
                     "code": (r.get("公司代號") or "").strip(),
                     "name": (r.get("公司名稱") or "").strip(),
                     "market": "上市", "title": title,
                     "cat": classify(title),
                     "content": (r.get("說明") or "").strip()[:6000]})
    return rows

def fetch_tpex():
    j = get_json("https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap04_O")
    rows = []
    for r in j:
        d = roc_date(r.get("發言日期"))
        title = (r.get("主旨") or "").strip()
        if not d or not title:
            continue
        rows.append({"date": d, "time": roc_time(r.get("發言時間")),
                     "code": (r.get("SecuritiesCompanyCode") or "").strip(),
                     "name": (r.get("CompanyName") or "").strip(),
                     "market": "上櫃", "title": title,
                     "cat": classify(title),
                     "content": (r.get("說明") or "").strip()[:6000]})
    return rows

def main():
    old = {}
    if OUT.exists():
        try:
            old = json.loads(OUT.read_text())
        except Exception:
            old = {}
    merged = {}
    for r in old.get("rows", []):
        r["cat"] = classify(r.get("title"))
        merged[(r.get("code"), r.get("date"), r.get("time"), r.get("title"))] = r
    errors, got_any = [], False
    for market, fn in (("上市", fetch_twse), ("上櫃", fetch_tpex)):
        try:
            got = fn()
            if not got:
                raise RuntimeError("空資料")
            got_any = True
            for r in got:
                merged[(r["code"], r["date"], r["time"], r["title"])] = r
            print(market, len(got))
        except Exception as e:
            errors.append(f"{market}: {e}")
            print("保留舊資料", market, e, file=sys.stderr)
    if not got_any and not merged:
        print("兩來源皆失敗且無舊資料，不覆寫", file=sys.stderr)
        return 1
    today = datetime.now(timezone(timedelta(hours=8))).date()
    cutoff = (today - timedelta(days=21)).isoformat()
    rows = [r for r in merged.values() if r["date"] >= cutoff]
    rows.sort(key=lambda r: (r["date"], r["time"], r["code"]), reverse=True)
    out = {"updated": datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M"),
           "source": "證交所OpenAPI上市公司每日重大訊息／櫃買中心上櫃公司每日重大訊息（MOPS公開資訊）",
           "errors": errors, "rows": rows}
    OUT.write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")))
    from collections import Counter
    print("寫入", OUT, len(rows), "筆", Counter(r["cat"] for r in rows),
          rows[-1]["date"] if rows else "-", "~", rows[0]["date"] if rows else "-")
    return 0

if __name__ == "__main__":
    sys.exit(main())
