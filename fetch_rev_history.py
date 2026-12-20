#!/usr/bin/env python3
"""月營收歷史回補：MOPS 每月營業收入彙總表靜態檔（全市場逐月一份）。
來源：https://mopsc.twse.com.tw/nas/t21/{sii|otc|rotc}/t21sc03_{民國年}_{月}_0.html（big5）
每份含該市場全部公司當月營收（千元）與去年同月增減(%)。
合併進 data/extras.json 的 rev 陣列 [ym, rev億, yoy]：只補缺的月份、
不覆蓋既有值、依 ym 排序。checkpoint 存 data/rev_history_state.json，可中斷續跑。

用法：
  python3 fetch_rev_history.py --months 36            # 回補近36個月（不含已存在的最新月也沒關係，會跳過）
  python3 fetch_rev_history.py --from 2023-12 --to 2026-11
  python3 fetch_rev_history.py --months 2 --dry-run   # 只抓不寫
  python3 fetch_rev_history.py --months 36 --interval 2
"""
import argparse, html, json, pathlib, re, sys, time
import requests

ROOT = pathlib.Path(__file__).resolve().parent
HOSTS = ("mopsc.twse.com.tw", "mopsov.twse.com.tw")
H = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}


def month_range(end_ym, count):
    y, m = map(int, end_ym.split("-"))
    out = []
    for _ in range(count):
        out.append(f"{y:04d}-{m:02d}")
        m -= 1
        if m == 0:
            y, m = y - 1, 12
    return list(reversed(out))


def parse(content):
    """回傳 {code: (rev億, yoy)}；欄位：代號 名稱 當月營收 上月 去年當月 上月% 去年同月% ..."""
    t = content.decode("big5", "ignore")
    out = {}
    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", t, re.S | re.I):
        cells = [html.unescape(re.sub(r"<[^>]+>", "", c)).strip()
                 for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", row, re.S | re.I)]
        if len(cells) < 7 or not re.fullmatch(r"[1-9]\d{3}", cells[0]):
            continue
        try:
            rev = float(cells[2].replace(",", "")) / 100000  # 千元 -> 億
        except ValueError:
            continue
        yoy_raw = cells[6].replace(",", "")
        try:
            yoy = round(float(yoy_raw), 1)
            if abs(yoy) >= 999999:  # MOPS 以 999999.99 表示無法計算
                yoy = None
        except ValueError:
            yoy = None
        out[cells[0]] = (round(rev, 2), yoy)
    return out


def fetch_month(session, market, ym, retries=3):
    y, m = map(int, ym.split("-"))
    path = f"/nas/t21/{market}/t21sc03_{y - 1911}_{m}_0.html"
    last = None
    for i in range(retries):
        for host in HOSTS:
            try:
                r = session.get(f"https://{host}{path}", timeout=60)
                if r.status_code == 200 and len(r.content) > 50000:
                    data = parse(r.content)
                    if len(data) > 100:
                        return data
                last = f"HTTP {r.status_code} len={len(r.content)}"
            except Exception as e:  # noqa: BLE001 - MOPS 偶爾斷線/502，換主機重試
                last = str(e)
            time.sleep(2 + i * 3)
    raise RuntimeError(f"{market} {ym} 抓取失敗: {last}")


def atomic_write(path, obj):
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, separators=(",", ":")))
    tmp.replace(path)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--months", type=int, default=36, help="往回回補幾個月（以 --to 為最後一個月）")
    ap.add_argument("--from", dest="from_ym", help="起始月 YYYY-MM（優先於 --months）")
    ap.add_argument("--to", dest="to_ym", default="2026-11", help="最後一個月 YYYY-MM")
    ap.add_argument("--markets", default="sii,otc,rotc")
    ap.add_argument("--interval", type=float, default=2.0, help="每次請求間隔秒數")
    ap.add_argument("--extras", default=str(ROOT / "data/extras.json"))
    ap.add_argument("--state", default=str(ROOT / "data/rev_history_state.json"))
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    if args.from_ym:
        months = []
        ym = args.from_ym
        while ym <= args.to_ym:
            months.append(ym)
            y, m = map(int, ym.split("-"))
            m += 1
            if m == 13:
                y, m = y + 1, 1
            ym = f"{y:04d}-{m:02d}"
    else:
        months = month_range(args.to_ym, args.months)
    markets = args.markets.split(",")

    extras_path = pathlib.Path(args.extras)
    state_path = pathlib.Path(args.state)
    extras = json.loads(extras_path.read_text()) if extras_path.exists() else {}
    state = json.loads(state_path.read_text()) if state_path.exists() else {"done": []}
    done = set(state["done"])

    session = requests.Session()
    session.headers.update(H)
    todo = [(mk, ym) for ym in months for mk in markets if f"{mk}:{ym}" not in done]
    print(f"月份 {months[0]}..{months[-1]} 市場 {markets} 待抓 {len(todo)} 份", flush=True)
    for mk, ym in todo:
        t0 = time.time()
        data = fetch_month(session, mk, ym)
        added = 0
        for code, (rev, yoy) in data.items():
            arr = extras.setdefault(code, {}).setdefault("rev", [])
            if any(x[0] == ym for x in arr):
                continue  # 不覆蓋既有值
            arr.append([ym, rev, yoy])
            arr.sort(key=lambda x: x[0])
            added += 1
        done.add(f"{mk}:{ym}")
        print(f"{mk} {ym}: {len(data)} 家，新增 {added}，{time.time()-t0:.1f}s", flush=True)
        if not args.dry_run:
            atomic_write(extras_path, extras)
            atomic_write(state_path, {"done": sorted(done)})
        time.sleep(args.interval)
    print("完成。5258 rev:", extras.get("5258", {}).get("rev"))


if __name__ == "__main__":
    main()
