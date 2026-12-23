#!/usr/bin/env python3
"""飆股雷達：抓上市櫃全市場日K（證交所 MI_INDEX＋櫃買中心每日收盤行情），
以官方除權除息／減資參考價把開高低收還原權息（向後還原，最新日=原始價，
成交量維持原量），計算 HiStock 智慧選股技術面訊號，輸出 data/screen.json。
還原係數來源（全市場區間查詢，每天共 4 個請求，不需逐家抓）：
  上市：證交所 TWT49U 除權除息計算結果表、TWTAUU 減資恢復買賣參考價格
  上櫃：櫃買中心 bulletin/exDailyQ 除權除息計算結果表、bulletin/revivt 減資恢復交易參考價
  係數 = 參考價 / 除權息（或停止買賣）前收盤價；事件日之前價格乘上其後所有係數連乘。
漲跌%仍以交易所公告漲跌為準，不受還原影響。
用法：python3 fetch_screen.py [--days 80]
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

def get_json(url, tries=3):
    for i in range(tries):
        try:
            r = S.get(url, timeout=30)
            if r.ok: return r.json()
        except Exception:
            pass
        time.sleep(1.5 * (i + 1))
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
    if not j or j.get("stat")!="OK": raise SystemExit("證交所除權除息表抓取失敗，中止更新")
    for r in j.get("data") or []: add(r[0],r[1],r[3],r[4])
    j=get_json(f"https://www.twse.com.tw/exchangeReport/TWTAUU?response=json"
               f"&startDate={start:%Y%m%d}&endDate={end:%Y%m%d}")
    if not j or j.get("stat")!="OK": raise SystemExit("證交所減資參考價抓取失敗，中止更新")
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


def inst_latest(d):
    """三大法人買賣超（張）：{code:[總,外資,投信,自營]}"""
    out={}
    j=get_json(f"https://www.twse.com.tw/rwd/zh/fund/T86?date={d:%Y%m%d}&selectType=ALLBUT0999&response=json")
    if j and j.get("data"):
        for r in j["data"]:
            code=r[0].strip()
            if re.fullmatch(r"[1-9]\d{3}",code):
                out[code]=[round((num(r[i]) or 0)/1000) for i in (18,4,10,11)]
    j=get_json(f"https://www.tpex.org.tw/www/zh-tw/insti/dailyTrade?date={d:%Y/%m/%d}&type=Daily&sect=AL&response=json")
    if j and j.get("tables"):
        for r in j["tables"][0].get("data") or []:
            code=str(r[0]).strip()
            # 欄位：外資買賣超4、投信13? 依 fields 動態找
            if re.fullmatch(r"[1-9]\d{3}",code) and len(r)>=24:
                out[code]=[round((num(r[i]) or 0)/1000) for i in (23,4,13,22)]
    return out

def margin_latest(d):
    """融資/融券餘額（張）：{code:[融資,融券]}"""
    out={}
    j=get_json(f"https://www.twse.com.tw/rwd/zh/marginTrading/MI_MARGN?date={d:%Y%m%d}&selectType=ALL&response=json")
    if j:
        for t in j.get("tables",[]):
            f=t.get("fields") or []
            if f and f[0]=="代號" and t.get("data"):
                # 融資今日餘額 idx6、融券今日餘額 idx12（依彙總表欄序）
                for r in t["data"]:
                    code=r[0].strip()
                    if re.fullmatch(r"[1-9]\d{3}",code) and len(r)>12:
                        out[code]=[round(num(r[6]) or 0), round(num(r[12]) or 0)]
    j=get_json(f"https://www.tpex.org.tw/www/zh-tw/margin/balance?date={d:%Y/%m/%d}&response=json")
    if j:
        for t in j.get("tables",[]):
            f=t.get("fields") or []
            if t.get("data") and len(f)>14:
                mi=f.index("資餘額") if "資餘額" in f else 6
                si=f.index("券餘額") if "券餘額" in f else 14
                for r in t["data"]:
                    code=str(r[0]).strip()
                    if re.fullmatch(r"[1-9]\d{3}",code):
                        out[code]=[round(num(r[mi]) or 0), round(num(r[si]) or 0)]
    return out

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

def sbl_day(d):
    """借券賣出餘額（張）：{code:張}"""
    out={}
    j=get_json(f"https://www.twse.com.tw/rwd/zh/marginTrading/TWT93U?date={d:%Y%m%d}&response=json")
    if j and j.get("data"):
        for r in j["data"]:
            code=r[0].strip()
            if re.fullmatch(r"[1-9]\d{3}",code) and len(r)>12:
                out[code]=round((num(r[12]) or 0)/1000)
    j=get_json(f"https://www.tpex.org.tw/www/zh-tw/margin/sbl?date={d:%Y/%m/%d}&response=json")
    if j and j.get("tables"):
        for r in j["tables"][0].get("data") or []:
            code=str(r[0]).strip()
            if re.fullmatch(r"[1-9]\d{3}",code) and len(r)>12:
                out[code]=round((num(r[12]) or 0)/1000)
    return out

def daytrade_day(d):
    """當沖成交量（張）：{code:張}"""
    out={}
    j=get_json(f"https://www.twse.com.tw/rwd/zh/dayTrading/TWTB4U?date={d:%Y%m%d}&selectType=All&response=json")
    if j:
        for t in j.get("tables",[]):
            if t.get("fields") and t["fields"][0]=="證券代號":
                for r in t.get("data") or []:
                    code=r[0].strip()
                    if re.fullmatch(r"[1-9]\d{3}",code):
                        out[code]=round((num(r[3]) or 0)/1000)
    j=get_json(f"https://www.tpex.org.tw/www/zh-tw/dayTrade/trade?date={d:%Y/%m/%d}&response=json")
    if j:
        for t in j.get("tables",[]):
            f=t.get("fields") or []
            if t.get("data") and f and "代號" in f[0]:
                for r in t["data"]:
                    code=str(r[0]).strip()
                    if re.fullmatch(r"[1-9]\d{3}",code) and len(r)>3:
                        out[code]=round((num(r[3]) or 0)/1000)
    return out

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

def main():
    ap=argparse.ArgumentParser(); ap.add_argument("--days",type=int,default=750)
    args=ap.parse_args()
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
