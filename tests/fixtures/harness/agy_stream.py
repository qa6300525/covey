"""A scripted ``agy --output-format stream-json --input-format stream-json`` run: records its argv, stdin and
cwd, then prints the NDJSON rows of ``FAKE_AGY_SCENARIO`` (default: one successful turn). ``FAKE_AGY_SPENT`` in its
environment (an account whose quota is spent, the agy_turn hook's) ends it failed instead: ``before-init`` before the
conversation, ``after-input`` once agy took the words in, ``after-steps`` after a tool step, ``logged-out`` as one."""
import json, os, sys, time
args = sys.argv[1:]
if args[:1] == ["models"]:
    if os.environ.get("FAKE_AGY_SCENARIO") == "logged-out":
        print("Authentication required. Please visit the URL to log in:", file=sys.stderr); sys.exit(1)
    # As agy 1.5.13 prints them (2026-11-20); "Fetching available models..." goes to stderr.
    print("Fetching available models...", file=sys.stderr)
    print("gemini-4-neon-high\tGemini 4 Neon (High)\ngemini-4-neon-low\tGemini 4 Neon (Low)\n"
          "gemini-pro-orchestrator\tOrchestrator (Carbon)\ngemini-3.8-flash-medium\tGemini 3.8 Flash (Medium)")
    sys.exit(0)
runs_file = os.environ["FAKE_AGY_RECORD"] + ".all"
if os.environ.get("FAKE_AGY_SCENARIO") == "model-gone-unread" or (
        os.environ.get("FAKE_AGY_SCENARIO") == "effort-flaky" and not os.path.exists(runs_file)):
    # agy refusing the effort as it resolved its model, before reading a word of its input: a prompt larger than
    # the pipe holds is never all written. "effort-flaky": only its first process, the next one goes through.
    with open(runs_file, "a") as runs:
        runs.write(json.dumps({"argv": args, "stdin": None}) + "\n")
    print('error: invalid model selection (--model "gemini-4-neon" --effort "xhigh"): --effort is not supported for '
          'model "gemini-4-neon"', file=sys.stderr); sys.exit(1)
record = {"argv": args, "stdin": sys.stdin.read(), "cwd": os.getcwd(), "home": os.environ.get("HOME", ""),
          "spent": os.environ.get("FAKE_AGY_SPENT", ""),
          "cli": os.path.realpath(os.path.join(os.environ.get("HOME", ""), ".gemini", "antigravity-cli"))}
spent = record["spent"]
try:  # The MCP servers this run's home gives agy (backends/agy/home.py).
    record["mcp"] = json.load(open(os.path.join(record["home"], ".gemini", "config", "mcp_config.json")))
except (OSError, ValueError):
    pass
try:  # The user rules this run's home gives agy's system prompt.
    record["rules"] = open(os.path.join(record["home"], ".gemini", "GEMINI.md"), encoding="utf-8").read()
except OSError:
    pass
json.dump(record, open(os.environ["FAKE_AGY_RECORD"], "w"))
with open(runs_file, "a") as runs:  # Every process of the turn, in order.
    runs.write(json.dumps(record) + "\n")
scenario = os.environ.get("FAKE_AGY_SCENARIO", "ok")
if scenario in ("steer", "steer-early", "truncated", "truncated-steer") and "--conversation" in args:
    scenario = "ok"  # The process after the supplement (or cut reply): the turn goes on and ends.
if scenario in ("steer", "steer-early"):
    import signal

    def interrupted(*_):
        # agy 1.5.13 on SIGINT (2026-11-20): an ERROR result "interrupted", exit 1; the command it ran stays behind.
        print("error: interrupted", file=sys.stderr)
        result("ERROR", error="interrupted")
        os._exit(1)
    signal.signal(signal.SIGINT, interrupted)
if scenario == "truncated-steer":
    # agy that had ended its turn as the supplement's SIGINT came: it reads the stop too late and exits on its own.
    import signal
    signal.signal(signal.SIGINT, signal.SIG_IGN)
SID = "055a398f-db14-4c5f-abbb-1bf03f8120a7"
sid = args[args.index("--conversation") + 1] if "--conversation" in args else SID
text = os.environ.get("FAKE_AGY_TEXT", "完成")
# Rows as agy 1.5.13 printed them (2026-11-20): each model request's usage on its agent_response's DONE, input
# without the cache reads; the result's usage is the turn's sum.
usage = {"input_tokens": 15436, "output_tokens": 132, "thinking_tokens": 65, "cache_read_tokens": 11130,
         "total_tokens": 15568}


def emit(row):
    print(json.dumps(row, ensure_ascii=False), flush=True)


def step(index, state, kind, **fields):
    if scenario == "result-usage":  # No request says its usage: only the result does.
        fields.pop("usage", None)
    emit({"event": "step_update", "step_update": {"conversation_id": sid, "step_index": index, "state": state,
                                                  "step_type": kind, **fields}})


def result(status, response="", **fields):
    emit({"event": "result", "result": {"conversation_id": sid, "status": status, "response": response,
                                        "duration_seconds": 7.1, "num_turns": 1, "usage": usage, **fields}})


if spent == "before-init":
    emit({"event": "result", "result": {"conversation_id": "", "status": "ERROR", "response": "", "error":
          "RESOURCE_EXHAUSTED (code 429): You have exhausted your capacity on this model. Your quota will reset after "
          "1h2m3s."}})
    sys.exit(1)
if scenario == "logged-out" or spent == "logged-out":
    print("Authentication required. Please visit the URL to log in:\n  https://accounts.google.com/o/oauth2/auth?x=1",
          file=sys.stderr)
    print("error: authentication failed or timed out", file=sys.stderr)
    emit({"event": "result", "result": {"conversation_id": "", "status": "ERROR", "response": "",
                                        "error": "authentication failed or timed out"}})
    sys.exit(1)
if scenario == "garbage":
    print("not json", flush=True); sys.exit(0)
if scenario in ("catalog-miss", "model-denied"):
    model = args[args.index("--model") + 1]
    reason = (f"model {model} is not recognized as a known model or custom model in settings"
              if scenario == "catalog-miss" else "model not found for this account")
    print(f'error: invalid model selection (--model "{model}" --effort ""): {reason}', file=sys.stderr)
    sys.exit(1)
if scenario == "empty-cid-once":
    marker = os.environ["FAKE_AGY_RECORD"] + ".empty_once"
    if not os.path.exists(marker):
        open(marker, "w").write("1")
        print("error: failed to start conversation: backend returned an empty conversation id", file=sys.stderr)
        emit({"event": "result", "result": {"conversation_id": "", "status": "ERROR", "response": "",
              "error": "failed to start conversation: backend returned an empty conversation id"}})
        sys.exit(1)
emit({"event": "init", "conversation_id": "11111111-2222-4333-8444-555555555555" if scenario == "mismatch" else sid,
      "init": {"cwd": os.getcwd(), "tools": ["run_command", "view_file"], "permission_mode": "always-proceed"}})
if scenario == "steer-early":
    # Wait after init until the test releases .go so a supplement arriving in the ~150ms window is tested.
    open(os.environ["FAKE_AGY_RECORD"] + ".init", "w").close()
    waited = time.monotonic() + 30
    while not os.path.exists(os.environ["FAKE_AGY_RECORD"] + ".go") and time.monotonic() < waited:
        time.sleep(0.05)
step(0, "DONE", "user_input")
with open(os.environ["FAKE_AGY_RECORD"] + ".taken", "a", encoding="utf-8") as taken:
    taken.write(json.dumps(json.loads(record["stdin"] or "{}").get("message", {}).get("content"), ensure_ascii=False) + "\n")
if scenario == "steer-early":
    time.sleep(30)  # Wait for the supplement's SIGINT.
if spent == "after-input":
    result("ERROR", error="You have exhausted your quota on this model."); sys.exit(1)
step(1, "ACTIVE", "agent_response", text_delta="先看一下")
step(1, "ACTIVE", "agent_response", text_delta="目录")
step(1, "DONE", "agent_response", duration_seconds=4.0, usage={
    "input_tokens": 13187, "output_tokens": 91, "thinking_tokens": 40, "cache_read_tokens": 0, "total_tokens": 13278})
if scenario == "steer":
    import subprocess
    # The command the tool step runs, in a session of its own and holding the output open: the stop ends it.
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)
    open(os.environ["FAKE_AGY_RECORD"] + ".child", "w").write(str(child.pid))
step(2, "ACTIVE", "tool", tool_name="run_command", tool_info={"name": "run_command", "parameters": {
    "CommandLine": "ls", "Cwd": "/x"}})
if scenario == "background":
    # agy 1.5.23 and 1.5.24: its command went to the background, so its step stays under way and every
    # later step's rows wait behind it until it ends, while each step goes to the transcript as it happens.
    logs = os.path.join(record["home"], ".gemini", "antigravity-cli", "brain", sid, ".system_generated", "logs")
    os.makedirs(logs, exist_ok=True)
    call = [{"name": "run_command", "args": {"CommandLine": '"tail -n 5 log"', "toolSummary": '"看日志"'}}]
    with open(os.path.join(logs, "transcript.jsonl"), "a") as transcript:
        for row in ({"step_index": 0, "type": "USER_INPUT", "status": "DONE", "content": "做个任务"},
                    {"step_index": 1, "type": "PLANNER_RESPONSE", "status": "DONE", "content": "先看一下目录",
                     "tool_calls": [{"name": "run_command", "args": {"CommandLine": '"ls"'}}]},
                    {"step_index": 2, "type": "GENERIC", "status": "RUNNING", "content": "Tool is running as a background task"},
                    {"step_index": 3, "type": "PLANNER_RESPONSE", "status": "DONE", "content": "后台还在跑，先看日志",
                     "tool_calls": call},
                    {"step_index": 4, "type": "GENERIC", "status": "DONE", "content": "PRIVATE_OUTPUT"},
                    {"step_index": 5, "type": "PLANNER_RESPONSE", "status": "DONE", "content": "PRIVATE_ANSWER",
                     "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}):
            transcript.write(json.dumps(row, ensure_ascii=False) + "\n")
        transcript.write('{"step_index": 6, "type": "PLANNER_RESPONSE", "status": "DO')  # Still being written.
    waited = time.monotonic() + 30
    while not os.path.exists(os.environ["FAKE_AGY_RECORD"] + ".go") and time.monotonic() < waited:
        time.sleep(0.05)
    step(2, "DONE", "tool", tool_name="run_command", tool_info={"name": "run_command", "parameters": {"CommandLine": "ls"}})
    step(3, "DONE", "agent_response", text_delta="后台还在跑，先看日志\n")
    step(4, "ACTIVE", "tool", tool_name="run_command", tool_info={"name": "run_command", "parameters": {
        "CommandLine": "tail -n 5 log"}})
    step(4, "DONE", "tool", tool_name="run_command", tool_info={"name": "run_command", "parameters": {
        "CommandLine": "tail -n 5 log"}})
    step(5, "DONE", "agent_response", text_delta=text + "\n")
    result("SUCCESS", "先看一下目录后台还在跑，先看日志\n" + text + "\n")
    sys.exit(0)
if scenario == "slow":
    time.sleep(30)
if scenario == "steer":
    time.sleep(30)
if scenario == "truncated-steer":
    waited = time.monotonic() + 30
    while not os.path.exists(os.environ["FAKE_AGY_RECORD"] + ".go") and time.monotonic() < waited:
        time.sleep(0.05)
step(2, "DONE", "tool", tool_name="run_command", duration_seconds=0.07, tool_info={
    "name": "run_command", "parameters": {"CommandLine": "ls"}, "output": "PRIVATE_OUTPUT\r\n"})
# A subagent's own step: never the root's answer.
emit({"event": "step_update", "step_update": {"conversation_id": "99999999-2222-4333-8444-555555555555",
                                              "step_index": 0, "state": "DONE", "step_type": "agent_response",
                                              "text_delta": "PRIVATE_SUBAGENT"}})
if spent == "after-steps":
    result("ERROR", error="You have exhausted your quota on this model. PRIVATE_DETAIL"); sys.exit(1)
if scenario == "busy":
    result("ERROR", error="429 RESOURCE_EXHAUSTED: PRIVATE_DETAIL"); sys.exit(3)
if scenario == "error":
    result("ERROR", error="PRIVATE_DETAIL internal"); sys.exit(3)
if scenario == "unavailable":
    result("ERROR", error="UNAVAILABLE (code 503): The model is overloaded. PRIVATE_DETAIL"); sys.exit(3)
if scenario == "quota-window":
    result("ERROR", error="RESOURCE_EXHAUSTED (code 429): You have exhausted your capacity on this model. "
                          "Your quota will reset after 1h2m3s. PRIVATE_DETAIL"); sys.exit(3)
if scenario == "quota":
    result("ERROR", error="PRIVATE_DETAIL: you are out of credits"); sys.exit(3)
if scenario == "waits":
    # A subagent sent in the background, a line while it runs, its return as a system message (T588 #5298).
    step(3, "DONE", "subagent", tool_name="invoke_subagent", subagent_info={"subagents": [{"role": "Counter"}]})
    step(4, "DONE", "agent_response", text_delta="正在等待子 Agent。\n")
    step(5, "DONE", "system_message")
    step(6, "ACTIVE", "agent_response", text_delta=text)
    step(6, "DONE", "agent_response", text_delta="\n")
    result("SUCCESS", "先看一下目录正在等待子 Agent。\n" + text + "\n")
    sys.exit(0)
if scenario in ("truncated", "truncated-always", "truncated-exit", "truncated-steer"):
    # agy 1.5.30 on a model stream that closed early: reply ends DONE with usage all 0, no tool after it;
    # result SUCCESS, exit 0 (truncated-exit: exit 3).
    nothing = {"input_tokens": 0, "output_tokens": 0, "thinking_tokens": 0, "cache_read_tokens": 0, "total_tokens": 0}
    step(3, "ACTIVE", "agent_response", text_delta="先补齐核心交付物：直接编写完整")
    step(3, "DONE", "agent_response", text_delta="\n", duration_seconds=159.8, usage=nothing)
    result("SUCCESS", "先看一下目录先补齐核心交付物：直接编写完整\n")
    sys.exit(3 if scenario == "truncated-exit" else 0)
step(3, "ACTIVE", "agent_response", text_delta=text)
step(3, "DONE", "agent_response", text_delta="\n", duration_seconds=1.0, usage={
    "input_tokens": 2249, "output_tokens": 41, "thinking_tokens": 25, "cache_read_tokens": 11130, "total_tokens": 2290})
# agy's response joins all the turn wrote: the progress line before the tool, then the answer (1.5.13, T588).
result("SUCCESS", "先看一下目录" + text + "\n")
if scenario == "exit-after-result":
    sys.exit(3)
