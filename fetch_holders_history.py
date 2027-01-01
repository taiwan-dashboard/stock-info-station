#!/usr/bin/env python3
"""大戶/散戶週歷史回補（集保結算所 TDCC 集保戶股權分散表，官方逐公司逐週）。

背景：extras.json h 只有 1 期的 414 家 = 興櫃 376 + 上櫃 31 + 上市 7
（以 stocks.json 母體計）。原因是大戶歷史原本靠神秘金字塔逐檔抓
（fetch_holders.py 只跑 screen.json 的上市櫃、且 state 已標完成），
興櫃不在其中、之後新上市櫃也不會再跑；fetch_extras.py 每週只 append
最新一期，所以這些家永遠只有 1 期。不是 TDCC 沒資料：
TDCC qryStock 對興櫃/新上市櫃都查得到週歷史（實測 2026-12-25：
1260 興櫃、1538 上市、1259 上櫃皆有；2330 回溯 2023-12-29 與
extras 既有大戶% 完全一致，2022-12-30 查無，官方約保留 3 年）。
注意表單下拉只列近 52 週，但 scaDate 直接帶更舊的週日期仍查得到，
故 fetch_retail_history.py「官方只保存近一年」的限制其實是下拉選單
造成的，本腳本以 extras 既有週日期（上市櫃 h 的聯集）為目標週。

定義與上市櫃一致：大戶 = 持股 >400 張（分級 12-15，12 級為
400,001-600,000 股）股數合計 / 合計股數；散戶 = 50 張以下（分級 1-8）。
用股數算（各級 % 相加有四捨五入差）。合計列分級 17（16 為差異數
調整）或 16（無差異數時），以實際合計列為準。
既有只有 1 期的列會以 TDCC 值覆寫校正（實測該列大戶% 為分級 13-15
口徑，與上市櫃 12-15 不一致，如 1260 2026-12-18 原 73.44、校正 76.93）。

異常值修復（2027-01-01 新增）：extras 既有 h 有 491 列散戶%為負的
天文數字（323 家、2025-12-26~2026-02，舊解析誤抓合計列所致），
列存在且非空故原本永遠不會重抓；本腳本把 0~100 外的值視為待修，
繞過 done checkpoint 逐列向 TDCC 重查覆寫，parse 也加範圍守衛防再犯。
任務算好後先把異常格清成 None（本批沒排到/查無也不顯示假值），
有效值不覆蓋；fetch_retail_history 同步處理。

漏週回補（2027-01-01 新增）：fetch_extras 每週只 append 集保開放資料的
最新一週，某週漏跑/晚公布時，h 已有 155 期的上市櫃不在本腳本原本
h < 52 期的目標內，該週會永久缺（實例 2026-12-24：上市櫃停 12/18、
興櫃已到 12/24）。故目標公司另含「近 5 個目標週中、已有 >=100 家
具備該週（代表該週已公布且多數已入庫）但自己缺列/缺值」者，且只補
那些漏週、不掃舊週散戶空值。最新一週若還沒人入庫（count < 100，
等 fetch_extras append）不觸發，避免每週逐檔重抓全市場。

分批/續跑：checkpoint 存 data/holders_history_state.json（done 為
"code:date"，含查無資料者如未上市期間），可中斷續跑。
任務排序新週優先：先讓每家都有近幾週可畫，再往舊補。
總量約 414 家 x 155 週 ≈ 6.4 萬次查詢，排程分批跑完約需數週
（--limit 4000/日約 16 天）；TDCC 偶爾斷線，腳本重試並換 token。

用法：
  python3 fetch_holders_history.py --codes 1260,1538,1259 --limit 30
  python3 fetch_holders_history.py --limit 4000          # 排程分批
  python3 fetch_holders_history.py --dry-run             # 只看待抓量
"""
import argparse, collections, html, json, pathlib, re, threading, time
from concurrent.futures import ThreadPoolExecutor
import requests

ROOT = pathlib.Path(__file__).resolve().parent
URL = "https://www.tdcc.com.tw/portal/zh/smWeb/qryStock"
H = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)", "Referer": URL}
_local = threading.local()


def session():
    if not hasattr(_local, "s"):
        _local.s = requests.Session()
        _local.s.headers.update(H)
        _local.token = None
        _local.fir = None
    return _local.s


def refresh_form():
    s = session()
    r = s.get(URL, timeout=60)
    r.raise_for_status()
    _local.token = re.search(r'name="SYNCHRONIZER_TOKEN" value="([^"]+)"', r.text).group(1)
    _local.fir = re.search(r'name="firDate" value="(\d+)"', r.text).group(1)
    return re.findall(r'<option[^>]*value="(\d{8})"', r.text)


def parse_holders(text):
    """回傳 (大戶%, 散戶%) 或 None（查無資料）。"""
    lvl = {}
    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", text, re.S | re.I):
        cells = [html.unescape(re.sub(r"<[^>]+>", "", c)).strip()
                 for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", row, re.S | re.I)]
        if len(cells) >= 5 and cells[0].isdigit() and 1 <= int(cells[0]) <= 17:
            try:
                lvl[int(cells[0])] = int(cells[3].replace(",", ""))
            except ValueError:
                pass
    total = lvl.get(17) or lvl.get(16)  # 17=合計（16=差異數調整）；無差異數時 16=合計
    if not total or total <= 0:
        return None
    big = round(sum(v for k, v in lvl.items() if 12 <= k <= 15) / total * 100, 2)
    retail = round(sum(v for k, v in lvl.items() if k <= 8) / total * 100, 2)
    if not (0 <= big <= 100 and 0 <= retail <= 100):
        return None  # 合計列誤抓差異數調整等異常值不寫入
    return big, retail


def fetch_one(task):
    code, date = task  # date: YYYY-MM-DD
    last = None
    for i in range(3):
        try:
            s = session()
            if not _local.token:
                refresh_form()
            data = {"SYNCHRONIZER_TOKEN": _local.token,
                    "SYNCHRONIZER_URI": "/portal/zh/smWeb/qryStock",
                    "method": "submit", "firDate": _local.fir,
                    "scaDate": date.replace("-", ""),
                    "sqlMethod": "StockNo", "stockNo": code, "stockName": ""}
            r = s.post(URL, data=data, timeout=60)
            if r.status_code in (403, 429):  # 被擋/限流：長退避再換 token
                last = f"HTTP {r.status_code}"
                _local.token = None
                time.sleep(30 * (i + 1))
                continue
            if r.status_code == 200:
                text = r.content.decode("utf-8", "ignore")
                m = re.search(r'name="SYNCHRONIZER_TOKEN" value="([^"]+)"', text)
                if m:
                    _local.token = m.group(1)  # token 每次回應輪替，沿用新值
                got = parse_holders(text)
                if got is not None:
                    return code, date, got
                # 查無資料或 token 失效：換新表單重試一次，仍無則視為無資料
                if i == 0:
                    _local.token = None
                    continue
                return code, date, None
            last = f"HTTP {r.status_code}"
            _local.token = None
        except Exception as e:  # noqa: BLE001 - TDCC 偶爾斷線/逾時
            last = str(e)
            _local.token = None
        time.sleep(2 + i * 3)
    return code, date, f"ERR:{last}"


def atomic_write(path, obj):
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, separators=(",", ":")))
    tmp.replace(path)


def is_bad_pct(v):
    """% 欄位異常：非空但不是 0~100 的數字（含負天文數字、NaN、字串）。"""
    return v is not None and not (isinstance(v, (int, float)) and 0 <= v <= 100)


def sanitize_bad(extras):
    """既有 h 大戶/散戶異常值先清成 None（顯示無資料、不畫假值），
    待向 TDCC 重查補回；有效值不動。回傳清除格數。
    須在任務清單算好後呼叫，否則異常列繞過 done 的判斷會失效。"""
    cleared = 0
    for e in extras.values():
        for row in e.get("h", []):
            for i in (1, 2):
                if len(row) > i and is_bad_pct(row[i]):
                    row[i] = None
                    cleared += 1
    return cleared


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--codes", help="逗號分隔代號；預設 stocks.json 中 h 期數 < --min-weeks 者")
    ap.add_argument("--min-weeks", type=int, default=52)
    ap.add_argument("--weeks", type=int, default=156, help="回補最近幾週（預設156，與 h 上限一致）")
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--interval", type=float, default=0.5)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--extras", default=str(ROOT / "data/extras.json"))
    ap.add_argument("--state", default=str(ROOT / "data/holders_history_state.json"))
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    extras_path, state_path = pathlib.Path(args.extras), pathlib.Path(args.state)
    extras = json.loads(extras_path.read_text())
    state = json.loads(state_path.read_text()) if state_path.exists() else {"done": []}
    done = set(state["done"])

    # 目標週：extras 既有 h 週日期聯集（上市櫃的週日期為準，含假日位移），
    # 取最近 --weeks 週；再加上 TDCC 下拉最新週（若比既有最新週還新）
    date_counts = collections.Counter(
        row[0] for e in extras.values() for row in e.get("h", []))
    canonical = sorted(d for d, n in date_counts.items() if n >= 100)
    target_dates = canonical[-args.weeks:]
    dropdown = refresh_form()
    for d in dropdown:
        iso = f"{d[:4]}-{d[4:6]}-{d[6:]}"
        if canonical and iso > canonical[-1] and iso not in target_dates:
            target_dates.append(iso)
    target_dates.sort()
    print(f"目標週 {len(target_dates)} 週：{target_dates[0]}..{target_dates[-1]}", flush=True)

    # 漏週：近 5 個目標週中已有 >=100 家具備、但個別公司缺列/缺值者。
    # 最新週 count<100 代表 fetch_extras 尚未 append，不算漏週。
    gap_dates = [d for d in target_dates[-5:] if date_counts.get(d, 0) >= 100]
    def missing_gap(code):
        rows = {row[0]: row for row in extras.get(code, {}).get("h", [])}
        return [d for d in gap_dates
                if d not in rows or len(rows[d]) < 3
                or rows[d][1] is None or rows[d][2] is None]
    gap_codes = {c for c in extras if missing_gap(c)}
    print(f"漏週檢查 {gap_dates}：缺漏公司 {len(gap_codes)} 家", flush=True)
    def bad_dates(code):
        # 掃 h 全部列（不限目標週）：非 canonical 週的異常列也要修
        return [row[0] for row in extras.get(code, {}).get("h", [])
                if any(len(row) > i and is_bad_pct(row[i]) for i in (1, 2))]
    bad_map = {c: bad_dates(c) for c in extras}
    bad_map = {c: v for c, v in bad_map.items() if v}
    print(f"異常值修復：{len(bad_map)} 家共 "
          f"{sum(len(v) for v in bad_map.values())} 列", flush=True)

    if args.codes:
        codes = args.codes.split(",")
    else:
        stocks = json.loads((ROOT / "data/stocks.json").read_text())["stocks"]
        codes = [s["code"] for s in stocks
                 if len(extras.get(s["code"], {}).get("h", [])) < args.min_weeks
                 or s["code"] in gap_codes or s["code"] in bad_map]
        # extras 有但 stocks.json 沒有者（ETF 等）漏週/異常也要補
        codes += sorted(c for c in set(gap_codes) | set(bad_map)
                        if c not in set(codes))
    print(f"目標公司 {len(codes)} 家（h < {args.min_weeks} 期或漏週）", flush=True)

    tasks = []
    for code in codes:
        h = extras.get(code, {}).get("h", [])
        rows = {row[0]: row for row in h}
        # h 已足夠者只補漏週，不掃全部舊週（舊週散戶空值由
        # fetch_retail_history 負責，避免任務量爆炸排擠漏週）
        dates_for = target_dates if (args.codes or len(h) < args.min_weeks) \
            else sorted(set(missing_gap(code)) | set(bad_map.get(code, [])))
        for date in dates_for:
            is_bad = date in bad_map.get(code, [])
            # 漏週/異常列繞過 done：曾在公布前查無而被標 done 者也要重查
            # （漏週只看近5週，重查量有界）
            if f"{code}:{date}" in done and not is_bad and date not in gap_dates:
                continue
            row = rows.get(date)
            # 缺列、或大戶/散戶任一為空/異常、或原本只有1期（口徑校正）才抓
            if row is None or len(h) <= 1 or len(row) < 3 \
                    or row[1] is None or row[2] is None or is_bad:
                tasks.append((code, date))
    # 漏週優先（已被新週取代、fetch_extras 補不回），其次新週優先：
    # 否則 h<52 的舊回補佇列（逾10萬任務）會把漏週排到數週後。
    tasks.sort(key=lambda t: (t[1] in gap_dates or t[1] in bad_map.get(t[0], []),
                              t[1], t[0]), reverse=True)
    if args.limit:
        tasks = tasks[:args.limit]
    print(f"待抓 {len(tasks)} 個任務（公司x週）", flush=True)
    # 異常值先清成 None：本批沒排到/查無資料時也不再顯示負天文數字，
    # 之後排程仍會重查（任務已算好，清除不影響本批清單；dry-run 不寫檔）
    cleared = sanitize_bad(extras)
    if cleared:
        print(f"異常值清除 {cleared} 格（清成空值待補抓）", flush=True)
    if args.dry_run:
        return

    ok = nodata = err = 0
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        for code, date, got in ex.map(fetch_one, tasks):
            if isinstance(got, str):
                err += 1
                print("ERR", code, date, got, flush=True)
                continue
            done.add(f"{code}:{date}")
            if got is None:
                nodata += 1
            else:
                e = extras.setdefault(code, {})
                rows = {row[0]: row for row in e.get("h", [])}
                old = rows.get(date) or [date, None, None]
                # 不覆蓋有效既有值，只填空值/異常值（口徑校正列除外：
                # 原本只有1期者 old 值為舊口徑，仍以 TDCC 值校正）
                keep = len(e.get("h", [])) > 1
                big = old[1] if keep and len(old) > 1 and old[1] is not None \
                    and not is_bad_pct(old[1]) else got[0]
                retail = old[2] if keep and len(old) > 2 and old[2] is not None \
                    and not is_bad_pct(old[2]) else got[1]
                rows[date] = [date, big, retail]
                e["h"] = [rows[d] for d in sorted(rows)][-156:]
                ok += 1
            n = ok + nodata + err
            if n % 200 == 0:
                print(f"progress {n}/{len(tasks)} ok={ok} nodata={nodata} "
                      f"err={err} {time.time()-t0:.0f}s", flush=True)
                atomic_write(extras_path, extras)
                atomic_write(state_path, {"done": sorted(done)})
            if args.interval:
                time.sleep(args.interval / args.workers)
    atomic_write(extras_path, extras)
    atomic_write(state_path, {"done": sorted(done)})
    print(f"完成 ok={ok} nodata={nodata} err={err} 耗時 {time.time()-t0:.0f}s")
    for c in codes[:5]:
        h = extras.get(c, {}).get("h", [])
        print(c, "h 期數", len(h), h[:1], h[-1:])


if __name__ == "__main__":
    main()
