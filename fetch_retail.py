#!/usr/bin/env python3
"""阿股達 agdstock.club 逐檔抓散戶(50張以下)持股比例近15週，合併 extras.json h 第三欄。"""
import json,re,sys,time,pathlib,html,datetime,gzip
from concurrent.futures import ThreadPoolExecutor
import requests
BASE=pathlib.Path(__file__).parent
EX=BASE/"data/extras.json"; STATE=BASE/"data/retail_state.json"
S=requests.Session(); S.headers["User-Agent"]="Mozilla/5.0 (Windows NT 10.0; Win64; x64)"
def one(code):
    for attempt in range(3):
        try:
            r=S.get(f"https://agdstock.club/EquityDistribution/{code}",timeout=40)
            if r.status_code!=200: raise RuntimeError(r.status_code)
            rows=re.findall(r'<tr[^>]*>(.*?)</tr>',r.text,re.S)
            pts=[]
            for row in rows:
                cells=[html.unescape(re.sub(r'<[^>]+>','',c)).strip()
                       for c in re.findall(r'<t[dh][^>]*>(.*?)</t[dh]>',row,re.S)]
                if len(cells)==7 and re.match(r'\d{2}/\d{2}$',cells[0]) and cells[1].endswith('%') and not cells[1].startswith(('+','-')):
                    pts.append((cells[0],float(cells[1].rstrip('%'))))
            if not pts: return code,None
            # 年份推算：第一筆為最新（台北今年），往回月份變大代表跨年
            out=[]; year=datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).year; prev_m=13
            for md,v in pts:
                m=int(md[:2])
                if m>prev_m: year-=1
                prev_m=m
                out.append([f"{year}-{md.replace('/','-')}",round(v,2)])
            return code,out
        except Exception:
            time.sleep(2+attempt*3)
    return code,"ERR"
def main():
    limit=int(sys.argv[1]) if len(sys.argv)>1 else 99999
    extras=json.loads(EX.read_text())
    state=json.loads(STATE.read_text()) if STATE.exists() else {"done":[]}
    done=set(state["done"])
    _sp=BASE/"data/screen.json"; screen=json.loads(_sp.read_text()) if _sp.exists() else json.loads(gzip.open(str(_sp)+".gz","rt",encoding="utf-8").read())
    codes=[s["code"] for s in screen["stocks"] if s["code"] not in done][:limit]
    print("todo",len(codes),flush=True)
    ok=err=0
    with ThreadPoolExecutor(max_workers=3) as ex:
        for code,pts in ex.map(one,codes):
            if pts=="ERR": err+=1; continue
            done.add(code)
            if pts:
                e=extras.setdefault(code,{})
                h={p[0]:p for p in e.get("h",[])}
                for d,retail in pts:
                    if d in h: h[d][2]=retail
                e["h"]=sorted(h.values(),key=lambda x:x[0])[-156:]
                ok+=1
            if (ok+err)%200==0 and ok+err:
                EX.write_text(json.dumps(extras,ensure_ascii=False,separators=(",",":")))
                STATE.write_text(json.dumps({"done":sorted(done)}))
                print("progress",ok,err,flush=True)
    EX.write_text(json.dumps(extras,ensure_ascii=False,separators=(",",":")))
    STATE.write_text(json.dumps({"done":sorted(done)}))
    print("done ok",ok,"err",err,"total",len(done))
if __name__=="__main__": main()
