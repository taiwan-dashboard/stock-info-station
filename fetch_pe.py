#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
股市資訊站 — 本益比河流圖資料（逐家補抓，合併保存，不覆蓋既有公司）
資料來源（真實公開來源，不造假）：
- EPS：公開資訊觀測站 MOPS 新站 POST /mops/api/t164sb04 綜合損益表
  「基本每股盈餘」：Q1/Q2/Q3 第一欄為單季 EPS、第五欄為累計 EPS；
  Q4 單季 = 全年 EPS - Q3 累計 EPS。
- 月收盤價：Yahoo Finance chart 月收盤一次抓近 5 年（上市 .TW、上櫃／興櫃 .TWO；
  官方逐月介面一家需 60 次請求、全市場不可行；已與證交所官方月收盤核對，
  台積電 60 個月僅 2024-03 差 3 元）。最新月收盤每天以官方批量行情覆蓋校正
  （--price-daily：上市 STOCK_DAY_ALL、上櫃 daily_close、興櫃 esb_latest_statistics）。
  興櫃官方無歷史月成交介面，Yahoo 為其月收盤來源，資料內標明來源。
- 日K線（daily）：只有早期 3 家（1101/2330/6488，停 2026-12-18）有，
  之後新補公司刻意不抓（fetch_company daily=[]）。前端 index.html
  本益比河流實際用 monthly 月收盤（peSeries/peForwardSeries），白線用
  SCREEN 日K聚合週收盤、無則退回月收盤，全程不讀 company.daily，
  故 daily 空/停舊不影響顯示；--daily-codes/--daily-refresh 僅保留備用。
- 預估 EPS（機構共識平均）：Yahoo Finance quoteSummary earningsTrend
  （0y 今年／+1y 明年平均、低、高、機構家數），上市 .TW、上櫃／興櫃 .TWO。
  無覆蓋不寫入（前端白色「無預估」）；只有 1 家時前端標「單一機構」。
輸出 data/pe.json：{meta, companies:{code:{name, market, eps, monthly, daily, consensus}},
  daily 為 [[日期, 開, 高, 低, 收], ...] 由舊到新；
  consensus:{code:{...}}}（consensus 另存一份給尚無河流資料的公司清單排序用），
  每抓完一家立即存檔，中斷不歸零；共識抓取失敗保留舊值與日期。
用法：
  python3 fetch_pe.py                       # 台積電 2330
  python3 fetch_pe.py --codes 6488,2317     # 指定多家（市場由 data/stocks.json 查）
  python3 fetch_pe.py --limit 20            # 從 stocks.json 依上市→上櫃→興櫃補未覆蓋的前 20 家
  python3 fetch_pe.py --codes 2330 --force  # 已覆蓋也重抓更新
  python3 fetch_pe.py --consensus-codes 2330,6488  # 只更新共識
  python3 fetch_pe.py --consensus-daily     # 每天：刷新既有共識＋補抓缺漏 200 家
  python3 fetch_pe.py --daily-codes 2330,6488  # 只補既有公司的近5年日K
  python3 fetch_pe.py --daily-refresh       # 每天：已覆蓋公司日K刷新最近2個月並合併
"""
import argparse, http.cookiejar, json, os, sys, time, urllib.parse, urllib.request
from datetime import datetime, timedelta, timezone

TAIPEI = timezone(timedelta(hours=8))
UA = {"User-Agent": "Mozilla/5.0 (compatible; stock-info-station/1.0)"}
HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "data", "pe.json")
STOCKS = os.path.join(HERE, "data", "stocks.json")


def post_json(url, payload, retries=4):
    last = None
    for i in range(retries):
        try:
            req = urllib.request.Request(
                url, data=json.dumps(payload).encode("utf-8"),
                headers={**UA, "Content-Type": "application/json",
                         "Accept": "application/json",
                         "Referer": "https://mops.twse.com.tw/mops/"})
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.loads(r.read().decode("utf-8"))
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(1.5 * (i + 1))
    raise RuntimeError(f"POST 失敗 {url}: {last}")


def get_json(url, retries=4):
    last = None
    for i in range(retries):
        try:
            req = urllib.request.Request(url, headers={**UA, "Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.loads(r.read().decode("utf-8-sig"))
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(1.5 * (i + 1))
    raise RuntimeError(f"GET 失敗 {url}: {last}")


def to_float(v):
    if v is None:
        return None
    s = str(v).replace(",", "").strip()
    if s in ("", "--", "-", "－"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def mops_eps_row(code, roc_year, season):
    """回傳基本每股盈餘列（list）或 None（未申報）。"""
    d = post_json("https://mops.twse.com.tw/mops/api/t164sb04", {
        "companyId": code, "dataType": "2", "year": str(roc_year),
        "season": f"{season:02d}", "subsidiaryCompanyId": code})
    if d.get("code") != 200 or not d.get("result"):
        return None
    for row in d["result"].get("reportList", []):
        if row and row[0].strip() == "基本每股盈餘" and len(row) > 1 and to_float(row[1]) is not None:
            return row
    return None


def fetch_eps(code, start_year, end_year, end_season, interval, start_season=1):
    """單季基本 EPS，由舊到新。Q4 = 全年 - Q3累計。"""
    out, missing = [], []
    q3_cum = {}
    for year in range(start_year, end_year + 1):
        for season in range(1, 5):
            if year == start_year and season < start_season:
                continue
            if year == end_year and season > end_season:
                continue
            row = mops_eps_row(code, year - 1911, season)
            label = f"{season}Q{year % 100:02d}"
            if row is None:
                missing.append(label)
                continue
            if season in (2, 3):
                # 累計 EPS：季報格式在第 6 欄；興櫃半年報格式只有 5 欄，第 2 欄即累計
                q3_cum[(year, season)] = to_float(row[5]) if len(row) > 5 else to_float(row[1])
            if season < 4:
                eps = to_float(row[1])  # 單季
            else:
                cum3 = q3_cum.get((year, 3))
                if cum3 is None:
                    row3 = mops_eps_row(code, year - 1911, 3)
                    cum3 = to_float(row3[5]) if row3 and len(row3) > 5 else None
                if cum3 is None:
                    cum3 = q3_cum.get((year, 2))  # 興櫃半年報：Q4 單季＝全年－上半年
                if cum3 is None:
                    row2 = mops_eps_row(code, year - 1911, 2)
                    cum3 = (to_float(row2[5]) if row2 and len(row2) > 5
                            else to_float(row2[1]) if row2 else None)
                eps = round(to_float(row[1]) - cum3, 2) if cum3 is not None else None
            if eps is None:
                missing.append(label)
            else:
                out.append({"quarter": label, "eps": eps})
            time.sleep(interval)
    return out, missing


def _daily_rows(code, market, year, month):
    """單月每日成交列（兩來源欄位相同：0日期 3開盤 4最高 5最低 6收盤）。
    上市：證交所 STOCK_DAY；上櫃：櫃買 tradingStock。興櫃無公開介面，拋錯不造假。"""
    if market == "興櫃":
        raise RuntimeError("興櫃日K／月收盤目前無公開介面來源，未抓取")
    if market == "上櫃":
        url = ("https://www.tpex.org.tw/www/zh-tw/afterTrading/tradingStock"
               f"?date={year}/{month:02d}/01&code={code}&id=&response=json")
        d = get_json(url)
        return (d.get("tables") or [{}])[0].get("data") or []
    url = (f"https://www.twse.com.tw/rwd/zh/afterTrading/STOCK_DAY"
           f"?date={year}{month:02d}01&stockNo={code}&response=json")
    return get_json(url).get("data") or []


def fetch_monthly_close(code, market, months, interval):
    """每月最後交易日收盤（來源同 _daily_rows）。"""
    out, missing = [], []
    for year, month in months:
        label = f"{year}-{month:02d}"
        rows = _daily_rows(code, market, year, month)
        close = to_float(rows[-1][6]) if rows else None
        last_day = rows[-1][0] if rows else None
        if close is None:
            missing.append(label)
        else:
            out.append({"month": label, "close": close, "last_day": last_day})
        time.sleep(interval)
    return out, missing


def roc_to_iso(s):
    """民國日期 115/12/18 → 2026-12-18；格式不符回 None。"""
    parts = str(s or "").strip().split("/")
    if len(parts) != 3:
        return None
    try:
        y, m, d = (int(p) for p in parts)
    except ValueError:
        return None
    return f"{y + 1911:04d}-{m:02d}-{d:02d}"


def fetch_yahoo_monthly(code, market, months_count=60):
    """興櫃月收盤替代來源：Yahoo Finance chart 1mo（.TWO）。回傳 (monthly, missing)。"""
    symbol = f"{code}.TWO" if market != "上市" else f"{code}.TW"
    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
           f"?range={months_count // 12 + 1}y&interval=1mo")
    d = get_json(url)
    result = ((d.get("chart") or {}).get("result") or [None])[0]
    if not result:
        raise RuntimeError(f"Yahoo chart 無資料 {symbol}")
    ts = result.get("timestamp") or []
    closes = (((result.get("indicators") or {}).get("quote") or [{}])[0]
              .get("close") or [])
    by_month = {}
    for t, c in zip(ts, closes):
        if c is None:
            continue
        dt = datetime.fromtimestamp(t, TAIPEI)
        by_month[f"{dt.year}-{dt.month:02d}"] = round(float(c), 2)
    keys = sorted(by_month)[-months_count:]
    monthly = [{"month": k, "close": by_month[k], "last_day": None} for k in keys]
    return monthly, []


def monthly_from_daily(daily, months):
    """由日K推導每月最後交易日收盤。"""
    by_month = {}
    for date, o, h, low, c in daily:
        by_month[date[:7]] = {"month": date[:7], "close": c,
                              "last_day": date.replace("-", "/")}
    monthly, missing = [], []
    for year, month in months:
        label = f"{year}-{month:02d}"
        if label in by_month:
            monthly.append(by_month[label])
        else:
            missing.append(label)
    return monthly, missing


def fetch_daily_ohlc(code, market, months, interval):
    """每日開高低收，由舊到新：[[日期, 開, 高, 低, 收], ...]。
    無成交日（開高低收缺值）跳過不補假K；整月無資料記入 missing。"""
    out, missing = [], []
    for year, month in months:
        rows = _daily_rows(code, market, year, month)
        got = 0
        for row in rows:
            if len(row) < 7:
                continue
            date = roc_to_iso(row[0])
            o, h, low, c = (to_float(row[3]), to_float(row[4]),
                            to_float(row[5]), to_float(row[6]))
            if date is None or None in (o, h, low, c):
                continue
            out.append([date, o, h, low, c])
            got += 1
        if not got:
            missing.append(f"{year}-{month:02d}")
        time.sleep(interval)
    out.sort(key=lambda b: b[0])
    return out, missing


def month_range(end_year, end_month, count):
    """含結束月在內往前 count 個月的 [(year, month), ...]，由舊到新。"""
    out = []
    y, m = end_year, end_month
    for _ in range(count):
        out.append((y, m))
        m -= 1
        if m < 1:
            y, m = y - 1, 12
    return out[::-1]


def merge_daily(old, new, keep_months=60, now=None):
    """合併日K（同日以新值為準），只保留最近 keep_months 個月。"""
    by_date = {b[0]: b for b in (old or []) if b}
    for b in new or []:
        by_date[b[0]] = b
    bars = [by_date[d] for d in sorted(by_date)]
    if now is not None and bars:
        start = month_range(now.year, now.month, keep_months)[0]
        cutoff = f"{start[0]:04d}-{start[1]:02d}-01"
        bars = [b for b in bars if b[0] >= cutoff]
    return bars


# ---------- 機構共識預估 EPS（Yahoo Finance earningsTrend） ----------
class YahooSession:
    """Yahoo quoteSummary 需 A3 cookie + crumb；fc.yahoo.com 回 404 但會種 cookie。"""
    def __init__(self):
        self.cj = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.cj))
        self.headers = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                                      "AppleWebKit/605.1.15 Safari/605.1.15",
                        "Accept-Language": "en-US"}
        self.crumb = None

    def _get(self, url, timeout=25):
        req = urllib.request.Request(url, headers=self.headers)
        with self.opener.open(req, timeout=timeout) as r:
            return r.read()

    def ensure_crumb(self):
        if self.crumb:
            return self.crumb
        try:
            self._get("https://fc.yahoo.com")
        except Exception:  # noqa: BLE001 404 仍會種 A3 cookie
            pass
        self.crumb = self._get(
            "https://query2.finance.yahoo.com/v1/test/getcrumb").decode().strip()
        if not self.crumb:
            raise RuntimeError("Yahoo crumb 取得失敗")
        return self.crumb

    def quote_summary(self, symbol):
        last = None
        for attempt in range(3):
            try:
                crumb = self.ensure_crumb()
                url = (f"https://query2.finance.yahoo.com/v10/finance/quoteSummary/"
                       f"{urllib.parse.quote(symbol)}?modules=earningsTrend,price"
                       f"&crumb={urllib.parse.quote(crumb)}")
                return json.loads(self._get(url).decode("utf-8"))
            except Exception as e:  # noqa: BLE001 401 時重拿 crumb 再試
                last = e
                self.crumb = None
                time.sleep(1.5 * (attempt + 1))
        raise RuntimeError(f"Yahoo quoteSummary 失敗 {symbol}: {last}")


def _raw(v):
    return v.get("raw") if isinstance(v, dict) else None


def fetch_consensus(session, code, market, now):
    """回傳共識 dict；無機構覆蓋回 None（不造假）。"""
    suffix = ".TW" if market == "上市" else ".TWO"
    symbol = f"{code}{suffix}"
    d = session.quote_summary(symbol)
    result = (d.get("quoteSummary") or {}).get("result") or []
    if not result:
        return None
    trend = {t.get("period"): t for t in
             ((result[0].get("earningsTrend") or {}).get("trend") or [])}

    def annual(period):
        t = trend.get(period)
        if not t:
            return None
        e = t.get("earningsEstimate") or {}
        avg, analysts = _raw(e.get("avg")), _raw(e.get("numberOfAnalysts"))
        if avg is None or not analysts:
            return None
        end = t.get("endDate") or ""
        return {"year": int(end[:4]) if end[:4].isdigit() else None,
                "avg": round(avg, 2), "low": _raw(e.get("low")),
                "high": _raw(e.get("high")), "analysts": int(analysts)}

    this_year, next_year = annual("0y"), annual("+1y")
    if not this_year and not next_year:
        return None
    price = _raw((result[0].get("price") or {}).get("regularMarketPrice"))
    growth_next = (round((next_year["avg"] / this_year["avg"] - 1) * 100, 1)
                   if this_year and next_year and this_year["avg"] else None)
    return {
        "source": "Yahoo Finance 彙總機構共識（earningsTrend）",
        "symbol": symbol,
        "updated_at": now.isoformat(timespec="seconds"),
        "price": price,
        "this_year": this_year, "next_year": next_year,
        "growth_next": growth_next,
        "forward_pe": round(price / next_year["avg"], 1)
                      if price and next_year and next_year["avg"] > 0 else None,
        "forward_pe_this": round(price / this_year["avg"], 1)
                           if price and this_year and this_year["avg"] > 0 else None,
    }


def update_consensus(data, index, codes, interval, now):
    """逐家更新共識；失敗保留舊值。回傳 (有共識家數, 無覆蓋, 失敗)。"""
    session = YahooSession()
    data.setdefault("consensus", {})
    checked = data.setdefault("consensus_checked", {})
    ok = none_count = failed_count = 0
    for i, code in enumerate(codes):
        info = index.get(code, {})
        try:
            cons = fetch_consensus(session, code, info.get("market", "上市"), now)
        except Exception as e:  # noqa: BLE001 保留舊值、繼續下一家
            failed_count += 1
            print(f"  {code} 共識抓取失敗，保留舊值：{e}", flush=True)
            cons = "error"
        if cons == "error":
            checked[code] = {"status": "ok" if code in data["consensus"] else "error", "checked_at": now.isoformat(timespec="seconds")}
        elif cons is None:
            none_count += 1
            checked[code] = {"status": "none", "checked_at": now.isoformat(timespec="seconds")}
            # 確認無覆蓋：清掉舊共識，避免拿過期數字冒充
            data["consensus"].pop(code, None)
            if code in data["companies"]:
                data["companies"][code].pop("consensus", None)
        else:
            ok += 1
            checked[code] = {"status": "ok", "checked_at": now.isoformat(timespec="seconds")}
            data["consensus"][code] = cons
            if code in data["companies"]:
                data["companies"][code]["consensus"] = cons
            ty, ny = cons.get("this_year"), cons.get("next_year")
            print(f"  {code} {info.get('name','')} 今年 {ty} 明年 {ny} "
                  f"成長 {cons.get('growth_next')}% 預估本益比 {cons.get('forward_pe')}",
                  flush=True)
        if (i + 1) % 20 == 0:
            save(data)  # 分批存檔，中斷不歸零
        time.sleep(interval)
    save(data)
    return ok, none_count, failed_count


def load_existing():
    if os.path.exists(OUT):
        with open(OUT, encoding="utf-8") as f:
            d = json.load(f)
        d.setdefault("companies", {})
        d.setdefault("meta", {})
        d.setdefault("consensus", {})
        d.setdefault("consensus_checked", {})
        return d
    return {"meta": {}, "companies": {}, "consensus": {}, "consensus_checked": {}}


def save(data):
    data["meta"]["updated_at"] = datetime.now(TAIPEI).isoformat(timespec="seconds")
    data["meta"]["source"] = ("EPS：公開資訊觀測站綜合損益表基本每股盈餘；"
                              "月收盤與日K（開高低收）：上市證交所 STOCK_DAY／上櫃櫃買中心 tradingStock 每日成交資訊")
    data["meta"]["daily_note"] = ("daily 僅早期3家有（停2026-12-18）、新補公司不抓；"
                                  "前端河流用 monthly 月收盤＋SCREEN 週收盤，不讀 daily，空值不影響顯示")
    data["meta"]["daily_coverage"] = sorted(
        c for c, v in data["companies"].items() if v.get("daily"))
    cons = data.get("consensus") or {}
    data["meta"]["consensus_note"] = ("預估 EPS 為 Yahoo Finance 彙總機構共識平均（earningsTrend），"
                                      "每天更新；無覆蓋不寫入，前端白色顯示無預估，1 家標單一機構")
    data["meta"]["consensus_coverage"] = sorted(cons.keys())
    checked = data.get("consensus_checked") or {}
    data["meta"]["consensus_checked_count"] = len(checked)
    data["meta"]["consensus_none_count"] = sum(
        1 for v in checked.values() if isinstance(v, dict) and v.get("status") == "none")
    data["meta"]["coverage"] = sorted(data["companies"].keys())
    try:
        with open(STOCKS, encoding="utf-8") as f:
            all_stocks = json.load(f)["stocks"]
        data["meta"]["total_count"] = len(all_stocks)
        by_market = {}
        for st in all_stocks:
            m = by_market.setdefault(st["market"], {"total": 0, "river": 0, "consensus": 0})
            m["total"] += 1
            if st["code"] in data["companies"]:
                m["river"] += 1
            if st["code"] in cons:
                m["consensus"] += 1
        data["meta"]["coverage_by_market"] = by_market
    except Exception:  # noqa: BLE001 總數算不到不擋存檔
        pass
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    tmp = OUT + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, OUT)


def stock_index():
    with open(STOCKS, encoding="utf-8") as f:
        stocks = json.load(f)["stocks"]
    return {s["code"]: s for s in stocks}, stocks


def latest_expected_quarter(now):
    """依申報期限推估最新已申報季 (year, season)。"""
    y, m = now.year, now.month
    if m >= 11:
        return y, 3
    if m >= 8:
        return y, 2
    if m >= 5:
        return y, 1
    if m >= 4:
        return y - 1, 4
    return y - 1, 3


def fetch_company(code, info, years, interval, now):
    """河流資料：EPS 近 years+1 年（算 TTM／預估回推）、月收盤近 years 年。
    上市／上櫃月收盤由同一次日K抓取推導；興櫃用 Yahoo 月收盤、無日K。"""
    y, m = now.year, now.month
    market = info.get("market", "上市")
    end_year, end_season = latest_expected_quarter(now)
    eps, eps_missing = fetch_eps(code, y - years - 1, end_year, end_season, interval, start_season=4)
    months = month_range(y, m, years * 12)
    daily, daily_missing = [], []
    daily_error = "前端不使用 pe.json daily（河流用 monthly 月收盤＋SCREEN 週收盤），不抓日K（非錯誤）"
    monthly, mon_missing = fetch_yahoo_monthly(code, market, years * 12)
    monthly_source = "Yahoo Finance chart 月收盤（最新月每天以官方批量行情校正）"
    if len(eps) < 4 or not monthly:
        raise RuntimeError(f"資料不足：EPS {len(eps)} 季、月收盤 {len(monthly)} 個月，不寫入")
    company = {"name": info.get("name", code), "market": market,
               "eps": eps, "monthly": monthly, "daily": daily,
               "monthly_source": monthly_source,
               "eps_missing": eps_missing, "monthly_missing": mon_missing,
               "daily_missing": daily_missing}
    if daily_error:
        company["daily_error"] = daily_error
    return company


def update_daily(data, index, codes, interval, now, refresh=False):
    """補／刷新既有公司日K，逐家存檔。
    refresh=False：抓近60個月整段；True：只抓最近2個月合併進既有日K（每天更新用）。
    失敗保留舊日K並記錄 daily_error，不造假。回傳 (成功, 失敗)。"""
    ok = failed_count = 0
    months = month_range(now.year, now.month, 2 if refresh else 60)
    for code in codes:
        company = data["companies"].get(code)
        if company is None:
            print(f"  {code} 尚無河流資料，先用 --codes 補抓整家，日K跳過", flush=True)
            failed_count += 1
            continue
        info = index.get(code, {})
        market = company.get("market") or info.get("market", "上市")
        try:
            bars, missing = fetch_daily_ohlc(code, market, months, interval)
            if not bars:
                raise RuntimeError(f"日K無資料（缺月 {missing}）")
        except Exception as e:  # noqa: BLE001 保留舊值、繼續下一家
            failed_count += 1
            company["daily_error"] = str(e)
            save(data)
            print(f"  {code} 日K抓取失敗，保留舊值：{e}", flush=True)
            continue
        company["daily"] = merge_daily(company.get("daily"), bars, now=now) \
            if refresh else bars
        company["daily_missing"] = missing
        company.pop("daily_error", None)
        save(data)  # 逐家存檔，中斷不歸零
        ok += 1
        d = company["daily"]
        print(f"  {code} {company.get('name','')} 日K {len(d)} 根"
              f"（{d[0][0]}–{d[-1][0]}，缺月 {missing}）", flush=True)
    return ok, failed_count


def bulk_latest_prices():
    """全市場最新收盤（各市場 1 次請求）：上市 STOCK_DAY_ALL、上櫃 daily_close、
    興櫃 esb_latest_statistics。回傳 {code: (date_iso, close)}，單一來源失敗跳過該市場。"""
    out = {}
    try:
        rows = get_json("https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL")
        for r in rows:
            d = str(r.get("Date") or "")
            iso = f"{int(d[:3]) + 1911}-{d[3:5]}-{d[5:7]}" if len(d) == 7 and d.isdigit() else None
            close = to_float(r.get("ClosingPrice"))
            if iso and close is not None and close > 0:
                out[r["Code"]] = (iso, close)
        print(f"  上市最新收盤 {len(rows)} 列")
    except Exception as e:  # noqa: BLE001
        print(f"  上市批量股價失敗，跳過：{e}", flush=True)
    for url, code_key, close_keys in [
        ("https://www.tpex.org.tw/openapi/v1/tpex_mainboard_daily_close_quotes",
         "SecuritiesCompanyCode", ["Close"]),
        ("https://www.tpex.org.tw/openapi/v1/tpex_esb_latest_statistics",
         "SecuritiesCompanyCode", ["LatestPrice", "Close", "ClosingPrice"]),
    ]:
        try:
            rows = get_json(url)
            got = 0
            for r in rows:
                d = str(r.get("Date") or "")
                iso = f"{int(d[:3]) + 1911}-{d[3:5]}-{d[5:7]}" if len(d) == 7 and d.isdigit() else None
                close = next((to_float(r.get(k)) for k in close_keys
                              if to_float(r.get(k)) is not None), None)
                code = r.get(code_key) or r.get("Code")
                if iso and close is not None and close > 0 and code:
                    out[code] = (iso, close)
                    got += 1
            print(f"  {url.rsplit('/', 1)[-1]} {got} 列")
        except Exception as e:  # noqa: BLE001
            print(f"  批量股價失敗 {url}，跳過：{e}", flush=True)
    return out


def _last_day_iso(v):
    """monthly last_day 格式混雜（2026/12/30、民國 115/11/30、None）統一成 ISO。"""
    if not v:
        return None
    parts = str(v).replace("-", "/").split("/")
    if len(parts) != 3:
        return None
    y, m, d = (int(x) for x in parts)
    if y < 1911:
        y += 1911
    return f"{y:04d}-{m:02d}-{d:02d}"


def update_prices_daily(data, now):
    """每天：批量最新收盤更新已覆蓋公司該月月收盤。

    以來源日期的月份找對應 monthly 列（不限最後一列）：月底最後交易日
    證交所 STOCK_DAY_ALL 晚間可能仍回前一交易日（實測 2026-12-31 22:30
    上市仍 12/30、櫃買已 12/31，隔晨 06:10 才 12/31），隔晨補跑時來源
    日期仍是上月最後交易日，須能回頭校正上月列；且來源日期比既有
    last_day 舊時不覆蓋，避免月收盤倒退。"""
    prices = bulk_latest_prices()
    # 來源日期分布印出：上市 STOCK_DAY_ALL 晚間/清晨可能仍停前一交易日
    # （2026-12-31 22:30 上市12/30、隔晨06:10才12/31），log 直接看得出
    # 是來源未翻還是程式沒補；隔晨06:40/07:40補跑班自動校正。
    from collections import Counter
    print("  批量來源日期分布", Counter(d for d, _ in prices.values()).most_common(4),
          flush=True)
    updated = skipped_stale = 0
    for code, company in data["companies"].items():
        if code not in prices:
            continue
        iso, close = prices[code]
        label = iso[:7]
        monthly = company.setdefault("monthly", [])
        entry = next((x for x in monthly if x.get("month") == label), None)
        if entry is not None:
            prev = _last_day_iso(entry.get("last_day"))
            if prev and iso < prev:
                skipped_stale += 1
                continue
            entry.update({"month": label, "close": close,
                          "last_day": iso.replace("-", "/")})
        elif not monthly or monthly[-1]["month"] < label:
            monthly.append({"month": label, "close": close,
                            "last_day": iso.replace("-", "/")})
            company["monthly"] = monthly[-60:]
        else:
            # 來源月份比既有最後一列舊、且該月列不存在（已被 -60 截掉等），不補
            skipped_stale += 1
            continue
        updated += 1
    save(data)
    last_days = Counter()
    for company in data["companies"].values():
        monthly = company.get("monthly") or []
        if monthly:
            last_days[_last_day_iso(monthly[-1].get("last_day"))] += 1
    print(f"批量股價完成：更新 {updated}／已覆蓋 {len(data['companies'])} 家"
          f"（來源較舊跳過 {skipped_stale}）；月收盤最後日分布 "
          f"{last_days.most_common(4)}")
    return updated


def refresh_latest_eps(data, index, limit, interval, now):
    """每天：已覆蓋但缺最新一季 EPS 者，逐家只抓該季（Q4 需 Q3 累計，多抓一筆）。"""
    end_year, end_season = latest_expected_quarter(now)
    label = f"{end_season}Q{end_year % 100:02d}"
    todo = [c for c, v in sorted(data["companies"].items())
            if (not v.get("eps") or v["eps"][-1]["quarter"] != label)
            # 興櫃僅申報半年報/年報，Q1/Q3 無財報，跳過免佔佇列名額
            and not (end_season in (1, 3) and v.get("market") == "興櫃")][:limit]
    print(f"EPS 最新季 {label}：缺 {len(todo)} 家（本次上限 {limit}）")
    ok = none_count = failed_count = 0
    for code in todo:
        company = data["companies"][code]
        try:
            row = mops_eps_row(code, end_year - 1911, end_season)
            if row is None:
                none_count += 1  # 尚未申報，保留舊值明天再試
                continue
            if end_season < 4:
                eps = to_float(row[1])
            else:
                row3 = mops_eps_row(code, end_year - 1911, 3)
                cum3 = to_float(row3[5]) if row3 and len(row3) > 5 else None
                if cum3 is None:
                    row2 = mops_eps_row(code, end_year - 1911, 2)
                    cum3 = (to_float(row2[5]) if row2 and len(row2) > 5
                            else to_float(row2[1]) if row2 else None)
                eps = round(to_float(row[1]) - cum3, 2) if cum3 is not None else None
            if eps is None:
                none_count += 1
                continue
            company["eps"] = [e for e in company["eps"] if e["quarter"] != label]
            company["eps"].append({"quarter": label, "eps": eps})
            company["eps"].sort(key=lambda e: (int(e["quarter"][2:]), int(e["quarter"][0])))
            ok += 1
            save(data)
        except Exception as e:  # noqa: BLE001
            failed_count += 1
            print(f"  {code} EPS 更新失敗，保留舊值：{e}", flush=True)
        time.sleep(interval)
    save(data)
    print(f"EPS 更新完成：補上 {ok}、尚未申報 {none_count}、失敗 {failed_count}")
    return ok


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--code", default=None, help="單一家（舊用法）")
    ap.add_argument("--name", default=None)
    ap.add_argument("--codes", default=None, help="逗號分隔多家代號")
    ap.add_argument("--limit", type=int, default=0,
                    help="從 stocks.json 依上市→上櫃→興櫃補未覆蓋的前 N 家")
    ap.add_argument("--years", type=int, default=5, help="河流年數（前端最長 5 年）")
    ap.add_argument("--interval", type=float, default=0.3, help="每筆請求間隔秒數（限流）")
    ap.add_argument("--force", action="store_true", help="已覆蓋也重抓")
    ap.add_argument("--consensus-codes", default=None, help="只更新指定代號的機構共識")
    ap.add_argument("--consensus-daily", action="store_true",
                    help="每天更新：刷新既有共識＋河流覆蓋公司，再補抓缺漏")
    ap.add_argument("--consensus-backfill", type=int, default=200,
                    help="--consensus-daily 每次補抓缺漏家數（預設 200）")
    ap.add_argument("--daily-codes", default=None,
                    help="只補指定代號既有公司的近5年日K（逗號分隔）")
    ap.add_argument("--daily-refresh", action="store_true",
                    help="每天更新：已覆蓋公司日K刷新最近2個月並合併")
    ap.add_argument("--price-daily", action="store_true",
                    help="每天更新：批量最新收盤更新全部已覆蓋公司當月月收盤")
    ap.add_argument("--eps-refresh", type=int, default=0, metavar="N",
                    help="每天更新：補已覆蓋公司最新一季 EPS，最多 N 家")
    ap.add_argument("--workers", type=int, default=4,
                    help="補抓河流並行家數（每家內部逐季循序，預設 4）")
    ap.add_argument("--no-consensus", action="store_true",
                    help="補抓河流時不一併抓機構共識")
    args = ap.parse_args()

    index, stocks = stock_index()
    data = load_existing()
    now = datetime.now(TAIPEI)
    if args.price_daily:
        update_prices_daily(data, now)
        return 0
    if args.eps_refresh:
        refresh_latest_eps(data, index, args.eps_refresh, args.interval, now)
        return 0
    if args.daily_codes or args.daily_refresh:
        if args.daily_codes:
            codes = [c.strip() for c in args.daily_codes.split(",") if c.strip()]
        else:
            codes = sorted(data["companies"].keys())
            print(f"每天日K刷新：已覆蓋 {len(codes)} 家，各抓最近2個月合併")
        ok, failed_count = update_daily(
            data, index, codes, args.interval, now, refresh=args.daily_refresh)
        print(f"日K完成：成功 {ok}、失敗保留舊值 {failed_count}；"
              f"日K總覆蓋 {len(data['meta'].get('daily_coverage') or [])} 家")
        return 0
    if args.consensus_codes or args.consensus_daily:
        if args.consensus_codes:
            codes = [c.strip() for c in args.consensus_codes.split(",") if c.strip()]
        else:
            checked = data.get("consensus_checked") or {}
            order = {"上市": 0, "上櫃": 1, "興櫃": 2}
            ordered = [s["code"] for s in sorted(
                stocks, key=lambda s: (order.get(s["market"], 3), s["code"]))]
            unchecked = [c for c in ordered if c not in checked]
            stale = []
            for c in ordered:
                v = checked.get(c) or {}
                if v.get("status") in ("none", "error"):
                    try:
                        age = (now - datetime.fromisoformat(v["checked_at"])).days
                    except Exception:  # noqa: BLE001
                        age = 99
                    if age >= 7:
                        stale.append(c)
            refresh_ok = [c for c in ordered
                          if (checked.get(c) or {}).get("status") == "ok"]
            codes = unchecked[:args.consensus_backfill] + stale + refresh_ok
            print(f"每天共識更新：補查未查 {min(len(unchecked), args.consensus_backfill)} 家"
                  f"（未查共 {len(unchecked)}）、重查無覆蓋/失敗 {len(stale)} 家、"
                  f"刷新有共識 {len(refresh_ok)} 家")
        ok, none_count, failed_count = update_consensus(
            data, index, codes, max(args.interval, 0.3), now)
        print(f"共識完成：有覆蓋 {ok}、無覆蓋 {none_count}、失敗保留舊值 {failed_count}；"
              f"共識總覆蓋 {len(data.get('consensus') or {})} 家")
        return 0
    if args.codes:
        codes = [c.strip() for c in args.codes.split(",") if c.strip()]
    elif args.limit:
        order = {"上市": 0, "上櫃": 1, "興櫃": 2}
        failed_meta = data["meta"].get("failed") or {}
        def recently_failed(code):
            v = failed_meta.get(code)
            if not isinstance(v, dict):
                return False
            try:
                return (now - datetime.fromisoformat(v["at"])).days < 7
            except Exception:  # noqa: BLE001
                return False
        codes = [s["code"] for s in sorted(stocks, key=lambda s: (order.get(s["market"], 3), s["code"]))
                 if s["code"] not in data["companies"]
                 and not recently_failed(s["code"])][:args.limit]
    else:
        codes = [args.code or "2330"]

    failed = dict(data["meta"].get("failed") or {})
    done = []
    todo = []
    for code in codes:
        if code in data["companies"] and not args.force:
            print(f"{code} 已覆蓋，跳過（--force 可重抓）")
        else:
            todo.append(code)
    print(f"補抓 {len(todo)} 家（並行 {args.workers} 家，邊抓邊寫入）…", flush=True)
    from concurrent.futures import ThreadPoolExecutor, as_completed

    def job(code):
        info = index.get(code, {"name": args.name or code, "market": "上市"})
        return code, info, fetch_company(code, info, args.years, args.interval, now)

    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as ex:
        futures = {ex.submit(job, c): c for c in todo}
        for fut in as_completed(futures):
            code = futures[fut]
            try:
                code, info, company = fut.result()
            except Exception as e:  # noqa: BLE001 逐家記錄、繼續下一家
                failed[code] = {"error": str(e), "at": now.isoformat(timespec="seconds")}
                data["meta"]["failed"] = failed
                save(data)
                print(f"  {code} 失敗：{e}", flush=True)
                continue
            old_cons = (data.get("consensus") or {}).get(code) or \
                (data["companies"].get(code) or {}).get("consensus")
            if old_cons:
                company["consensus"] = old_cons
            data["companies"][code] = company
            failed.pop(code, None)
            data["meta"]["failed"] = failed
            save(data)  # 邊抓邊寫入，中斷不歸零
            done.append(code)
            print(f"  {code} {info.get('name','')} EPS {len(company['eps'])} 季"
                  f"（缺 {company['eps_missing']}）、月收盤 {len(company['monthly'])} 個月；"
                  f"已覆蓋 {len(data['companies'])} 家", flush=True)
            if not args.no_consensus:
                update_consensus(data, index, [code], 0, now)
    print(f"完成 {done}；覆蓋共 {len(data['companies'])} 家；失敗 {list(failed)}")
    print(f"寫入 {OUT}（{os.path.getsize(OUT)} bytes）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
