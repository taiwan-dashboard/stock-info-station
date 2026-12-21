#!/usr/bin/env python3
"""內部人（董監）持股比率歷史回補：MOPS 董監事持股餘額明細資料（逐公司逐月）。
來源：https://mopsc.twse.com.tw/mops/web/stapap1?co_id={code}&firstin=true&step=1&year={民國年}&month={月}
官方無全市場逐月彙總檔（stapap1_all 只回公司清單、OpenAPI t187ap11 只有最新月），
故逐公司逐月抓：全部上市櫃約 1,961 家 x 35 個月 ≈ 68,600 次請求。
計算與 fetch_extras.py 一致：sum(目前持股+內部人關係人目前持股合計) / (股本億*1e8/10) %，
股本取 data/stocks.json；該月所屬季別在 stocks history 有股本時用該季股本（增減資較準），
否則用現行 capital。合併進 extras.json ins [ym, pct]：只補缺、不覆蓋。
checkpoint 存 data/insider_history_state.json（done 為 "code:ym"），可中斷續跑、分批跑。

用法：
  python3 fetch_insider_history.py --months 36 --workers 3 --interval 0.5
  python3 fetch_insider_history.py --codes 5258,2330 --from 2026-10 --to 2026-11
  python3 fetch_insider_history.py --months 36 --limit 2000   # 本次最多跑2000個任務（排程分批）
"""
import argparse, html, json, pathlib, re, threading, time
from concurrent.futures import ThreadPoolExecutor
import requests

ROOT = pathlib.Path(__file__).resolve().parent
H = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
_local = threading.local()


def session():
    if not hasattr(_local, "s"):
        _local.s = requests.Session()
        _local.s.headers.update(H)
    return _local.s


def month_range(end_ym, count):
    y, m = map(int, end_ym.split("-"))
    out = []
    for _ in range(count):
        out.append(f"{y:04d}-{m:02d}")
        m -= 1
        if m == 0:
            y, m = y - 1, 12
    return list(reversed(out))


def parse_held(text, code, ym):
    """回傳 held 股數；查無該公司該月資料回 None。"""
    if f"資料年月:{int(ym[:4]) - 1911}{ym[5:]}" not in text.replace(" ", ""):
        return None
    held = 0.0
    found = False
    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", text, re.S | re.I):
        cells = [html.unescape(re.sub(r"<[^>]+>", "", c)).strip()
                 for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", row, re.S | re.I)]
        # 明細列：職稱 姓名 選任時 目前 設質 設質% 關係人合計 設質 設質%
        if len(cells) != 9 or cells[0] in ("職稱", "") or "合計" in cells[0]:
            continue
        try:
            held += float(cells[3].replace(",", "") or 0)
            held += float(cells[6].replace(",", "") or 0)
            found = True
        except ValueError:
            continue
    if not found:
        return None
    # 同一人多職稱會重複計算關係人持股（興櫃常見，合計可超過股本）；
    # 明顯重複時改用官方「全體董監持股合計」
    m = re.search(r"全體董監持股合計</t[dh]>\s*<t[dh][^>]*>\s*([\d,]+)", text, re.I)
    if m:
        total = float(m.group(1).replace(",", ""))
        if total > 0 and held > total * 2:
            return total
    return held


def fetch_one(task):
    code, ym, capital = task
    y, m = map(int, ym.split("-"))
    url = (f"https://mopsc.twse.com.tw/mops/web/stapap1?co_id={code}"
           f"&firstin=true&step=1&year={y - 1911}&month={m:02d}")
    last = None
    for i in range(3):
        try:
            r = session().get(url, timeout=60)
            if r.status_code == 200:
                held = parse_held(r.content.decode("utf-8", "ignore"), code, ym)
                if held is None:
                    return code, ym, None  # 該月無資料（未上市/未申報），標記完成不重抓
                pct = round(held / (capital * 1e8 / 10) * 100, 2)
                return code, ym, pct
            last = f"HTTP {r.status_code}"
        except Exception as e:  # noqa: BLE001
            last = str(e)
        time.sleep(2 + i * 3)
    return code, ym, f"ERR:{last}"


def atomic_write(path, obj):
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, separators=(",", ":")))
    tmp.replace(path)


def capital_for(stock, ym):
    """該月所屬季別的股本（history 有才用），否則現行 capital。"""
    y, m = map(int, ym.split("-"))
    label = f"{(m - 1) // 3 + 1}Q{y % 100:02d}"
    for h in stock.get("history", []):
        if h.get("quarter") == label and h.get("capital"):
            return h["capital"]
    return stock.get("capital")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--months", type=int, default=36)
    ap.add_argument("--from", dest="from_ym")
    ap.add_argument("--to", dest="to_ym", default="2026-11")
    ap.add_argument("--codes", help="逗號分隔代號；預設 screen.json 全部上市櫃")
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--interval", type=float, default=0.5, help="每完成一個任務的節流秒數（除以 workers）")
    ap.add_argument("--limit", type=int, default=0, help="本次最多任務數，0=不限")
    ap.add_argument("--extras", default=str(ROOT / "data/extras.json"))
    ap.add_argument("--state", default=str(ROOT / "data/insider_history_state.json"))
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    if args.from_ym:
        months, ym = [], args.from_ym
        while ym <= args.to_ym:
            months.append(ym)
            y, m = map(int, ym.split("-"))
            m += 1
            if m == 13:
                y, m = y + 1, 1
            ym = f"{y:04d}-{m:02d}"
    else:
        months = month_range(args.to_ym, args.months)

    stocks = {s["code"]: s for s in json.loads((ROOT / "data/stocks.json").read_text())["stocks"]}
    if args.codes:
        codes = args.codes.split(",")
    else:
        screen = json.loads((ROOT / "data/screen.json").read_text())
        codes = [s["code"] for s in screen["stocks"]]

    extras_path, state_path = pathlib.Path(args.extras), pathlib.Path(args.state)
    extras = json.loads(extras_path.read_text()) if extras_path.exists() else {}
    state = json.loads(state_path.read_text()) if state_path.exists() else {"done": []}
    done = set(state["done"])

    tasks = []
    for code in codes:
        st = stocks.get(code)
        if not st or not st.get("capital"):
            continue
        have = {x[0] for x in extras.get(code, {}).get("ins", [])}
        for ym in months:
            if ym in have or f"{code}:{ym}" in done:
                continue
            tasks.append((code, ym, capital_for(st, ym)))
    if args.limit:
        tasks = tasks[:args.limit]
    print(f"公司 {len(codes)} 月份 {months[0]}..{months[-1]} 待抓 {len(tasks)} 個任務", flush=True)

    ok = nodata = err = 0
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        for code, ym, pct in ex.map(fetch_one, tasks):
            if isinstance(pct, str):  # ERR，不標記完成，下次重試
                err += 1
                print("ERR", code, ym, pct, flush=True)
                continue
            done.add(f"{code}:{ym}")
            if pct is None:
                nodata += 1
            else:
                arr = extras.setdefault(code, {}).setdefault("ins", [])
                if not any(x[0] == ym for x in arr):
                    arr.append([ym, pct])
                    arr.sort(key=lambda x: x[0])
                ok += 1
            n = ok + nodata + err
            if n % 200 == 0:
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
    for c in codes[:3]:
        print(c, extras.get(c, {}).get("ins"))


if __name__ == "__main__":
    main()
