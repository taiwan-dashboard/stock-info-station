#!/usr/bin/env python3
"""ETF籌碼副圖回補：把三大法人/借券/融資/當沖寫進 data/etf.json 每檔 chip。

chip 格式（index.html etfStock 讀取，單位皆張）：
  [[日期, [三大法人合計,外資,投信,自營]或None, 借券賣出餘額, 融資餘額, 當沖量], ...]
來源與個股 fetch_screen.py 同四張官方每日表，差別只在代號過濾：
fetch_screen 用 [1-9]\\d{3} 把 00 開頭 ETF 全濾掉，這裡改認 etf.json 清單代號。
  上市：TWSE T86 / TWT93U / MI_MARGN / TWTB4U
  上櫃：TPEX insti/dailyTrade / margin/sbl / margin/balance / intraday/stat
實測（2026-12-31、2025-06-16、2024-01-02）八張表都含 ETF 代號。

回補窗預設最近 750 個交易日（使用者 2027-01-01 選定，對齊 bars 全部
750 日，副圖整段有資料；--window 可調整）。交易日曆取 bars 日期聯集。
只填空：既有 chip 欄位非 None 不覆蓋（00917 舊種子保留）；
chip 日期只留該檔 bars 內的日期（前端以 bars 日期對齊）。
分批續跑：state（data/etf_chip_state.json）記已完成日期，
每跑一次補最新 N 個未完成日（新到舊），重複執行直到印出「已補齊」；
補齊後每日跑只補新交易日。單一市場抓不到的日期不標記完成，下一批再試
（已抓到的欄位先填入，fill-only 不會被重抓覆蓋）。
用法：python3 fetch_etf_chip.py [--batch 20] [--window 750] [--interval 0.4]
驗證可用 --etf-in/--etf-out/--state 指向 /tmp 副本，不動 data/。
"""
import argparse
import datetime as dt
import json
import pathlib
import time

import requests

import finmind_fallback

ROOT = pathlib.Path(__file__).resolve().parent
# 使用者2027-01-02決定：2026-10-23借券官方抓不到、FinMind備援402付費，
# 該日借券標無資料（維持None斷柱、不補假數字），其他類別照補齊後標記完成，
# 不再為這一天無限重試。官方若日後抓得到真資料仍會照填（fill-only）。
KNOWN_NO_DATA = {"2026-10-23": {1}}  # 日期 -> 欄位索引（1=借券）
S = requests.Session()
S.headers.update({"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})


def num(x):
    if x is None:
        return None
    x = str(x).replace(",", "").replace("+", "").strip()
    if x in ("", "--", "---", "X"):
        return None
    try:
        return float(x)
    except ValueError:
        return None


def get_json(url, tries=3):
    for i in range(tries):
        try:
            r = S.get(url, timeout=40)
            if r.ok:
                return r.json()
        except Exception:
            pass
        time.sleep(1.5 * (i + 1))
    return None


def _rows(j):
    rows = []
    if isinstance(j, dict):
        if isinstance(j.get("data"), list):
            rows += j["data"]
        for t in j.get("tables") or []:
            if isinstance(t, dict) and isinstance(t.get("data"), list):
                rows.append((t, t["data"]))
    return rows


def _flat(j):
    out = []
    if isinstance(j, dict):
        if isinstance(j.get("data"), list):
            out += j["data"]
        for t in j.get("tables") or []:
            if isinstance(t, dict) and isinstance(t.get("data"), list):
                out += t["data"]
    return out


def _ok_twse(j, day):
    return bool(j) and str(j.get("date")) == f"{day:%Y%m%d}" and _flat(j)


def _ok_tpex(j, day):
    return bool(j) and str(j.get("date")) == f"{day:%Y%m%d}" and _flat(j)


def inst_day(day, codes, interval=0.4):
    """三大法人買賣超（張）：{code:[總,外資,投信,自營]}，回傳 (dict, 成功市場數)"""
    out, ok = {}, 0
    j = get_json(f"https://www.twse.com.tw/rwd/zh/fund/T86?date={day:%Y%m%d}"
                 "&selectType=ALLBUT0999&response=json")
    time.sleep(interval)
    if _ok_twse(j, day):
        ok += 1
        for r in _flat(j):
            code = str(r[0]).strip()
            if code in codes and len(r) > 18:
                out[code] = [round((num(r[i]) or 0) / 1000) for i in (18, 4, 10, 11)]
    j = get_json(f"https://www.tpex.org.tw/www/zh-tw/insti/dailyTrade?date={day:%Y/%m/%d}"
                 "&type=Daily&sect=AL&response=json")
    time.sleep(interval)
    if _ok_tpex(j, day):
        ok += 1
        for r in _flat(j):
            code = str(r[0]).strip()
            if code in codes and len(r) >= 24:
                out[code] = [round((num(r[i]) or 0) / 1000) for i in (23, 4, 13, 22)]
    return out, ok


def sbl_day(day, codes, interval=0.4):
    """借券賣出餘額（張）：{code:張}"""
    out, ok = {}, 0
    j = get_json(f"https://www.twse.com.tw/rwd/zh/marginTrading/TWT93U?date={day:%Y%m%d}"
                 "&response=json")
    time.sleep(interval)
    if _ok_twse(j, day):
        ok += 1
        for r in _flat(j):
            code = str(r[0]).strip()
            if code in codes and len(r) > 12 and num(r[12]) is not None:
                out[code] = round(num(r[12]) / 1000)  # 空欄缺資料=null斷柱，不寫0
    j = get_json(f"https://www.tpex.org.tw/www/zh-tw/margin/sbl?date={day:%Y/%m/%d}"
                 "&response=json")
    time.sleep(interval)
    if _ok_tpex(j, day):
        ok += 1
        for r in _flat(j):
            code = str(r[0]).strip()
            if code in codes and len(r) > 12 and num(r[12]) is not None:
                out[code] = round(num(r[12]) / 1000)  # 空欄缺資料=null斷柱，不寫0
    return out, ok


def margin_day(day, codes, interval=0.4):
    """融資餘額（張）：{code:張}"""
    out, ok = {}, 0
    j = get_json(f"https://www.twse.com.tw/rwd/zh/marginTrading/MI_MARGN?date={day:%Y%m%d}"
                 "&selectType=ALL&response=json")
    time.sleep(interval)
    if _ok_twse(j, day):
        ok += 1
        for t, data in _rows(j):
            f = t.get("fields") or []
            if f and f[0] == "代號":
                for r in data:
                    code = str(r[0]).strip()
                    if code in codes and len(r) > 6:
                        out[code] = round(num(r[6]) or 0)
    j = get_json(f"https://www.tpex.org.tw/www/zh-tw/margin/balance?date={day:%Y/%m/%d}"
                 "&response=json")
    time.sleep(interval)
    if _ok_tpex(j, day):
        ok += 1
        for t, data in _rows(j):
            f = t.get("fields") or []
            mi = f.index("資餘額") if "資餘額" in f else 6
            for r in data:
                code = str(r[0]).strip()
                if code in codes and len(r) > mi:
                    out[code] = round(num(r[mi]) or 0)
    return out, ok


def daytrade_day(day, codes, interval=0.4):
    """當沖成交量（張）：{code:張}；非當沖標的不在表內維持 None，不填 0。"""
    out, ok = {}, 0
    for url, check in (
            (f"https://www.twse.com.tw/rwd/zh/dayTrading/TWTB4U?date={day:%Y%m%d}"
             "&selectType=All&response=json", _ok_twse),
            (f"https://www.tpex.org.tw/www/zh-tw/intraday/stat?type=Daily"
             f"&date={day:%Y/%m/%d}&response=json", _ok_tpex)):
        j = get_json(url)
        time.sleep(interval)
        if check(j, day):
            ok += 1
            for t, data in _rows(j):
                f = t.get("fields") or []
                if "當日沖銷交易成交股數" not in f or "證券代號" not in f:
                    continue
                ci, vi = f.index("證券代號"), f.index("當日沖銷交易成交股數")
                for r in data:
                    if len(r) <= max(ci, vi):
                        continue
                    code = str(r[ci]).strip()
                    if code in codes:
                        out[code] = round((num(r[vi]) or 0) / 1000)
    return out, ok


def _pick(r, names):
    for n in names:
        if r.get(n) is not None:
            return num(r[n])
    return None


def finmind_day(day, codes, values):
    """官方端點不全時 FinMind 備援逐檔補空欄（FINMIND_TOKEN 環境變數）。
    只補 values 內缺的欄位，抓不到留 None 不做假；額度/錯誤即停回已補部分。
    回傳補入欄位數。"""
    filled = 0
    cats = [
        (0, "TaiwanStockInstitutionalInvestorsBuySell"),
        (1, "TaiwanDailyShortSaleBalances"),
        (2, "TaiwanStockMarginPurchaseShortSale"),
        (3, "TaiwanStockDayTrading"),
    ]
    skip = KNOWN_NO_DATA.get(day.isoformat(), set())
    for idx, dataset in cats:
        if idx in skip:
            continue  # 已知無資料欄位不打備援，避免402擋住後面類別
        for code in sorted(codes):
            cur = values.setdefault(code, [None, None, None, None])
            if cur[idx] is not None:
                continue
            try:
                rows = finmind_fallback.finmind(dataset, code, day, day)
            except Exception as e:  # 額度402/付費400等：只停這一類，續試其他類別
                print(f"FinMind備援停止 {dataset}: {e}", flush=True)
                break
            rows = [r for r in rows if r.get("date") == day.isoformat()]
            if not rows:
                continue
            v = None
            if idx == 0:
                agg = {"foreign": 0, "trust": 0, "dealer": 0}
                seen = set()
                for r in rows:
                    name = str(r.get("name", ""))
                    key = ("foreign" if "Foreign" in name else
                           "trust" if "Investment_Trust" in name else
                           "dealer" if "Dealer" in name else None)
                    if key:
                        agg[key] += (num(r.get("buy")) or 0) - (num(r.get("sell")) or 0)
                        seen.add(key)
                if seen:
                    f, t, d = (round(agg[k] / 1000) for k in ("foreign", "trust", "dealer"))
                    v = [f + t + d, f, t, d]
            elif idx == 1:
                x = _pick(rows[0], ["SBLShortSalesCurrentDayBalance",
                                    "SecuritiesLendingBalance", "balance"])
                v = round(x) if x is not None else None
            elif idx == 2:
                x = _pick(rows[0], ["MarginPurchaseTodayBalance",
                                    "MarginPurchaseBalance"])
                v = round(x) if x is not None else None
            else:
                x = _pick(rows[0], ["Volume", "volume", "Trading_Volume"])
                v = round(x / 1000) if x is not None else None
            if v is not None:
                cur[idx] = v
                filled += 1
    # 清掉全空列
    for code in [c for c, v in values.items() if all(x is None for x in v)]:
        del values[code]
    return filled


def fetch_day(day, codes, interval=0.4):
    """回傳 ({code:[inst,sbl,margin,daytrade]}, 成功端點數/8, 各類成功市場數)"""
    inst, a = inst_day(day, codes, interval)
    sbl, b = sbl_day(day, codes, interval)
    margin, c = margin_day(day, codes, interval)
    daytrade, d = daytrade_day(day, codes, interval)
    values = {code: [inst.get(code), sbl.get(code), margin.get(code),
                     daytrade.get(code)]
              for code in codes
              if code in inst or code in sbl or code in margin or code in daytrade}
    return values, a + b + c + d, (a, b, c, d)


def apply_day(rows_by_code, bar_dates, day_iso, values):
    """只填空合併一天；回傳填入欄位數。"""
    filled = 0
    for code, vals in values.items():
        r = rows_by_code.get(code)
        if r is None or day_iso not in bar_dates.get(code, ()):
            continue
        chip = {c[0]: c for c in r.get("chip") or []}
        entry = chip.get(day_iso)
        if entry is None:
            if all(v is None for v in vals):
                continue
            entry = [day_iso, None, None, None, None]
            chip[day_iso] = entry
        for i, v in enumerate(vals, start=1):
            if entry[i] is None and v is not None:
                entry[i] = v
                filled += 1
        r["chip"] = [chip[k] for k in sorted(chip)]
    return filled


def prune_chip(rows, bar_dates):
    """刪掉不在該檔 bars 日期內的 chip（前端對不到、永遠畫不出來），其餘保留。"""
    for r in rows:
        chip = r.get("chip") or []
        if chip:
            keep = [c for c in chip if c[0] in bar_dates.get(r["code"], ())]
            if len(keep) != len(chip):
                r["chip"] = keep


def atomic_write(path, obj):
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def day_complete(day_iso, endpoints, cat_ok, cov, fm_filled, n_values):
    """完成判定。已知無資料日（2026-10-23借券）：官方7/8以上、且三大法人
    與融資兩類各至少一個市場成功並有真資料覆蓋，即可完成；借券維持None
    標no_data，FinMind 402不擋。舊判定要求inst/margin各覆蓋>=1/10檔數，
    缺一個市場（如上市表失敗、只剩上櫃少數ETF）就永遠不過，是run55卡住主因。
    一般日維持：8/8，或端點不全但FinMind有補入真資料。"""
    if not n_values:
        return False
    known = KNOWN_NO_DATA.get(day_iso, set())
    if known:
        return endpoints >= 7 and cat_ok[0] >= 1 and cat_ok[2] >= 1 \
            and cov[0] > 0 and cov[2] > 0
    return endpoints == 8 or bool(fm_filled)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--batch", type=int, default=20, help="本批最多補幾個交易日")
    ap.add_argument("--window", type=int, default=750, help="回補窗（最近幾個交易日）")
    ap.add_argument("--interval", type=float, default=0.4, help="請求間隔秒數")
    ap.add_argument("--etf-in", help="輸入 etf.json（預設 data/etf.json）")
    ap.add_argument("--etf-out", help="輸出 etf.json（預設同輸入）")
    ap.add_argument("--state", help="state 路徑（預設 data/etf_chip_state.json）")
    args = ap.parse_args()

    in_path = pathlib.Path(args.etf_in) if args.etf_in else ROOT / "data" / "etf.json"
    out_path = pathlib.Path(args.etf_out) if args.etf_out else in_path
    state_path = pathlib.Path(args.state) if args.state \
        else ROOT / "data" / "etf_chip_state.json"

    data = json.loads(in_path.read_text(encoding="utf-8"))
    rows = data["rows"]
    rows_by_code = {r["code"]: r for r in rows}
    codes = set(rows_by_code)
    bar_dates = {r["code"]: {b[0] for b in r.get("bars") or []} for r in rows}
    calendar = sorted(set().union(*bar_dates.values())) if bar_dates else []
    window = calendar[-args.window:]
    state = json.loads(state_path.read_text(encoding="utf-8")) \
        if state_path.exists() else {"done": {}}
    done = state.setdefault("done", {})

    prune_chip(rows, bar_dates)
    todo = [d for d in reversed(window) if d not in done]
    print(f"ETF chip 回補：{len(rows)}檔、窗內 {len(window)} 日"
          f"（{window[0]}~{window[-1]}）、已完成 {len(window) - len(todo)} 日、"
          f"待補 {len(todo)} 日，本批最多 {args.batch} 日", flush=True)
    if not todo:
        print("已補齊", flush=True)
        return 0
    ok = fail = 0
    for day_iso in todo[:args.batch]:
        day = dt.date.fromisoformat(day_iso)
        values, endpoints, cat_ok = fetch_day(day, codes, args.interval)
        cov0 = [sum(1 for v in values.values() if v[i] is not None)
                for i in range(4)]
        # 已知無資料日官方已達完成門檻就不再打FinMind，避免402與逐檔空轉
        fm_filled = 0 if (endpoints == 8 or day_complete(
            day_iso, endpoints, cat_ok, cov0, 0, len(values))) \
            else finmind_day(day, codes, values)
        filled = apply_day(rows_by_code, bar_dates, day_iso, values)
        atomic_write(out_path, data)  # 先寫 etf（fill-only，重跑不覆蓋）
        cov = [sum(1 for v in values.values() if v[i] is not None)
               for i in range(4)]
        names = ["inst", "sbl", "margin", "daytrade"]
        known = KNOWN_NO_DATA.get(day_iso, set())
        if day_complete(day_iso, endpoints, cat_ok, cov, fm_filled,
                        len(values)):
            # 端點不全但有真資料（官方+FinMind備援）：標記完成並記錄缺項，
            # 缺欄維持None無資料，不做假（使用者2027-01-01定版）
            done[day_iso] = {"codes": len(values), "inst": cov[0],
                             "endpoints": endpoints, "finmind_filled": fm_filled,
                             "missing": [names[i] for i in range(4)
                                         if cov[i] < max(1, len(codes) // 10)],
                             **({"no_data": [names[i] for i in sorted(known)
                                             if cov[i] < max(1, len(codes) // 10)]}
                                if known else {})}
            state["updated"] = dt.datetime.now(
                dt.timezone(dt.timedelta(hours=8))).strftime("%Y-%m-%d %H:%M")
            atomic_write(state_path, state)
            ok += 1
        else:
            fail += 1
            print(day_iso, f"端點成功 {endpoints}/8，不標記完成，下一批再試",
                  flush=True)
        have = sum(1 for r in rows if r.get("chip"))
        print(day_iso, f"端點{endpoints}/8 命中{len(values)}檔 填入{filled}格 "
              f"已有chip {have}/{len(rows)}檔", flush=True)
    remain = len(todo) - ok
    print(f"本批完成 {ok} 日、失敗 {fail} 日、窗內尚待補 {remain} 日"
          + ("（已補齊）" if remain == 0 else "，重跑同指令續補"), flush=True)
    return 0 if fail == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
