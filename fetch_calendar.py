#!/usr/bin/env python3
"""行事曆：台灣、美國未來一週重要經濟事件＋有關展覽 -> data/calendar.json
公開來源（抓不到不造假，單一來源失敗保留其他來源，全部失敗不覆寫）：
- 台灣：中華民國統計資訊網預告發布時間表（主計總處/財政部/經濟部/國發會/央行）
- 美國：Census Bureau 經濟指標行事曆、BEA 發布行事曆 ICS、聯準會 FOMC 行事曆、
  勞工部每週四初領失業金（固定週四發布）
- 展覽：台北南港展覽館 TaiNEX 展會活動（半導體/電子/AI/生技等關鍵字）"""
import html, json, re, sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo
import requests

OUT = Path(__file__).parent / "data" / "calendar.json"
S = requests.Session(); S.headers.update({"User-Agent": "Mozilla/5.0"})
TPE = ZoneInfo("Asia/Taipei"); ET = ZoneInfo("America/New_York")
TODAY = datetime.now(TPE).date()
END = TODAY + timedelta(days=7)

def get(url):
    r = S.get(url, timeout=40); r.raise_for_status(); return r.text

def strip(t):
    t = re.sub(r"<script.*?</script>|<style.*?</style>", " ", t, flags=re.S | re.I)
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", t)))

def in_range(d): return TODAY <= d <= END

def us_row(d, hhmm, title, source, note=""):
    hh, mm = map(int, hhmm.split(":"))
    tw = datetime(d.year, d.month, d.day, hh, mm, tzinfo=ET).astimezone(TPE)
    return {"date": d.isoformat(), "time": f"{hhmm} ET（台北 {tw:%m/%d %H:%M}）",
            "region": "美國", "kind": "經濟", "title": title, "source": source, "note": note}

# ---------- 台灣：預告發布時間表 ----------
TW_DEPTS = ["4527", "A07000000D", "A13000000G", "A41000000G", "A59000000N"]
TW_IMPORTANT = re.compile(
    r"消費者物價|生產者物價|失業率|薪資|國民所得|經濟成長|經濟預測|海關進出口|"
    r"工業生產|外銷訂單|批發、零售|景氣|採購經理人|貨幣機構|外匯存底|經常帳")
TW_SHORT = [
    (r"勞動力.*失業率", "失業率"), (r"消費者物價指數", "消費者物價指數 CPI"),
    (r"生產者物價指數", "生產者物價指數 PPI"), (r"海關進出口", "海關進出口貿易初步統計（出口）"),
    (r"工業生產", "工業生產指數"), (r"外銷訂單", "外銷訂單統計"),
    (r"批發、零售", "批發、零售及餐飲業營業額"), (r"景氣對策信號", "景氣對策信號（景氣燈號）"),
    (r"景氣動向", "景氣動向指標"), (r"採購經理人", "台灣採購經理人指數 PMI"),
    (r"國民所得概估", "國民所得概估（GDP）"), (r"經濟預測", "經濟預測（GDP）"),
    (r"薪資", "受僱員工薪資統計"), (r"貨幣機構存款", "貨幣供給（存款餘額）"),
    (r"貨幣機構放款", "貨幣機構放款與投資"), (r"外匯存底", "外匯存底"),
]
def fetch_taiwan():
    rows = []
    for dept in TW_DEPTS:
        t = None
        for _ in range(3):
            try:
                t = get(f"https://www.stat.gov.tw/News_NoticeCalendar.aspx?n=3717&Dept={dept}&PageSize=200"); break
            except Exception:
                t = None
        if t is None: continue
        try:  # 單部門解析異常不丟整組台灣事件
            i = t.find("var VueData = ")
            if i < 0: continue
            d, _ = json.JSONDecoder().raw_decode(t[i + 14:])
            base_y, base_m = d["year"] + 1911, d["month"]  # timedatas[0] 為 year/month 當月
            for it in d["list"]:
                name = it.get("name") or ""
                if not TW_IMPORTANT.search(name): continue
                title = next((s for p, s in TW_SHORT if re.search(p, name)), name)
                for idx, cells in enumerate(it.get("timedatas") or []):
                    y = base_y + (base_m - 1 + idx) // 12
                    m = (base_m - 1 + idx) % 12 + 1
                    for c in cells or []:
                        try: dd = date(y, m, int(c["date"]))
                        except Exception: continue
                        if in_range(dd):
                            rows.append({"date": dd.isoformat(), "time": c.get("time") or "",
                                         "region": "台灣", "kind": "經濟", "title": title,
                                         "source": it.get("DeptName") or "預告發布時間表",
                                         "note": (c.get("notice") or "").strip("()")})
        except Exception:
            continue
    return rows

# ---------- 美國 Census ----------
CENSUS_IMPORTANT = re.compile(
    r"Advance Economic Indicators|International Trade|Retail|Durable Goods|"
    r"Housing Starts|New Home Sales|Construction Spending|Manufacturers|Wholesale|"
    r"Factory Orders|Business Inventories|Housing Vacancies", re.I)
CENSUS_ZH = [
    (r"Advance Economic Indicators", "商品貿易逆差（提前指標）"),
    (r"International Trade", "國際貿易（進出口）"), (r"Retail", "零售銷售"),
    (r"Durable Goods", "耐久財訂單"), (r"Housing Starts", "新屋開工"),
    (r"New Home Sales", "新屋銷售"), (r"Construction Spending", "營建支出"),
    (r"Manufacturers", "製造業訂單"), (r"Wholesale", "批發存貨"),
    (r"Factory Orders", "工廠訂單"), (r"Business Inventories", "企業存貨"),
]
def fetch_census():
    rows = []
    for y in (TODAY.year, TODAY.year + 1):
        url = ("https://www.census.gov/economic-indicators/calendar-listview.html" if y >= 2027
               else f"https://www.census.gov/economic-indicators/calendar-listview-{y}.html")
        try: t = get(url)
        except Exception: continue
        for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", t, re.S | re.I):
            cells = [strip(c).strip() for c in re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S | re.I)]
            if len(cells) < 4: continue
            name, dstr, tstr, period = cells[0], cells[1], cells[2], cells[3]
            if not CENSUS_IMPORTANT.search(name): continue
            try: dd = datetime.strptime(dstr, "%B %d, %Y").date()
            except Exception: continue
            if not in_range(dd): continue
            m = re.match(r"(\d+):(\d+)\s*(AM|PM)", tstr, re.I)
            hh = int(m.group(1)) % 12 + (12 if m.group(3).upper() == "PM" else 0) if m else 8
            mm = int(m.group(2)) if m else 30
            title = next((s for p, s in CENSUS_ZH if re.search(p, name, re.I)), name)
            rows.append(us_row(dd, f"{hh:02d}:{mm:02d}", title, "美國普查局 Census", period))
    return rows

# ---------- 美國 BEA ICS ----------
BEA_ZH = [(r"Gross Domestic Product", "GDP 國內生產毛額"),
          (r"Personal Income and Outlays", "個人所得與支出（PCE 物價）"),
          (r"International Trade", "國際貿易（進出口）")]
def fetch_bea():
    t = get("https://www.bea.gov/news/schedule/ics/online-calendar-subscription.ics")
    t = t.replace("\r\n ", "").replace("\n ", "")
    rows = []
    for ev in re.findall(r"BEGIN:VEVENT(.*?)END:VEVENT", t, re.S):
        sm = re.search(r"SUMMARY:(.+)", ev); dm = re.search(r"DTSTART[^:]*:(\d{8}T\d{6}Z)", ev)
        if not sm or not dm: continue
        title = sm.group(1).replace("\\,", ",").strip()
        hit = next((s for p, s in BEA_ZH if re.search(p, title, re.I)), None)
        if not hit: continue
        utc = datetime.strptime(dm.group(1), "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
        et = utc.astimezone(ET)
        if in_range(et.date()):
            rows.append(us_row(et.date(), et.strftime("%H:%M"), hit, "美國經濟分析局 BEA",
                               title.split(",", 1)[1].strip() if "," in title else ""))
    return rows

# ---------- 聯準會 FOMC ----------
MONTHS = {m: i + 1 for i, m in enumerate(
    ["January","February","March","April","May","June","July","August",
     "September","October","November","December"])}
def fetch_fed():
    t = strip(get("https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm"))
    rows = []
    for y in (TODAY.year, TODAY.year + 1):
        sec = re.search(rf"{y} FOMC Meetings(.*?)(?:\d{{4}} FOMC Meetings|Historical|$)", t, re.S)
        if not sec: continue
        body = sec.group(1)
        for m in re.finditer(r"(January|February|March|April|May|June|July|August|September|October|November|December)"
                             r"\s+(\d{1,2})(?:-(\d{1,2}))?\*?(.*?)(?=(?:January|February|March|April|May|June|July|August|September|October|November|December)\s+\d|$)",
                             body, re.S):
            if body[max(0, m.start()-12):m.start()].rstrip().endswith("Released"): continue
            mon, d1, d2, rest = MONTHS[m.group(1)], int(m.group(2)), m.group(3), m.group(4)
            end_day = int(d2) if d2 else d1
            try: dd = date(y, mon, end_day)
            except Exception: continue
            if in_range(dd):
                rows.append(us_row(dd, "14:00", "聯準會 FOMC 利率決策", "聯準會 Federal Reserve"))
            mm = re.search(r"Minutes:.*?\(Released ([A-Za-z]+) (\d{1,2}), (\d{4})\)", rest)
            if mm and mm.group(1) in MONTHS:
                md = date(int(mm.group(3)), MONTHS[mm.group(1)], int(mm.group(2)))
            else:  # 紀要固定於會議結束後三週公布，官網公布前不列日期
                md = dd + timedelta(days=21)
            if in_range(md):
                rows.append(us_row(md, "14:00", "聯準會 FOMC 會議紀要", "聯準會 Federal Reserve"))
    return rows

def fetch_claims():
    rows, d = [], TODAY
    while d <= END:
        if d.weekday() == 3:  # 勞工部固定週四發布初領失業金
            rows.append(us_row(d, "08:30", "初領失業救濟金人數", "美國勞工部（每週四發布）"))
        d += timedelta(days=1)
    return rows

# ---------- 展覽：南港展覽館 ----------
EXPO_KW = re.compile(r"半導體|電子|AI|人工智慧|生技|醫療|智慧|顯示|製造|電腦|科技|封裝|矽光子|機器人|能源|電池")
def fetch_expo():
    t = strip(get("https://www.tainex.com.tw/event"))
    rows = []
    for m in re.finditer(r"(\d{4})\s+(\d{2})/(\d{2})\([^)]*\)\s*-\s*(?:(\d{2})/)?(\d{2})\([^)]*\)\s+(.+?)\s+地點", t):
        y, m1, d1, m2, d2, name = int(m.group(1)), int(m.group(2)), int(m.group(3)), \
            int(m.group(4) or m.group(2)), int(m.group(5)), m.group(6).strip()
        if not EXPO_KW.search(name): continue
        try:
            start, end = date(y, m1, d1), date(y, m2, d2)
        except Exception: continue
        if end < TODAY or start > END: continue
        rows.append({"date": max(start, TODAY).isoformat(), "time": "",
                     "region": "台灣", "kind": "展覽", "title": name,
                     "source": "台北南港展覽館 TaiNEX",
                     "note": f"{start:%m/%d}–{end:%m/%d}"})
    return rows

def main():
    rows, errors = [], []
    for name, fn in (("台灣", fetch_taiwan), ("Census", fetch_census), ("BEA", fetch_bea),
                     ("聯準會", fetch_fed), ("失業金", fetch_claims), ("展覽", fetch_expo)):
        try:
            got = fn(); rows += got; print(name, len(got))
        except Exception as e:
            errors.append(f"{name}: {e}"); print("失敗", name, e, file=sys.stderr)
    if not rows and OUT.exists():
        print("全部來源失敗，保留舊資料", file=sys.stderr); return 1
    seen, uniq = set(), []
    for r in sorted(rows, key=lambda r: (r["date"], r["region"], r["title"])):
        k = (r["date"], r["title"])
        if k not in seen: seen.add(k); uniq.append(r)
    OUT.write_text(json.dumps({
        "updated": datetime.now(TPE).strftime("%Y-%m-%d %H:%M"),
        "range": f"{TODAY} ~ {END}", "rows": uniq, "errors": errors,
        "source": "統計資訊網預告發布時間表／Census／BEA／聯準會／南港展覽館",
    }, ensure_ascii=False, indent=1))
    print("共", len(uniq), "筆 ->", OUT)
    return 0

if __name__ == "__main__":
    sys.exit(main())
