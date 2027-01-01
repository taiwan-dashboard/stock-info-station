#!/usr/bin/env python3
"""散戶持股（50張以下）週歷史回補：集保結算所 TDCC 集保戶股權分散表（官方，逐公司逐週）。
來源：https://www.tdcc.com.tw/portal/zh/smWeb/qryStock（表單 POST，需 SYNCHRONIZER_TOKEN）
表單下拉只列近52週，但 scaDate 直接帶更舊週日期仍查得到
（實測 2026-12-25 可回溯至 2023-12-29、2022-12-30 查無，
官方約保留3年）。2027-01-01 起不再以表單下拉範圍過濾任務，
extras h 既有週（與大戶約155週同長）散戶%為空/異常者全補；
缺列的漏週（如 2026-12-24）由 fetch_holders_history.py 的
gap 回補建列。之後每週由 fetch_extras.py 累積。
散戶% = 分級1-8股數合計 / 合計股數 * 100（用股數算，與 agdstock/TDCC 最新值一致；
用各級%相加會因四捨五入差 0.03）。只填 extras.json h 第三欄為 None 的日期，不覆蓋。
checkpoint 存 data/retail_history_state.json（done 為 "code:date"），可中斷續跑、分批跑。

用法：
  python3 fetch_retail_history.py --workers 3 --interval 0.5
  python3 fetch_retail_history.py --codes 5258 --limit 5
  python3 fetch_retail_history.py --limit 3000   # 排程分批
注意：TDCC 站偶爾斷線/逾時，腳本會重試並換新 token；workers 不要開太大。
"""
import argparse, html, json, pathlib, re, threading, time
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
        _local.dates = None
    return _local.s


def refresh_form():
    s = session()
    r = s.get(URL, timeout=60)
    r.raise_for_status()
    _local.token = re.search(r'name="SYNCHRONIZER_TOKEN" value="([^"]+)"', r.text).group(1)
    _local.fir = re.search(r'name="firDate" value="(\d+)"', r.text).group(1)
    _local.dates = re.findall(r'<option[^>]*value="(\d{8})"', r.text)
    return _local.dates


def parse_retail(text):
    lvl = {}
    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", text, re.S | re.I):
        cells = [html.unescape(re.sub(r"<[^>]+>", "", c)).strip()
                 for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", row, re.S | re.I)]
        if len(cells) >= 5 and cells[0].isdigit() and 1 <= int(cells[0]) <= 17:
            try:
                lvl[int(cells[0])] = int(cells[3].replace(",", ""))
            except ValueError:
                pass
    total = lvl.get(17) or lvl.get(16)
    if not total or total <= 0:
        return None
    pct = round(sum(v for k, v in lvl.items() if k <= 8) / total * 100, 2)
    return pct if 0 <= pct <= 100 else None  # 異常值不寫入


def fetch_one(task):
    code, date = task  # date: YYYY-MM-DD
    sca = date.replace("-", "")
    last = None
    for i in range(3):
        try:
            s = session()
            if not _local.token:
                refresh_form()
            data = {"SYNCHRONIZER_TOKEN": _local.token,
                    "SYNCHRONIZER_URI": "/portal/zh/smWeb/qryStock",
                    "method": "submit", "firDate": _local.fir, "scaDate": sca,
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
                pct = parse_retail(text)
                if pct is not None:
                    return code, date, pct
                # 查無資料或 token 失效：換 token 重試一次，仍無則視為無資料
                if i == 0:
                    _local.token = None
                    continue
                return code, date, None
            last = f"HTTP {r.status_code}"
            _local.token = None
        except Exception as e:  # noqa: BLE001 - TDCC 偶爾斷線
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
    待本腳本/大戶腳本向 TDCC 重查補回；有效值不動。回傳清除列數。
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
    ap.add_argument("--codes", help="逗號分隔代號；預設 extras 中 h 有缺散戶%者")
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--interval", type=float, default=0.5)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--extras", default=str(ROOT / "data/extras.json"))
    ap.add_argument("--state", default=str(ROOT / "data/retail_history_state.json"))
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    extras_path, state_path = pathlib.Path(args.extras), pathlib.Path(args.state)
    extras = json.loads(extras_path.read_text())
    state = json.loads(state_path.read_text()) if state_path.exists() else {"done": []}
    done = set(state["done"])

    dates = refresh_form()  # 先取 token；下拉僅近52週，不作任務過濾
    avail = {f"{d[:4]}-{d[4:6]}-{d[6:]}" for d in dates}
    print(f"TDCC 下拉 {len(dates)} 週：{min(avail)}..{max(avail)}"
          "（scaDate 可查更舊週，任務不限下拉範圍）", flush=True)

    codes = args.codes.split(",") if args.codes else list(extras.keys())
    tasks = []
    for code in codes:
        for row in extras.get(code, {}).get("h", []):
            date = row[0]
            # 有效既有值不覆蓋；空值與 0~100 外異常值才補
            if len(row) > 2 and row[2] is not None and not is_bad_pct(row[2]):
                continue
            is_bad = len(row) > 2 and is_bad_pct(row[2])
            if f"{code}:{date}" in done and not is_bad:
                continue  # 異常值繞過 checkpoint 重查
            tasks.append((code, date))
    tasks.sort(key=lambda t: (t[1], t[0]))  # 最舊週先抓：TDCC 保存窗每週往後滑，舊週會先過期
    if args.limit:
        tasks = tasks[:args.limit]
    print(f"待抓 {len(tasks)} 個任務（公司x週）", flush=True)
    # 異常值先清成 None：本批沒排到/查無資料時也不再顯示負天文數字，
    # 之後排程仍會重查（任務已算好，清除不影響本批清單）
    cleared = sanitize_bad(extras)
    if cleared:
        print(f"異常值清除 {cleared} 格（清成空值待補抓）", flush=True)

    ok = nodata = err = 0
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        for code, date, pct in ex.map(fetch_one, tasks):
            if isinstance(pct, str):
                err += 1
                print("ERR", code, date, pct, flush=True)
                continue
            done.add(f"{code}:{date}")
            if pct is None:
                nodata += 1
            else:
                for row in extras[code]["h"]:
                    if row[0] == date and (len(row) <= 2 or row[2] is None
                                           or is_bad_pct(row[2])):
                        while len(row) < 3:
                            row.append(None)
                        row[2] = pct
                ok += 1
            n = ok + nodata + err
            if n % 500 == 0:  # checkpoint：中斷可續跑
                print(f"progress {n}/{len(tasks)} ok={ok} nodata={nodata} err={err} "
                      f"{time.time()-t0:.0f}s", flush=True)
                if not args.dry_run:
                    atomic_write(extras_path, extras)
                    atomic_write(state_path, {"done": sorted(done)})
            if args.interval:
                time.sleep(args.interval / args.workers)
    if not args.dry_run:
        atomic_write(extras_path, extras)
        atomic_write(state_path, {"done": sorted(done)})
    print(f"完成 ok={ok} nodata={nodata} err={err} 耗時 {time.time()-t0:.0f}s")
    for c in codes[:2]:
        h = extras.get(c, {}).get("h", [])
        print(c, "散戶非空週數", sum(1 for x in h if len(x) > 2 and x[2] is not None), "/", len(h))


if __name__ == "__main__":
    main()
