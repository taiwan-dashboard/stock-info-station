#!/usr/bin/env python3
"""內部人（董監）持股比率歷史回補：MOPS 董監事持股餘額明細資料（逐公司逐月）。
來源：https://mopsc.twse.com.tw/mops/web/stapap1?co_id={code}&firstin=true&step=1&year={民國年}&month={月}
官方無全市場逐月彙總檔（stapap1_all 只回公司清單、OpenAPI t187ap11 只有最新月），
故逐公司逐月抓：全部上市櫃約 1,961 家 x 35 個月 ≈ 68,600 次請求。
計算與 fetch_extras.py 一致：同一人兼多職稱只算一次（姓名去重複，
本人目前持股+關係人持股各取最大值）/ 實際發行股數 %。
分母用 data/issued_shares.json 實際發行股數（非10元面額不能用股本/10）；
歷史月份依該季股本/現行股本比例縮放發行股數。合併進 extras.json ins [ym, pct]：
預設只補缺，--overwrite 覆蓋既有月份（重算修正用，搭配新的 checkpoint）。
checkpoint 存 data/insider_history_state.json（done 為 "code:ym"），可中斷續跑、分批跑。

用法：
  python3 fetch_insider_history.py --months 36 --workers 3 --interval 0.5
  python3 fetch_insider_history.py --codes 5258,2330 --from 2026-10 --to 2026-11
  python3 fetch_insider_history.py --months 36 --limit 2000   # 本次最多跑2000個任務（排程分批）
"""
import argparse, gzip, html, json, pathlib, re, threading, time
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
    people = {}
    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", text, re.S | re.I):
        cells = [html.unescape(re.sub(r"<[^>]+>", "", c)).strip()
                 for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", row, re.S | re.I)]
        # 明細列：職稱 姓名 選任時 目前 設質 設質% 關係人合計 設質 設質%
        if len(cells) != 9 or cells[0] in ("職稱", "") or "合計" in cells[0]:
            continue
        try:
            cur = float(cells[3].replace(",", "") or 0)
            rel = float(cells[6].replace(",", "") or 0)
        except ValueError:
            continue
        # 同一人兼多職稱（董事長+總經理+大股東）只算一次
        u = people.setdefault(cells[1], [0.0, 0.0])
        u[0] = max(u[0], cur); u[1] = max(u[1], rel)
    if not people:
        return None
    held = sum(cur + rel for cur, rel in people.values())
    # 家族關係人互相重疊時本人+關係人會超過發行股數（如元進莊7895），
    # 此時改用本人合計+最大一筆關係人合計，避免超過100%的不合理值
    fallback = sum(cur for cur, rel in people.values()) + max(rel for cur, rel in people.values())
    return held, fallback


def fetch_one(task):
    code, ym, shares = task
    y, m = map(int, ym.split("-"))
    url = (f"https://mopsc.twse.com.tw/mops/web/stapap1?co_id={code}"
           f"&firstin=true&step=1&year={y - 1911}&month={m:02d}")
    last = None
    for i in range(3):
        try:
            r = session().get(url, timeout=60)
            if r.status_code == 200:
                parsed = parse_held(r.content.decode("utf-8", "ignore"), code, ym)
                if parsed is None:
                    return code, ym, None  # 該月無資料（未上市/未申報），標記完成不重抓
                held, fallback = parsed
                if held > shares:
                    held = fallback
                pct = round(held / shares * 100, 2)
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


def shares_for(stock, ym, issued):
    """實際發行股數；歷史月份依該季股本/現行股本比例縮放。"""
    cap_now = stock.get("capital")
    cap_then = capital_for(stock, ym)
    if issued and cap_now and cap_then:
        return issued * cap_then / cap_now
    if issued:
        return issued
    return (cap_then or 0) * 1e7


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
    ap.add_argument("--overwrite", action="store_true", help="覆蓋既有月份（重算修正）")
    ap.add_argument("--all-markets", action="store_true", help="含興櫃全部公司（預設 screen 上市櫃）")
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
    elif args.all_markets:
        codes = list(stocks)
    else:
        _sp = ROOT / "data/screen.json"
        screen = json.loads(_sp.read_text()) if _sp.exists() else json.loads(gzip.open(str(_sp)+".gz","rt",encoding="utf-8").read())
        codes = [s["code"] for s in screen["stocks"]]

    issued_path = ROOT / "data/issued_shares.json"
    issued = json.loads(issued_path.read_text()) if issued_path.exists() else {}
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
            if f"{code}:{ym}" in done or (ym in have and not args.overwrite):
                continue
            tasks.append((code, ym, shares_for(st, ym, issued.get(code))))
    tasks.sort(key=lambda t: (t[1], t[0]), reverse=True)  # 最新月份先修，全部公司一起變正確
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
                arr[:] = [x for x in arr if x[0] != ym]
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
