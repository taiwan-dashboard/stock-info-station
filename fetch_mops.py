#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
股市資訊站 — 第一階段資料管線

資料來源（實測 2026-12-19）：
- TWSE OpenAPI  t187ap03_L            上市公司基本資料（代號/簡稱/產業別代碼）
- TPEx OpenAPI  mopsfin_t187ap03_O    上櫃公司基本資料
- TPEx OpenAPI  mopsfin_t187ap03_R    興櫃公司基本資料
- TWSE/TPEx OpenAPI t187ap07_*        資產負債表「彙總」（只有流動/非流動負債總計與股本，
                                      沒有合約負債明細）→ 用來判定最新季別與股本備援
- TWSE STOCK_DAY_ALL / TPEx tpex_mainboard_quotes / tpex_esb_latest_statistics  每日股價
- MOPS 新站 POST https://mops.twse.com.tw/mops/api/t164sb03
  逐公司資產負債表明細，取「合約負債－流動」「合約負債－非流動」「股本合計」。
  一次回傳三欄：當季、去年底、去年同季，三個真實歷史點一起存入 history。

只用 Python 標準函式庫，GitHub Actions 直接可跑。

用法：
  python3 fetch_mops.py                 # 全市場最新一季（已抓過的跳過，可中斷續跑）
  python3 fetch_mops.py --limit 20      # 只抓前 20 家（測試）
  python3 fetch_mops.py --codes 6196,3167
  python3 fetch_mops.py --backfill --limit 80 --interval 4
      # 慢速分批補 14 季：自動挑下一批未滿 14 季的公司（上市→上櫃→興櫃），
      # 已試過無申報的季別記在 data/backfill_state.json 不重抓；GitHub Actions 每 6 小時跑一批
  python3 fetch_mops.py --force         # 最新一季重抓
  python3 fetch_mops.py --prices-only   # 只更新 stocks.json 股價欄（早班補抓）

股價停更根因（2026-12-31）：companies 排程台北21:00 跑時 TWSE/TPEx OpenAPI
每日股價常還停在前一交易日（隔天早上才更新到當日），stocks.json 股價
因此慢一天。修法：記錄各來源價格日期寫入 meta.price_date；screen.json.gz
（fetch_screen 盤後16:30 已更新當日收盤）日期較新時同步其收盤價；
companies.yml 另加台北07:10 --prices-only 早班補齊。
"""
import argparse
import gzip
import http.client
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

TAIPEI = timezone(timedelta(hours=8))
UA = {"User-Agent": "Mozilla/5.0 (compatible; stock-info-station/1.0)"}

TWSE = "https://openapi.twse.com.tw/v1"
TPEX = "https://www.tpex.org.tw/openapi/v1"
MOPS_BS = "https://mops.twse.com.tw/mops/api/t164sb03"

INDUSTRY = {
    "01": "水泥工業", "02": "食品工業", "03": "塑膠工業", "04": "紡織纖維",
    "05": "電機機械", "06": "電器電纜", "07": "化學工業", "08": "玻璃陶瓷",
    "09": "造紙工業", "10": "鋼鐵工業", "11": "橡膠工業", "12": "汽車工業",
    "13": "電子工業", "14": "建材營造", "15": "航運業", "16": "觀光餐旅",
    "17": "金融保險", "18": "貿易百貨", "19": "綜合", "20": "其他",
    "21": "化學工業", "22": "生技醫療業", "23": "油電燃氣業", "24": "半導體業",
    "25": "電腦及週邊設備業", "26": "光電業", "27": "通信網路業",
    "28": "電子零組件業", "29": "電子通路業", "30": "資訊服務業",
    "31": "其他電子業", "32": "文化創意業", "33": "農業科技業",
    "34": "電子商務", "35": "綠能環保", "36": "數位雲端",
    "37": "運動休閒", "38": "居家生活",
}

BS_TYPES = ["ci", "basi", "bd", "fh", "ins", "mim"]  # 一般/金融/證券期貨/金控/保險/異業


# ---------------------------------------------------------------- HTTP
def http_get_json(url, retries=12):
    """GET JSON。大型 OpenAPI 回應偶爾被中途截斷，用 Range 續傳補齊。"""
    data = b""
    want = None
    last = None
    for i in range(retries):
        headers = {**UA, "Accept": "application/json"}
        if data:
            headers["Range"] = f"bytes={len(data)}-"
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=60) as r:
                if r.status == 200:
                    data = b""  # 伺服器不支援 Range，從頭來
                    want = int(r.headers.get("Content-Length") or 0) or None
                elif r.status == 206:
                    cr = r.headers.get("Content-Range", "")
                    m = re.search(r"/(\d+)$", cr)
                    if m:
                        want = int(m.group(1))
                data += r.read()
        except http.client.IncompleteRead as e:
            data += e.partial
            last = e
        except Exception as e:  # noqa: BLE001 - 記錄後重試
            last = e
            time.sleep(2)
            continue
        if want is None or len(data) >= want:
            try:
                return json.loads(data[:want].decode("utf-8-sig"))
            except Exception as e:  # noqa: BLE001
                last = e
                data, want = b"", None
        time.sleep(1)
    raise RuntimeError(f"GET 失敗 {url}: {last}（已取得 {len(data)}/{want} bytes）")


def mops_balance_sheet(code, roc_year, season, retries=3, interval=0.4):
    """回傳 MOPS 資產負債表 result dict；查無資料回 None；連線失敗 raise。"""
    payload = {
        "companyId": code,
        "dataType": "2",
        "year": str(roc_year),
        "season": f"{season:02d}",
        "subsidiaryCompanyId": code,
    }
    last = None
    for i in range(retries):
        try:
            req = urllib.request.Request(
                MOPS_BS,
                data=json.dumps(payload).encode("utf-8"),
                headers={**UA, "Content-Type": "application/json",
                         "Accept": "application/json",
                         "Referer": "https://mops.twse.com.tw/mops/"},
            )
            with urllib.request.urlopen(req, timeout=30) as r:
                data = json.loads(r.read().decode("utf-8"))
            if data.get("code") == 200 and data.get("result"):
                return data["result"]
            # 500 傳入參數異常/查無資料：多半是該季未申報或無此公司，不重試
            return None
        except Exception as e:  # noqa: BLE001 - MOPS 常斷線，重試
            last = e
            time.sleep(interval + 0.8 * (i + 1))
    raise RuntimeError(f"MOPS 連線失敗 {code} {roc_year}Q{season}: {last}")


# ---------------------------------------------------------------- 季別工具
def q_label(roc_year, season):
    """民國115年第3季 -> 3Q26（西元年後兩碼）"""
    return f"{season}Q{(roc_year + 1911) % 100:02d}"


def q_index(roc_year, season):
    return roc_year * 4 + (season - 1)


def q_from_index(idx):
    return idx // 4, idx % 4 + 1


def parse_q_label(label):
    m = re.match(r"^([1-4])Q(\d{2})$", label or "")
    if not m:
        return None
    return (2000 + int(m.group(2))) - 1911, int(m.group(1))


# ---------------------------------------------------------------- 數字
def to_float(v):
    if v is None:
        return None
    s = str(v).replace(",", "").strip()
    if s in ("", "--", "-", "－"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def thousand_to_yi(v):
    """仟元 -> 億元，小數 2 位"""
    if v is None:
        return None
    return round(v / 100000.0, 2)


def pct(cur, base):
    if cur is None or base is None or base == 0:
        return None
    return round((cur - base) / abs(base) * 100, 2)


# ---------------------------------------------------------------- OpenAPI
def fetch_companies():
    """回傳 {code: {name, market, industry}}"""
    companies = {}
    rows = http_get_json(f"{TWSE}/opendata/t187ap03_L")
    for r in rows:
        code = str(r.get("公司代號", "")).strip()
        if code:
            companies[code] = {
                "name": (r.get("公司簡稱") or r.get("公司名稱") or "").strip(),
                "market": "上市",
                "industry": INDUSTRY.get(str(r.get("產業別", "")).strip()),
            }
    for ds, market in [("mopsfin_t187ap03_O", "上櫃"), ("mopsfin_t187ap03_R", "興櫃")]:
        rows = http_get_json(f"{TPEX}/{ds}")
        for r in rows:
            code = str(r.get("SecuritiesCompanyCode", "")).strip()
            if code and code not in companies:
                companies[code] = {
                    "name": (r.get("CompanyAbbreviation") or r.get("CompanyName") or "").strip(),
                    "market": market,
                    "industry": INDUSTRY.get(str(r.get("SecuritiesIndustryCode", "")).strip()),
                }
    return companies


def fetch_bs_summary():
    """t187ap07 彙總：判定最新季別 + 股本（仟元）備援。回傳 (latest_idx, {code: capital_thousand})"""
    latest_idx = None
    capital = {}
    # 只抓一般業（ci）判定季別即可；股本以 MOPS 明細為準，彙總僅備援。
    # 其他業別（金融/證券/金控/保險/異業）彙總欄位不同且無合約負債，不必抓。
    sources = [(f"{TWSE}/opendata/t187ap07_L_ci", "公司代號"),
               (f"{TPEX}/mopsfin_t187ap07_O_ci", "SecuritiesCompanyCode"),
               (f"{TPEX}/mopsfin_t187ap07_U_ci", "SecuritiesCompanyCode")]
    for url, code_key in sources:
        try:
            rows = http_get_json(url)
        except Exception as e:  # noqa: BLE001
            print(f"  [警告] 資產負債彙總抓取失敗 {url}: {e}", file=sys.stderr)
            continue
        for r in rows if isinstance(rows, list) else []:
            try:
                idx = q_index(int(r["年度"]), int(r["季別"]))
            except (KeyError, ValueError, TypeError):
                continue
            if latest_idx is None or idx > latest_idx:
                latest_idx = idx
            code = str(r.get(code_key, "")).strip()
            cap = to_float(r.get("股本"))
            if code and cap is not None:
                capital[code] = cap
    return latest_idx, capital


def _roc_date(s):
    """民國日期 1151231 / 115/12/31 -> 2026-12-31，解析失敗回 None。"""
    digits = re.sub(r"\D", "", str(s or ""))
    if len(digits) == 7:
        return f"{int(digits[:3]) + 1911}-{digits[3:5]}-{digits[5:]}"
    if len(digits) == 8:
        return f"{digits[:4]}-{digits[4:6]}-{digits[6:]}"
    return None


def fetch_prices():
    """回傳 ({code: (price, change, change_pct)}, 價格日期或 None)。
    OpenAPI 每日股價在晚間常仍為前一交易日，日期必須一起回報不可假裝當日。"""
    prices = {}
    dates = []
    try:
        for r in http_get_json(f"{TWSE}/exchangeReport/STOCK_DAY_ALL"):
            d = _roc_date(r.get("Date"))
            if d:
                dates.append(d)
            code, close, chg = str(r.get("Code", "")).strip(), to_float(r.get("ClosingPrice")), to_float(r.get("Change"))
            if code and close:
                prev = close - chg if chg is not None else None
                prices[code] = (close, chg, round(chg / prev * 100, 2) if prev else None)
    except Exception as e:  # noqa: BLE001
        print(f"  [警告] 上市股價抓取失敗: {e}", file=sys.stderr)
    try:
        for r in http_get_json(f"{TPEX}/tpex_mainboard_quotes"):
            d = _roc_date(r.get("Date"))
            if d:
                dates.append(d)
            code, close = str(r.get("SecuritiesCompanyCode", "")).strip(), to_float(r.get("Close"))
            chg_raw = str(r.get("Change", "")).replace("+", "").strip()
            chg = to_float(chg_raw)
            if code and close and code not in prices:
                prev = close - chg if chg is not None else None
                prices[code] = (close, chg, round(chg / prev * 100, 2) if prev else None)
    except Exception as e:  # noqa: BLE001
        print(f"  [警告] 上櫃股價抓取失敗: {e}", file=sys.stderr)
    try:
        for r in http_get_json(f"{TPEX}/tpex_esb_latest_statistics"):
            code = str(r.get("SecuritiesCompanyCode", "")).strip()
            close = to_float(r.get("LatestPrice")) or to_float(r.get("Average"))
            prev = to_float(r.get("PreviousAveragePrice"))
            if code and close and code not in prices:
                chg = round(close - prev, 2) if prev else None
                prices[code] = (close, chg, round(chg / prev * 100, 2) if prev and chg is not None else None)
    except Exception as e:  # noqa: BLE001
        print(f"  [警告] 興櫃股價抓取失敗: {e}", file=sys.stderr)
    return prices, (max(dates) if dates else None)


def screen_prices():
    """screen.json.gz 當日收盤（fetch_screen 盤後更新）-> (prices, 日期)。
    僅在日期比 OpenAPI 股價新時由呼叫端採用，補晚間 OpenAPI 慢一天。"""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "data", "screen.json.gz")
    try:
        with gzip.open(path, "rt", encoding="utf-8") as f:
            d = json.load(f)
    except Exception as e:  # noqa: BLE001
        print(f"  [警告] screen.json.gz 讀取失敗: {e}", file=sys.stderr)
        return {}, None
    prices = {}
    for st in d.get("stocks", []):
        if st.get("code") and st.get("close"):
            prices[st["code"]] = (st["close"], st.get("chg"), st.get("chgPct"))
    return prices, (d.get("meta") or {}).get("date")


def latest_prices():
    """OpenAPI 股價 + screen 同步（取日期較新者）-> (prices, price_date)。"""
    prices, price_date = fetch_prices()
    print(f"  OpenAPI 股價 {len(prices)} 家，價格日期 {price_date}")
    scr, scr_date = screen_prices()
    if scr and scr_date and (price_date is None or scr_date > price_date):
        prices.update(scr)
        price_date = scr_date
        print(f"  screen 收盤較新（{scr_date}），同步 {len(scr)} 家股價")
    return prices, price_date


# ---------------------------------------------------------------- MOPS 解析
def parse_bs_result(result):
    """
    解析 reportList，回傳 {quarter_idx: {cl_thousand, capital_thousand}}
    欄位依 titles 的日期判定季別（當季/去年底/去年同季）。
    合約負債 = 流動 + 非流動；兩者都未列示 -> cl 為 None（不造假為 0）。
    """
    titles = result.get("titles") or []
    col_idx = []  # 每個金額欄對應的季別 index
    for t in titles[1:]:
        m = re.search(r"(\d+)年(\d+)月", str(t.get("main", "")))
        if m:
            col_idx.append(q_index(int(m.group(1)), (int(m.group(2)) - 1) // 3 + 1))
    if not col_idx:
        return {}

    found = {}  # label -> [金額...]
    for row in result.get("reportList") or []:
        if not row:
            continue
        label = re.sub(r"[\s　]", "", str(row[0]))
        if label in ("合約負債－流動", "合約負債-流動", "合約負債－非流動",
                     "合約負債-非流動", "股本合計", "普通股股本"):
            amounts = [to_float(row[1 + i * 2]) if 1 + i * 2 < len(row) else None
                       for i in range(len(col_idx))]
            # 同名列取第一列（明細列在前）
            found.setdefault(label, amounts)

    def pick(*labels):
        for lb in labels:
            if lb in found:
                return found[lb]
        return [None] * len(col_idx)

    cur = pick("合約負債－流動", "合約負債-流動")
    noncur = pick("合約負債－非流動", "合約負債-非流動")
    cap = pick("股本合計", "普通股股本")

    out = {}
    for i, idx in enumerate(col_idx):
        if cur[i] is None and noncur[i] is None:
            cl = None
        else:
            cl = (cur[i] or 0) + (noncur[i] or 0)
        out[idx] = {"cl": thousand_to_yi(cl), "capital": thousand_to_yi(cap[i])}
    return out


# ---------------------------------------------------------------- 組裝輸出
def build_stock(code, info, history_by_idx, price):
    """history_by_idx: {idx: {cl, capital}}（億元）"""
    idxs = sorted(history_by_idx)[-14:]
    history = []
    for idx in idxs:
        y, s = q_from_index(idx)
        h = history_by_idx[idx]
        history.append({"quarter": q_label(y, s), "cl": h.get("cl"), "capital": h.get("capital")})

    latest = {"quarter": None, "cl": None, "cl_qoq": None, "cl_yoy": None, "cl_to_capital": None}
    capital = None
    if idxs:
        li = idxs[-1]
        y, s = q_from_index(li)
        cur = history_by_idx[li]
        prev_q = history_by_idx.get(li - 1, {})
        prev_y = history_by_idx.get(li - 4, {})
        capital = cur.get("capital")
        latest = {
            "quarter": q_label(y, s),
            "cl": cur.get("cl"),
            "cl_qoq": pct(cur.get("cl"), prev_q.get("cl")),
            "cl_yoy": pct(cur.get("cl"), prev_y.get("cl")),
            "cl_to_capital": (round(cur["cl"] / capital * 100, 2)
                              if cur.get("cl") is not None and capital else None),
        }
    p = price or (None, None, None)
    return {
        "code": code,
        "name": info["name"],
        "market": info["market"],
        "industry": info.get("industry"),
        "price": p[0],
        "change": p[1],
        "change_pct": p[2],
        "capital": capital,
        "latest": latest,
        "history": history,
    }


def load_existing(path):
    """既有 stocks.json -> {code: {idx: {cl, capital}}}，供歷史累積/續跑"""
    histories = {}
    if not os.path.exists(path):
        return histories
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except Exception as e:  # noqa: BLE001
        print(f"  [警告] 既有 {path} 讀取失敗，視為無歷史: {e}", file=sys.stderr)
        return histories
    for st in data.get("stocks", []):
        h = {}
        for point in st.get("history", []):
            parsed = parse_q_label(point.get("quarter"))
            if parsed:
                h[q_index(*parsed)] = {"cl": point.get("cl"), "capital": point.get("capital")}
        if h:
            histories[st["code"]] = h
    return histories


def backfill_state_path(output):
    return os.path.join(os.path.dirname(os.path.abspath(output)), "backfill_state.json")


def load_backfill_state(output):
    """{code: {季別idx: 嘗試日期}}；30天內不重抓，逾30天可重試（申報期限前跑不會永久漏）。
    舊格式 attempted_no_data（無日期）視為已過期，允許重試一次後改記日期。"""
    path = backfill_state_path(output)
    state = {}
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as f:
                raw = json.load(f)
            for code, items in raw.get("attempted_no_data_dates", {}).items():
                d = {}
                for lb, dt in items.items():
                    parsed = parse_q_label(lb)
                    if parsed:
                        d[q_index(*parsed)] = dt
                if d:
                    state[code] = d
        except Exception as e:  # noqa: BLE001
            print(f"  [警告] {path} 讀取失敗，視為無紀錄: {e}", file=sys.stderr)
    return state


def attempted_fresh(attempted, t, days=30):
    dt = attempted.get(t)
    if not dt:
        return False
    try:
        return (datetime.now(TAIPEI).date() - datetime.strptime(dt, "%Y-%m-%d").date()).days < days
    except Exception:
        return False


def save_backfill_state(output, state):
    path = backfill_state_path(output)
    data = {"attempted_no_data_dates": {
        code: {q_label(*q_from_index(i)): dt for i, dt in sorted(items.items())}
        for code, items in sorted(state.items()) if items}}
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def save(path, companies, histories, prices, latest_idx, price_date=None):
    stocks = [build_stock(code, companies[code], histories.get(code, {}), prices.get(code))
              for code in sorted(companies)]
    # 只輸出有最新一季資料或至少有歷史的公司？規格：涵蓋所有公司 -> 全輸出，缺資料欄位 null
    y, s = q_from_index(latest_idx)
    counts = {}
    for st in stocks:
        counts[st["market"]] = counts.get(st["market"], 0) + 1
    out = {
        "meta": {
            "updated_at": datetime.now(TAIPEI).isoformat(timespec="seconds"),
            "price_date": price_date,
            "latest_quarter": q_label(y, s),
            "source": "MOPS / TWSE / TPEx OpenAPI",
            "total_count": len(stocks),
            "market_counts": counts,
        },
        "stocks": stocks,
    }
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)
    return out


# ---------------------------------------------------------------- 主流程
def main():
    ap = argparse.ArgumentParser(description="股市資訊站資料管線")
    ap.add_argument("--output", default=os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                                     "data", "stocks.json"))
    ap.add_argument("--limit", type=int, default=0, help="只處理前 N 家（測試用）")
    ap.add_argument("--codes", default="", help="只處理指定代號，逗號分隔")
    ap.add_argument("--backfill", action="store_true", help="逐公司補歷史到 14 季")
    ap.add_argument("--with-prev", action="store_true", help="連上一季一起抓（補季增率 QoQ）")
    ap.add_argument("--force", action="store_true", help="最新一季已抓過也重抓")
    ap.add_argument("--interval", type=float, default=0.6, help="MOPS 請求間隔秒數")
    ap.add_argument("--prices-only", action="store_true",
                    help="只更新既有 stocks.json 的股價欄與 meta.price_date")
    args = ap.parse_args()

    if args.prices_only:
        with open(args.output, encoding="utf-8") as f:
            data = json.load(f)
        prices, price_date = latest_prices()
        if not prices:
            print("股價抓取全失敗，保留舊檔", file=sys.stderr)
            return 1
        updated = 0
        for st in data.get("stocks", []):
            p = prices.get(st.get("code"))
            if p and p[0] is not None:
                st["price"], st["change"], st["change_pct"] = p
                updated += 1
        data.setdefault("meta", {})["updated_at"] = \
            datetime.now(TAIPEI).isoformat(timespec="seconds")
        data["meta"]["price_date"] = price_date
        tmp = args.output + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        os.replace(tmp, args.output)
        print(f"股價更新 {updated} 家，價格日期 {price_date}")
        return 0

    print("抓取公司基本資料（上市/上櫃/興櫃）…")
    companies = fetch_companies()
    counts = {}
    for c in companies.values():
        counts[c["market"]] = counts.get(c["market"], 0) + 1
    print(f"  共 {len(companies)} 家：{counts}")

    print("抓取資產負債彙總（判定最新季別）…")
    latest_idx, cap_fallback = fetch_bs_summary()
    if latest_idx is None:
        print("無法判定最新季別，中止", file=sys.stderr)
        return 1
    y, s = q_from_index(latest_idx)
    print(f"  最新季別：{q_label(y, s)}（民國 {y} 年第 {s} 季）")

    print("抓取股價…")
    prices = {}
    if os.path.exists(args.output):  # 既有股價墊底，某市場抓取失敗時不歸零
        try:
            with open(args.output, encoding="utf-8") as f:
                for st in json.load(f).get("stocks", []):
                    if st.get("price") is not None:
                        prices[st["code"]] = (st["price"], st.get("change"), st.get("change_pct"))
        except Exception:  # noqa: BLE001
            pass
    fresh_prices, price_date = latest_prices()
    prices.update(fresh_prices)
    print(f"  股價 {len(prices)} 家，價格日期 {price_date}")

    histories = load_existing(args.output)
    print(f"  既有歷史：{len(histories)} 家")

    backfill_state = load_backfill_state(args.output) if args.backfill else {}
    codes = sorted(companies)
    if args.codes:
        want = [c.strip() for c in args.codes.split(",") if c.strip()]
        codes = [c for c in want if c in companies]
        missing = [c for c in want if c not in companies]
        if missing:
            print(f"  [警告] 查無公司：{missing}", file=sys.stderr)
    if args.limit and args.backfill and not args.codes:
        # 慢速分批：挑「下一批」還沒補滿 14 季的公司（上市→上櫃→興櫃、代號順序），
        # 不是代號前 N 家，否則每批都重抓同一批、永遠補不到後面。
        targets_all = [latest_idx - i for i in range(14)]
        market_rank = {"上市": 0, "上櫃": 1, "興櫃": 2}
        pending = [c for c in codes
                   if any(t not in histories.get(c, {})
                          and not attempted_fresh(backfill_state.get(c, {}), t)
                          for t in targets_all)]
        pending.sort(key=lambda c: (market_rank.get(companies[c]["market"], 3), c))
        print(f"  14 季待補 {len(pending)} 家，本批取 {min(args.limit, len(pending))} 家")
        codes = pending[: args.limit]
    elif args.limit:
        codes = codes[: args.limit]

    done = skipped = failed = 0
    for n, code in enumerate(codes, 1):
        hist = histories.setdefault(code, {})
        if args.backfill:
            targets = [latest_idx - i for i in range(14)]
        elif args.with_prev:
            targets = [latest_idx, latest_idx - 1]
        else:
            targets = [latest_idx]
        attempted = backfill_state.get(code, {})
        need = [t for t in targets
                if (args.force or (t not in hist and not attempted_fresh(attempted, t)))
                and not (companies[code]["market"] == "興櫃" and q_from_index(t)[1] in (1, 3))]  # 興櫃只申報半年/年報，Q1/Q3不查MOPS
        if not need:
            skipped += 1
            continue
        try:
            for t in need:
                if t in hist and not args.force:
                    continue  # 前一請求的三欄可能已補到
                ty, ts = q_from_index(t)
                try:
                    result = mops_balance_sheet(code, ty, ts, interval=args.interval)
                except Exception as e:  # noqa: BLE001 - 單季失敗不中斷該公司其他季
                    print(f"  {code} {q_label(ty, ts)} 失敗：{e}", file=sys.stderr)
                    continue
                time.sleep(args.interval)
                if result is None and args.backfill:
                    # 該季無申報：記日期，30天後可重試，不永久標記
                    backfill_state.setdefault(code, {})[t] = datetime.now(TAIPEI).strftime("%Y-%m-%d")
                if result is None:
                    if t == latest_idx and not args.backfill:
                        # 最新季未申報：往前一季試，至少有最近一季
                        py, ps = q_from_index(t - 1)
                        try:
                            result = mops_balance_sheet(code, py, ps, interval=args.interval)
                        except Exception as e:  # noqa: BLE001
                            print(f"  {code} {q_label(py, ps)} 失敗：{e}", file=sys.stderr)
                            continue
                        time.sleep(args.interval)
                    if result is None:
                        continue
                for idx, point in parse_bs_result(result).items():
                    old = hist.get(idx, {})
                    hist[idx] = {
                        "cl": point["cl"] if point["cl"] is not None else old.get("cl"),
                        "capital": point["capital"] if point["capital"] is not None else old.get("capital"),
                    }
            # 股本備援（OpenAPI 彙總，仟元）
            if latest_idx in hist and hist[latest_idx].get("capital") is None \
                    and code in cap_fallback:
                hist[latest_idx]["capital"] = thousand_to_yi(cap_fallback[code])
            done += 1
        except Exception as e:  # noqa: BLE001 - 單家失敗不中斷全市場
            failed += 1
            print(f"  [{n}/{len(codes)}] {code} {companies[code]['name']} 失敗：{e}",
                  file=sys.stderr)
        if n % 20 == 0:
            save(args.output, companies, histories, prices, latest_idx, price_date)
            if args.backfill:
                save_backfill_state(args.output, backfill_state)
            print(f"  進度 {n}/{len(codes)}（完成 {done}、跳過 {skipped}、失敗 {failed}）已存檔")

    if args.backfill:
        save_backfill_state(args.output, backfill_state)
    out = save(args.output, companies, histories, prices, latest_idx, price_date)
    with_cl = sum(1 for st in out["stocks"] if st["latest"]["cl"] is not None)
    with_qoq = sum(1 for st in out["stocks"] if st["latest"]["cl_qoq"] is not None)
    print(f"完成：輸出 {args.output}")
    print(f"  總家數 {out['meta']['total_count']}，{out['meta']['market_counts']}")
    print(f"  本次抓取 {done}、跳過（已有資料）{skipped}、失敗 {failed}")
    print(f"  最新一季有合約負債 {with_cl} 家、有季增率 {with_qoq} 家")
    return 0


if __name__ == "__main__":
    sys.exit(main())
