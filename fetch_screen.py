#!/usr/bin/env python3
"""飆股雷達：抓上市櫃全市場日K（證交所 MI_INDEX＋櫃買中心每日收盤行情），
以官方除權除息／減資參考價把開高低收還原權息（向後還原，最新日=原始價，
成交量維持原量），計算 HiStock 智慧選股技術面訊號，輸出 data/screen.json。
還原係數來源（全市場區間查詢，每天共 4 個請求，不需逐家抓）：
  上市：證交所 TWT49U 除權除息計算結果表、TWTAUU 減資恢復買賣參考價格
  上櫃：櫃買中心 bulletin/exDailyQ 除權除息計算結果表、bulletin/revivt 減資恢復交易參考價
  係數 = 參考價 / 除權息（或停止買賣）前收盤價；事件日之前價格乘上其後所有係數連乘。
漲跌%仍以交易所公告漲跌為準，不受還原影響。
用法：python3 fetch_screen.py [--days 750] [--full]（預設增量只補新日期）
      python3 fetch_screen.py --backfill-chip 60（分批回補法人/融資/借券/當沖歷史至 chartDays 全窗）
訊號以代號字串存於每檔 sig（近10個交易日，每日一組），前端依條件對應。
"""
import argparse, datetime, json, pathlib, re, sys, time
from concurrent.futures import ThreadPoolExecutor
import requests

ROOT = pathlib.Path(__file__).resolve().parent
HEADERS = {"User-Agent": "Mozilla/5.0"}
S = requests.Session(); S.headers.update(HEADERS)

def num(x):
    if x is None: return None
    x = str(x).replace(",", "").replace("+", "").strip()
    if x in ("", "--", "---", "X", "除權息"): return None
    try: return float(x)
    except ValueError: return None

FETCH_ERROR = [False]  # 最近一次 get_json 是否為連線/HTTP失敗（與非交易日 stat!=OK 區分）
def get_json(url, tries=3):
    for i in range(tries):
        try:
            r = S.get(url, timeout=30)
            if r.ok:
                FETCH_ERROR[0] = False
                return r.json()
        except Exception:
            pass
        time.sleep(1.5 * (i + 1))
    FETCH_ERROR[0] = True
    return None

def twse_day(d):
    """回傳 {code: [o,h,l,c,vol_shares]} 或 None（非交易日）"""
    url = f"https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX?date={d:%Y%m%d}&type=ALLBUT0999&response=json"
    j = get_json(url)
    if not j or j.get("stat") != "OK": return None
    for t in j.get("tables", []):
        if t.get("fields") and t["fields"][0] == "證券代號" and t.get("data"):
            out = {}
            for row in t["data"]:
                code = row[0].strip()
                if not re.fullmatch(r"[1-9]\d{3}", code): continue
                o,h,l,c = num(row[5]),num(row[6]),num(row[7]),num(row[8])
                v = num(row[2])
                if c is None: continue
                if "X" in str(row[9]): chg = None   # 減資恢復等無漲跌比較
                else:
                    sign = -1 if "-" in str(row[9]) else 1
                    chg = num(row[10]); chg = sign*chg if chg is not None else None
                out[code] = [o or c, h or c, l or c, c, v or 0, row[1].strip(), chg]
            return out
    return None

def tpex_day(d):
    url = f"https://www.tpex.org.tw/www/zh-tw/afterTrading/dailyQuotes?date={d:%Y/%m/%d}&id=&response=json"
    j = get_json(url)
    if not j or not j.get("tables") or j.get("date") != f"{d:%Y%m%d}": return None
    t = j["tables"][0]
    if not t.get("data"): return None
    out = {}
    for row in t["data"]:
        code = str(row[0]).strip()
        if not re.fullmatch(r"[1-9]\d{3}", code): continue
        c = num(row[2]); chg = num(row[3]); o,h,l = num(row[4]),num(row[5]),num(row[6])
        v = num(row[8])
        if c is None: continue
        out[code] = [o or c, h or c, l or c, c, v or 0, str(row[1]).strip(), chg]
    return out or None

def sma(vals, n, i):
    if i + 1 < n: return None
    w = vals[i-n+1:i+1]
    return sum(w)/n if all(v is not None for v in w) else None

def rsi_series(closes, n):
    out = [None]*len(closes)
    if len(closes) <= n: return out
    gains = [max(closes[i]-closes[i-1],0) for i in range(1,len(closes))]
    losses = [max(closes[i-1]-closes[i],0) for i in range(1,len(closes))]
    ag = sum(gains[:n])/n; al = sum(losses[:n])/n
    out[n] = 100.0 if al == 0 else 100-100/(1+ag/al)
    for i in range(n, len(gains)):
        ag = (ag*(n-1)+gains[i])/n; al = (al*(n-1)+losses[i])/n
        out[i+1] = 100.0 if al == 0 else 100-100/(1+ag/al)
    return out

def kd_series(rows, n=9):
    K=[None]*len(rows); D=[None]*len(rows); k=d=50.0
    for i,r in enumerate(rows):
        if i+1 < n: continue
        hh = max(x[1] for x in rows[i-n+1:i+1]); ll = min(x[2] for x in rows[i-n+1:i+1])
        rsv = 50.0 if hh==ll else (r[3]-ll)/(hh-ll)*100
        k = k*2/3 + rsv/3; d = d*2/3 + k/3
        K[i]=k; D[i]=d
    return K,D

def signals_for(rows):
    """rows: [[o,h,l,c,v],...] 舊到新。回傳近10日每日訊號代號清單（舊到新）。"""
    n = len(rows)
    closes=[r[3] for r in rows]; vols=[r[4] for r in rows]
    ma={p:[sma(closes,p,i) for i in range(n)] for p in (5,10,20,60,120,240)}
    vma={p:[sma(vols,p,i) for i in range(n)] for p in (5,10,20)}
    r6=rsi_series(closes,6); r12=rsi_series(closes,12)
    K,D=kd_series(rows)
    out=[]
    for i in range(max(0,n-10), n):
        s=set(); o,h,l,c,v = rows[i]
        if i==0: out.append([]); continue
        po,ph,pl,pc,pv = rows[i-1]
        chg = (c-pc)/pc*100 if pc else 0
        body = (c-o)/pc*100 if pc else 0
        vavg5 = sma(vols,5,i-1)
        vr = v/vavg5 if vavg5 else 0
        long_red = body>=3 and c>o and chg>0
        long_black = body<=-3 and c<o and chg<0
        if long_red: s.add("longRed")
        if long_black: s.add("longBlack")
        if vr>=1.5: s.add("volUp")
        for m in (1.5,2,3):
            if vr>=m:
                s.add(f"vol{m}")
                if long_red: s.add(f"volRed{m}")
                if long_black: s.add(f"volBlack{m}")
        # 連續爆量長紅/黑（2倍，含昨日）
        if i>=2:
            pvavg=sma(vols,5,i-2); pvr=pv/pvavg if pvavg else 0
            pbody=(pc-po)/rows[i-2][3]*100 if rows[i-2][3] else 0
            if vr>=2 and long_red and pvr>=2 and pbody>=3 and pc>po: s.add("consecVolRed")
            if vr>=2 and long_black and pvr>=2 and pbody<=-3 and pc<po: s.add("consecVolBlack")
        # 價量關係（量比昨日）
        if chg>0 and v>pv: s.add("pvUU")
        if chg>0 and v<pv: s.add("pvUD")
        if chg<0 and v>pv: s.add("pvDU")
        if chg<0 and v<pv: s.add("pvDD")
        # 突破/跌破整理區間與前波段高低點
        for p in (5,10,20,60):
            if i>=p:
                if c>max(x[1] for x in rows[i-p:i]): s.add(f"breakHigh{p}")
                if c<min(x[2] for x in rows[i-p:i]): s.add(f"breakLow{p}")
        # 突破/跌破均線
        for p in (5,10,20,60):
            if ma[p][i] and ma[p][i-1]:
                if pc<=ma[p][i-1] and c>ma[p][i]: s.add(f"crossUpMA{p}")
                if pc>=ma[p][i-1] and c<ma[p][i]: s.add(f"crossDownMA{p}")
        # 均線交叉
        for a,b in ((5,10),(5,20),(10,20),(20,60)):
            if ma[a][i] and ma[b][i] and ma[a][i-1] and ma[b][i-1]:
                if ma[a][i-1]<=ma[b][i-1] and ma[a][i]>ma[b][i]: s.add(f"maGold{a}_{b}")
                if ma[a][i-1]>=ma[b][i-1] and ma[a][i]<ma[b][i]: s.add(f"maDeath{a}_{b}")
        for a,b in ((5,10),(5,20),(10,20)):
            if vma[a][i] and vma[b][i] and vma[a][i-1] and vma[b][i-1]:
                if vma[a][i-1]<=vma[b][i-1] and vma[a][i]>vma[b][i]: s.add(f"vmaGold{a}_{b}")
                if vma[a][i-1]>=vma[b][i-1] and vma[a][i]<vma[b][i]: s.add(f"vmaDeath{a}_{b}")
        # RSI 交叉
        if None not in (r6[i],r12[i],r6[i-1],r12[i-1]):
            if r6[i-1]<=r12[i-1] and r6[i]>r12[i]:
                for th in (20,30,50):
                    if r6[i]<=th: s.add(f"rsiGold{th}")
            if r6[i-1]>=r12[i-1] and r6[i]<r12[i]:
                for th in (80,70,50):
                    if r6[i]>=th: s.add(f"rsiDeath{th}")
        # KD 交叉
        if None not in (K[i],D[i],K[i-1],D[i-1]):
            if K[i-1]<=D[i-1] and K[i]>D[i]:
                for th in (20,30,50):
                    if K[i]<=th: s.add(f"kdGold{th}")
            if K[i-1]>=D[i-1] and K[i]<D[i]:
                for th in (80,70,50):
                    if K[i]>=th: s.add(f"kdDeath{th}")
        if chg>=9.5: s.add("limitUp")
        if chg<=-9.5: s.add("limitDown")
        if i>=20 and c>=max(closes[:i]): s.add("newHigh")
        if i>=20 and c<=min(closes[:i]): s.add("newLow")
        # 多頭吞噬/空頭吞噬/貫穿/烏雲罩頂
        if pc<po and c>o and o<=pc and c>=po: s.add("engulfBull")
        if pc>po and c<o and o>=pc and c<=po: s.add("engulfBear")
        if pc<po and o<pl and c>(po+pc)/2 and c<po: s.add("piercing")
        if pc>po and o>ph and c<(po+pc)/2 and c>po: s.add("darkCloud")
        # 均線合一（5/10/20/60 糾結 3% 內）
        ms=[ma[p][i] for p in (5,10,20,60)]
        if all(ms) and (max(ms)-min(ms))/c*100<=3: s.add("maConverge")
        out.append(sorted(s))
    return out


def roc_date(x):
    """民國日期字串（115年12月10日／115/12/18／1151218）→ date，失敗回 None"""
    x=str(x).strip()
    m=re.fullmatch(r"(\d+)年(\d+)月(\d+)日",x) or re.fullmatch(r"(\d+)/(\d+)/(\d+)",x)
    if m:
        y,mo,d=(int(v) for v in m.groups())
    elif re.fullmatch(r"\d{7}",x):
        y,mo,d=int(x[:3]),int(x[3:5]),int(x[5:7])
    else:
        return None
    try: return datetime.date(y+1911,mo,d)
    except ValueError: return None

def adjust_events(start,end):
    """官方還原事件：{code:[(事件日, 係數=參考價/前收盤, 參考價),...]舊到新}
    任一來源抓不到就中止（寧可保留昨日資料，不發布未還原或半還原的K線）。"""
    ev={}
    def add(date_s,code,prev,ref):
        code=str(code).strip(); d=roc_date(date_s)
        prev,ref=num(prev),num(ref)
        if d and re.fullmatch(r"[1-9]\d{3}",code) and prev and ref and prev>0 and ref>0:
            ev.setdefault(code,[]).append((d,ref/prev,ref))
    j=get_json(f"https://www.twse.com.tw/exchangeReport/TWT49U?response=json"
               f"&startDate={start:%Y%m%d}&endDate={end:%Y%m%d}")
    if not j or (j.get("stat")!="OK" and "沒有符合條件" not in str(j.get("stat"))):
        raise SystemExit("證交所除權除息表抓取失敗，中止更新")
    for r in j.get("data") or []: add(r[0],r[1],r[3],r[4])
    j=get_json(f"https://www.twse.com.tw/exchangeReport/TWTAUU?response=json"
               f"&startDate={start:%Y%m%d}&endDate={end:%Y%m%d}")
    if not j or (j.get("stat")!="OK" and "沒有符合條件" not in str(j.get("stat"))):
        raise SystemExit("證交所減資參考價抓取失敗，中止更新")
    for r in j.get("data") or []:
        add(r[0],r[1],r[3],r[4])
        if num(r[8]): add(r[0],r[1],r[4],r[8])  # 減資並現金增資：再乘除權段
    for action in ("exDailyQ","revivt"):
        j=get_json(f"https://www.tpex.org.tw/www/zh-tw/bulletin/{action}"
                   f"?startDate={start:%Y/%m/%d}&endDate={end:%Y/%m/%d}&response=json")
        rows=(j.get("tables") or [{}])[0].get("data") if j else None
        if rows is None: raise SystemExit(f"櫃買中心 {action} 抓取失敗，中止更新")
        for r in rows:
            add(r[0],r[1],r[3],r[4])
            if action=="revivt" and num(r[8]): add(r[0],r[1],r[4],r[8])
    for v in ev.values(): v.sort()
    return ev

def adjusted_rows(filled,filled_days,events):
    """向後還原：某日價格 × 其後所有事件係數連乘（事件日當天不乘該事件）。
    成交量維持原量。價格四捨五入 2 位小數控制檔案大小。"""
    if not events: return filled
    out=[]; factor=1.0; ei=len(events)-1
    for r,day in zip(reversed(filled),reversed(filled_days)):
        while ei>=0 and events[ei][0]>day:
            factor*=events[ei][1]; ei-=1
        out.append([round(r[0]*factor,2),round(r[1]*factor,2),
                    round(r[2]*factor,2),round(r[3]*factor,2),r[4]])
    return out[::-1]


def inst_day_parts(d):
    """三大法人買賣超（張）分市場：(上市{code:[總,外資,投信,自營]}, 上櫃同)。
    兩邊都核對回傳日期，防非交易日/未公布時把別日值存成當日（回補舊日期尤其重要）。"""
    tw={}
    j=get_json(f"https://www.twse.com.tw/rwd/zh/fund/T86?date={d:%Y%m%d}&selectType=ALLBUT0999&response=json")
    if j and j.get("data") and j.get("date")==f"{d:%Y%m%d}":
        for r in j["data"]:
            code=r[0].strip()
            if re.fullmatch(r"[1-9]\d{3}",code):
                tw[code]=[round((num(r[i]) or 0)/1000) for i in (18,4,10,11)]
    tp={}
    j=get_json(f"https://www.tpex.org.tw/www/zh-tw/insti/dailyTrade?date={d:%Y/%m/%d}&type=Daily&sect=AL&response=json")
    if j and j.get("tables") and j.get("date")==f"{d:%Y%m%d}":
        for r in j["tables"][0].get("data") or []:
            code=str(r[0]).strip()
            # 欄位：總23、外資買賣超4、投信13、自營22（2020~2026 欄序一致，已抽測）
            if re.fullmatch(r"[1-9]\d{3}",code) and len(r)>=24:
                tp[code]=[round((num(r[i]) or 0)/1000) for i in (23,4,13,22)]
    return tw,tp

def inst_latest(d):
    """三大法人買賣超（張）：{code:[總,外資,投信,自營]}（上市＋上櫃）"""
    tw,tp=inst_day_parts(d)
    return {**tw,**tp}

def margin_day_parts(d):
    """融資/融券餘額（張）分市場：(上市{code:[融資,融券]}, 上櫃同)，核對回傳日期。"""
    tw={}
    j=get_json(f"https://www.twse.com.tw/rwd/zh/marginTrading/MI_MARGN?date={d:%Y%m%d}&selectType=ALL&response=json")
    if j and j.get("date")==f"{d:%Y%m%d}":
        for t in j.get("tables",[]):
            f=t.get("fields") or []
            if f and f[0]=="代號" and t.get("data"):
                # 融資今日餘額 idx6、融券今日餘額 idx12（依彙總表欄序）
                for r in t["data"]:
                    code=r[0].strip()
                    if re.fullmatch(r"[1-9]\d{3}",code) and len(r)>12:
                        tw[code]=[round(num(r[6]) or 0), round(num(r[12]) or 0)]
    tp={}
    j=get_json(f"https://www.tpex.org.tw/www/zh-tw/margin/balance?date={d:%Y/%m/%d}&response=json")
    if j and j.get("date")==f"{d:%Y%m%d}":
        for t in j.get("tables",[]):
            f=t.get("fields") or []
            if t.get("data") and len(f)>14:
                mi=f.index("資餘額") if "資餘額" in f else 6
                si=f.index("券餘額") if "券餘額" in f else 14
                for r in t["data"]:
                    code=str(r[0]).strip()
                    if re.fullmatch(r"[1-9]\d{3}",code):
                        tp[code]=[round(num(r[mi]) or 0), round(num(r[si]) or 0)]
    return tw,tp

def margin_latest(d):
    """融資/融券餘額（張）：{code:[融資,融券]}（上市＋上櫃）"""
    tw,tp=margin_day_parts(d)
    return {**tw,**tp}

def pe_latest(d):
    out={}
    j=get_json(f"https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX?date={d:%Y%m%d}&type=ALLBUT0999&response=json")
    if j:
        for t in j.get("tables",[]):
            f=t.get("fields") or []
            if f and f[0]=="證券代號" and "本益比" in f:
                pi=f.index("本益比")
                for r in t["data"]:
                    code=r[0].strip()
                    if re.fullmatch(r"[1-9]\d{3}",code): out[code]=num(r[pi])
    j=get_json(f"https://www.tpex.org.tw/www/zh-tw/afterTrading/dailyQuotes?date={d:%Y/%m/%d}&id=&response=json")
    if j:
        for t in j.get("tables",[]):
            f=t.get("fields") or []
            if t.get("data") and any("本益比" in x for x in f):
                pi=[i for i,x in enumerate(f) if "本益比" in x][0]
                for r in t["data"]:
                    code=str(r[0]).strip()
                    if re.fullmatch(r"[1-9]\d{3}",code): out[code]=num(r[pi])
    return out

def sbl_day_parts(d):
    """借券賣出餘額（張）分市場：(上市{code:張}, 上櫃同)，核對回傳日期。"""
    tw={}
    j=get_json(f"https://www.twse.com.tw/rwd/zh/marginTrading/TWT93U?date={d:%Y%m%d}&response=json")
    if j and j.get("data") and j.get("date")==f"{d:%Y%m%d}":
        for r in j["data"]:
            code=r[0].strip()
            if re.fullmatch(r"[1-9]\d{3}",code) and len(r)>12 and num(r[12]) is not None:
                tw[code]=round(num(r[12])/1000)  # 欄位空=缺資料寫null斷柱，不寫0不沿用前值
    tp={}
    j=get_json(f"https://www.tpex.org.tw/www/zh-tw/margin/sbl?date={d:%Y/%m/%d}&response=json")
    if j and j.get("tables") and j.get("date")==f"{d:%Y%m%d}":
        for r in j["tables"][0].get("data") or []:
            code=str(r[0]).strip()
            if re.fullmatch(r"[1-9]\d{3}",code) and len(r)>12 and num(r[12]) is not None:
                tp[code]=round(num(r[12])/1000)
    return tw,tp

def sbl_day(d):
    """借券賣出餘額（張）：{code:張}（上市＋上櫃）"""
    tw,tp=sbl_day_parts(d)
    return {**tw,**tp}

def _daytrade_parse(j):
    """當沖表（上市/上櫃同格式）：欄位 [證券代號,證券名稱,暫停註記,
    當日沖銷交易成交股數,買進金額,賣出金額]，量為股、換算張。
    只列得為當沖標的者，非標的個股不在表內（維持 None，非 0）。"""
    out={}
    if not j:
        return out
    for t in j.get("tables",[]):
        f=t.get("fields") or []
        if "當日沖銷交易成交股數" not in f or "證券代號" not in f:
            continue
        ci=f.index("證券代號"); vi=f.index("當日沖銷交易成交股數")
        for r in t.get("data") or []:
            if len(r)<=max(ci,vi):
                continue
            code=str(r[ci]).strip()
            if re.fullmatch(r"[1-9]\d{3}",code):
                out[code]=round((num(r[vi]) or 0)/1000)
    return out

def daytrade_day_parts(d):
    """回傳 (上市{ code:張}, 上櫃{code:張})，供回補判斷單一市場是否抓取失敗。
    上櫃正確端點為 intraday/stat?type=Daily（舊 dayTrade/trade 回 404 HTML，
    get_json 解析失敗回 None，上櫃因此長期全空）。"""
    j=get_json(f"https://www.twse.com.tw/rwd/zh/dayTrading/TWTB4U?date={d:%Y%m%d}&selectType=All&response=json")
    tw=_daytrade_parse(j) if j and j.get("date")==f"{d:%Y%m%d}" else {}
    j=get_json(f"https://www.tpex.org.tw/www/zh-tw/intraday/stat?type=Daily&date={d:%Y/%m/%d}&response=json")
    # 日期不符（非交易日回最近一日等）不採用，避免把別日量填進該日
    tp=_daytrade_parse(j) if j and j.get("date")==f"{d:%Y%m%d}" else {}
    return tw,tp

def daytrade_day(d):
    """當沖成交量（張）：{code:張}（上市＋上櫃）"""
    tw,tp=daytrade_day_parts(d)
    return {**tw,**tp}

def cost_estimates(filled, chart_days, inst_hist, code):
    """主力成本≈近60日量加權均價；外資/投信成本≈近120日淨買超日收盤加權（推估）。"""
    seg=filled[-60:]
    tv=sum(r[4] for r in seg)
    main=round(sum(r[3]*r[4] for r in seg)/tv,2) if tv else None
    def inst_cost(idx):
        rows=filled[-120:]; days=chart_days[-120:]
        num=den=0
        for r,d in zip(rows,days):
            v=(inst_hist[d].get(code) or [None,None,None])[idx] if idx < len(inst_hist[d].get(code) or []) else None
            if v and v>0:
                num+=r[3]*v; den+=v
        return round(num/den,2) if den else None
    return {"main":main,"foreign":inst_cost(1),"trust":inst_cost(2)}

# ---------------- 增量抓取（預設） ----------------
# 先讀現有 data/screen.json(.gz)，只抓最後日期之後的新交易日，
# 把新K線 append 到每檔 k、法人/借券/融資/當沖歷史 append 到各 Hist 陣列。
# 還原權息：新事件（除權息/減資）係數乘回事件日之前全部歷史還原價，
# 與全量向後還原結果一致（價格已四捨五入2位，連乘誤差<0.01元級）。
# 歷史欄位不存在（舊格式）時一次性回補近260天，之後每班只抓新日期。
# 任一市場（上市/上櫃）抓不到就中止、保留舊檔，下一班再補，不發布半套資料。
# --full 走原本全量重抓（修歷史缺口/格式大改時用）。

def load_existing_screen():
    """讀現有 screen.json / screen.json.gz，取日期最新者（同日取欄位較全者）。"""
    import gzip as _gzip
    best = None
    for name in ("screen.json", "screen.json.gz"):
        p = ROOT / "data" / name
        if not p.exists():
            continue
        try:
            if name.endswith(".gz"):
                d = json.loads(_gzip.open(p, "rt", encoding="utf-8").read())
            else:
                d = json.loads(p.read_text(encoding="utf-8"))
        except Exception as e:
            print(f"舊 {name} 讀取失敗：{e}", flush=True)
            continue
        meta = d.get("meta") or {}
        if not meta.get("chartDays") or not d.get("stocks"):
            continue
        score = (meta["chartDays"][-1],
                 1 if "foreignHist" in d["stocks"][0] else 0)
        if best is None or score > best[0]:
            best = (score, d)
    return best[1] if best else None


def _hist_value(field, code, im, sm, mm, dm):
    if field == "instHist":
        v = im.get(code); return v[0] if v else None
    if field == "foreignHist":
        v = im.get(code); return v[1] if v and len(v) > 1 else None
    if field == "trustHist":
        v = im.get(code); return v[2] if v and len(v) > 2 else None
    if field == "marginHist":
        v = mm.get(code); return v[0] if v else None
    if field == "daytradeHist":
        return dm.get(code)
    if field == "sbl":
        return sm.get(code)
    return None


HIST_FIELDS = ("instHist", "foreignHist", "trustHist",
               "marginHist", "daytradeHist", "sbl")


def incremental_screen(args):
    """回傳 True=已處理（含中止保留舊檔）；False=無可用舊檔，請走全量。"""
    old = load_existing_screen()
    if not old:
        print("無現有 screen 資料，改全量抓取", flush=True)
        return False
    chart_days = [datetime.date.fromisoformat(x)
                  for x in old["meta"]["chartDays"]]
    last = chart_days[-1]
    today = datetime.datetime.now(
        datetime.timezone(datetime.timedelta(hours=8))).date()
    cand = []
    d = last + datetime.timedelta(days=1)
    while d <= today:
        if d.weekday() < 5:
            cand.append(d)
        d += datetime.timedelta(days=1)
    day_data = {}   # day -> (tw, tp)
    for day in cand:
        FETCH_ERROR[0] = False
        tw = twse_day(day); tw_err = FETCH_ERROR[0]
        FETCH_ERROR[0] = False
        tp = tpex_day(day); tp_err = FETCH_ERROR[0]
        if tw and tp:
            day_data[day] = (tw, tp)
            print(day, "上市", len(tw), "上櫃", len(tp), flush=True)
        elif not tw and not tp and (tw_err or tp_err):
            print(f"{day} 平日上市+上櫃同時抓取失敗（疑被擋），中止保留舊檔，下一班再補", flush=True)
            return True
        elif not tw and not tp:
            print(day, "非交易日或尚未公布，略過", flush=True)
        else:
            print(f"{day} 單一市場抓取失敗（上市{'有' if tw else '無'}"
                  f"／上櫃{'有' if tp else '無'}），中止更新保留舊檔，"
                  "下一班再補", flush=True)
            return True
    new_days = sorted(day_data)
    stocks_old = old["stocks"]
    need_backfill = not any("foreignHist" in s for s in stocks_old[:50])
    # 上一交易日法人/融資/借券歷史大面積缺漏（當天抓取失敗或尚未公布）時補抓那一天
    patch_days = []
    if not need_backfill and stocks_old:
        for field in ("instHist", "marginHist", "sbl"):
            miss = sum(1 for s in stocks_old
                       if not s.get(field) or s[field][-1] is None)
            if miss > len(stocks_old) * 0.5:
                patch_days = [last]
                break
        # 當沖：非當沖標的本來就缺（上市約8%、上櫃約17%），全市場缺漏率
        # 看不出單一市場整批失敗，改逐市場判斷（>50% 缺才算抓取失敗）
        if not patch_days:
            for market in ("上市", "上櫃"):
                grp = [s for s in stocks_old if s.get("market") == market]
                miss = sum(1 for s in grp
                           if not s.get("daytradeHist")
                           or s["daytradeHist"][-1] is None)
                if grp and miss > len(grp) * 0.5:
                    print(f"上一交易日{market}當沖缺漏 {miss}/{len(grp)}，"
                          "補抓該日", flush=True)
                    patch_days = [last]
                    break
    if not new_days and not need_backfill and not patch_days:
        print(f"已是最新（{last}），不需更新", flush=True)
        return True

    events = {}
    if new_days:
        events = adjust_events(last + datetime.timedelta(days=1), new_days[-1])
        print("新還原事件", sum(len(v) for v in events.values()), "筆、",
              len(events), "家", flush=True)
    # 法人/借券/融資/當沖歷史：新日期 +（舊格式回補近260天）+ 缺漏補抓日
    hist_days = list(new_days) + patch_days
    if need_backfill:
        hist_days += chart_days[-260:]
        print("舊格式無外資/投信/融資/當沖歷史，一次性回補近260天",
              flush=True)
    hist_by_day = {}
    if hist_days:
        def hist_day(day):
            return day, inst_latest(day), sbl_day(day), margin_latest(day), daytrade_day(day)
        with ThreadPoolExecutor(max_workers=4) as ex:
            for day, im, sm, mm, dm in ex.map(hist_day, sorted(set(hist_days))):
                hist_by_day[day] = (im, sm, mm, dm)
    latest_day = new_days[-1] if new_days else last
    inst = inst_latest(latest_day)
    margin = margin_latest(latest_day)
    pe = pe_latest(latest_day)
    print("法人", len(inst), "融資券", len(margin), "本益比", len(pe),
          flush=True)

    all_days = chart_days + new_days
    excess = max(0, len(all_days) - args.days)
    chart_days2 = all_days[excess:]
    day_index = {day: i for i, day in enumerate(chart_days)}
    old_codes = set()
    stocks = []
    for s in stocks_old:
        code = s["code"]; old_codes.add(code)
        ev = events.get(code) or []
        factor_all = 1.0
        for _, f, _ in ev:
            factor_all *= f
        k = []
        for r in s.get("k") or []:
            if factor_all != 1.0:
                k.append([round(r[0] * factor_all, 2),
                          round(r[1] * factor_all, 2),
                          round(r[2] * factor_all, 2),
                          round(r[3] * factor_all, 2), r[4]])
            else:
                k.append(list(r))
        raw_last = s.get("close")
        raw_prev = None
        latest_row = None
        for day in new_days:
            tw, tp = day_data[day]
            rowv = tw.get(code) or tp.get(code)
            # 該日還原係數 = 其後所有事件係數連乘
            f_day = 1.0
            for ed, f, _ in ev:
                if ed > day:
                    f_day *= f
            raw_prev = raw_last
            if rowv:
                o, h, l, c, v, name = rowv[:6]
                s["name"] = name
                s["market"] = "上市" if code in tw else "上櫃"
                k.append([round(o * f_day, 2), round(h * f_day, 2),
                          round(l * f_day, 2), round(c * f_day, 2),
                          round(v / 1000)])
                raw_last = c
                if day == latest_day:
                    latest_row = rowv
            else:
                # 停牌/未上市該日：以最近收盤填、量0（同全量邏輯，不刪檔保歷史）
                base = raw_last if raw_last is not None else 0
                k.append([round(base * f_day, 2)] * 4 + [0])
        if excess:
            # k 可能比 chart_days 短（晚上市），依對齊位置裁切
            k_start = len(chart_days) - (len(k) - len(new_days))
            drop = max(0, excess - k_start)
            k = k[drop:]
        s["k"] = k
        for field in HIST_FIELDS:
            arr = list(s.get(field) or [None] * len(chart_days))
            if len(arr) < len(chart_days):
                arr = [None] * (len(chart_days) - len(arr)) + arr
            for day in hist_by_day:
                if day in day_index:
                    v = _hist_value(field, code, *hist_by_day[day])
                    if v is not None or need_backfill:
                        arr[day_index[day]] = v
            for day in new_days:
                arr.append(_hist_value(field, code,
                                       *hist_by_day.get(day, ({}, {}, {}, {}))))
            s[field] = arr[excess:]
        if latest_row:
            o, h, l, c, v = latest_row[:5]
            exchg = latest_row[6] if len(latest_row) > 6 else None
            ev_today = [ref for ed, f, ref in ev if ed == latest_day]
            if exchg is not None:
                pc = round(c - exchg, 2)
            elif ev_today:
                pc = ev_today[-1]
            elif len(k) >= 2 and k[-2][4] == 0:
                pc = c
            else:
                pc = raw_prev if raw_prev is not None else c
            week_c = k[-6][3] if len(k) >= 6 else k[0][3]
            s.update({
                "close": c, "chg": round(c - pc, 2),
                "chgPct": round((c - pc) / pc * 100, 2) if pc else 0,
                "amp": round((h - l) / pc * 100, 2) if pc else 0,
                "vol": round(v / 1000),
                "weekPct": round((c - week_c) / week_c * 100, 2) if week_c else 0,
                "open": o, "high": h, "low": l, "prev": pc,
            })
        closes = [r[3] for r in k]; vols = [r[4] for r in k]
        s["ma"] = {str(p): (round(sma(closes, p, len(closes) - 1), 2)
                            if sma(closes, p, len(closes) - 1) else None)
                   for p in (5, 10, 20, 60)}
        s["vavg"] = {str(p): (round(sma(vols, p, len(vols) - 1))
                              if sma(vols, p, len(vols) - 1) else None)
                     for p in (5, 10, 20, 60)}
        s["inst"] = inst.get(code)
        s["margin"] = margin.get(code)
        s["pe"] = pe.get(code)
        # 成本推估（同 cost_estimates，改用陣列）
        seg = k[-60:]
        tv = sum(r[4] for r in seg)
        def inst_cost(field):
            num = den = 0
            arr = s[field][-120:]; rows = k[-120:]
            # arr 與 k 尾端對齊（k 較短時取對應尾段）
            arr = arr[-len(rows):] if len(arr) > len(rows) else arr
            for r, v in zip(rows[-len(arr):], arr):
                if v and v > 0:
                    num += r[3] * v; den += v
            return round(num / den, 2) if den else None
        s["cost"] = {
            "main": round(sum(r[3] * r[4] for r in seg) / tv, 2) if tv else None,
            "foreign": inst_cost("foreignHist"),
            "trust": inst_cost("trustHist"),
        }
        s["sig"] = signals_for(k)
        stocks.append(s)
    # 新上市/新出現代號：以新日期資料建檔累積（k 較短，前端尾端對齊）
    if new_days:
        tw, tp = day_data[latest_day]
        for market, data in (("上市", tw), ("上櫃", tp)):
            for code, rowv in data.items():
                if code in old_codes:
                    continue
                k = []; raw_last = None; first_idx = None
                for i, day in enumerate(new_days):
                    r2 = day_data[day][0].get(code) or day_data[day][1].get(code)
                    if r2:
                        if first_idx is None:
                            first_idx = i
                        o, h, l, c, v = r2[:5]
                        k.append([o, h, l, c, round(v / 1000)])
                        raw_last = c
                    elif first_idx is not None:
                        k.append([raw_last] * 4 + [0])
                o, h, l, c, v, name = rowv[:6]
                exchg = rowv[6] if len(rowv) > 6 else None
                pc = round(c - exchg, 2) if exchg is not None else c
                s = {"code": code, "name": name, "market": market,
                     "close": c, "chg": round(c - pc, 2),
                     "chgPct": round((c - pc) / pc * 100, 2) if pc else 0,
                     "amp": round((h - l) / pc * 100, 2) if pc else 0,
                     "vol": round(v / 1000), "weekPct": 0,
                     "open": o, "high": h, "low": l, "prev": pc,
                     "ma": {str(p): None for p in (5, 10, 20, 60)},
                     "vavg": {str(p): None for p in (5, 10, 20, 60)},
                     "inst": inst.get(code), "margin": margin.get(code),
                     "pe": pe.get(code), "k": k,
                     "cost": {"main": c, "foreign": None, "trust": None},
                     "sig": signals_for(k)}
                for field in HIST_FIELDS:
                    arr = [None] * len(chart_days)
                    for day in new_days:
                        arr.append(_hist_value(
                            field, code, *hist_by_day.get(day, ({}, {}, {}, {}))))
                    s[field] = arr[excess:]
                stocks.append(s)
                print("新增代號", code, name, flush=True)
    stocks.sort(key=lambda x: x["code"])
    out = {"meta": {"date": latest_day.isoformat(),
                    "days": [x.isoformat() for x in chart_days2[-10:]],
                    "historyDays": len(chart_days2),
                    "total": len(stocks),
                    "chartDays": [x.isoformat() for x in chart_days2],
                    "source": old["meta"].get("source", ""),
                    "adjusted": True},
           "stocks": stocks}
    p = ROOT / "data" / "screen.json"
    tmp = ROOT / "data" / "screen.json.tmp"
    tmp.write_text(json.dumps(out, ensure_ascii=False,
                              separators=(",", ":")), encoding="utf-8")
    tmp.replace(p)
    print("written", p, p.stat().st_size, "stocks", len(stocks),
          "date", latest_day, "增量新增", len(new_days), "個交易日")
    return True


def _atomic_write_json(path, obj):
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False,
                              separators=(",", ":")), encoding="utf-8")
    tmp.replace(path)

def backfill_daytrade(args):
    """分批回補 daytradeHist 歷史（上市＋上櫃），逐日存 state 可中斷續跑。

    用法：python3 fetch_screen.py --backfill-daytrade 10
      每跑一次補最近 N 個未補交易日（新到舊，近260個交易日窗內，
      與法人/借券歷史窗一致），重複執行直到印出「已補齊」。
    state（data/daytrade_backfill_state.json）存每日抓到的 {code:張} 原始值：
    先寫 state 再寫 screen，中斷在寫 screen 前，下次啟動會先把 state
    全部重新套用（只填 None，不覆蓋既有值），不會遺失已抓日期。
    單一市場抓不到的日期不標記完成，下一批再試。
    預設寫 data/screen.json（不動 .gz，排程 gzip 後提交）；
    驗證可用 --screen-in/--screen-out/--state 指向 /tmp 副本。
    """
    import gzip as _gzip
    if args.screen_in:
        p = pathlib.Path(args.screen_in)
        screen = json.loads(_gzip.open(p, "rt", encoding="utf-8").read()
                            if p.suffix == ".gz" else p.read_text(encoding="utf-8"))
    else:
        screen = load_existing_screen()
    if not screen:
        print("無現有 screen 資料，無法回補", flush=True)
        return 1
    out_path = pathlib.Path(args.screen_out) if args.screen_out \
        else ROOT / "data" / "screen.json"
    state_path = pathlib.Path(args.state) if args.state \
        else ROOT / "data" / "daytrade_backfill_state.json"
    state = json.loads(state_path.read_text(encoding="utf-8")) \
        if state_path.exists() else {"done": {}}
    done = state.setdefault("done", {})
    chart_days = screen["meta"]["chartDays"]
    day_index = {d: i for i, d in enumerate(chart_days)}
    stocks = screen["stocks"]

    def apply_day(day_iso, values):
        idx = day_index.get(day_iso)
        if idx is None:
            return 0
        filled = 0
        for s in stocks:
            v = values.get(s["code"])
            if v is None:
                continue
            arr = s.get("daytradeHist")
            if arr is None:
                arr = s["daytradeHist"] = [None] * len(chart_days)
            elif len(arr) < len(chart_days):
                # 先補長再填（右對齊左補 None，同 backfill_chip）
                arr = s["daytradeHist"] = \
                    [None] * (len(chart_days) - len(arr)) + arr
            if arr[idx] is None:
                arr[idx] = v
                filled += 1
        return filled

    # 先套用 state 既有日期（上次中斷在寫 screen 前的保險）
    reapplied = sum(apply_day(d, v) for d, v in done.items())
    if reapplied:
        _atomic_write_json(out_path, screen)
        print(f"套用 state 既有 {len(done)} 日，補入 {reapplied} 格", flush=True)

    window = chart_days[-(args.backfill_window or 260):]
    todo = [d for d in reversed(window) if d not in done]
    print(f"當沖回補：窗內 {len(window)} 日、已完成 {len(window)-len(todo)} 日、"
          f"待補 {len(todo)} 日，本批最多 {args.backfill_daytrade} 日", flush=True)
    if not todo:
        print("已補齊", flush=True)
        return 0
    ok = fail = 0
    for day_iso in todo[:args.backfill_daytrade]:
        day = datetime.date.fromisoformat(day_iso)
        tw, tp = daytrade_day_parts(day)
        if not tw or not tp:
            fail += 1
            print(day_iso, f"抓取失敗（上市{len(tw)}／上櫃{len(tp)}），"
                  "不標記完成，下一批再試", flush=True)
            continue
        values = {**tw, **tp}
        done[day_iso] = values
        _atomic_write_json(state_path, state)   # 先存原始值
        filled = apply_day(day_iso, values)
        _atomic_write_json(out_path, screen)    # 再寫 screen（原子取代）
        ok += 1
        _idx = day_index[day_iso]
        otc = 0
        for s in stocks:
            arr = s.get("daytradeHist") or []
            pos = _idx - (len(chart_days) - len(arr))  # 短陣列右對齊
            if s.get("market") == "上櫃" and 0 <= pos < len(arr) \
                    and arr[pos] is not None:
                otc += 1
        print(day_iso, f"上市{len(tw)} 上櫃{len(tp)} 補入{filled}格 "
              f"上櫃有值{otc}家", flush=True)
    remain = len(todo) - ok
    print(f"本批完成 {ok} 日、失敗 {fail} 日、窗內尚待補 {remain} 日"
          + ("（已補齊）" if remain == 0 else "，重跑同指令續補"), flush=True)
    return 0 if fail == 0 else 1

# 通用籌碼歷史回補：法人（總/外資/投信）、融資、借券、當沖四組資料，
# 對齊 chart_days 全窗（預設不限 260 天），把 instHist/foreignHist/trustHist/
# marginHist/sbl/daytradeHist 補到跟 K 線一樣長。
# 官方來源實測（2026-12-31 抽測）：TWSE T86/MI_MARGN/TWT93U/TWTB4U 與
# TPEX dailyTrade/margin-balance/margin-sbl/intraday-stat 在 2023-12-11
# （chartDays 起點）與 2020-06-01 都回完整資料、欄序與現行解析一致、
# 回應 date 正確，故全窗可補。欄位對應：(資料組名, 分市場抓取函式, [(欄位, 取值)])
CHIP_DATASETS = (
    ("法人", inst_day_parts,
     (("instHist", lambda v: v[0]), ("foreignHist", lambda v: v[1]),
      ("trustHist", lambda v: v[2]))),
    ("融資", margin_day_parts, (("marginHist", lambda v: v[0]),)),
    ("借券", sbl_day_parts, (("sbl", lambda v: v),)),
    ("當沖", daytrade_day_parts, (("daytradeHist", lambda v: v),)),
)
# 單一市場抓取成功的最低筆數（歷史實測上市約 920~1050、櫃買約 700~810，
# 門檻取半數以下，擋截斷/半套回應又不誤殺舊日期）
CHIP_MIN_ROWS = (500, 300)   # (上市, 上櫃)
# 覆蓋率門檻：該日該欄位逐市場有值比例低於此值才需抓（有資料時實測最低
# 0.785、整市場缺漏時為 0，0.4 兩邊都留足餘裕）
CHIP_COVER_MIN = 0.4
CHIP_MAX_FAIL = 5            # 同一日部分資料組連續失敗達此次數就跳過並記錄

def backfill_chip(args):
    """分批回補籌碼歷史（法人/融資/借券/當沖），逐日存、可中斷續跑。

    用法：python3 fetch_screen.py --backfill-chip 60
      每跑一次由新到舊補最多 N 個「需要抓取」的交易日（已全覆蓋的日子
      直接標記完成、不占額度），重複執行直到印出「已補齊」。
    state（data/chip_backfill_state.json）只存進度 {done, fail, skipped}，
    不存原始值：每補完一天先原子寫 screen 再寫 state，中斷後重跑同一天
    只填空值、不覆蓋既有值，結果冪等，不會遺失或寫壞。
    某日某資料組逐市場覆蓋率都 >=0.4 就不抓該組（省請求、也自動涵蓋
    內部缺口日）；抓取時上市/上櫃任一邊筆數不足視為該組失敗，該日不標
    完成、下一批再試；全部資料組都失敗視為疑被擋，連續 2 天就中止本批
    且不累計失敗次數；部分失敗累計 5 次跳過該日（記在 skipped，可手動
    從 state 移除後重補）。
    預設寫 data/screen.json（不動 .gz，排程 gzip 後提交）；
    驗證可用 --screen-in/--screen-out/--state 指向 /tmp 副本。
    """
    import gzip as _gzip
    if args.screen_in:
        p = pathlib.Path(args.screen_in)
        screen = json.loads(_gzip.open(p, "rt", encoding="utf-8").read()
                            if p.suffix == ".gz" else p.read_text(encoding="utf-8"))
    else:
        screen = load_existing_screen()
    if not screen:
        print("無現有 screen 資料，無法回補", flush=True)
        return 1
    out_path = pathlib.Path(args.screen_out) if args.screen_out \
        else ROOT / "data" / "screen.json"
    state_path = pathlib.Path(args.state) if args.state \
        else ROOT / "data" / "chip_backfill_state.json"
    state = json.loads(state_path.read_text(encoding="utf-8")) \
        if state_path.exists() else {}
    done = set(state.get("done") or [])
    fail = dict(state.get("fail") or {})
    skipped = set(state.get("skipped") or [])
    chart_days = screen["meta"]["chartDays"]
    day_index = {d: i for i, d in enumerate(chart_days)}
    stocks = screen["stocks"]
    groups = {m: [s for s in stocks if s.get("market") == m]
              for m in ("上市", "上櫃")}

    # 逐欄位逐市場覆蓋率（一次算好；補某日不影響其他日）
    cover = {}
    for _, _, fields in CHIP_DATASETS:
        for field, _ in fields:
            cover[field] = {}
            for m, grp in groups.items():
                cov = [0] * len(chart_days)
                for s in grp:
                    arr = s.get(field) or []
                    # 短陣列右對齊（尾端對齊最新日，同 incremental_screen
                    # 左補 None 的對齊方式），覆蓋率位置才不會算錯日
                    off = len(chart_days) - len(arr)
                    for i, v in enumerate(arr):
                        j = i + off
                        if v is not None and 0 <= j < len(chart_days):
                            cov[j] += 1
                cover[field][m] = [c / len(grp) if grp else 1.0 for c in cov]

    def needed_datasets(idx):
        out = []
        for name, fn, fields in CHIP_DATASETS:
            if any(cover[f][m][idx] < CHIP_COVER_MIN
                   for f, _ in fields for m in groups):
                out.append((name, fn, fields))
        return out

    def apply_values(idx, fields, values):
        filled = 0
        for s in stocks:
            raw = values.get(s["code"])
            if raw is None:
                continue
            for field, pick in fields:
                arr = s.get(field)
                if arr is None:
                    arr = s[field] = [None] * len(chart_days)
                elif len(arr) < len(chart_days):
                    # 先補長再填：短陣列右對齊（尾端對齊最新日，同
                    # incremental_screen），左邊補 None 到全窗長，
                    # 否則最舊段 idx 超出長度被跳過、永遠補不進去
                    arr = s[field] = [None] * (len(chart_days) - len(arr)) + arr
                if arr[idx] is None:
                    arr[idx] = pick(raw)
                    filled += 1
        return filled

    def save_state():
        _atomic_write_json(state_path, {"done": sorted(done),
                                        "fail": fail,
                                        "skipped": sorted(skipped)})

    window = chart_days[-args.backfill_window:] if args.backfill_window \
        else chart_days
    todo = [d for d in reversed(window) if d not in done and d not in skipped]
    print(f"籌碼回補：窗內 {len(window)} 日（{window[0]}~{window[-1]}）、"
          f"已完成 {len(window)-len(todo)-len(skipped & set(window))} 日、"
          f"待處理 {len(todo)} 日、已跳過 {len(skipped & set(window))} 日，"
          f"本批最多抓 {args.backfill_chip} 日", flush=True)
    fetched = free = filled_total = fail_days = 0
    block_streak = 0
    for day_iso in todo:
        idx = day_index[day_iso]
        need = needed_datasets(idx)
        if not need:
            done.add(day_iso); free += 1
            continue
        if fetched >= args.backfill_chip:
            break
        day = datetime.date.fromisoformat(day_iso)
        ok_names, bad_names, filled = [], [], 0
        for j, (name, fn, fields) in enumerate(need):
            if j:
                time.sleep(args.interval)
            tw, tp = fn(day)
            if len(tw) >= CHIP_MIN_ROWS[0] and len(tp) >= CHIP_MIN_ROWS[1]:
                filled += apply_values(idx, fields, {**tw, **tp})
                ok_names.append(f"{name}({len(tw)}/{len(tp)})")
            else:
                bad_names.append(f"{name}({len(tw)}/{len(tp)})")
        fetched += 1
        filled_total += filled
        if filled:
            _atomic_write_json(out_path, screen)   # 先存資料
        if not bad_names:
            done.add(day_iso); fail.pop(day_iso, None); block_streak = 0
            print(day_iso, " ".join(ok_names), f"補入{filled}格", flush=True)
        elif not ok_names:
            # 全部失敗：疑被擋/斷線，不累計該日失敗次數，連續 2 天中止本批
            block_streak += 1; fail_days += 1
            print(day_iso, "全部抓取失敗", " ".join(bad_names),
                  "疑被擋，不標記完成", flush=True)
            save_state()
            if block_streak >= 2:
                print("連續 2 天全部失敗，中止本批，下一批再試", flush=True)
                break
            time.sleep(args.interval)
            continue
        else:
            block_streak = 0; fail_days += 1
            fail[day_iso] = fail.get(day_iso, 0) + 1
            print(day_iso, "成功", " ".join(ok_names), "失敗",
                  " ".join(bad_names), f"補入{filled}格，"
                  f"累計失敗 {fail[day_iso]} 次", flush=True)
            if fail[day_iso] >= CHIP_MAX_FAIL:
                skipped.add(day_iso)
                print(day_iso, f"部分失敗達 {CHIP_MAX_FAIL} 次，跳過該日"
                      "（記在 state skipped）", flush=True)
        save_state()                               # 再存進度
        time.sleep(args.interval)
    save_state()
    remain = [d for d in window if d not in done and d not in skipped]
    print(f"本批抓取 {fetched} 日、免抓標記完成 {free} 日、補入 {filled_total} 格、"
          f"失敗 {fail_days} 日；窗內尚待補 {len(remain)} 日"
          + (f"（最舊待補 {remain[0]}）" if remain else "")
          + ("，已補齊" if not remain else "，重跑同指令續補"), flush=True)
    return 0 if fail_days == 0 else 1

def main():
    ap=argparse.ArgumentParser(); ap.add_argument("--days",type=int,default=750)
    ap.add_argument("--full",action="store_true",help="全量重抓（預設增量只補新日期）")
    ap.add_argument("--backfill-daytrade",type=int,default=0,metavar="N",
                    help="分批回補當沖歷史：本批補最近 N 個未補交易日後結束")
    ap.add_argument("--backfill-chip",type=int,default=0,metavar="N",
                    help="分批回補籌碼歷史（法人/融資/借券/當沖對齊 chartDays 全窗）：本批最多抓 N 個交易日後結束")
    ap.add_argument("--backfill-window",type=int,default=0,
                    help="回補窗（最近幾個交易日；當沖預設260、籌碼預設全窗）")
    ap.add_argument("--interval",type=float,default=0.8,
                    help="籌碼回補請求間隔秒數（預設0.8）")
    ap.add_argument("--screen-in",help="回補輸入 screen 路徑（.json/.json.gz，預設讀 data/ 最新者）")
    ap.add_argument("--screen-out",help="回補輸出路徑（預設 data/screen.json）")
    ap.add_argument("--state",help="回補 state 路徑（預設 data/daytrade_backfill_state.json 或 data/chip_backfill_state.json）")
    args=ap.parse_args()
    if args.backfill_chip:
        sys.exit(backfill_chip(args))
    if args.backfill_daytrade:
        sys.exit(backfill_daytrade(args))
    if not args.full and incremental_screen(args):
        return
    # 先列候選日（平日往回多抓 40 天容忍假日），平行抓取後取最近 args.days 個交易日
    cand=[]; d=datetime.date.today()
    while len(cand)<args.days+40:
        if d.weekday()<5: cand.append(d)
        d-=datetime.timedelta(days=1)
    def fetch_day(day):
        tw=twse_day(day)
        if not tw: return day,None,None
        return day,tw,tpex_day(day) or {}
    results={}
    with ThreadPoolExecutor(max_workers=4) as ex:
        for day,tw,tp in ex.map(fetch_day,cand):
            if tw: results[day]=(tw,tp)
    days=sorted(results)[-args.days:]
    if not days or not results[days[-1]][1]:
        print("全量抓取上櫃最新日全滅，中止不覆寫舊檔", flush=True); sys.exit(1)
    _tp_days=sum(1 for d in days if results[d][1])
    if _tp_days < len(days)*0.8:
        print(f"全量上櫃覆蓋不足 {_tp_days}/{len(days)}，中止不覆寫舊檔", flush=True); sys.exit(1)
    series={}
    for day in days:
        tw,tp=results[day]
        for market,data in (("上市",tw),("上櫃",tp)):
            for code,rowv in data.items():
                o,h,l,c,v,name = rowv[:6]
                e=series.setdefault(code,{"market":market,"name":name,"rows":{}})
                e["name"]=name; e["rows"][day.isoformat()]=[o,h,l,c,v]
                if day==max(results) and len(rowv)>6: e["chg"]=rowv[6]
        print(day,"上市",len(tw),"上櫃",len(tp),flush=True)
    days=sorted(days)
    events=adjust_events(days[0],days[-1])
    print("還原事件",sum(len(v) for v in events.values()),"筆、",len(events),"家",flush=True)
    inst=inst_latest(days[-1]); margin=margin_latest(days[-1]); pe=pe_latest(days[-1])
    chart_days=days[-750:]
    def hist_day(day):
        return day, inst_latest(day), sbl_day(day), margin_latest(day), daytrade_day(day)
    inst_hist={}; sbl_hist={}; margin_hist={}; daytrade_hist={}
    with ThreadPoolExecutor(max_workers=4) as ex:
        for day,im,sm,mm,dm in ex.map(hist_day,chart_days[-260:]):
            inst_hist[day]=im; sbl_hist[day]=sm; margin_hist[day]=mm; daytrade_hist[day]=dm
    for day in chart_days[:-260]:
        inst_hist[day]={}; sbl_hist[day]={}; margin_hist[day]={}; daytrade_hist[day]={}
    print("法人/借券歷史",len(chart_days),"日",flush=True)
    print("法人",len(inst),"融資券",len(margin),"本益比",len(pe),flush=True)
    stocks=[]
    for code,e in series.items():
        rows=[e["rows"].get(day.isoformat()) for day in days]
        if rows[-1] is None: continue
        # 補缺日（停牌等）：以最近一筆收盤填、量0
        last=None; filled=[]
        for r in rows:
            if r is None:
                filled.append([last,last,last,last,0] if last else None)
            else:
                filled.append(r); last=r[3]
        first=next((i for i,r in enumerate(filled) if r),None)
        filled=filled[first:]; filled_days=days[first:]
        if len(filled)<25: continue
        o,h,l,c,v=filled[-1]
        adj=adjusted_rows(filled,filled_days,events.get(code))
        # 漲跌以交易所公告為準（減資恢復交易等參考價不同於前收盤）
        exchg=e.get("chg")
        ev_today=[ref for d,f,ref in events.get(code,[]) if d==days[-1]]
        if exchg is not None: pc=round(c-exchg,2)
        elif ev_today: pc=ev_today[-1]  # 減資恢復等：官方參考價為漲跌基準
        elif filled[-2][4]==0: pc=c   # 停牌後恢復，參考價未知，不用舊收盤算漲幅
        else: pc=filled[-2][3]
        week_c=adj[-6][3] if len(adj)>=6 else adj[0][3]  # 週漲幅用還原價（含股利）
        stocks.append({
            "code":code,"name":e["name"],"market":e["market"],
            "close":c,"chg":round(c-pc,2),"chgPct":round((c-pc)/pc*100,2) if pc else 0,
            "amp":round((h-l)/pc*100,2) if pc else 0,
            "vol":round(v/1000),"weekPct":round((c-week_c)/week_c*100,2) if week_c else 0,
            "open":o,"high":h,"low":l,"prev":pc,
            "ma":{str(p):(round(sma([r[3] for r in adj],p,len(adj)-1),2) if sma([r[3] for r in adj],p,len(adj)-1) else None) for p in (5,10,20,60)},
            "vavg":{str(p):(round(sma([r[4] for r in filled],p,len(filled)-1)/1000) if sma([r[4] for r in filled],p,len(filled)-1) else None) for p in (5,10,20,60)},
            "inst":inst.get(code),"margin":margin.get(code),"pe":pe.get(code),
            "k":[[r[0],r[1],r[2],r[3],round(r[4]/1000)] for r in adj[-750:]],
            "instHist":[(inst_hist[d].get(code) or [None])[0] for d in chart_days],
            "foreignHist":[(inst_hist[d].get(code) or [None,None])[1] if len(inst_hist[d].get(code) or [])>1 else None for d in chart_days],
            "trustHist":[(inst_hist[d].get(code) or [None,None,None])[2] if len(inst_hist[d].get(code) or [])>2 else None for d in chart_days],
            "marginHist":[(margin_hist[d].get(code) or [None])[0] for d in chart_days],
            "daytradeHist":[daytrade_hist[d].get(code) for d in chart_days],
            "sbl":[sbl_hist[d].get(code) for d in chart_days],
            "cost":cost_estimates(adj, chart_days, inst_hist, code),
            "sig":signals_for(adj),
        })
    stocks.sort(key=lambda x:x["code"])
    out={"meta":{"date":days[-1].isoformat(),"days":[x.isoformat() for x in days[-10:]],
                 "historyDays":len(days),"total":len(stocks),"chartDays":[x.isoformat() for x in chart_days],
                 "source":"證交所 MI_INDEX／櫃買中心每日收盤行情；開高低收以官方除權除息與減資參考價還原權息（量維持原量，漲跌%為交易所公告值）","adjusted":True},
         "stocks":stocks}
    p=ROOT/"data"/"screen.json"
    p.write_text(json.dumps(out,ensure_ascii=False,separators=(",",":")),encoding="utf-8")
    print("written",p,p.stat().st_size,"stocks",len(stocks),"date",days[-1])

if __name__=="__main__":
    main()
