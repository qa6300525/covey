"""What agy's failures mean in Covey's failure codes (``error_code``, ``outcome``), and what a failed turn says of
them: its title's words, agy's own words and a spent quota's reset (``failed_turn``).

``error_code`` reads agy's table of core/failure_rules.py (``CODES``); a spent quota's reset is core/limit_reset.py
``reset_after``'s, read by backends/agy/runtime.py itself."""
from __future__ import annotations

import dataclasses
import re

from covey.backends.agy import accounts
from covey.core.failure import said_of
from covey.core.failure_rules import Rules, rule
from covey.core.limit_reset import remaining_words
from covey.core.process import device_of
from covey.core.providers import provider_of
from covey.core.quota_hold import clock
from covey.core.result import MAX_REPLY_BYTES
from covey.core.text import cut_middle, redact

STDERR_LINES = 40
NOT_LOGGED_IN = ("Antigravity 还没有登录：在运行机器人的账号下执行一次 agy，选 Google OAuth 登录"
                 "（远程机器上打开它给的链接、把授权码贴回终端），再重试本轮。")
# What agy's error says when the turn failed for the account, not the task (its own words, matched loosely; "sign in"
# and "log in" as words of their own: "assigning tool ids" or "catalog index" is no login).
AUTH_RE = re.compile(r"authenticat|\bsign(ed)? ?in|\blog(ged)? ?in|unauthori[sz]ed|\b401\b|credential", re.I)
# agy's own login-expired / unauthenticated error markers, safe to classify even after a conversation has a ``sid``
# without misclassifying a child tool's stderr (e.g. "error: git credential helper failed: authentication required").
AGY_AUTH_CODES = re.compile(r"\bUNAUTHENTICATED\b|\(code 401\)")
AGY_AUTH_RE = re.compile(
    r"\brun\s+['\"]?agy(?:\s+login)?['\"]?\s+to\s+(?:log|sign)\s*in\b|"
    r"\bnot\s+(?:logged|signed)\s+in(?:to)?\s+antigravity\b|"
    r"\bantigravity\b[^\n]{0,80}(?:not\s+(?:logged|signed)\s+in|unauthenticated|"
    r"authentication\s+(?:required|failed|expired)|(?:token|session|login)\s+expired)|"
    r"\bauthentication\s+failed\s+or\s+timed\s+out\b|"
    r"\binvalid_grant\b|"
    r"\boauth2?\b[^\n]{0,80}\b(?:expired|invalid|revoked)\b",
    re.I,
)
LIMIT_RE = re.compile(
    r"\b429\b|rate.?limit|resource.?exhausted|too many requests|(?:model[_ ])?capacity[_ ]exhausted|no capacity available",
    re.I,
)
QUOTA_RE = re.compile(
    r"quota|credits?\b.*(exhausted|insufficient|out)|out of credits|usage limit|exhausted your capacity",
    re.I,
)
# A quota that comes back by itself, as Google words one ("Your quota will reset after 2h31m10s", "… per minute", "model
# … is out of quota until <time>"), or a gateway's quota of tokens or requests a minute (Ark through AGY_LLM_GATEWAY_URL:
# "429: TPM quota exhausted. No spare capacity…", 7 turns failed for good on it 11-30 to 12-01, T1167): a limit,
# retried like one, not a spent one.
WINDOW_RE = re.compile(r"\b(?:reset|refresh)\w*\s+(?:after|in|at|on)\b|\btry again (?:in|after|at)\b|"
                       r"\bretry (?:after|in)\b|per minute|\buntil\s+\d|\b[TR]PM\b", re.I)
# A passing server fault: Google's status names as agy prints them ("UNAVAILABLE (code 503): …"; upper case only, so
# "internal" in a sentence is none), and the words of an overload or a dropped connection (agy's own "There was a
# network issue connecting to the server, please try again." among them).
FAULT_CODES = re.compile(r"\b(?:UNAVAILABLE|INTERNAL|DEADLINE_EXCEEDED)\b|\(code 50[0234]\)")
# "stream error" as a word of its own: a gateway's "Upstream error (400): … Unsupported mime_type 'video/mp4'" is its
# upstream refusing the request, which a retry sends again as it was (2026-12-11, retried as a fault).
FAULT_RE = re.compile(r"\b50[0234] (?:internal|bad gateway|service unavailable|gateway time-?out)|overloaded|"
                      r"high demand|temporarily unavailable|service unavailable|connection reset|\beconnreset\b|"
                      r"broken pipe|unexpected eof|\bgoaway\b|i/o timeout|tls handshake timeout|deadline exceeded|"
                      r"\bstream (?:error|closed|disconnected|ended)|network (?:issue|error)", re.I)
# A safety block (Gemini's finish reasons and policy words, OpenAI's policy_violation codes for the GPT models): never a
# limit or a fault, whatever else the error says. A violation is a policy's or terms' ("violates Google's Generative AI
# Prohibited Use Policy", "violates the Gemini API Additional Terms of Service"), not a protocol's.
POLICY_RE = re.compile(
    r"\bsafety\b|prohibited.?(?:content|use)|blocklist|recitation|\bspii\b|"
    r"(?:policy|safety|content|terms|guideline)s?[\s_]+violat|"
    r"violat\w*\s+(?:[\w'’-]+\s+){0,6}?(?:polic|terms|guideline)|"
    r"usage polic|content polic|acceptable use|flagged",
    re.I,
)
# Google's NOT_FOUND once the conversation is under way (agy 1.5.27, 2026-12-09: "NOT_FOUND (code 404): Requested entity was
# not found." 3 to 5 tool steps into four turns of gemini-4-neon, its AGY_ERROR saying retryable false; each one run again went
# through): a passing fault of its server, retried as one (``outcome``). Before the conversation began it may be the account's
# or the model's, and stays what the turn said.
LOST_MIDWAY_RE = re.compile(r"\bNOT_FOUND\b|\(code 404\)")
# Google's INVALID_ARGUMENT that names no reason, once the conversation is under way (agy 1.5.30, 2026-12-12: the fifth
# model request of a lead's turn, its answer already streaming, ended "INVALID_ARGUMENT (code 400): Request contains an
# invalid argument." and no more; the same history had gone through four times that turn, and 161 requests as large in
# two days). One request lost as to a NOT_FOUND: the turn goes on once in the same conversation (``lost_midway``). Only
# the sentence alone, where agy ends it: its ``error:`` line (which may add "(response may be truncated)"), its AGY_ERROR's
# short_error, its result's error. A 400 that names its reason (a tool's schema, a context over the window, a region,
# a file type a gateway refuses) would fail again as it is, and stays what the turn said.
BARE_400_RE = re.compile(r"\bINVALID_ARGUMENT \(code 400\): Request contains an invalid argument\."
                         r"(?=[ \t]*(?:\(response may be truncated\))?[ \t]*(?:$|\"))", re.M)
CODE_400_RE = re.compile(r"\(code 400\)")  # Every 400 agy says in Google's words, a bare one or not.
# Which request a lost one was (``lost_midway``), as backends/agy/words.py LOST_WHAT says it.
NOT_FOUND, BARE_400 = "not_found", "bare_400"
# agy's AGY_ERROR line names the request that failed ("error_id":"<trajectory>-<step>"): its step number is no status code.
# A NOT_FOUND at step 401 read as a login (AUTH_RE's 401) stayed root_failed and was never retried (2026-12-09); one at step
# 429 would read as a limit. What the error says is read without it (``error_words``, ``auth_failure``); the failure
# card shows it as the request's own (``error_id``).
ERROR_ID_RE = re.compile(r'"error_id"\s*:\s*"([^"]*)"')
# Of one line of agy's stderr in the task runner's log (``stderr_lines``): its end is kept, where an AGY_ERROR says
# retryable and error_id after a long short_error.
LINE_CHARS, LINE_TAIL = 400, 120
# The model is not the account's, not with this budget, or no longer anyone's (agy 1.5.18: 'invalid model selection
# (--model "gemini-4-neon" --effort "xhigh"): --effort is not supported for model …' once its list lost the model;
# 'unknown model key MODEL_PLACEHOLDER_M535: model not found' resuming a conversation of a model gone). T872.
MODEL_RE = re.compile(r"invalid model selection|unknown model key|model not found", re.I)
# Transient AGY model-mapping glitches (cold-start or remote catalog race), excluding deterministic effort mismatches.
TRANSIENT_MODEL_MAP_RE = re.compile(r"unknown model key|MODEL_PLACEHOLDER_\w+|model mapping|failed to resolve model", re.I)
EFFORT_MISMATCH_RE = re.compile(r"--effort\s+is\s+not\s+supported", re.I)
# What agy's error names, the first row that matches (``error_code``): a login (never retried), a safety block, a model
# the account cannot use, a spent quota (never retried), a limit or a quota that resets by itself, a passing server fault.
# agy refusing the account's region or eligibility (accounts.ELIGIBILITY_WORDS) is the account's failure as a login gone
# is: of several accounts it is held out and the next takes over (accounts.Turn); said as nothing in particular, every new
# conversation went on failing on it.
CODES = Rules((
    rule("authentication_error", AUTH_RE, accounts.ELIGIBILITY_WORDS),
    rule("policy_refusal", POLICY_RE),
    rule("model_unavailable", MODEL_RE),
    rule("quota_exhausted", QUOTA_RE, unless=WINDOW_RE),
    rule("rate_limited", LIMIT_RE, QUOTA_RE),
    rule("server_fault", FAULT_CODES, FAULT_RE),
))
LONG_RESET = 6 * 3600  # A quota back later than this is a spent one, not a passing limit (app/turns/auto_retry.py MAX_RESET_WAIT).
UNSAID = ("root_failed", "process_exit", "root_incomplete", "output_missing")  # Codes that say nothing of their own.
RETRIED = ("rate_limited", "server_fault")  # What app/turns/auto_retry.py retries, of what error_code says.


def error_code(error):
    """The failure code agy's ``result.error`` names, '' for none of these: a login (never retried), a safety block
    (``policy_refusal``), a model the account cannot use (``model_unavailable``), a spent quota (never retried), a limit
    or a quota that resets by itself (``rate_limited``), a passing server fault (``server_fault``); the last two are
    what app/turns/auto_retry.py retries (``CODES``)."""
    return CODES.first(error)


def is_transient_model_map(words) -> bool:
    """Whether ``words`` indicates a transient AGY model-mapping lookup miss eligible for automatic short retry."""
    text = str(words or "")
    if not text or EFFORT_MISMATCH_RE.search(text):
        return False
    return bool(TRANSIENT_MODEL_MAP_RE.search(text))


def stream_outcome(rows, rc, cancel_event):
    """(status, code) of a run whose output the reader has drained; ("completed", "") when the result's
    ``response`` is the reply."""
    result = rows.result or {}
    status, error = result.get("status"), str(result.get("error") or "")
    if rows.invalid:
        return "failed", "protocol_error"
    if status == "ERROR" and error:
        code = error_code(error)
        if code in RETRIED and cancel_event is not None and cancel_event.is_set():
            return "cancelled", "cancelled"  # The stop's own end (a cut stream, a closed connection): no fault.
        if code:
            return "failed", code
    if status in ("CANCELED", "INTERRUPTED") and cancel_event is not None and cancel_event.is_set():
        return "cancelled", "cancelled"
    if type(rc) is not int or rc != 0:
        return "failed", "process_exit" if rows.result is None else "root_failed"
    if not (rows.sid and rows.result is not None):
        return "failed", "root_incomplete"
    if status != "SUCCESS":
        return "failed", "root_failed"
    if cancel_event is not None and cancel_event.is_set():
        return "cancelled", "cancelled"
    text = result.get("response")
    if not isinstance(text, str) or not text.strip() or len(text.encode("utf-8")) > MAX_REPLY_BYTES:
        return "failed", "output_missing"
    return "completed", ""


def stderr_lines(stderr):
    """agy's last lines of stderr for the failure log, credentials hidden and its sign-in URL left out; a long one cut in
    its middle (LINE_CHARS), its end kept."""
    lines = [line for line in str(stderr or "").splitlines() if line.strip() and "oauth2" not in line]
    return [cut_middle(redact(line), LINE_CHARS, LINE_TAIL) for line in lines[-STDERR_LINES:]]


def auth_failure(stderr):
    """Whether agy stopped before its turn for want of a usable login or account eligibility."""
    cleaned = ERROR_ID_RE.sub("", stderr or "")
    return bool(AUTH_RE.search(cleaned) or accounts.ELIGIBILITY_WORDS.search(cleaned))


def own_auth_failure(stderr) -> bool:
    """Whether ``stderr`` names agy's own login or account-eligibility refusal (safe even when a conversation
    already has a ``sid``: does not trip on a child tool's stderr such as ``git credential helper failed``)."""
    cleaned = ERROR_ID_RE.sub("", str(stderr or ""))
    if accounts.ELIGIBILITY_WORDS.search(cleaned) or AGY_AUTH_CODES.search(cleaned) or AGY_AUTH_RE.search(cleaned):
        return True
    for line in cleaned.splitlines():
        if re.match(r"\s*AGY_ERROR\b", line, re.I) and AUTH_RE.search(line):
            return True
    return False


def error_words(rows, stderr) -> str:
    """What agy said of a failure: its result's ``error`` and the error lines of its stderr (``AGY_ERROR``, ``error:``),
    an AGY_ERROR's ``error_id`` left out (ERROR_ID_RE)."""
    lines = [ERROR_ID_RE.sub("", line) for line in str(stderr or "").splitlines()
             if re.match(r"\s*(?:AGY_ERROR|error)\b", line, re.I)]
    return "\n".join([str((rows.result or {}).get("error") or ""), *lines[-STDERR_LINES:]]).strip()


def bare_400(words) -> bool:
    """Whether ``words`` name a 400 of Google's and every one of them is its INVALID_ARGUMENT with no reason (BARE_400_RE)."""
    bare = len(BARE_400_RE.findall(words))
    return bare > 0 and bare == len(CODE_400_RE.findall(words))


def lost_midway(rows, stderr) -> str:
    """Which model request of its conversation under way a failed process lost, '' for none: one answered NOT_FOUND
    (LOST_MIDWAY_RE) or INVALID_ARGUMENT with no reason (``bare_400``), both of Google's server. The steps before it are
    done and kept, so backends/agy/runtime.py goes on in the same conversation once; a second one ends the turn, a
    NOT_FOUND as the server fault ``outcome`` says it, a bare 400 as root_failed, not retried later: each retry would
    send the whole context again for what may fail on it."""
    if rows.sid is None:
        return ""
    words = error_words(rows, stderr)
    return NOT_FOUND if LOST_MIDWAY_RE.search(words) else BARE_400 if bare_400(words) else ""


def error_id(stderr) -> str:
    """The ``error_id`` agy's last AGY_ERROR line gives the failed request ("<trajectory>-<step>"), '' for none: the
    failure card's 报错号, what Antigravity's side would look the request up by."""
    for line in reversed(str(stderr or "").splitlines()):
        found = ERROR_ID_RE.search(line) if "AGY_ERROR" in line else None
        if found:
            return found[1]
    return ""


def outcome(rows, rc, stderr, cancel_event):
    """``stream_outcome``, with a process that ended for want of a login or eligibility said as
    ``authentication_error`` (with or without a ``sid``: before a conversation starts any ``auth_failure`` counts;
    once a conversation has a ``sid``, only agy's own login/eligibility refusal ``own_auth_failure`` counts so a
    child tool's stderr is not misclassified), and one that said nothing of its own whose stderr names a classified
    error (auth/policy/model/quota/limit/fault) promoted to it, or, its conversation under way, a NOT_FOUND of
    Google's (LOST_MIDWAY_RE) as a passing server fault. A bare INVALID_ARGUMENT stays as it was said (``lost_midway``)."""
    status, code = stream_outcome(rows, rc, cancel_event)
    cancelled = cancel_event is not None and cancel_event.is_set()
    if code in ("process_exit", "root_incomplete", "root_failed") and (
        auth_failure(stderr) if rows.sid is None else own_auth_failure(stderr)
    ):
        code = "authentication_error"
    elif status == "failed" and code in UNSAID:
        words = error_words(rows, stderr)
        said = error_code(words)
        # A login word in a line of a conversation under way may be a tool's ("git credential helper failed"): only agy
        # refusing the account itself holds it out from there.
        if said == "authentication_error" and rows.sid is not None and not own_auth_failure(words):
            said = ""
        if said in ("authentication_error", "policy_refusal", "model_unavailable", "quota_exhausted"):
            code = said
        elif said in RETRIED and not cancelled:
            code = said
        elif not said and rows.sid is not None and LOST_MIDWAY_RE.search(words) and not cancelled:
            code = "server_fault"
    return status, code


def failure_words(ctx, code, words, reset, now) -> str:
    """What the failure card's title says of a failed turn in agy's terms (RunResult.failure_detail): account
    eligibility, login required, the model it could not use, or a spent quota with when it is back; "" otherwise
    (agy's own words are in 技术详情, ``said_words``)."""
    model = ctx.model or "所选模型"
    if code == "authentication_error":
        if accounts.ELIGIBILITY_WORDS.search(str(words or "")):
            return "当前 Antigravity 账号在该地区或当前资格不可用，请检查账号地区、出口网络或切换其他可用账号"
        return NOT_LOGGED_IN
    if code == "model_unavailable":
        return f"Antigravity 不认 {model}（账号没有它的权限、它已下线，或不支持所选档位）"
    if code == "quota_exhausted" and reset:
        left = remaining_words(reset, now)
        when = f"{clock(reset, now)} 恢复" + (f"（还剩{left}）" if left else "")
        return f"Antigravity 的 {model} 额度用完了，{when}；恢复前重试也没用，可以换个模型接着做"
    return ""


def said_words(rows, stderr, rc=None) -> str:
    """What agy said of a failed turn (RunResult.backend_said, core/failure.py said_of): its result's error, else the
    last ``AGY_ERROR`` line's short_error, else its last ``error:`` line, else its last line of stderr (a sign-in URL
    left out, ``stderr_lines``), else its exit code."""
    said = str((rows.result or {}).get("error") or "").strip()
    if not said:
        for line in reversed(str(stderr or "").splitlines()):
            short = re.search(r'"short_error"\s*:\s*"((?:[^"\\]|\\.)*)"', line) if "AGY_ERROR" in line else None
            if short or re.match(r"\s*error\b", line, re.I):
                said = short[1] if short else line.strip()
                break
    if not said:
        lines = stderr_lines(stderr)
        said = lines[-1] if lines else (f"Antigravity 退出码 {rc}" if type(rc) is int and rc else "")
    return said_of(said)


def failed_turn(result, ctx, code, words, reset, now, said="", ref=""):
    """``result`` of a failed turn with its words (``failure_words``), what agy said (``said``) and the failed request's
    ``error_id`` (``ref``), and a spent quota's reset (``limit.reset_at``, for app/turns/auto_retry.py), and that quota
    held (accounts.hold: no turn on its group starts meanwhile, accounts.holding); any other result as it is. The
    accounts' own (accounts.turn) say theirs over these."""
    if not result.is_error:
        return result
    detail = result.failure_detail or failure_words(ctx, code, words, reset, now)
    limit = {**(result.limit or {}), "reset_at": reset} if reset else result.limit
    provider = provider_of("agy", ctx.model) if ctx.model else None
    external = provider is not None and bool(provider.prefix)
    if code == "quota_exhausted" and reset and not device_of(ctx) and not accounts.configured() and not external:
        accounts.hold(ctx.state_dir, ctx.model, reset, now)
    return dataclasses.replace(result, failure_detail=detail, limit=limit, backend_said=said, backend_error_id=ref)
