// 股市DNA Cloudflare Worker：證交所即時報價代理（盤中／13:35-15:00 收盤終價補位）
// 部署：Cloudflare Dashboard → Workers & Pages → stock-dna-quote → Edit code 貼上本檔 → Deploy
// 伺服器秘密（預覽647起，勿寫死在程式碼）：Settings → Variables and Secrets 新增加密變數
//   APP_PIN      = App開啟8位數密碼
//   TOKEN_SECRET = 長隨機字串（簽token用，自己產生、勿外流）
// 驗證：POST /auth {pin} 正確回token（180天）；資料請求帶 Authorization: Bearer <token>，無/錯/過期回403
// 防呆：1) 價格只接受 >0（跌停無委買時 b="0.0000_..." 不會整檔消失）
//       2) 證交所擋 Cloudflare IP／回空／舊日期時，台股改抓鉅亨批次報價（TWS:代號:STOCK，逗號批次）
//          加權指數改抓 Yahoo ^TWII；鉅亨也缺漏才用 Yahoo 逐檔備援
//       3) 回傳每檔 date 與 is_today，前端發現 date 非今日（假日）自動降級盤後、停止輪詢
const CORS = {
  "Access-Control-Allow-Origin": "*",
  "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
  "Access-Control-Allow-Headers": "Content-Type, Authorization, X-SJ-Secret",
};
function timingSafeEqual(a, b) {
  a = String(a || ""); b = String(b || "");
  if (a.length !== b.length) return false;
  let diff = 0;
  for (let i = 0; i < a.length; i++) diff |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return diff === 0;
}
function unauthorized() {
  return new Response(JSON.stringify({ error: "unauthorized" }), {
    status: 403,
    headers: { "Content-Type": "application/json", ...CORS },
  });
}
async function hmacHex(secret, msg) {
  const key = await crypto.subtle.importKey("raw", new TextEncoder().encode(secret),
    { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  const sig = await crypto.subtle.sign("HMAC", key, new TextEncoder().encode(msg));
  return [...new Uint8Array(sig)].map(b => b.toString(16).padStart(2, "0")).join("");
}
async function issueToken(env) {
  const exp = Math.floor(Date.now() / 1000) + 180 * 86400; // 180天，記住這支手機
  const payload = "v1." + exp;
  return payload + "." + await hmacHex(env.TOKEN_SECRET, payload);
}
async function tokenOK(request, env) {
  if (!env || !env.TOKEN_SECRET) return false;
  const auth = request.headers.get("Authorization") || "";
  const token = auth.startsWith("Bearer ") ? auth.slice(7).trim() : "";
  const parts = token.split(".");
  if (parts.length !== 3 || parts[0] !== "v1") return false;
  if (!(Number(parts[1]) * 1000 > Date.now())) return false; // 過期
  return timingSafeEqual(parts[2], await hmacHex(env.TOKEN_SECRET, "v1." + parts[1]));
}
const authAttempts = new Map(); // IP -> {n, until} 密碼錯誤限流
async function handleAuth(request, env) {
  if (!env || !env.APP_PIN || !env.TOKEN_SECRET)
    return json({ error: "server not configured" }, 500, CORS);
  const ip = request.headers.get("CF-Connecting-IP") || "unknown";
  // 預覽658：指數退避限流；若綁定Cloudflare Rate Limiting(env.RATE_LIMITER)跨節點計數優先
  if (env.RATE_LIMITER?.limit) {
    try { const { success } = await env.RATE_LIMITER.limit({ key: ip });
      if (!success) return json({ error: "too many attempts" }, 429, CORS); } catch (e) {}
  }
  const rec = authAttempts.get(ip);
  if (rec && rec.lockUntil > Date.now())
    return json({ error: "too many attempts" }, 429, CORS);
  let pin = "";
  try { pin = String((await request.json())?.pin || ""); } catch (e) {}
  if (!/^\d{8}$/.test(pin) || !timingSafeEqual(pin, env.APP_PIN)) {
    const r = (rec && rec.until > Date.now()) ? rec : { n: 0, until: Date.now() + 600000, lockUntil: 0 };
    r.n++;
    if (r.n >= 5) r.lockUntil = Date.now() + Math.min(3600000, 60000 * Math.pow(2, r.n - 5)); // 5次起1分→2→4…上限1小時
    authAttempts.set(ip, r);
    if (authAttempts.size > 1000) authAttempts.delete(authAttempts.keys().next().value);
    return json({ error: "wrong pin" }, 401, CORS);
  }
  authAttempts.delete(ip);
  return json({ token: await issueToken(env) }, 200, CORS);
}

/* v840 永豐逐筆/五檔：電腦bridge推送、手機讀取，存D1(env.SJ_DB)，推送密碼env.SJ_SECRET */
let _sjTableReady=false;
async function sjTable(env){ if(_sjTableReady)return; await env.SJ_DB.prepare("CREATE TABLE IF NOT EXISTS sj_store(id INTEGER PRIMARY KEY,payload TEXT,updated_at INTEGER)").run(); _sjTableReady=true; }
async function handleSj(request,env,path){
  if(!env.SJ_DB||!env.SJ_SECRET)return json({error:"sj not configured"},500,CORS);
  const secretOK=timingSafeEqual(request.headers.get("X-SJ-Secret")||"",env.SJ_SECRET);
  await sjTable(env);
  if(path==="/sj-push"&&request.method==="POST"){
    if(!secretOK)return unauthorized();
    const body=await request.json().catch(()=>null);
    if(!body||typeof body.data!=="object")return json({error:"bad body"},400,CORS);
    await env.SJ_DB.prepare("INSERT INTO sj_store(id,payload,updated_at) VALUES(1,?,?) ON CONFLICT(id) DO UPDATE SET payload=excluded.payload,updated_at=excluded.updated_at").bind(JSON.stringify(body.data),Date.now()).run();
    return json({ok:true},200,CORS);
  }
  if(path==="/sj-want"&&request.method==="POST"){
    if(!(await tokenOK(request,env)))return unauthorized();
    const body=await request.json().catch(()=>null);
    const codes=[...new Set((body?.codes||[]).map(c=>String(c).toUpperCase()).filter(c=>/^[A-Z0-9]{4,6}$/.test(c)))].slice(0,50);
    await env.SJ_DB.prepare("INSERT INTO sj_store(id,payload,updated_at) VALUES(2,?,?) ON CONFLICT(id) DO UPDATE SET payload=excluded.payload,updated_at=excluded.updated_at").bind(JSON.stringify(codes),Date.now()).run();
    return json({ok:true,codes},200,CORS);
  }
  if(path==="/sj-want"&&request.method==="GET"){
    if(!secretOK)return unauthorized();
    const row=await env.SJ_DB.prepare("SELECT payload,updated_at FROM sj_store WHERE id=2").first();
    return json({codes:row?JSON.parse(row.payload):[],age:row?Date.now()-row.updated_at:null},200,CORS);
  }
  if(path==="/sj"&&request.method==="GET"){
    if(!(await tokenOK(request,env)))return unauthorized();
    const code=(new URL(request.url).searchParams.get("code")||"").toUpperCase();
    const row=await env.SJ_DB.prepare("SELECT payload,updated_at FROM sj_store WHERE id=1").first();
    const data=row?JSON.parse(row.payload):{};
    return json(code?{quote:data[code]||null,age:row?Date.now()-row.updated_at:null}:{quotes:data,age:row?Date.now()-row.updated_at:null},200,CORS); /* v841 */
  }
  return json({error:"method not allowed"},405,CORS);
}
const memCache = new Map(); // Isolate記憶體快取（workers.dev上caches.default不生效）
const inFlight = new Map(); // in-flight請求合併去重
export default {
  async fetch(request, env) {
    if (request.method === "OPTIONS") return new Response(null, { headers: CORS });
    const path = new URL(request.url).pathname;
    if (path === "/auth") {
      if (request.method !== "POST") return json({ error: "method not allowed" }, 405, CORS);
      return handleAuth(request, env);
    }
    if (path.startsWith("/sj")) return handleSj(request, env, path); /* v840 */
    if (request.method !== "GET") return json({ error: "method not allowed" }, 405, CORS); // 預覽658
    if (!(await tokenOK(request, env))) return unauthorized(); // 無token/錯/過期：403，不給快取也不抓上游
    const url = new URL(request.url);
    const key = url.pathname + "?" + [...url.searchParams.entries()]
      .filter(([k]) => k !== "t" && k !== "_" && k !== "key" && k !== "token").sort().map(([k, v]) => k + "=" + v).join("&");
    const ttl = path === "/intl-quotes" ? 45000 /* 預覽740：國際價快取45秒 */
      : url.searchParams.get("scan") === "1" ? 60000
      : url.searchParams.get("jk") === "1" ? 10000 // 預覽663：海外每10秒同步
      : url.searchParams.get("index") === "1" ? 10000 : 10000;
    const hit = memCache.get(key);
    if (hit && Date.now() - hit.at < ttl)
      return new Response(hit.body, { status: hit.status, headers: hit.headers });
    if (inFlight.has(key)) {
      const shared = await inFlight.get(key);
      return new Response(shared.body, { status: shared.status, headers: shared.headers });
    }
    const job = (async () => {
      const res = await handleRequest(request, env);
      const body = await res.text();
      const entry = { body, status: res.status,
        headers: Object.fromEntries(res.headers.entries()), at: Date.now() };
      let cacheable = res.status === 200;
      if (cacheable) { // 錯誤/空回傳不寫快取，避免空資料卡住60秒
        try { const parsed = JSON.parse(body);
          const hasStocks = parsed.stocks && Object.keys(parsed.stocks).length > 0;
          const hasIndices = parsed.indices && Object.keys(parsed.indices).length > 0;
          const hasJk = parsed.jk && Object.keys(parsed.jk).length > 0;
          const hasQuotes = parsed.quotes && Object.keys(parsed.quotes).length > 0;
          const hasAmounts = parsed.amounts && Object.keys(parsed.amounts).length > 0; /* v861：鉅亨金額端點快取10秒(入口ttl預設) */
          if ((!hasStocks && !hasIndices && !hasJk && !hasQuotes && !hasAmounts) || parsed.error || parsed.warnings?.length) cacheable = false; // 部分成功含warnings不快取，缺漏不被卡住
        } catch (e) { cacheable = false; }
      }
      if (cacheable) { memCache.set(key, entry); while (memCache.size > 500) memCache.delete(memCache.keys().next().value); }
      return entry;
    })();
    inFlight.set(key, job);
    try {
      const entry = await job;
      return new Response(entry.body, { status: entry.status, headers: entry.headers });
    } finally { inFlight.delete(key); }
  }
};
async function fetchT(url, opts = {}, ms = 6000) {
  const ctl = new AbortController();
  const timer = setTimeout(() => ctl.abort(), ms);
  try { return await fetch(url, { ...opts, signal: ctl.signal }); }
  finally { clearTimeout(timer); }
}
async function handleRequest(request, env) {
    const corsHeaders = CORS;
    if (request.method === "OPTIONS") return new Response(null, { headers: corsHeaders });
    const url = new URL(request.url);
    // 預覽658：token已在fetch入口驗證，不重複tokenOK
    const exChParam = (url.searchParams.get("ex_ch") || "").trim();
    const codesParam = (url.searchParams.get("codes") || "").trim();
    const scanMode = url.searchParams.get("scan") === "1"; // 全市場掃描不做Yahoo逐檔備援，避免爆subrequest
    if (url.pathname === "/intl-quotes") return intlQuotes(corsHeaders); /* 預覽740 */
    if (url.pathname === "/hist") { const sym=(url.searchParams.get("sym")||"").trim();
      if(!/^[A-Za-z0-9.^=_-]{1,20}$/.test(sym)) return json({error:"bad sym"},400,corsHeaders);
      try{ const r=await fetchT("https://query1.finance.yahoo.com/v8/finance/chart/"+encodeURIComponent(sym)+"?range=7d&interval=1m",{headers:{"User-Agent":"Mozilla/5.0"}},8000);
        return new Response(await r.text(),{status:r.status,headers:{...corsHeaders,"Content-Type":"application/json"}});
      }catch(e){ return json({error:"hist failed"},502,corsHeaders); } }
    if (url.pathname === "/em") { const sec=(url.searchParams.get("secid")||"").trim();
      if(!/^(NQ|YM|ES)$/.test(sec)) return json({error:"bad secid"},400,corsHeaders);
      try{ const r=await fetchT("https://stock2.finance.sina.com.cn/futures/api/jsonp.php/var%20t=/GlobalFuturesService.getGlobalFuturesMinLine?symbol="+sec,{headers:{"User-Agent":"Mozilla/5.0","Referer":"https://finance.sina.com.cn/"}},8000);
        return new Response(await r.text(),{status:r.status,headers:{...corsHeaders,"Content-Type":"application/json"}});
      }catch(e){ return json({error:"em failed"},502,corsHeaders); } }
    if (url.pathname === "/cnyes-amount") return cnyesAmount(corsHeaders); /* v861：鉅亨加權/櫃買金額經Worker，token已在入口驗證、快取10秒 */
    if (url.searchParams.get("index") === "1") return indexQuotes(corsHeaders);
    if (url.searchParams.get("jk") === "1") return jkQuotes(corsHeaders);

    // channels: [{code, market:"TWSE"|"TPEx"}]，同代號可同時查上市與上櫃
    let channels = [];
    if (exChParam) {
      for (const s of exChParam.split("|").map(x => x.trim())) {
        const m = /^(tse|otc)_([A-Za-z0-9]+)\.tw$/.exec(s);
        if (m) channels.push({ code: m[2].toUpperCase(), raw: m[2], market: m[1] === "otc" ? "TPEx" : "TWSE" });
      }
    } else if (codesParam) {
      const codes = [...new Set(codesParam.split(",").map(s => s.trim().toUpperCase())
        .filter(s => /^[A-Z0-9]{4,6}$/.test(s)))];
      for (const code of codes) channels.push({ code, raw: code, market: "TWSE" }, { code, raw: code, market: "TPEx" });
    }
    if (!channels.length)
      return json({ error: "請提供有效參數，例如 ?codes=2330,00878 或 ?ex_ch=tse_2330.tw|otc_8069.tw" }, 400, corsHeaders);
    if (channels.length > 160)
      return json({ error: "單次查詢標的過多（上限 80 檔）" }, 400, corsHeaders);

    const todayTw = taipeiDate(new Date());
    const stocks = {};
    const errors = [];

    // 每 80 筆分批請求證交所即時 API（單批不超過100個ex_ch項目，網址過長再拆）
    const chunks = [];
    for (let i = 0; i < channels.length;) { // 預覽658：while推進索引，每段都檢查1800上限
      let part = channels.slice(i, i + 80);
      while (part.length > 1 && encodeURIComponent(part.map(c => `${c.market === "TPEx" ? "otc" : "tse"}_${c.raw || c.code}.tw`).join("|")).length > 1800)
        part = part.slice(0, Math.ceil(part.length / 2));
      chunks.push(part); i += part.length;
    }
    await Promise.all(chunks.map(async chunk => {
      const exCh = chunk.map(c => `${c.market === "TPEx" ? "otc" : "tse"}_${c.raw || c.code}.tw`).join("|");
      const twseUrl = `https://mis.twse.com.tw/stock/api/getStockInfo.jsp?json=1&delay=0&ex_ch=${encodeURIComponent(exCh)}&_=${Date.now()}`;
      try {
        const resp = await fetchT(twseUrl, { headers: {
          "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
          "Referer": "https://mis.twse.com.tw/stock/fibest.jsp",
          "Accept-Language": "zh-TW,zh;q=0.9",
        }});
        if (!resp.ok) { errors.push(`TWSE HTTP ${resp.status}`); return; }
        const data = await resp.json();
        for (const item of (Array.isArray(data.msgArray) ? data.msgArray : [])) {
          const code = (item.c || "").trim().toUpperCase();
          if (!code) continue;
          const prevClose = parsePositive(item.y);
          const price = parsePositive(item.z) ?? firstBookPrice(item.b)
                     ?? firstBookPrice(item.a) ?? prevClose;
          if (price === null) continue;
          const rawDate = String(item.d || "");
          const tradeDate = rawDate.length === 8
            ? `${rawDate.slice(0,4)}-${rawDate.slice(4,6)}-${rawDate.slice(6,8)}` : rawDate;
          const volumeLots = parseNum(item.v) ?? parseNum(item.m); // 指數無v欄，m為累計成交量(張)
          stocks[code] = {
            name: (item.n || "").trim(),
            market: item.ex === "otc" ? "TPEx" : "TWSE",
            close: price, prev_close: prevClose,
            change: prevClose !== null ? Number((price - prevClose).toFixed(2)) : null,
            open: parsePositive(item.o), high: parsePositive(item.h), low: parsePositive(item.l),
            volume: volumeLots !== null ? Math.round(volumeLots * 1000) : 0,
            bids: bookLevels(item.b, item.g), asks: bookLevels(item.a, item.f),
            last_volume: parseNum(item.tv),
            date: tradeDate, time: item.t || "", is_today: tradeDate === todayTw,
            is_realtime: true, source: "twse-mis",
          };
        }
      } catch (err) { errors.push("TWSE " + String(err.message || err)); }
    }));

    // 鉅亨備援：MIS缺漏或日期非今日（被擋回舊資料）時，批次補抓台股即時（含全市場掃描）
    const needCnyes = [...new Set(channels.filter(c => !stocks[c.code] || !stocks[c.code].is_today).map(c => c.code))];
    for (let i = 0; i < needCnyes.length; i += 80) {
      const part = needCnyes.slice(i, i + 80);
      try {
        const syms = part.map(c => `TWS:${c}:STOCK`).join(",");
        const r = await fetchT(`https://ws.api.cnyes.com/ws/api/v1/quote/quotes/${syms}`,
          { headers: { "User-Agent": "Mozilla/5.0", "Origin": "https://www.cnyes.com" } });
        if (!r.ok) { errors.push(`Cnyes HTTP ${r.status}`); continue; }
        const data = await r.json();
        for (const q of (Array.isArray(data.data) ? data.data : [])) {
          const code = String(q["200010"] || "").trim().toUpperCase();
          const price = parsePositive(q["6"]), prev = parsePositive(q["21"]);
          const ts = Number(q["200007"]) ? new Date(Number(q["200007"]) * 1000) : null;
          if (!code || price === null || !ts) continue;
          const tradeDate = taipeiDate(ts);
          if (stocks[code]?.is_today && tradeDate !== todayTw) continue; // 不用舊資料蓋今日
          const ch = channels.find(c => c.code === code);
          stocks[code] = {
            name: String(q["200009"] || code), market: stocks[code]?.market || ch?.market || "TWSE",
            close: price, prev_close: prev,
            change: parseNum(q["11"]) ?? (prev !== null ? Number((price - prev).toFixed(2)) : null),
            open: parsePositive(q["19"]), high: parsePositive(q["12"]), low: parsePositive(q["13"]),
            volume: Math.round((parseNum(q["200013"]) ?? 0) * 1000),
            bids: stocks[code]?.bids || [], asks: stocks[code]?.asks || [],
            last_volume: stocks[code]?.last_volume ?? null,
            date: tradeDate, time: taipeiTime(ts), is_today: tradeDate === todayTw,
            is_realtime: true, source: "cnyes",
          };
        }
      } catch (err) { errors.push("Cnyes " + String(err.message || err)); }
    }

    // Yahoo 備援：仍缺漏標的每5檔同時補抓（不逐檔排隊）
    const missing = scanMode ? [] : [...new Map(channels.filter(c => !stocks[c.code] || !stocks[c.code].is_today)
      .map(c => [c.code, channels.filter(x => x.code === c.code).map(x => x.market)])).entries()];
    let fallbackBudget = 40; // Yahoo備援總量上限，避免超Cloudflare 50 subrequest
    for (let i = 0; i < missing.length && fallbackBudget > 0; i += 5) {
      await Promise.all(missing.slice(i, i + 5).map(async ([code, markets]) => {
        for (const market of markets) {
          if (fallbackBudget-- <= 0) return;
          try {
            const sym = code + (market === "TPEx" ? ".TWO" : ".TW");
            const r = await fetchT(
              `https://query1.finance.yahoo.com/v8/finance/chart/${encodeURIComponent(sym)}?interval=1m&range=1d`,
              { headers: { "User-Agent": "Mozilla/5.0", "Accept-Language": "zh-TW,zh;q=0.9" } });
            if (!r.ok) continue;
            const meta = (await r.json())?.chart?.result?.[0]?.meta;
            const price = parsePositive(meta?.regularMarketPrice);
            if (!meta || price === null) continue;
            const prevClose = parsePositive(meta.chartPreviousClose ?? meta.previousClose);
            const ts = meta.regularMarketTime ? new Date(meta.regularMarketTime * 1000) : new Date();
            const tradeDate = taipeiDate(ts);
            stocks[code] = {
              name: meta.shortName || meta.longName || code, market,
              close: price, prev_close: prevClose,
              change: prevClose !== null ? Number((price - prevClose).toFixed(2)) : null,
              open: null, high: parsePositive(meta.regularMarketDayHigh),
              low: parsePositive(meta.regularMarketDayLow),
              volume: parseNum(meta.regularMarketVolume) ?? 0,
              date: tradeDate, time: taipeiTime(ts), is_today: tradeDate === todayTw,
              is_realtime: true, source: "yahoo-fallback",
            };
            return;
          } catch (err) { errors.push(`Yahoo ${code} ` + String(err.message || err)); }
        }
      }));
    }

    return json({
      source: "cloudflare-realtime", updated_at: `${todayTw} ${taipeiTime(new Date())}`,
      today: todayTw, count: Object.keys(stocks).length, stocks,
      ...(errors.length ? { warnings: errors } : {}),
    }, 200, corsHeaders);
}


async function cnyesAmount(corsHeaders) { /* v861：只回加權/櫃買累積成交金額，800001=元→億；抓不到回502前端不顯示，不湊假數字 */
  const todayTw = taipeiDate(new Date());
  try {
    const r = await fetchT("https://ws.api.cnyes.com/ws/api/v1/quote/quotes/TWS:TSE01:INDEX,TWS:OTC01:INDEX?column=ALL",
      { headers: { "User-Agent": "Mozilla/5.0", "Origin": "https://www.cnyes.com" } });
    if (!r.ok) return json({ error: "cnyes amount HTTP " + r.status }, 502, corsHeaders);
    const data = await r.json();
    const amounts = {};
    for (const q of (Array.isArray(data?.data) ? data.data : [])) {
      const key = { TSE01: "taiex", OTC01: "otc" }[String(q["200010"] || "").trim().toUpperCase()];
      const amt = parsePositive(q["800001"]); // 累積成交金額(元)
      const ts = Number(q["200007"]) ? new Date(Number(q["200007"]) * 1000) : null;
      if (!key || amt === null || !ts) continue;
      amounts[key] = { amountYi: amt / 1e8, date: taipeiDate(ts), time: taipeiTime(ts), source: "cnyes-worker" };
    }
    if (!Object.keys(amounts).length) return json({ error: "cnyes amount empty" }, 502, corsHeaders);
    return json({ amounts, today: todayTw }, 200, corsHeaders);
  } catch (err) { return json({ error: "cnyes amount " + String(err.message || err) }, 502, corsHeaders); }
}
async function indexQuotes(corsHeaders) {
  const todayTw = taipeiDate(new Date());
  const indices = {};
  const errors = [];
  try {
    const exCh = "tse_t00.tw|otc_o00.tw";
    const r = await fetchT(`https://mis.twse.com.tw/stock/api/getStockInfo.jsp?json=1&delay=0&ex_ch=${encodeURIComponent(exCh)}&_=${Date.now()}`, {
      headers: { "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        "Referer": "https://mis.twse.com.tw/stock/fibest.jsp", "Accept-Language": "zh-TW,zh;q=0.9" } });
    const data = await r.json();
    for (const item of (Array.isArray(data.msgArray) ? data.msgArray : [])) {
      const key = item.c === "t00" ? "taiex" : item.c === "o00" ? "otc" : null;
      const price = parsePositive(item.z), prev = parsePositive(item.y);
      if (!key || price === null) continue;
      const rawDate = String(item.d || "");
      const tradeDate = rawDate.length === 8 ? `${rawDate.slice(0,4)}-${rawDate.slice(4,6)}-${rawDate.slice(6,8)}` : rawDate;
      const lots = parseNum(item.m);
      indices[key] = { close: price, prev_close: prev,
        change: prev !== null ? Number((price - prev).toFixed(2)) : null,
        open: parsePositive(item.o), high: parsePositive(item.h), low: parsePositive(item.l),
        volume: lots !== null ? Math.round(lots * 1000) : 0,
        date: tradeDate, time: item.t || "", is_today: tradeDate === todayTw, source: "twse-mis" };
    }
  } catch (err) { errors.push("TWSE index " + String(err.message || err)); }
  if (!indices.taiex?.is_today) try { // 加權：MIS被擋/舊日期改Yahoo ^TWII
    const r = await fetchT("https://query1.finance.yahoo.com/v8/finance/chart/%5ETWII?interval=1m&range=1d",
      { headers: { "User-Agent": "Mozilla/5.0", "Accept-Language": "zh-TW,zh;q=0.9" } });
    const result = (await r.json())?.chart?.result?.[0], meta = result?.meta;
    const price = parsePositive(meta?.regularMarketPrice), prev = parsePositive(meta?.chartPreviousClose ?? meta?.previousClose);
    const ts = meta?.regularMarketTime ? new Date(meta.regularMarketTime * 1000) : null;
    if (price !== null && ts && taipeiDate(ts) === todayTw) {
      const quotes = result?.indicators?.quote?.[0] || {};
      const first = (quotes.open || []).find(v => parsePositive(v) !== null);
      indices.taiex = { close: price, prev_close: prev,
        change: prev !== null ? Number((price - prev).toFixed(2)) : null,
        open: parsePositive(first), high: parsePositive(meta.regularMarketDayHigh),
        low: parsePositive(meta.regularMarketDayLow),
        volume: Math.round(parseNum(meta.regularMarketVolume) ?? 0),
        date: todayTw, time: taipeiTime(ts), is_today: true, source: "yahoo-twii" };
    }
  } catch (err) { errors.push("TWII " + String(err.message || err)); }
  try { // 台指期：鉅亨公開報價（期交所MIS擋Cloudflare），只採用今日日盤時段報價
    const r = await fetchT("https://ws.api.cnyes.com/ws/api/v1/quote/quotes/TWF:TXF:FUTURES",
      { headers: { "User-Agent": "Mozilla/5.0", "Origin": "https://www.cnyes.com" } });
    const q = (await r.json())?.data?.[0];
    const price = parsePositive(q?.["6"]), prev = parsePositive(q?.["21"]);
    const ts = Number(q?.["200007"]) ? new Date(Number(q["200007"]) * 1000) : null;
    if (price !== null && ts) {
      const tradeDate = taipeiDate(ts), time = taipeiTime(ts);
      const mins = Number(time.slice(0,2)) * 60 + Number(time.slice(3,5));
      if (tradeDate === todayTw && ((mins >= 525 && mins <= 825) || mins >= 900 || mins < 300)) { // 預覽742夜盤
        indices.tx = { close: price, prev_close: prev,
          change: parseNum(q["11"]) ?? (prev !== null ? Number((price - prev).toFixed(2)) : null),
          open: parsePositive(q["19"]), high: parsePositive(q["12"]), low: parsePositive(q["13"]),
          volume: Math.round((parseNum(q["200013"]) ?? 0) * 1000),
          date: tradeDate, time, is_today: true, source: "cnyes-txf" };
      }
    }
  } catch (err) { errors.push("TXF " + String(err.message || err)); }
  try { // 小那斯達克NQ：Yahoo Finance免費報價，CME資料延遲約10分鐘
    const r = await fetchT("https://query1.finance.yahoo.com/v8/finance/chart/NQ%3DF?interval=1m&range=2d",
      { headers: { "User-Agent": "Mozilla/5.0", "Accept-Language": "zh-TW,zh;q=0.9" } });
    const result = (await r.json())?.chart?.result?.[0], meta = result?.meta;
    const price = parsePositive(meta?.regularMarketPrice);
    if (meta && price !== null) {
      const prev = parsePositive(meta.chartPreviousClose ?? meta.previousClose);
      const ts = meta.regularMarketTime ? new Date(meta.regularMarketTime * 1000) : new Date();
      const quotes = result?.indicators?.quote?.[0] || {};
      const first = (quotes.open || []).find(v => parsePositive(v) !== null);
      const vol = (quotes.volume || []).filter(v => Number.isFinite(v)).reduce((a,v)=>a+v,0);
      indices.nq = { close: price, prev_close: prev,
        change: prev !== null ? Number((price - prev).toFixed(2)) : null,
        open: parsePositive(first), high: parsePositive(meta.regularMarketDayHigh),
        low: parsePositive(meta.regularMarketDayLow),
        volume: Math.round(parseNum(meta.regularMarketVolume) ?? vol),
        date: taipeiDate(ts), time: taipeiTime(ts), is_today: taipeiDate(ts) === todayTw,
        delayed_minutes: 10, source: "yahoo-nq-delayed", series: yahooSeries(result) }; // 預覽662
    }
  } catch (err) { errors.push("NQ " + String(err.message || err)); }
  return json({ source: "cloudflare-realtime", updated_at: `${todayTw} ${taipeiTime(new Date())}`,
    today: todayTw, indices, ...(errors.length ? { warnings: errors } : {}) }, 200, corsHeaders);
}

function yahooSeries(result) { // 預覽662：Yahoo 1分K歷史[[ts秒,close,vol]...]，供前端補齊走勢
  const ts = result?.timestamp || [], q = result?.indicators?.quote?.[0] || {}, out = [];
  for (let i = 0; i < ts.length; i++) {
    const c = parsePositive(q.close?.[i]);
    if (c !== null && Number.isFinite(ts[i])) out.push([ts[i], c, Math.max(0, parseNum(q.volume?.[i]) ?? 0)]);
  }
  return out;
}
async function jkQuotes(corsHeaders) { // 日韓早盤：Yahoo延遲報價（7檔並行）
  const syms = [["ym","YM=F"],["es","ES=F"],["nikkei","^N225"],["kospi","^KS11"],["sse","000001.SS"],["szse","399001.SZ"],["hsi","^HSI"]];
  const out = {}, errors = [];
  await Promise.all(syms.map(async ([key, sym]) => {
    try {
      const r = await fetchT(`https://query1.finance.yahoo.com/v8/finance/chart/${encodeURIComponent(sym)}?interval=1m&range=2d`,
        { headers: { "User-Agent": "Mozilla/5.0", "Accept-Language": "zh-TW,zh;q=0.9" } });
      if (!r.ok) { errors.push(key + " HTTP " + r.status); return; }
      const result = (await r.json())?.chart?.result?.[0], meta = result?.meta;
      const price = parsePositive(meta?.regularMarketPrice);
      const prev = parsePositive(meta?.chartPreviousClose ?? meta?.previousClose);
      if (price !== null && prev !== null) {
        const ts = meta.regularMarketTime ? new Date(meta.regularMarketTime * 1000) : new Date();
        out[key] = { close: price, prev_close: prev,
          change_pct: Number(((price / prev - 1) * 100).toFixed(2)),
          date: taipeiDate(ts), time: taipeiTime(ts), source: "yahoo-jk",
          series: yahooSeries(result) }; // 預覽662：歷史分時
      }
    } catch (err) { errors.push(key + " " + String(err.message || err)); }
  }));
  return json({ source: "cloudflare-realtime", jk: out,
    ...(errors.length ? { warnings: errors } : {}) }, 200, corsHeaders);
}


/* 預覽740 AS版：國際財經當天K即時價。只追加路由，不改/auth、token與既有報價。
   Symbol與fetch_global.py歷史K同口徑；dateStr用市場時區，不用台灣日期硬算。 */
async function intlQuotes(corsHeaders) {
  const syms = [
    ["usVix","^VIX"],["dxy","DX-Y.NYB"],["twd","TWD=X"],["btc","BTC-USD"],
    ["gold","GC=F"],["oil","CL=F"],["copper","HG=F"],
    ["nikkei","^N225"],["kospi","^KS11"],["sse","000001.SS"],["szse","399001.SZ"],["hsi","^HSI"],
    ["dji","^DJI"],["ixic","^IXIC"],["gspc","^GSPC"],["sox","^SOX"],
    ["ewt","EWT"],["tsmAdr","TSM"],["hyg","HYG"],["lqd","LQD"], /* 預覽741領先指標 */
    ["y3m","^IRX"],["y10","^TNX"],["y30","^TYX"],
  ];
  const quotes = {}, errors = [];
  const jobs = syms.map(async ([key, sym]) => {
    try {
      const r = await fetchT(
        `https://query1.finance.yahoo.com/v8/finance/chart/${encodeURIComponent(sym)}?range=5d&interval=1d`,
        { headers: { "User-Agent": "Mozilla/5.0", "Accept-Language": "zh-TW,zh;q=0.9" } }, 4000);
      if (!r.ok) { errors.push(key + " HTTP " + r.status); return; }
      const result = (await r.json())?.chart?.result?.[0], meta = result?.meta;
      const price = parsePositive(meta?.regularMarketPrice);
      const tsArr = result?.timestamp || [], q = result?.indicators?.quote?.[0] || {};
      let i = tsArr.length - 1;
      while (i >= 0 && parsePositive(q.close?.[i]) === null) i--;
      if (!meta || price === null || i < 0) { errors.push(key + " no price"); return; }
      const offset = Number(meta.gmtoffset) || 0;
      const dateStr = new Date((tsArr[i] + offset) * 1000).toISOString().slice(0, 10);
      quotes[key] = {
        price,
        open: parsePositive(q.open?.[i]),
        high: parsePositive(meta.regularMarketDayHigh) ?? parsePositive(q.high?.[i]),
        low: parsePositive(meta.regularMarketDayLow) ?? parsePositive(q.low?.[i]),
        prevClose: parsePositive(meta.chartPreviousClose ?? meta.previousClose),
        vol: parseNum(q.volume?.[i]) ?? parseNum(meta.regularMarketVolume) ?? 0,
        dateStr,
        marketTime: meta.regularMarketTime || tsArr[i],
        timezone: meta.exchangeTimezoneName || null,
        source: "yahoo-intl",
      };
    } catch (err) { errors.push(key + " " + String(err.message || err)); }
  });
  // 台灣VIX對齊歷史來源：期交所當月盤中檔；抓不到就缺項，不造假
  jobs.push((async () => {
    try {
      const today = taipeiDate(new Date());
      const r = await fetchT(
        `https://www.taifex.com.tw/cht/7/getVixData?filesname=${today.replace(/-/g, "")}`,
        { headers: { "User-Agent": "Mozilla/5.0", "Accept-Language": "zh-TW,zh;q=0.9" } }, 4000);
      if (!r.ok) { errors.push("twVix HTTP " + r.status); return; }
      const text = new TextDecoder("big5").decode(await r.arrayBuffer());
      const vals = [];
      for (const line of text.split(/\r?\n/)) {
        const parts = line.trim().split(/\s+/);
        if (parts.length >= 3 && parts[0] === today.replace(/-/g, "") && /^\d+$/.test(parts[1])) {
          const v = parsePositive(parts[parts.length - 1]);
          if (v !== null) vals.push(v);
        }
      }
      if (!vals.length) { errors.push("twVix no data"); return; }
      quotes.twVix = { price: vals[vals.length - 1], open: vals[0],
        high: Math.max(...vals), low: Math.min(...vals), vol: 0,
        dateStr: today, timezone: "Asia/Taipei", source: "taifex-vix" };
    } catch (err) { errors.push("twVix " + String(err.message || err)); }
  })());
  await Promise.allSettled(jobs);
  return json({ source: "cloudflare-intl", quotes,
    ...(errors.length ? { warnings: errors } : {}) }, 200, corsHeaders);
}

function bookLevels(prices, volumes) {
  const ps = String(prices || "").split("_"), vs = String(volumes || "").split("_");
  return ps.map((p,i)=>({price:parsePositive(p),volume:parseNum(vs[i]) ?? 0}))
    .filter(x=>x.price !== null).slice(0,5);
}
function parseNum(val) {
  if (val === undefined || val === null) return null;
  const s = String(val).replace(/,/g, "").trim();
  if (!s || s === "-" || s === "--") return null;
  const n = Number(s);
  return Number.isFinite(n) ? n : null;
}
function parsePositive(val) { const n = parseNum(val); return n !== null && n > 0 ? n : null; }
function firstBookPrice(bookStr) {
  if (!bookStr || bookStr === "-") return null;
  return parsePositive(String(bookStr).split("_")[0]);
}
function taipeiParts(d) {
  return new Intl.DateTimeFormat("sv-SE", { timeZone: "Asia/Taipei", year: "numeric",
    month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit",
    hourCycle: "h23" }).format(d); // YYYY-MM-DD HH:MM:SS（預覽658：午夜不輸出24:xx）
}
function taipeiDate(d) { return taipeiParts(d).slice(0, 10); }
function taipeiTime(d) { return taipeiParts(d).slice(11); }
function json(body, status, extraHeaders = {}) {
  return new Response(JSON.stringify(body), { status, headers: {
    "Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store", ...extraHeaders } });
}
