#!/usr/bin/env python3
"""飆股雷達附加資料：集保大戶/散戶持股（週）、月營收、內部人持股比率（月）。
來源：集保結算所開放資料、證交所/櫃買中心 OpenAPI（公開資訊觀測站申報）。
歷史以累積方式保存於 data/extras.json（每次執行 append 新一期，不覆蓋舊期）。
大戶=持股400張以上（分級12-15，12級為400,001-600,000股）佔集保庫存比例；散戶=50張以下（分級1-8）。"""
import csv, io, json, pathlib, re
import requests

ROOT = pathlib.Path(__file__).resolve().parent
H = {"User-Agent": "Mozilla/5.0"}

def get(url):
    r = requests.get(url, headers=H, timeout=60)
    r.raise_for_status()
    return r

def holders():
    text = get("https://smart.tdcc.com.tw/opendata/getOD.ashx?id=1-5").content.decode("utf-8-sig")
    out = {}
    for row in csv.DictReader(io.StringIO(text)):
        code = row["證券代號"].strip()
        # 一般股4碼＋ETF（00開頭，如0050/006208/00878）都收
        if not re.fullmatch(r"[1-9]\d{3}|00\d{2,4}[A-Z]?", code):
            continue
        lvl = int(row["持股分級"]); pct = float(row["占集保庫存數比例%"] or 0)
        e = out.setdefault(code, {"date": row["資料日期"], "big": 0.0, "retail": 0.0})
        if 12 <= lvl <= 15: e["big"] += pct  # >400張
        if lvl <= 8: e["retail"] += pct
    for e in out.values():
        e["big"] = round(e["big"], 2); e["retail"] = round(e["retail"], 2)
        d = e["date"]; e["date"] = f"{d[:4]}-{d[4:6]}-{d[6:]}"
    return out

def revenue():
    out = {}
    for url in ("https://openapi.twse.com.tw/v1/opendata/t187ap05_L",
                "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap05_O"):
        for row in get(url).json():
            code = row["公司代號"].strip()
            if not re.fullmatch(r"[1-9]\d{3}", code): continue
            ym = row["資料年月"]  # 民國11511
            ym = f"{int(ym[:3])+1911}-{ym[3:]}"
            rev = float(row["營業收入-當月營收"] or 0) / 100000  # 千元->億
            yoy = row.get("營業收入-去年同月增減(%)")
            out[code] = {"ym": ym, "rev": round(rev, 2),
                         "yoy": round(float(yoy), 1) if yoy not in (None, "", "-") else None}
    return out

def insider(capital, issued=None):
    """內部人持股：同一人兼多職稱只算一次（本人+關係人）/ 實際發行股數 %"""
    issued = issued or {}
    people = {}
    for url in ("https://openapi.twse.com.tw/v1/opendata/t187ap11_L",
                "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap11_O",
                "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap11_R"):
        for row in get(url).json():
            code = (row.get("公司代號") or row.get("SecuritiesCompanyCode") or "").strip()
            if not re.fullmatch(r"[1-9]\d{3}", code): continue
            def n(k):
                try: return float(str(row.get(k, 0)).replace(",", "") or 0)
                except ValueError: return 0
            e = people.setdefault(code, {"ym": row["資料年月"], "p": {}})
            u = e["p"].setdefault(str(row.get("姓名", "")).strip(), [0.0, 0.0])
            u[0] = max(u[0], n("目前持股"))
            u[1] = max(u[1], n("內部人關係人目前持股合計"))
    out = {}
    for code, e in people.items():
        total = issued.get(code) or (capital.get(code) or 0) * 1e7
        if not total: continue
        held = sum(cur + rel for cur, rel in e["p"].values())
        if held > total:  # 家族關係人重疊，改本人合計+最大一筆關係人
            held = sum(cur for cur, rel in e["p"].values()) + max(rel for cur, rel in e["p"].values())
        ym = e["ym"]; ym = f"{int(ym[:3])+1911}-{ym[3:]}"
        out[code] = {"ym": ym, "pct": round(held / total * 100, 2)}
    return out

def main():
    stocks = json.loads((ROOT / "data/stocks.json").read_text())
    capital = {s["code"]: s.get("capital") for s in stocks["stocks"]}
    path = ROOT / "data/extras.json"
    data = json.loads(path.read_text()) if path.exists() else {}
    issued_path = ROOT / "data/issued_shares.json"
    issued = json.loads(issued_path.read_text()) if issued_path.exists() else {}
    h, r, ins = holders(), revenue(), insider(capital, issued)
    for code, e in h.items():
        arr = data.setdefault(code, {}).setdefault("h", [])
        arr[:] = [x for x in arr if x[0] != e["date"]]  # 同期去重（新值覆蓋）
        arr.append([e["date"], e["big"], e["retail"]])
        arr.sort(key=lambda x: x[0])
    for code, e in r.items():
        arr = data.setdefault(code, {}).setdefault("rev", [])
        arr[:] = [x for x in arr if x[0] != e["ym"]]
        arr.append([e["ym"], e["rev"], e["yoy"]])
        arr.sort(key=lambda x: x[0])
    for code, e in ins.items():
        arr = data.setdefault(code, {}).setdefault("ins", [])
        arr[:] = [x for x in arr if x[0] != e["ym"]]
        arr.append([e["ym"], e["pct"]])
        arr.sort(key=lambda x: x[0])
    path.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")))
    print("holders", len(h), "revenue", len(r), "insider", len(ins), "bytes", path.stat().st_size)
    print("2330", data.get("2330"), "6108", data.get("6108"))

if __name__ == "__main__":
    main()
