#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
股市DNA 自動 AI 審碼（GitHub Actions 執行）

- 只用 Python 標準函式庫（urllib.request / subprocess / json / os），免 pip install。
- 取得本次 commit 的 git diff（BEFORE_SHA..AFTER_SHA；手動觸發或抓不到時
  退回 HEAD~1..HEAD），只納入程式碼檔案：index.html、service-worker.js、
  scripts/、.github/workflows/；嚴格排除 data/ 與預覽 HTML 檔
  （路徑白名單以外的一律不進 diff）。
- 單行超過 2,000 字元的長行（壓縮資料/base64）整行省略；
  整體 diff 超過 60,000 字元安全截斷；無程式碼變動直接 exit 0。
- 呼叫 Gemini API：金鑰只放 HTTP Header（x-goog-api-key），
  絕不放網址參數、絕不印在 log。
- 免費模型備援：優先 gemini-3.5-flash；遇 HTTP 429/404/503 自動改用
  gemini-3.5-flash-lite 重試一次，結果開頭註明使用的模型。
- 審查結果用 GITHUB_TOKEN 貼到標題「[AI 審碼] 股市DNA 自動審查紀錄」
  的開放 Issue（沒有就自動建立）成為新留言，含 commit 短碼與台北時間。
"""

import json
import os
import subprocess
import urllib.error
import urllib.request

# 只審這些路徑（白名單）：data/ 與預覽 HTML 不在其中，自動排除
CODE_PATHS = ["index.html", "service-worker.js", "scripts", ".github/workflows", "cloudflare-worker", ":(glob)fetch_*.py"]

MAX_LINE_CHARS = 2000      # 單行超過此長度整行省略
MAX_DIFF_CHARS = 60000     # 整體 diff 上限，超過安全截斷
MAX_COMMENT_CHARS = 60000  # Issue 留言上限（GitHub 上限 65536，留緩衝）

PRIMARY_MODEL = "gemini-3.5-flash"
FALLBACK_MODEL = "gemini-3.5-flash-lite"
FALLBACK_HTTP_CODES = (429, 404, 503)

ISSUE_TITLE = "[AI 審碼] 股市DNA 自動審查紀錄"


def log(msg):
    print(msg, flush=True)


def fail(msg):
    log("錯誤：" + msg)
    raise SystemExit(1)


def is_valid_sha(value):
    """GitHub 傳入的 SHA 應為 7~40 位十六進位；全 0 代表無前一版（首次 push）。"""
    if not value:
        return False
    value = value.strip()
    if len(value) < 7 or len(value) > 40:
        return False
    if set(value) == {"0"}:
        return False
    return all(c in "0123456789abcdefABCDEF" for c in value)


def git_diff(before, after):
    """回傳 diff 文字；git 失敗回傳 None（呼叫端再退回備援範圍）。"""
    cmd = ["git", "diff", "--unified=3", before, after, "--"] + CODE_PATHS
    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True, timeout=120
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        log("git diff 執行失敗（%s..%s）：%s" % (before, after, exc))
        return None
    if result.returncode != 0:
        log("git diff 失敗（%s..%s）：%s"
            % (before, after, (result.stderr or "").strip()[:500]))
        return None
    return result.stdout


def get_diff():
    """依序嘗試 BEFORE_SHA..AFTER_SHA、HEAD~1..HEAD；都抓不到回傳空字串。"""
    before = os.environ.get("BEFORE_SHA", "").strip()
    after = os.environ.get("AFTER_SHA", "").strip()

    ranges = []
    if is_valid_sha(before) and is_valid_sha(after) and before != after:
        ranges.append((before, after))
    ranges.append(("HEAD~1", "HEAD"))

    seen = set()
    for rng in ranges:
        if rng in seen:
            continue
        seen.add(rng)
        diff = git_diff(rng[0], rng[1])
        if diff is not None:
            log("diff 範圍：%s..%s（原始 %d 字元）" % (rng[0], rng[1], len(diff)))
            return diff
    return ""


def clean_diff(diff):
    """省略超長行；整體超過上限安全截斷。回傳（清理後 diff, 是否截斷）。"""
    lines = []
    omitted = 0
    for line in diff.splitlines():
        if len(line) > MAX_LINE_CHARS:
            omitted += 1
            lines.append("[超長行已省略：原長 %d 字元]" % len(line))
        else:
            lines.append(line)
    if omitted:
        log("已省略 %d 行超長行（單行 > %d 字元）" % (omitted, MAX_LINE_CHARS))

    cleaned = "\n".join(lines)
    truncated = False
    if len(cleaned) > MAX_DIFF_CHARS:
        cleaned = cleaned[:MAX_DIFF_CHARS]
        truncated = True
        log("diff 超過 %d 字元，已安全截斷" % MAX_DIFF_CHARS)
    return cleaned, truncated


def taipei_now():
    """台北時間字串（用系統 date + TZ，避免額外相依）。"""
    try:
        env = dict(os.environ)
        env["TZ"] = "Asia/Taipei"
        result = subprocess.run(
            ["date", "+%Y-%m-%d %H:%M:%S"],
            capture_output=True, text=True, timeout=10, env=env,
        )
        if result.returncode == 0 and result.stdout.strip():
            return result.stdout.strip() + "（台北時間）"
    except (OSError, subprocess.TimeoutExpired):
        pass
    return "（時間取得失敗）"


def commit_short():
    after = os.environ.get("AFTER_SHA", "").strip()
    if is_valid_sha(after):
        return after[:7]
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            capture_output=True, text=True, timeout=10,
        )
        if result.returncode == 0 and result.stdout.strip():
            return result.stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        pass
    return "unknown"


def build_prompt(diff, truncated):
    note = "（注意：diff 過長已被截斷，請就可見部分審查）\n" if truncated else ""
    return (
        "你是資深程式碼審查員，審查「股市DNA」台股資訊 App 的本次程式碼變更。\n"
        "這個 App 是單檔 index.html（內嵌 JS/CSS）+ service-worker.js，"
        "部署在 GitHub Pages，手機（Android WebView/瀏覽器）使用，"
        "含 K 線圖、盤中即時報價（Cloudflare Worker 輪詢）、"
        "GitHub Actions 排程抓台股資料。\n"
        "請只根據下方 diff 審查，不要臆測 diff 以外看不到的程式碼；"
        "沒有問題的項目就明說「無」。\n"
        "請以繁體中文輸出，依序包含以下四段：\n"
        "1. 本次改動摘要：改了哪些檔案、做了什麼。\n"
        "2. 高優先 Bug：語法錯誤、邏輯錯誤、手機觸控問題、K 線圖繪製風險、"
        "盤中即時輪詢風險、排程（workflow）風險；每項指出檔案與原因，"
        "沒有就寫「無」。\n"
        "3. 中優先建議：可改善但不急的項目；沒有就寫「無」。\n"
        "4. 結論：只能是「驗收通過」或「建議修正」，並用一句話說明理由。\n"
        + note
        + "\n===== git diff 開始 =====\n"
        + diff
        + "\n===== git diff 結束 =====\n"
    )


def call_gemini(model, api_key, prompt):
    """
    呼叫 Gemini generateContent。
    成功回傳審查文字；HTTP 錯誤丟出 urllib.error.HTTPError 給呼叫端判斷備援。
    金鑰只放 x-goog-api-key header，不進網址、不進 log。
    """
    url = ("https://generativelanguage.googleapis.com/v1beta/models/"
           + model + ":generateContent")
    body = json.dumps({
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.2},
    }).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "x-goog-api-key": api_key,
        },
    )
    with urllib.request.urlopen(request, timeout=180) as response:
        payload = json.loads(response.read().decode("utf-8"))

    candidates = payload.get("candidates") or []
    if not candidates:
        fail("Gemini 回傳無 candidates（可能被安全過濾）：%s"
             % json.dumps(payload, ensure_ascii=False)[:500])
    parts = ((candidates[0].get("content") or {}).get("parts")) or []
    text = "".join(part.get("text", "") for part in parts).strip()
    if not text:
        fail("Gemini 回傳內容為空：%s"
             % json.dumps(payload, ensure_ascii=False)[:500])
    return text


def review_with_fallback(api_key, prompt):
    """優先主模型；429/404/503 改備援模型重試一次。回傳（模型, 審查文字）。"""
    try:
        return PRIMARY_MODEL, call_gemini(PRIMARY_MODEL, api_key, prompt)
    except urllib.error.HTTPError as exc:
        if exc.code not in FALLBACK_HTTP_CODES:
            detail = ""
            try:
                detail = exc.read().decode("utf-8", "replace")[:500]
            except Exception:
                pass
            fail("Gemini API 失敗（HTTP %d）：%s" % (exc.code, detail))
        log("主模型 %s 回 HTTP %d，改用備援模型 %s 重試"
            % (PRIMARY_MODEL, exc.code, FALLBACK_MODEL))
    except urllib.error.URLError as exc:
        fail("Gemini API 連線失敗：%s" % exc.reason)

    try:
        return FALLBACK_MODEL, call_gemini(FALLBACK_MODEL, api_key, prompt)
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", "replace")[:500]
        except Exception:
            pass
        fail("備援模型 %s 也失敗（HTTP %d）：%s" % (FALLBACK_MODEL, exc.code, detail))
    except urllib.error.URLError as exc:
        fail("備援模型連線失敗：%s" % exc.reason)


def github_api(method, path, token, body=None):
    """呼叫 GitHub REST API，回傳解析後 JSON。"""
    url = "https://api.github.com" + path
    data = None
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": "Bearer " + token,
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "stock-dna-ai-review",
    }
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            raw = response.read().decode("utf-8")
            return json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", "replace")[:500]
        except Exception:
            pass
        fail("GitHub API 失敗（%s %s，HTTP %d）：%s" % (method, path, exc.code, detail))
    except urllib.error.URLError as exc:
        fail("GitHub API 連線失敗（%s %s）：%s" % (method, path, exc.reason))


def find_or_create_issue(repo, token):
    """找標題相符的開放 Issue（排除 PR），沒有就建立。回傳 Issue dict。"""
    page = 1
    while True:
        issues = github_api(
            "GET",
            "/repos/%s/issues?state=open&per_page=100&page=%d" % (repo, page),
            token,
        )
        if not isinstance(issues, list) or not issues:
            break
        for issue in issues:
            if "pull_request" in issue:
                continue
            if issue.get("title") == ISSUE_TITLE:
                log("找到既有審查 Issue #%s" % issue.get("number"))
                return issue
        if len(issues) < 100:
            break
        page += 1

    log("尚無審查 Issue，自動建立")
    return github_api("POST", "/repos/%s/issues" % repo, token, {
        "title": ISSUE_TITLE,
        "body": ("此 Issue 由 GitHub Actions「自動 AI 審碼」自動建立，\n"
                 "每次程式碼 push 到 main 後，Gemini 審查結果會留言在此。\n"
                 "請勿關閉；關閉後下次審查會自動再建立一個。"),
    })


def main():
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    repo = os.environ.get("GITHUB_REPOSITORY", "").strip()

    # 先檢查必要環境變數，避免白白消耗 Gemini 額度後才發現貼不了留言
    if not api_key:
        fail("缺少 GEMINI_API_KEY（請到 repo Settings > Secrets and variables "
             "> Actions 新增 GEMINI_API_KEY）")
    if not token:
        fail("缺少 GITHUB_TOKEN")
    if not repo or "/" not in repo:
        fail("缺少或格式錯誤的 GITHUB_REPOSITORY：%r" % repo)

    diff, truncated = clean_diff(get_diff())
    if not diff.strip():
        log("本次無程式碼變動（index.html / service-worker.js / scripts/ / "
            ".github/workflows/），略過 AI 審碼。")
        return

    model, review = review_with_fallback(api_key, build_prompt(diff, truncated))
    log("Gemini 審查完成（模型：%s，%d 字元）" % (model, len(review)))

    comment = (
        "## AI 審碼：commit `%s`\n\n"
        "- 時間：%s\n"
        "- 使用模型：%s\n\n"
        "%s\n"
        % (commit_short(), taipei_now(), model, review)
    )
    if len(comment) > MAX_COMMENT_CHARS:
        comment = comment[:MAX_COMMENT_CHARS] + "\n\n（留言過長，已截斷）"

    issue = find_or_create_issue(repo, token)
    number = issue.get("number")
    if not number:
        fail("取得 Issue 編號失敗：%s"
             % json.dumps(issue, ensure_ascii=False)[:500])

    posted = github_api(
        "POST", "/repos/%s/issues/%s/comments" % (repo, number), token,
        {"body": comment},
    )
    log("審查結果已留言到 Issue #%s：%s"
        % (number, posted.get("html_url") or issue.get("html_url") or ""))


if __name__ == "__main__":
    main()
