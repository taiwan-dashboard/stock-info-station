#!/usr/bin/env python3
"""打包資料內嵌預覽：python3 build_preview.py 50"""
import json, gzip, base64, pathlib, io, sys
from PIL import Image
n = sys.argv[1]
files = {'EMBEDDED_DATA':'data/stocks.json','EMBEDDED_PE':'data/pe.json','EMBEDDED_MARKET':'data/market.json',
 'EMBEDDED_GLOBAL':'data/global.json','EMBEDDED_SCREEN':'data/screen.json','EMBEDDED_EXTRAS':'data/extras.json','EMBEDDED_MARKET_PE':'data/market_pe.json','EMBEDDED_K60':'data/k60_sample.json','EMBEDDED_EMERGING':'data/emerging_sample.json','EMBEDDED_INDICES':'data/indices.json','EMBEDDED_MARKET_EXTRA':'data/market_extra.json','EMBEDDED_ETF':'data/etf.json','EMBEDDED_USSTOCKS':'data/us_stocks.json','EMBEDDED_USPROFILES':'data/us_profiles.json','EMBEDDED_FINANCIALS':'data/financials_sample.json','EMBEDDED_PROFILES':'data/profiles.json','EMBEDDED_ETF_INDEX':'data/etf_index.json','EMBEDDED_LARGE_TRADER':'data/large_trader.json','EMBEDDED_MATERIAL':'data/material.json','EMBEDDED_CALENDAR':'data/calendar.json','EMBEDDED_LEADING':'data/leading.json'}
parts = []
for k, f in files.items():
    raw = gzip.decompress(pathlib.Path(f+'.gz').read_bytes()) if k=='EMBEDDED_INTRADAY' else pathlib.Path(f).read_bytes()
    if k == 'EMBEDDED_PROFILES':
        d = json.loads(raw)
        keep = set(sorted(d['profiles'])[:30]) | {'2330','4968','5212','2374','4174','6697'}
        d['profiles'] = {c:{**v,'business':(v.get('business') or '')[:40]} for c,v in d['profiles'].items() if c in keep}
        raw = json.dumps(d, ensure_ascii=False, separators=(',',':')).encode()
    if k == 'EMBEDDED_ETF_INDEX':
        # 預覽只嵌指數月報酬（拿掉tipNames快取），正式版讀data/etf_index.json
        d = json.loads(raw); d.pop('tipNames', None)
        raw = json.dumps(d, ensure_ascii=False, separators=(',',':')).encode()
    if k == 'EMBEDDED_MATERIAL':
        # 預覽只嵌近5天、說明截100字（正式版近21天全文）
        d = json.loads(raw)
        days = sorted({r['date'] for r in d.get('rows',[])})[-5:]
        d['rows'] = [{**r,'content':(r.get('content') or '')[:60]} for r in d.get('rows',[]) if r['date'] in days]
        raw = json.dumps(d, ensure_ascii=False, separators=(',',':')).encode()
    if k == 'EMBEDDED_LEADING':
        # 預覽瘦身：歷史只嵌近段（正式版讀 data/leading.json 全量）
        d = json.loads(raw)
        d['tsmHist'] = d.get('tsmHist',[])[-90:]
        d['copperGold'] = d.get('copperGold',[])[-90:]
        d['night'] = d.get('night',[])[-45:]
        d['optHist'] = d.get('optHist',[])[-45:]
        d['ewtDiv'] = d.get('ewtDiv',[])[-90:]
        d['hygLqd'] = d.get('hygLqd',[])[-90:]
        d['twLeading'] = d.get('twLeading',[])[-120:]
        d['yieldLines'] = d.get('yieldLines',[])[-500:]
        if d.get('usLeiItems'): d['usLeiItems'] = {k:(v or [])[-120:] for k,v in d['usLeiItems'].items()}
        if d.get('idxBars'): d['idxBars'] = {k:v[-130:] for k,v in d['idxBars'].items()}
        if d.get('yieldCurve'): d['yieldCurve']['spreadHist'] = d['yieldCurve'].get('spreadHist',[])[-90:]
        raw = json.dumps(d, ensure_ascii=False, separators=(',',':')).encode()
    if k == 'EMBEDDED_PE':
        d = json.loads(raw)
        def trim(o):
            if isinstance(o, dict): return {kk: trim(vv) for kk, vv in o.items() if kk not in ('daily','errors','consensus_checked')}
            if isinstance(o, list): return [trim(x) for x in o]
            return o
        raw = json.dumps(trim(d), ensure_ascii=False, separators=(',',':')).encode()
    if k == 'EMBEDDED_DATA':
        d = json.loads(raw)
        for st in d['stocks']: st['history'] = st.get('history',[])[-14:]  # 季K合約負債副圖近12季＋年增需去年同季
        raw = json.dumps(d, ensure_ascii=False, separators=(',',':')).encode()
    # 預覽瘦身（正式資料檔不動）：全球/重點資訊只留近300筆，雷達K線近30日
    if k == 'EMBEDDED_USSTOCKS':
        d = json.loads(raw)
        for key in ('tech','adr'):
            for r in d.get(key,[]): r['bars'] = r.get('bars',[])[-30:]
        raw = json.dumps(d, ensure_ascii=False, separators=(',',':')).encode()
    if k == 'EMBEDDED_GLOBAL':
        d = json.loads(raw)
        for ins in d['instruments']: ins['rows'] = ins['rows'][-200:] if ins['key'] in ('dji','ixic','gspc','sox') else ins['rows'][-30:]
        raw = json.dumps(d, ensure_ascii=False, separators=(',',':')).encode()
    if k == 'EMBEDDED_MARKET':
        d = json.loads(raw); d['rows']=[dict({kk:r.get(kk) for kk in ('date','open','high','low','close','change','amountYi','pcMacro','pcRaw')},inst=r.get('inst'),futInst=r.get('futInst'),mtx=r.get('mtx'),tmf=r.get('tmf')) for r in d['rows']]
        raw = json.dumps(d, ensure_ascii=False, separators=(',',':')).encode()
    if k == 'EMBEDDED_ETF':
        # 預覽嵌全部ETF近58天K線（壓縮打包），點任何一檔都能開；正式版750天。另嵌近240天日報酬（與大盤比較日線用）
        d = json.loads(raw)
        def varint3(n):
            n=(n<<1) if n>=0 else ((-n<<1)-1)
            out=bytearray()
            while True:
                b=n&0x7f; n>>=7
                if n: out.append(b|0x80)
                else: out.append(b); break
            return bytes(out)
        ref=max(d.get('rows',[]), key=lambda r: len(r.get('bars',[])), default={})
        bar_dates=[b[0] for b in ref.get('bars',[])[-58:]]
        dret_dates=[b[0] for b in ref.get('bars',[])[-240:]]
        d['dretDates']=dret_dates
        dret_idx={dt:i for i,dt in enumerate(dret_dates)}
        d['barDates']=bar_dates
        for r in d.get('rows',[]):
            bars=r.get('bars',[])
            end=bar_dates.index(bars[-1][0]) if bars and bars[-1][0] in bar_dates else len(bar_dates)-1
            bars=bars[-(end+1):][-58:]
            buf=bytearray(); prev=0
            for dt_,o,h,l,c,v in bars:
                for val in (round(o*100)-prev,round((h-o)*100),round((l-o)*100),round((c-o)*100),int(v)):
                    buf+=varint3(val)
                prev=round(c*100)
            r['pack']=base64.b64encode(bytes(buf)).decode()
            r['packDays']=len(bars); r['packEnd']=end
            # 月報酬打包（歷史回測推估用，與正式版同算法）：月收盤(hist+bars覆寫)+配息再投入
            close={}
            for ym,c in r.get('hist',[]):
                if c: close[int(ym[:4])*12+int(ym[5:7])-1]=c
            for b in r.get('bars',[]):
                if b[4]: close[int(b[0][:4])*12+int(b[0][5:7])-1]=b[4]
            # 當月收盤用最新價（日K可能落後一天，與正式版 etfMonthly 一致）
            if r.get('price') and close:
                cur=max(int(b[0][:4])*12+int(b[0][5:7])-1 for b in r['bars']) if r.get('bars') else max(close)
                close[cur]=r['price']
            div={}
            for dt_,a in r.get('divs',[]):
                kk=int(dt_[:4])*12+int(dt_[5:7])-1; div[kk]=div.get(kk,0)+a
            ks=sorted(kk for kk in close if close.get(kk-1))
            ks=ks[-84:]
            if ks:
                buf2=bytearray()
                for val in [ks[0],len(ks)]+[round(((close[kk]+div.get(kk,0))/close[kk-1]-1)*10000) for kk in ks]+[round((close[kk]/close[kk-1]-1)*10000) for kk in ks]:
                    buf2+=varint3(val)
                r['mret']=base64.b64encode(bytes(buf2)).decode()
            # 日報酬打包（含配息再投入，除息日非交易日算到下一個交易日）：start,count,報酬bp...
            allbars=r.get('bars',[]); bdates=[b[0] for b in allbars]
            ddiv={}
            for dt_,a in r.get('divs',[]):
                import bisect as _bisect
                ii=_bisect.bisect_left(bdates,dt_)
                if ii<len(bdates): ddiv[bdates[ii]]=ddiv.get(bdates[ii],0)+a
            retmap={}
            for ii in range(1,len(allbars)):
                if allbars[ii][0] in dret_idx and allbars[ii-1][4]:
                    retmap[dret_idx[allbars[ii][0]]]=(allbars[ii][4]+ddiv.get(allbars[ii][0],0))/allbars[ii-1][4]-1
            if retmap:
                lo,hi=min(retmap),max(retmap)
                buf4=bytearray(); buf4+=varint3(lo); buf4+=varint3(hi-lo+1)
                for di in range(lo,hi+1): buf4+=varint3(round(retmap.get(di,0)*10000))
                r['dretPack']=base64.b64encode(bytes(buf4)).decode()
            r.pop('bars',None); r.pop('hist',None)
        # 折溢價歷史打包：navDates共用日期，navPack=start,count,(股價差*100,淨值差*10000)...
        nav_dates=sorted({a[0] for r in d.get('rows',[]) for a in r.get('navHist') or []})
        d['navDates']=nav_dates
        didx={dt:i for i,dt in enumerate(nav_dates)}
        for r in d.get('rows',[]):
            hist=r.pop('navHist',None)
            if not hist: continue
            buf3=bytearray(); buf3+=varint3(didx[hist[0][0]]); buf3+=varint3(len(hist))
            pp=nn=0; pd=didx[hist[0][0]]
            for dt_,price,nav in hist:
                buf3+=varint3(didx[dt_]-pd); pd=didx[dt_]
                buf3+=varint3(round(price*100)-pp); pp=round(price*100)
                buf3+=varint3(round(nav*10000)-nn); nn=round(nav*10000)
            r['navPack']=base64.b64encode(bytes(buf3)).decode()
        raw = json.dumps(d, ensure_ascii=False, separators=(',',':')).encode()
    if k == 'EMBEDDED_SCREEN':
        d = json.loads(raw)
        DAYS=30
        d['meta']['chartDays'] = d['meta']['chartDays'][-DAYS:]
        def varint(n):
            n=(n<<1) if n>=0 else ((-n<<1)-1)
            out=bytearray()
            while True:
                b=n&0x7f; n>>=7
                if n: out.append(b|0x80)
                else: out.append(b); break
            return bytes(out)
        for st in d['stocks']:
            buf=bytearray(); prev=0
            pdays=min(DAYS,len(st['k']))  # 各歷史陣列只打包packDays筆，與decodePackedScreen對齊（短K新股）
            for r in st['k'][-DAYS:]:
                o,h,l,c,v=r
                for val in (round(o*100)-prev,round((h-o)*100),round((l-o)*100),round((c-o)*100),int(v)):
                    buf+=varint(val)
                prev=round(c*100)
            for v in st['instHist'][-pdays:]:
                buf+=varint(0 if v is None else v+(1 if v>=0 else -1))
            for v in st['sbl'][-pdays:]:
                buf+=varint(0 if v is None else v+1)
            closes=[r[3] for r in st['k']]
            prev60=0
            for j in range(len(closes)-min(DAYS,len(closes)),len(closes)):
                v=round(sum(closes[j-59:j+1])/60*100) if j>=59 else 0
                buf+=varint(v-prev60 if v else 0); prev60=v or prev60
            # 法人/融資/當沖歷史一併打包進pack（省預覽空間給ETF日報酬，解碼在decodePackedScreen）
            for kk in ('foreignHist','trustHist','marginHist','daytradeHist'):
                for v in (st.get(kk) or [])[-pdays:]:
                    buf+=varint(0 if v is None else int(v)+(1 if int(v)>=0 else -1))
                st.pop(kk,None)
            st['pack']=base64.b64encode(bytes(buf)).decode()
            st['packDays']=min(DAYS,len(st['k']))
            for kk in ('k','instHist','sbl','vavg','margin','pe'): st.pop(kk,None)
        raw = json.dumps(d, ensure_ascii=False, separators=(',',':')).encode()
    if k == 'EMBEDDED_EXTRAS':
        d = json.loads(raw)
        keep={st['code'] for st in json.loads(pathlib.Path('data/screen.json').read_bytes())['stocks']}
        # 興櫃不在 screen 裡，預覽嵌的興櫃樣本公司 extras（月營收/內部人/大戶散戶）也要留，
        # 不然預覽點興櫃月K看不到副圖（預覽165 就是這樣，正式版 extras 有、預覽被濾掉）
        try: keep |= set(json.loads(pathlib.Path('data/emerging_sample.json').read_bytes()).get('stocks',{}))
        except Exception: pass
        def varint2(n):
            n=(n<<1) if n>=0 else ((-n<<1)-1)
            out=bytearray()
            while True:
                b=n&0x7f; n>>=7
                if n: out.append(b|0x80)
                else: out.append(b); break
            return bytes(out)
        all_dates=sorted({x[0] for c,v in d.items() if c in keep for x in v.get('h',[])[-8:]})
        didx={dt:i for i,dt in enumerate(all_dates)}
        stocks={}
        for c,v in d.items():
            if c not in keep: continue
            e={}
            if v.get('rev'): e['rev']=v['rev'][-4:]
            if v.get('ins'): e['ins']=v['ins'][-8:]
            h=v.get('h',[])[-8:]
            if h:
                buf=bytearray(); buf+=varint2(didx[h[0][0]]); buf+=varint2(len(h)); prev=0
                for dt,big,retail in h:
                    bv=round(big*100); buf+=varint2(bv-prev); prev=bv
                    buf+=varint2(0 if retail is None else round(retail*100)+1)
                e['hp']=base64.b64encode(bytes(buf)).decode()
            stocks[c]=e
        raw=json.dumps({'dates':all_dates,'stocks':stocks},ensure_ascii=False,separators=(',',':')).encode()
    b64 = base64.b64encode(gzip.compress(raw, 9)).decode()
    parts.append(k + ':' + '+'.join('"'+b64[i:i+200]+'"' for i in range(0, len(b64), 200)))
import re
html = pathlib.Path('index.html').read_text()
im = Image.open('icons/icon-512.png').convert('RGB'); im.thumbnail((96,96))
buf = io.BytesIO(); im.save(buf, 'JPEG', quality=82)
icon = 'data:image/jpeg;base64,' + base64.b64encode(buf.getvalue()).decode()
html = re.sub(r'<link rel="preload" as="image"[^>]*>\n?', '', html)
html = html.replace('type="image/png"', 'type="image/jpeg"')
splash = 'data:image/jpeg;base64,' + base64.b64encode(pathlib.Path('icons/splash.jpg').read_bytes()).decode()
html = html.replace('icons/splash.jpg', splash)
html = re.sub(r'icons/icon-(?:512|192)\.png(?:\?v=\d+)?', icon, html)
loader = ('<script>\nwindow.__EMBEDDED_GZ__={\n' + ',\n'.join(parts) +
 '\n};\nwindow.__embeddedLoad=(()=>{const done={};const decode=async b64=>{const bin=atob(b64);'
 'const bytes=new Uint8Array(bin.length);for(let i=0;i<bin.length;i++)bytes[i]=bin.charCodeAt(i);'
 'const stream=new Blob([bytes]).stream().pipeThrough(new DecompressionStream("gzip"));'
 'return await new Response(stream).json();};'
 'return keys=>Promise.all(keys.map(k=>{if(window[k]!==undefined)return Promise.resolve();'
 'if(!done[k])done[k]=decode(window.__EMBEDDED_GZ__[k]).then(v=>{window[k]=v;});return done[k];}));})();'
 '\n</script>\n')
idx = html.find('<script>\n"use strict"'); assert idx > 0
html = html[:idx] + loader + html[idx:]
out = pathlib.Path.home() / f'workspace/your_files/股市資訊站預覽{n}.html'
out.write_text(html)
print(out, out.stat().st_size)
