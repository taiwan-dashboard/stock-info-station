#!/usr/bin/env python3
"""實際發行股數：證交所/櫃買中心公司基本資料（上市/上櫃/興櫃）。
內部人持股比率分母用實際發行股數，非10元面額公司不能用股本/10推算。"""
import json, pathlib
import requests
ROOT = pathlib.Path(__file__).resolve().parent
H = {"User-Agent": "Mozilla/5.0"}
def main():
    out = {}
    d = requests.get("https://openapi.twse.com.tw/v1/opendata/t187ap03_L", headers=H, timeout=60).json()
    for row in d:
        code = str(row.get("公司代號", "")).strip()
        shares = row.get("已發行普通股數或TDR原股發行股數")
        if code and shares:
            out[code] = int(float(str(shares).replace(",", "")))
    for ds in ("mopsfin_t187ap03_O", "mopsfin_t187ap03_R"):
        d = requests.get(f"https://www.tpex.org.tw/openapi/v1/{ds}", headers=H, timeout=60).json()
        for row in d:
            code = str(row.get("SecuritiesCompanyCode", "")).strip()
            shares = row.get("IssueShares")
            if code and shares:
                out[code] = int(float(str(shares).replace(",", "")))
    path = ROOT / "data/issued_shares.json"
    path.write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")))
    print("issued shares", len(out), "3031", out.get("3031"), "4157", out.get("4157"), "7895", out.get("7895"))
if __name__ == "__main__":
    main()
