#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
股市DNA「大盤分頁」副圖資料抓取，輸出 data/market_extra.json。

欄位與來源（官方公開，不造假）：
  foreignNet 外資買賣超（億）：證交所 BFI82U 三大法人買賣金額統計表，
      「外資及陸資(不含外資自營商)」買賣差額 ÷ 1e8。
  trustNet   投信買賣超（億）：同上 BFI82U「投信」買賣差額 ÷ 1e8。
  marginBal  融資餘額（億）：證交所 MI_MARGN（selectType=MS）信用交易統計
      「融資金額(仟元)」今日餘額 ÷ 100000。
  shortBal   融券餘額（張）：同上 MI_MARGN「融券(交易單位)」今日餘額。
  sbl        借券賣出餘額（張，上市+上櫃合計，含 ETF 等全部標的）：
      逐日直抓證交所 TWT93U 與櫃買中心 margin/sbl「信用額度總量管制
      餘額表」借券賣出「當日餘額」（單位：股）全標的加總 ÷1000。
      注意不可只加總四位數普通股：ETF（00 開頭）借券賣出量很大，
      2026-12-18 上市普通股約 1,262 萬張、含 ETF 合計 1,737 萬張
      （與證交所合計列、玩股網公布值一致）；上櫃含 ETF 約 197 萬張，
      上市+上櫃合計約 1,934 萬張。screen.json 逐股值僅普通股，
      不可用來算全市場合計。預設直抓近 260 天覆寫，--full 補全部；
      兩市場都成功才寫入，失敗保留舊值。
  marginMaint 上市櫃整體融資維持率（%，含 ETF，2026-12-22 使用者改）：
      官方資料自行計算 = (上市+上櫃 Σ收盤價×融資餘額張×1000)
      ÷ (上市+上櫃融資金額) × 100。上市逐股融資餘額與融資金額
      來自證交所 MI_MARGN selectType=ALL、收盤價 MI_INDEX；
      上櫃逐股資餘額與融資金合計來自櫃買中心 margin/balance
      summary、收盤價 afterTrading/dailyQuotes。無收盤價個股不計
      入市值；2026-12-18 上市158.77/上櫃156.16/整體158.16
      （愛玩股公布值），與籌碼K的147不同（其公式未公開）。
      預設補最近約 1 年（250 個交易日），--full 補近 3 年全部。
  govNet     官股買賣超（億）：fetch_gov() 抓 HiStock 八大官股公開頁
      （broker8.aspx）的 SumMoney 走勢資料。證交所、櫃買中心、財政部
      均無八大公股行庫買賣超彙總的官方公開統計，該數字由券商分點
      進出彙總八大行庫分點而得；2026-12-21 使用者說明本 App 為
      個人使用後加上此來源。該頁僅提供近約 121 個交易日，歷史
      無法再往前補，之後靠每天排程接續累積；抓取失敗保留舊值。
      不要因「無官方來源」誤刪此欄位。

交易日對齊：以 data/market.json 的 rows 日期為準（近 3 年）；無 market.json
時退回近 N 天平日逐日試抓（非交易日官方回空自動略過）。
可重跑增量合併：已抓到的欄位不重抓，失敗保留舊資料，每 50 天存檔一次。
增量模式（預設）只補近 30 個交易日的缺口與新日期（舊缺口不每班重抓，
避免被擋來源拖慢）；--full／--days 才處理更早的缺口。

用法：
  python3 fetch_market_extra.py            # 增量：只補缺的日期/欄位
  python3 fetch_market_extra.py --days 90  # 只處理最近 90 個交易日
  python3 fetch_market_extra.py --full     # 全部重抓，並補齊近3年融資維持率
"""
import argparse
import gzip
import json
import os
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, timedelta

BASE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(BASE, "data", "market_extra.json")
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) stock-info-station/1.0",
      "Accept-Encoding": "gzip"}  # 大表須 gzip，否則回應易被截斷
FIELDS = ["sbl", "marginMaint", "foreignNet", "trustNet", "dealerNet", "govNet", "marginBal", "shortBal"]


def num(s):
    try:
        return float(str(s).replace(",", "").strip())
    except (ValueError, AttributeError):
        return None


def get_json(url, tries=3, timeout=40):
    # requests 對證交所大表較穩（urllib 常 IncompleteRead 截斷），無則退回 urllib
    try:
        import requests
    except ImportError:
        requests = None
    for i in range(tries):
        try:
            if requests is not None:
                r = requests.get(url, headers=UA, timeout=timeout)
                r.raise_for_status()
                return r.json()
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read()
                if r.headers.get("Content-Encoding") == "gzip":
                    raw = gzip.decompress(raw)
                return json.loads(raw.decode("utf-8", "ignore"))
        except Exception:
            if i == tries - 1:
                return None
            time.sleep(2.5 * (i + 1))
    return None


def fetch_gov():
    """官股買賣超（億）：HiStock 八大官股頁面公開走勢資料（個人使用）。"""
    import re as _re, datetime as _dt
    try:
        req = urllib.request.Request("https://histock.tw/stock/broker8.aspx",
                                     headers={"User-Agent": "Mozilla/5.0"})
        html = urllib.request.urlopen(req, timeout=30).read().decode("utf-8", "ignore")
        m = _re.search(r'"SumMoney":"(\[\[.*?\]\])"', html)
        if not m: return {}
        out = {}
        for ts, v in json.loads(m.group(1)):
            d = _dt.datetime.fromtimestamp(ts/1000, _dt.timezone(_dt.timedelta(hours=8))).strftime("%Y-%m-%d")
            out[d] = round(v, 2)
        return out
    except Exception as e:
        print("官股抓取失敗", e, flush=True); return {}

def fetch_day(dstr):
    """回傳該日 dict（抓不到的欄位不放），非交易日/全失敗回 {}。"""
    ymd = dstr.replace("-", "")
    out = {}
    j = get_json(f"https://www.twse.com.tw/rwd/zh/fund/BFI82U?dayDate={ymd}&type=day&response=json")
    if j and j.get("stat") == "OK":
        for r in j.get("data") or []:
            if r[0].startswith("外資及陸資"):
                v = num(r[3])
                if v is not None:
                    out["foreignNet"] = round(v / 1e8, 2)
            elif r[0] == "投信":
                v = num(r[3])
                if v is not None:
                    out["trustNet"] = round(v / 1e8, 2)
            elif r[0] == "自營商(自行買賣)":
                v = num(r[3])
                if v is not None:
                    out["_dealerSelf"] = v
            elif r[0] == "自營商(避險)":
                v = num(r[3])
                if v is not None:
                    out["_dealerHedge"] = v
    if "_dealerSelf" in out or "_dealerHedge" in out:
        out["dealerNet"] = round((out.pop("_dealerSelf",0)+out.pop("_dealerHedge",0))/1e8,2)
    time.sleep(0.15)
    j = get_json(f"https://www.twse.com.tw/rwd/zh/marginTrading/MI_MARGN?date={ymd}&selectType=MS&response=json")
    if j and j.get("stat") == "OK":
        for t in j.get("tables") or []:
            for r in t.get("data") or []:
                if r[0].startswith("融資金額"):
                    v = num(r[5])
                    if v is not None:
                        out["marginBal"] = round(v / 100000, 2)  # 仟元 -> 億
                elif r[0].startswith("融券"):
                    v = num(r[5])
                    if v is not None:
                        out["shortBal"] = int(v)
    return out


def fetch_margin_maint_day(dstr):
    """上市櫃整體融資維持率（%）：(上市+上櫃融資餘額市值) ÷ (上市+上櫃融資金額) ×100。"""
    ymd = dstr.replace("-", "")
    j = get_json(f"https://www.twse.com.tw/rwd/zh/marginTrading/MI_MARGN?date={ymd}&selectType=ALL&response=json", tries=5)
    if not j or j.get("stat") != "OK" or len(j.get("tables") or []) < 2:
        return None
    amount = None
    for r in j["tables"][0].get("data") or []:
        if str(r[0]).startswith("融資金額"):
            v = num(r[5])
            amount = v * 1000 if v else None  # 仟元 -> 元
    bal = {}
    for r in j["tables"][1].get("data") or []:
        v = num(r[6])  # 融資今日餘額（張）
        if v:
            bal[str(r[0]).strip()] = v
    if not amount or not bal:
        return None
    time.sleep(0.15)
    j = get_json(f"https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX?date={ymd}&type=ALLBUT0999&response=json", tries=5)
    if not j or j.get("stat") != "OK":
        return None
    close = {}
    for t in j.get("tables") or []:
        fields = t.get("fields") or []
        if "收盤價" not in fields or "證券代號" not in fields:
            continue
        ci, pi = fields.index("證券代號"), fields.index("收盤價")
        for r in t.get("data") or []:
            v = num(r[pi])  # "--"（停牌/無成交）-> None，不計入市值
            if v:
                close[str(r[ci]).strip()] = v
    if len(close) < 500:
        return None
    mv = sum(bal[c] * 1000 * close[c] for c in bal if c in close)
    if not mv:
        return None
    # 上櫃：逐股資餘額 + 融資金合計（櫃買中心），收盤價 dailyQuotes
    roc = f"{int(dstr[:4]) - 1911}/{dstr[5:7]}/{dstr[8:10]}"
    j = get_json("https://www.tpex.org.tw/web/stock/margin_trading/margin_balance/"
                 f"margin_bal_result.php?l=zh-tw&o=json&d={roc}", tries=5)
    t = (j or {}).get("tables", [{}])[0]
    obal, oamount = {}, None
    for r in t.get("data") or []:
        v = num(r[6])  # 資餘額（張）
        if v:
            obal[str(r[0]).strip()] = v
    for r in t.get("summary") or []:
        if len(r) > 6 and "融資金" in str(r[1]):
            v = num(r[6])  # 融資金今日餘額（仟元）
            oamount = v * 1000 if v else None
    if not obal or not oamount:
        return None
    time.sleep(0.15)
    j = get_json("https://www.tpex.org.tw/www/zh-tw/afterTrading/dailyQuotes"
                 f"?date={dstr.replace('-', '/')}&response=json", tries=5)
    oclose = {}
    for t in (j or {}).get("tables") or []:
        fields = t.get("fields") or []
        if "收盤" not in fields or "代號" not in fields:
            continue
        ci, pi = fields.index("代號"), fields.index("收盤")
        for r in t.get("data") or []:
            v = num(r[pi])
            if v:
                oclose[str(r[ci]).strip()] = v
    if len(oclose) < 300:
        return None
    omv = sum(obal[c] * 1000 * oclose[c] for c in obal if c in oclose)
    if not omv:
        return None
    return round((mv + omv) / (amount + oamount) * 100, 2)


def fetch_sbl_day(dstr):
    """借券賣出餘額上市+上櫃合計（張）：兩市場全標的（含 ETF）加總。

    TWT93U / 櫃買 margin/sbl 欄位 12 = 借券賣出當日餘額，單位股。
    證交所表末有「合計」列（代號空白），加總時排除並用來交叉核對。
    兩市場都成功才回傳，避免只抓到單一市場而低估。
    """
    total_shares, got_twse, got_tpex = 0.0, False, False
    j = get_json(f"https://www.twse.com.tw/rwd/zh/marginTrading/TWT93U?date={dstr.replace('-','')}&response=json", tries=2, timeout=15)
    if j and j.get("data"):
        subtotal, official = 0.0, None
        for r in j["data"]:
            if len(r) <= 12:
                continue
            code = str(r[0]).strip()
            if not code:  # 合計列
                official = num(r[12])
                continue
            subtotal += num(r[12]) or 0
        if subtotal > 0 and (official is None or abs(subtotal - official) < 1000):
            total_shares += subtotal
            got_twse = True
    time.sleep(0.15)
    y, m, dd = dstr.split("-")
    j = get_json(f"https://www.tpex.org.tw/www/zh-tw/margin/sbl?date={y}/{m}/{dd}&response=json", tries=2, timeout=15)
    if j and j.get("tables"):
        subtotal = 0.0
        for r in j["tables"][0].get("data") or []:
            if len(r) > 12 and str(r[0]).strip():
                subtotal += num(r[12]) or 0
        if subtotal > 0:
            total_shares += subtotal
            got_tpex = True
    return round(total_shares / 1000) if (got_twse and got_tpex) else None


def sbl_totals():
    """screen.json 逐股借券賣出餘額逐日加總 -> {date: 張}。"""
    path = os.path.join(BASE, "data", "screen.json")
    gz = path + ".gz"
    try:
        if os.path.exists(path):
            d = json.load(open(path, encoding="utf-8"))
        elif os.path.exists(gz):
            d = json.loads(gzip.open(gz, "rt", encoding="utf-8").read())
        else:
            return {}
    except Exception as e:
        print("screen.json 讀取失敗，sbl 留空:", e)
        return {}
    days = (d.get("meta") or {}).get("chartDays") or []
    totals = [0] * len(days)
    counts = [0] * len(days)
    for s in d.get("stocks") or []:
        for i, v in enumerate(s.get("sbl") or []):
            if v is not None and i < len(days):
                totals[i] += v
                counts[i] += 1
    return {days[i]: totals[i] for i in range(len(days)) if counts[i] > 100}


def trading_days():
    path = os.path.join(BASE, "data", "market.json")
    try:
        d = json.load(open(path, encoding="utf-8"))
        days = [r["date"] for r in d.get("rows") or [] if r.get("date")]
        if days:
            return sorted(days)
    except Exception:
        pass
    today = date.today()
    return [(today - timedelta(days=i)).isoformat()
            for i in range(365 * 3, -1, -1)
            if (today - timedelta(days=i)).weekday() < 5]


def load_existing():
    try:
        d = json.load(open(OUT, encoding="utf-8"))
        return {r["date"]: r for r in d.get("rows") or []}
    except Exception:
        return {}


def save(rows_by_date):
    rows = []
    for dstr in sorted(rows_by_date):
        r = {"date": dstr}
        for f in FIELDS:
            r[f] = rows_by_date[dstr].get(f)
        rows.append(r)
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    tmp = OUT + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"rows": rows}, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, OUT)
    return rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=0, help="只處理最近 N 個交易日")
    ap.add_argument("--full", action="store_true", help="全部重抓覆寫")
    ap.add_argument("--workers", type=int, default=5)
    ap.add_argument("--sbl-days", type=int, default=0,
                    help="強制直抓覆寫最近 N 天 sbl（一次性修正舊值用）")
    args = ap.parse_args()

    days = trading_days()
    if args.days:
        days = days[-args.days:]
    rows = load_existing()
    for dstr in days:
        rows.setdefault(dstr, {"date": dstr})

    gov = fetch_gov()
    for dstr, v in gov.items():
        if dstr in rows: rows[dstr]["govNet"] = v
    # sbl 不用 screen.json 加總（僅普通股、漏 ETF 會低估），改下方直抓

    # 增量預設只看近 30 個交易日；--full/--days 明確指定才往前補舊缺口
    scan_days = days if (args.full or args.days) else days[-30:]
    need = [d for d in scan_days if args.full or any(
        rows[d].get(f) is None for f in ("foreignNet", "trustNet", "dealerNet", "marginBal", "shortBal"))]
    print(f"交易日 {len(days)} 天（{days[0]} ~ {days[-1]}），需抓 {len(need)} 天", flush=True)

    done = 0
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        for dstr, got in zip(need, ex.map(fetch_day, need)):
            if got:
                rows[dstr].update(got)
            done += 1
            if done % 50 == 0:
                save(rows)
                print(f"  {done}/{len(need)}", flush=True)
            time.sleep(0.05)
    # 融資維持率逐日抓兩張全市場大表：預設只補最近 250 個交易日缺口，
    # --full 補全部（近3年）；已抓到的不重抓（--full 亦只補缺，避免覆寫好值）。
    mm_days = days if args.full else (days[-250:] if args.days else days[-30:])
    need_mm = [d for d in mm_days if rows[d].get("marginMaint") is None]
    if need_mm:
        print(f"融資維持率補齊 {len(need_mm)} 天（{need_mm[0]} ~ {need_mm[-1]}）", flush=True)
        done = 0
        with ThreadPoolExecutor(max_workers=min(args.workers, 4)) as ex:
            for dstr, v in zip(need_mm, ex.map(fetch_margin_maint_day, need_mm)):
                if v is not None:
                    rows[dstr]["marginMaint"] = v
                done += 1
                if done % 25 == 0:
                    save(rows); print(f"  marginMaint {done}/{len(need_mm)}", flush=True)
        save(rows)
    # sbl 逐日直抓兩市場大表：預設只補近 30 天缺口並覆寫最新 1 天
    # （當日值可能盤後修正）；--sbl-days N 強制覆寫最近 N 天
    # （一次性修正舊普通股加總值）；--full 覆寫全部。失敗保留舊值。
    if args.full:
        need_sbl = days
    elif args.sbl_days:
        need_sbl = days[-args.sbl_days:]
    else:
        need_sbl = sorted({d for d in days[-30:] if rows[d].get("sbl") is None}
                          | set(days[-1:]))
    if need_sbl:
        print(f"sbl 直抓覆寫 {len(need_sbl)} 天", flush=True)
        done = 0
        with ThreadPoolExecutor(max_workers=args.workers) as ex:
            futs = {ex.submit(fetch_sbl_day, d): d for d in need_sbl}
            for fut in as_completed(futs):
                v = fut.result()
                if v is not None:
                    rows[futs[fut]]["sbl"] = v
                done += 1
                if done % 25 == 0:
                    save(rows); print(f"  sbl {done}/{len(need_sbl)}", flush=True)
    out = save(rows)
    print(f"完成 {len(out)} 列 -> {OUT}")
    for f in FIELDS:
        n = sum(1 for r in out if r.get(f) is not None)
        print(f"  {f}: {n}/{len(out)} 天有值")
    if out:
        print("最新列:", json.dumps(out[-1], ensure_ascii=False))


if __name__ == "__main__":
    main()
