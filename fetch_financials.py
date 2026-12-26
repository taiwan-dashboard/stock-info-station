#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
股市DNA — 全市場季報財務副圖資料（data/financials.json）分批補齊

資料來源（只用公開資訊觀測站 MOPS，不用 FinMind 充數）：
- 綜合損益表 POST https://mops.twse.com.tw/mops/api/t164sb04
- 資產負債表 POST https://mops.twse.com.tw/mops/api/t164sb03
- 現金流量表 POST https://mops.twse.com.tw/mops/api/t164sb05
公司清單與市場別（上市/上櫃/興櫃）讀 data/stocks.json。
金額單位：MOPS 原始為仟元；現金流輸出億元整數，其餘為比率/EPS。

輸出格式（與 index.html 季K副圖、data/financials_sample.json 一致）：
  {code: [[季別, EPS, ROE, 毛利率, 營益率, 淨利率, 存貨週轉率,
           營業現金流, 自由現金流, 保留欄], ...], ...}   由舊到新
  [0] 季別 "2026Q3"（興櫃只有半年報/年報，僅 Q2/Q4 列，不造假補 Q1/Q3）
  [1] 基本每股盈餘（元，單季；興櫃為半年；Q4＝全年－前三季累計，
      興櫃下半年＝全年－上半年）
  [2] ROE（%，單季/半年淨利年化 ÷ 平均權益總額；平均＝本期＋前期期末/2，
      前期缺資料時用本期期末）
  [3] 毛利率（%，單季營業毛利淨額 ÷ 營業收入；金融業無此科目為 null）
  [4] 營益率（%，單季營業利益 ÷ 營業收入；金融業為 null，不拿稅前淨利冒充）
  [5] 淨利率（%，單季本期淨利 ÷ 營業收入；金融業分母用淨收益）
  [6] 存貨週轉率（次，單季/半年營業成本年化 ÷ 平均存貨；無存貨科目為 null）
  [7] 營業現金流（億元，當年度累計 YTD，與樣本 2330 一致：Q1 重置、Q4 為全年）
  [8] 自由現金流（億元，累計營業現金流＋取得不動產/廠房及設備現金流出，
      後者為負值；與樣本 2330 核對一致，不含取得無形資產）
  [9] 保留欄：index.html 未使用此欄，樣本定義不明，輸出 null 不造假。
前端只顯示近 12 列（fin.slice(-12)），預設輸出近 20 列。

抓取方式：
- 每家公司逐季抓三張表，並利用報表內的比較欄位（去年同季/去年底）
  一併補齊舊季，約每家 30 次請求（20 列）而非 60 次。
- 逐家完成立即存檔（data/financials.json + data/financials_state.json，
  原子寫入），中斷可續跑；單家/單季失敗保留舊值（逐欄合併，null 不覆蓋舊值）。
- 最新季別以「季底後 30 天」為預期申報季（--end-quarter 可覆寫）；
  尚未申報的最新季記入 state，3 天內不重抓、不佔批次名額優先序。

用法：
  python3 fetch_financials.py --limit 300 --workers 4   # 下一批未完成公司
  python3 fetch_financials.py --codes 2330,6488,1260,2882
  python3 fetch_financials.py --limit 20 --interval 0.3 # 試跑
  python3 fetch_financials.py --codes 2330 --quarters 20 --end-quarter 2026Q3
只用 Python 標準函式庫，GitHub Actions 直接可跑。
"""
import argparse
import json
import os
import re
import sys
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone

TAIPEI = timezone(timedelta(hours=8))
UA = {"User-Agent": "Mozilla/5.0 (compatible; stock-info-station/1.0)"}
HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "data", "financials.json")
STATE = os.path.join(HERE, "data", "financials_state.json")
STOCKS = os.path.join(HERE, "data", "stocks.json")
MOPS = "https://mops.twse.com.tw/mops/api"
SOURCE = "公開資訊觀測站 MOPS t164sb03/t164sb04/t164sb05（合併財報）"


# ------------------------------------------------------------------ 基本工具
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


def norm_label(v):
    return re.sub(r"[\s　]", "", str(v or "")).replace("∕", "／")


def q_idx(year, season):
    return year * 4 + (season - 1)


def q_from_idx(idx):
    return idx // 4, idx % 4 + 1


def q_label(idx):
    y, s = q_from_idx(idx)
    return f"{y}Q{s}"


def parse_q_label(label):
    m = re.match(r"^(\d{4})Q([1-4])$", label or "")
    return q_idx(int(m.group(1)), int(m.group(2))) if m else None


def expected_end_idx(now):
    """季底後 30 天起視為該季應已陸續申報（申報期限前兩週左右）。"""
    y, m = now.year, now.month
    # 目前所在季的上一季季底
    season = (m - 1) // 3 + 1
    idx = q_idx(y, season) - 1
    while True:
        ey, es = q_from_idx(idx)
        end_month = es * 3
        # 季底 +30 天是否已過：用下月 30 日近似（季底月末 +30 天 ≈ 次月末）
        threshold = datetime(ey + (end_month == 12), end_month % 12 + 1, 28,
                             tzinfo=TAIPEI)
        if now >= threshold:
            return idx
        idx -= 1


def periods_for(market, end_idx, count):
    """輸出列的季別 idx（由舊到新）＋多抓一個前期（算平均與 Q4/下半年差額）。"""
    if market == "興櫃":
        # 只有 Q2（半年報）/Q4（年報）；end_idx 若為 Q1/Q3 退到最近的 Q2/Q4
        end = end_idx
        while q_from_idx(end)[1] not in (2, 4):
            end -= 1
        out = [end - 2 * i for i in range(count - 1, -1, -1)]
    else:
        out = [end_idx - i for i in range(count - 1, -1, -1)]
    step = 2 if market == "興櫃" else 1
    return out, out[0] - step  # (輸出季別, 前期季別)


# ------------------------------------------------------------------ MOPS 請求
def mops_report(api, code, idx, interval, retries=3):
    """回傳 result dict；查無申報回 None；連線失敗重試後 raise。"""
    year, season = q_from_idx(idx)
    payload = {"companyId": code, "dataType": "2", "year": str(year - 1911),
               "season": f"{season:02d}", "subsidiaryCompanyId": code}
    last = None
    for i in range(retries):
        try:
            req = urllib.request.Request(
                f"{MOPS}/{api}", data=json.dumps(payload).encode("utf-8"),
                headers={**UA, "Content-Type": "application/json",
                         "Accept": "application/json",
                         "Referer": "https://mops.twse.com.tw/mops/"})
            with urllib.request.urlopen(req, timeout=30) as r:
                data = json.loads(r.read().decode("utf-8"))
            if interval:
                time.sleep(interval)
            if data.get("code") == 200 and data.get("result"):
                return data["result"]
            if data.get("code") in (200, 404, 406):
                return None  # 查無申報/無此報表，不重試
            last = RuntimeError(f"MOPS 回傳 code={data.get('code')}")  # 伺服器錯誤：重試
            time.sleep(1.0 * (i + 1))
        except Exception as e:  # noqa: BLE001 - MOPS 常斷線，重試
            last = e
            time.sleep(1.0 * (i + 1))
    raise RuntimeError(f"MOPS {api} {code} {q_label(idx)} 連線失敗：{last}")


def columns(result):
    """解析 titles，回傳 [(kind, idx, amount_col)]。
    kind: single（單季）/ cum（累計至該季）/ bs（期末）；
    amount_col 為 reportList 列中的金額欄索引（損益/資產負債金額+%成對，現金流單欄）。"""
    cols = []
    pos = 1
    for t in (result.get("titles") or [])[1:]:
        main = str(t.get("main", ""))
        stride = max(1, len(t.get("sub") or []))
        kind = idx = None
        m = re.search(r"(\d+)年第(\d)季", main)
        if m:
            kind, idx = "single", q_idx(int(m.group(1)) + 1911, int(m.group(2)))
        elif re.search(r"(\d+)年上半年度", main):
            m = re.search(r"(\d+)年上半年度", main)
            kind, idx = "cum", q_idx(int(m.group(1)) + 1911, 2)
        elif re.search(r"(\d+)年度", main):
            m = re.search(r"(\d+)年度", main)
            kind, idx = "cum", q_idx(int(m.group(1)) + 1911, 4)
        else:
            m = re.search(r"(\d+)年(\d+)月(\d+)日至(\d+)年(\d+)月(\d+)日", main)
            if m:  # 期間：以結束月判定累計至哪一季；Q1 期間即單季（另有單季欄時重複無妨）
                ey, em = int(m.group(4)) + 1911, int(m.group(5))
                kind, idx = "cum", q_idx(ey, (em - 1) // 3 + 1)
            else:
                m = re.search(r"(\d+)年(\d+)月(\d+)日", main)
                if m:  # 資產負債表期末日
                    kind = "bs"
                    idx = q_idx(int(m.group(1)) + 1911,
                                (int(m.group(2)) - 1) // 3 + 1)
        if kind:
            cols.append((kind, idx, pos))
        pos += stride
    return cols


def rows_by_label(result):
    """{正規化科目: row}；同名取第一列有金額者（標題列金額為空）。"""
    out = {}
    for row in result.get("reportList") or []:
        if not row:
            continue
        label = norm_label(row[0])
        if not label:
            continue
        if label not in out or (to_float(out[label][1]) is None
                                and len(row) > 1 and to_float(row[1]) is not None):
            out[label] = row
    return out


def pick(rows, labels, col):
    for lb in labels:
        row = rows.get(lb)
        if row is not None and col < len(row):
            v = to_float(row[col])
            if v is not None:
                return v
    return None


def pick_prefix(rows, prefix, col, exclude=()):
    for lb, row in rows.items():
        if lb.startswith(prefix) and not any(x in lb for x in exclude):
            if col < len(row):
                v = to_float(row[col])
                if v is not None:
                    return v
    return None


# ------------------------------------------------------------------ 三張表解析
# raw[idx] = {"single": {...}, "cum": {...}, "bs": {...}, "cf": {...}}
def blank_raw():
    return {"single": None, "cum": None, "bs": None, "cf": None}


def parse_income(result, raw):
    rows = rows_by_label(result)
    for kind, idx, col in columns(result):
        if kind not in ("single", "cum"):
            continue
        rev = pick(rows, ["營業收入合計", "營業收入", "淨收益", "收益合計",
                          "營業收入淨額", "保險收入"], col)
        data = {
            "rev": rev,
            "cogs": pick(rows, ["營業成本合計", "營業成本"], col),
            "gross": pick(rows, ["營業毛利（毛損）淨額", "營業毛利（毛損）",
                                 "營業毛利"], col),
            "op": pick(rows, ["營業利益（損失）", "營業利益"], col),
            "net": pick(rows, ["本期淨利（淨損）", "本期稅後淨利（淨損）"], col),
            "eps": pick(rows, ["基本每股盈餘", "基本每股盈餘合計"], col),
        }
        if data["net"] is None:  # 金融業等無「本期淨利」列時用母公司業主淨利
            data["net"] = pick_prefix(rows, "母公司業主（淨利", col)
        if all(v is None for v in data.values()):
            continue
        slot = raw.setdefault(idx, blank_raw())
        old = slot[kind] or {}
        slot[kind] = {k: (v if v is not None else old.get(k))
                      for k, v in data.items()}


def parse_bs(result, raw):
    rows = rows_by_label(result)
    for kind, idx, col in columns(result):
        if kind != "bs":
            continue
        data = {
            "inv": pick(rows, ["存貨", "存貨淨額"], col),
            "equity": pick(rows, ["權益總額", "權益總計"], col),
        }
        if data["equity"] is None and data["inv"] is None:
            continue
        slot = raw.setdefault(idx, blank_raw())
        old = slot["bs"] or {}
        slot["bs"] = {k: (v if v is not None else old.get(k))
                      for k, v in data.items()}


def parse_cf(result, raw):
    rows = rows_by_label(result)
    for kind, idx, col in columns(result):
        if kind != "cum":
            continue
        data = {
            "opcf": pick(rows, ["營業活動之淨現金流入（流出）",
                                "營業活動之淨現金流量"], col),
            "capex": pick_prefix(rows, "取得不動產", col),
        }
        if data["opcf"] is None and data["capex"] is None:
            continue
        slot = raw.setdefault(idx, blank_raw())
        old = slot["cf"] or {}
        slot["cf"] = {k: (v if v is not None else old.get(k))
                      for k, v in data.items()}


APIS = [("t164sb04", parse_income, ("single", "cum")),
        ("t164sb03", parse_bs, ("bs",)),
        ("t164sb05", parse_cf, ("cf",))]


def component_done(raw, idx, keys):
    slot = raw.get(idx) or {}
    for k in keys:
        v = slot.get(k)
        if v and any(x is not None for x in v.values()):
            return True
    return False


# ------------------------------------------------------------------ 逐家抓取
def fetch_company(code, market, end_idx, count, interval):
    """回傳 (rows, info)。rows 為輸出列 list；info 含 no_data/failed 季別。"""
    out_periods, prev_period = periods_for(market, end_idx, count)
    step = 2 if market == "興櫃" else 1
    plan = sorted(set(out_periods + [prev_period]), reverse=True)
    raw, attempted, no_data, failed = {}, set(), [], []
    for idx in plan:
        income_no_data = False
        for api, parser, keys in APIS:
            if (idx, api) in attempted or component_done(raw, idx, keys):
                continue
            if income_no_data:
                continue  # 該季未申報，資產負債/現金流也不會有，省請求
            attempted.add((idx, api))
            try:
                result = mops_report(api, code, idx, interval)
            except Exception as e:  # noqa: BLE001 - 單表失敗保留舊值、繼續其他季
                failed.append(f"{q_label(idx)}:{api}:{e}")
                continue
            if result is None:
                if api == "t164sb04":
                    income_no_data = True
                    no_data.append(q_label(idx))
                continue
            parser(result, raw)
    rows = build_rows(raw, out_periods, step)
    info = {"no_data": no_data, "failed": failed,
            "latest_period": q_label(out_periods[-1])}
    return rows, info


def sub_amounts(a, b):
    """a-b（全年－累計）；任一缺值該欄為 None。"""
    if not a:
        return None
    out = {}
    for k, v in a.items():
        bv = (b or {}).get(k)
        out[k] = round(v - bv, 2) if (v is not None and bv is not None) else None
    return out


def build_rows(raw, out_periods, step):
    rows = []
    for idx in out_periods:
        slot = raw.get(idx) or blank_raw()
        season = q_from_idx(idx)[1]
        # 單季/半年金額
        if season == 4:
            prev = raw.get(idx - step) or blank_raw()
            single = sub_amounts(slot["cum"], prev["cum"])
            if single is None or all(v is None for v in single.values()):
                single = slot["single"]
        elif season == 2 and step == 2:
            single = slot["cum"]  # 興櫃上半年
        elif season == 1:
            single = slot["single"] or slot["cum"]  # Q1累計即單季
        else:
            # Q2/Q3單季欄缺失：累計減前季累計，絕不直接用累計（會放大2-3倍）
            single = slot["single"]
            if not single or all(v is None for v in single.values()):
                prev = raw.get(idx - step) or blank_raw()
                single = sub_amounts(slot["cum"], prev["cum"])
        if not single or all(v is None for v in single.values()):
            continue  # 該季未申報/上市前，不造假列
        months = 6 if step == 2 else 3
        annualize = 12 / months
        rev, net = single.get("rev"), single.get("net")
        bs, prev_bs = slot["bs"] or {}, (raw.get(idx - step) or {}).get("bs") or {}

        def avg(cur, prev):
            if cur is None:
                return None
            return (cur + prev) / 2 if prev is not None else cur

        def pct(num, den):
            return round(num / den * 100, 1) if (num is not None and den) else None

        eq_avg = avg(bs.get("equity"), prev_bs.get("equity"))
        inv_avg = avg(bs.get("inv"), prev_bs.get("inv"))
        roe = (round(net * annualize / eq_avg * 100, 1)
               if net is not None and eq_avg else None)
        inv_turn = (round(single["cogs"] * annualize / inv_avg, 2)
                    if single.get("cogs") is not None and inv_avg else None)
        cf = slot["cf"] or {}
        opcf = cf.get("opcf")
        opcf_yi = round(opcf / 100000) if opcf is not None else None
        fcf_yi = (round((opcf + cf["capex"]) / 100000)
                  if opcf is not None and cf.get("capex") is not None else None)
        eps = single.get("eps")
        rows.append([
            q_label(idx),
            round(eps, 2) if eps is not None else None,
            roe,
            pct(single.get("gross"), rev),
            pct(single.get("op"), rev),
            pct(net, rev),
            inv_turn,
            opcf_yi,
            fcf_yi,
            None,  # [9] 保留欄，前端未使用
        ])
    return rows


# ------------------------------------------------------------------ 存檔/合併
def load_json(path, default):
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:  # noqa: BLE001
            print(f"  [警告] {path} 讀取失敗，視為空：{e}", file=sys.stderr)
    return default


def save_all(data, state):
    for path, obj in [(OUT, data), (STATE, state)]:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, separators=(",", ":"),
                      sort_keys=True)
        os.replace(tmp, path)


def merge_rows(old_rows, new_rows, window_labels):
    """逐欄合併：新值非 null 才覆蓋；只保留視窗內季別。"""
    by_q = {r[0]: list(r) for r in (old_rows or []) if r and r[0] in window_labels}
    for r in new_rows:
        if r[0] not in window_labels:
            continue
        old = by_q.get(r[0])
        if old is None:
            by_q[r[0]] = list(r)
        else:
            by_q[r[0]] = [r[0]] + [r[i] if r[i] is not None else old[i]
                                   for i in range(1, 10)]
    return [by_q[q] for q in sorted(by_q)]


# ------------------------------------------------------------------ 主流程
def main():
    ap = argparse.ArgumentParser(description="全市場季報財務副圖分批補齊（MOPS）")
    ap.add_argument("--limit", type=int, default=0,
                    help="下一批未完成公司家數（上市→上櫃→興櫃）")
    ap.add_argument("--codes", default="", help="指定代號，逗號分隔（強制重抓）")
    ap.add_argument("--workers", type=int, default=4, help="並行家數（預設 4）")
    ap.add_argument("--interval", type=float, default=0.25,
                    help="每家公司內每次 MOPS 請求後間隔秒數（預設 0.25）")
    ap.add_argument("--quarters", type=int, default=20, help="輸出列數（預設 20）")
    ap.add_argument("--end-quarter", default="",
                    help="最新季別，如 2026Q3（預設依日期推估）")
    args = ap.parse_args()

    now = datetime.now(TAIPEI)
    end_idx = parse_q_label(args.end_quarter) if args.end_quarter \
        else expected_end_idx(now)
    if end_idx is None:
        print(f"--end-quarter 格式錯誤：{args.end_quarter}", file=sys.stderr)
        return 2

    stocks = load_json(STOCKS, {}).get("stocks", [])
    index = {s["code"]: s for s in stocks}
    if not index:
        print(f"讀不到公司清單 {STOCKS}", file=sys.stderr)
        return 1
    data = load_json(OUT, {})
    state = load_json(STATE, {"meta": {}, "companies": {}})
    state.setdefault("companies", {})

    def is_complete(code):
        st = state["companies"].get(code) or {}
        return (st.get("status") == "complete"
                and st.get("end_quarter") == q_label(end_idx)
                and st.get("quarters") == args.quarters
                and code in data)

    def is_waiting(code):
        """只差最新季未申報且 3 天內已試過：本批排後面，不佔名額。"""
        st = state["companies"].get(code) or {}
        if st.get("status") != "waiting" or st.get("end_quarter") != q_label(end_idx):
            return False
        try:
            tried = datetime.fromisoformat(st.get("updated_at", ""))
        except ValueError:
            return False
        return (now - tried).days < 3

    if args.codes:
        codes = [c.strip() for c in args.codes.split(",") if c.strip()]
        missing = [c for c in codes if c not in index]
        if missing:
            print(f"  [警告] stocks.json 查無：{missing}", file=sys.stderr)
        codes = [c for c in codes if c in index]
    elif args.limit:
        rank = {"上市": 0, "上櫃": 1, "興櫃": 2}
        ordered = sorted(index, key=lambda c: (rank.get(index[c]["market"], 3), c))
        pending = [c for c in ordered if not is_complete(c)]
        codes = ([c for c in pending if not is_waiting(c)]
                 + [c for c in pending if is_waiting(c)])[:args.limit]
        print(f"全市場 {len(index)} 家，已完成 {len(index) - len(pending)} 家，"
              f"待補 {len(pending)} 家，本批 {len(codes)} 家")
        if not pending:
            print("已全部補齊，待補清單為空，直接結束（不抓取、不寫檔）")
            return 0
    else:
        codes = ["2330"] if "2330" in index else []

    print(f"最新季別 {q_label(end_idx)}，輸出近 {args.quarters} 列，"
          f"並行 {args.workers} 家，來源：{SOURCE}", flush=True)
    lock = threading.Lock()
    done = failed = 0

    def job(code):
        info = index[code]
        rows, meta = fetch_company(code, info["market"], end_idx,
                                   args.quarters, args.interval)
        return code, rows, meta

    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as ex:
        futures = {ex.submit(job, c): c for c in codes}
        for fut in as_completed(futures):
            code = futures[fut]
            info = index[code]
            try:
                _, rows, meta = fut.result()
            except Exception as e:  # noqa: BLE001 - 單家失敗保留舊值
                with lock:
                    failed += 1
                    st = state["companies"].get(code, {})
                    st.update({"status": "failed", "error": str(e),
                               "end_quarter": q_label(end_idx),
                               "quarters": args.quarters,
                               "updated_at": now.isoformat(timespec="seconds")})
                    state["companies"][code] = st
                    save_all(data, state)
                print(f"  {code} {info['name']} 失敗（保留舊值）：{e}", flush=True)
                continue
            out_periods, _ = periods_for(info["market"], end_idx, args.quarters)
            window = {q_label(i) for i in out_periods}
            merged = merge_rows(data.get(code), rows, window)
            latest_label = q_label(out_periods[-1])
            has_latest = bool(merged) and merged[-1][0] == latest_label
            status = "complete" if has_latest and not meta["failed"] else \
                ("waiting" if not has_latest and not meta["failed"] else "partial")
            with lock:
                if merged:
                    data[code] = merged
                state["companies"][code] = {
                    "status": status, "rows": len(merged),
                    "first": merged[0][0] if merged else None,
                    "last": merged[-1][0] if merged else None,
                    "no_data": meta["no_data"], "failed": meta["failed"][:5],
                    "end_quarter": q_label(end_idx), "quarters": args.quarters,
                    "updated_at": now.isoformat(timespec="seconds"),
                }
                state["meta"] = {
                    "source": SOURCE,
                    "updated_at": now.isoformat(timespec="seconds"),
                    "end_quarter": q_label(end_idx), "quarters": args.quarters,
                    "companies_with_data": len(data),
                    "total_companies": len(index),
                }
                save_all(data, state)  # 逐家存檔，中斷可續跑
                done += 1
            last = merged[-1] if merged else None
            print(f"  {code} {info['name']}（{info['market']}）{len(merged)} 列"
                  f" 最新 {last} [{status}]"
                  + (f" 無申報 {meta['no_data']}" if meta["no_data"] else "")
                  + (f" 失敗 {len(meta['failed'])} 表" if meta["failed"] else ""),
                  flush=True)

    complete = sum(1 for c in index if is_complete(c))
    print(f"完成：本批成功 {done}、失敗 {failed}；financials.json 共 "
          f"{len(data)} 家（全市場 {len(index)} 家，本視窗完成 {complete} 家）")
    print(f"寫入 {OUT}（{os.path.getsize(OUT) if os.path.exists(OUT) else 0} bytes）"
          f"與 {STATE}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
