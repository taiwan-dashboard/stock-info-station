#!/usr/bin/env python3
"""神秘金字塔(norway.twsthr.info)逐檔抓大股東(>400張)週歷史，合併進 extras.json。
散戶%該站無歷史，保留集保最新值逐週累積。禮貌限速、checkpoint可續跑。"""
import json,re,sys,time,pathlib
from concurrent.futures import ThreadPoolExecutor
import requests
BASE=pathlib.Path(__file__).parent
EX=BASE/"data/extras.json"; STATE=BASE/"data/holders_state.json"
S=requests.Session(); S.headers["User-Agent"]="Mozilla/5.0 (Windows NT 10.0; Win64; x64)"
def one(code):
    for attempt in range(3):
        try:
            r=S.get(f"https://norway.twsthr.info/StockHolders.aspx?stock={code}",timeout=40)
            if r.status_code!=200: raise RuntimeError(r.status_code)
            s=r.text
            m=re.search(r"majorchartweek.*?categories: \[([^\]]+)\].*?name: '大股東持有率\(>400張\)'",s,re.S)
            if not m: return code,None
            cats=re.findall(r"'(\d{8})'",m.group(1))
            seg=s[m.start():]
            dm=re.search(r"\{ data: \[([\d\., ]+)\], name: '大股東持有率\(>400張\)'",seg)
            if not dm: return code,None
            vals=[float(x) for x in dm.group(1).split(",")]
            pts=[[f"{d[:4]}-{d[4:6]}-{d[6:]}",v] for d,v in zip(cats,vals)]
            return code,pts[-156:]
        except Exception as e:
            time.sleep(2+attempt*3)
    return code,"ERR"
def main():
    limit=int(sys.argv[1]) if len(sys.argv)>1 else 99999
    extras=json.loads(EX.read_text()) if EX.exists() else {}
    state=json.loads(STATE.read_text()) if STATE.exists() else {"done":[]}
    done=set(state["done"])
    screen=json.loads((BASE/"data/screen.json").read_text())
    codes=[s["code"] for s in screen["stocks"] if s["code"] not in done][:limit]
    print("todo",len(codes),"done",len(done),flush=True)
    ok=err=0
    with ThreadPoolExecutor(max_workers=3) as ex:
        for code,pts in ex.map(one,codes):
            if pts=="ERR": err+=1; continue
            done.add(code)
            if pts:
                e=extras.setdefault(code,{})
                old={p[0]:p for p in e.get("h",[])}
                merged=[]
                for d,big in pts:
                    retail=old[d][2] if d in old and len(old[d])>2 and old[d][2] is not None and old[d][2]<=100 else None
                    merged.append([d,big,retail])
                for d,p in old.items():
                    if d not in {x[0] for x in merged}: merged.append(p)
                merged.sort(key=lambda x:x[0])
                e["h"]=merged[-156:]; ok+=1
            if (ok+err)%100==0:
                EX.write_text(json.dumps(extras,ensure_ascii=False,separators=(",",":")))
                STATE.write_text(json.dumps({"done":sorted(done)}))
                print("progress ok",ok,"err",err,flush=True)
    EX.write_text(json.dumps(extras,ensure_ascii=False,separators=(",",":")))
    STATE.write_text(json.dumps({"done":sorted(done)}))
    print("done ok",ok,"err",err,"total done",len(done))
if __name__=="__main__": main()
