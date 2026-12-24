#!/usr/bin/env python3
"""興櫃日K：Yahoo Finance .TWO 近2年，輸出 data/emerging.json.gz。

跟著 screen.yml 每天更新（交易日16:20、21:40）。
抓取失敗的公司保留舊資料，不讓一次限流把整份資料洗掉；
台北時間15:05前抓到的當日未收盤K不寫入，避免盤中半根K混進日K。
"""
import json, gzip, pathlib, time, urllib.request, datetime

TZ = datetime.timezone(datetime.timedelta(hours=8))
now = datetime.datetime.now(TZ)
today = now.strftime('%Y-%m-%d')
market_closed = (now.hour, now.minute) >= (15, 5)

codes = [s['code'] for s in json.load(open('data/stocks.json'))['stocks'] if s.get('market') == '興櫃']

old = {}
old_path = pathlib.Path('data/emerging.json.gz')
if old_path.exists():
    try:
        old = json.loads(gzip.decompress(old_path.read_bytes())).get('stocks', {})
    except Exception as e:
        print('old emerging unreadable, starting fresh:', e)

out = {}
fetched = 0
for i, code in enumerate(codes):
    rows = []
    try:
        req = urllib.request.Request(
            f'https://query2.finance.yahoo.com/v8/finance/chart/{code}.TWO?range=2y&interval=1d',
            headers={'User-Agent': 'Mozilla/5.0'})
        r = json.load(urllib.request.urlopen(req, timeout=20))['chart']['result'][0]
        q = r['indicators']['quote'][0]
        for ts, o, h, l, c, v in zip(r['timestamp'], q['open'], q['high'], q['low'], q['close'], q['volume']):
            if None in (o, h, l, c):
                continue
            d = datetime.datetime.fromtimestamp(ts, TZ).strftime('%Y-%m-%d')
            if d == today and not market_closed:
                continue
            rows.append([d, round(o, 2), round(h, 2), round(l, 2), round(c, 2), int((v or 0) // 1000)])
    except Exception as e:
        print(code, 'err', e)
    if rows:
        # Yahoo 偶爾只回 1 筆（或遠少於舊歷史），直接覆寫會洗掉整段歷史；
        # 新資料明顯較短時依日期合併舊歷史，新資料同日優先。
        if code in old and len(rows) < len(old[code]) * 0.5:
            merged = {r[0]: r for r in old[code]}
            merged.update({r[0]: r for r in rows})
            rows = [merged[d] for d in sorted(merged)]
            print(code, 'short response, merged with old history ->', len(rows))
        out[code] = rows
        fetched += 1
    elif code in old:
        out[code] = old[code]  # 抓不到就留舊的，不開天窗
    if i % 50 == 0:
        print(i, '/', len(codes), 'ok', fetched)
    time.sleep(0.3)

if fetched < len(codes) * 0.5 and old:
    raise SystemExit(f'only fetched {fetched}/{len(codes)}, keeping old emerging.json.gz untouched')

pathlib.Path('data/emerging.json.gz').write_bytes(
    gzip.compress(json.dumps({'stocks': out}, ensure_ascii=False, separators=(',', ':')).encode(), 9))
print('done', len(out), '/', len(codes), 'fetched', fetched)
