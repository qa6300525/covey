"""The words and argv a turn's next agy process goes on with: after a supplement (RESUMED, BETWEEN_RESUMED), in
another environment (SWITCH_RESUMED, ``next_words``), after a model request lost to a NOT_FOUND (LOST_RESUMED,
``next_words``) or after a hung model request (STALL_RESUMED, ``stall_words``), and what the task card and the failure
card say of a hung one."""
from __future__ import annotations

import json

# The last reply is the turn's whole answer: StreamRows.reply() takes only what the last process wrote.
WHOLE_REPLY = "最后的回复要写完整的结论，不要只写补充之后的部分。"
RESUMED = ("用户补充（你刚才的执行被这条补充打断了，已经做完的仍然有效，停下来的命令没有跑完；"
           f"先看补充，再决定怎么接着做。{WHOLE_REPLY}）：\n")
# A supplement that waited for the running step to end (AgyControl.step_done): nothing was cut off.
BETWEEN_RESUMED = ("用户补充（上一步做完后停下来读这条补充，已经做完的仍然有效；"
                   f"先看补充，再决定怎么接着做。{WHOLE_REPLY}）：\n")
SWITCH_RESUMED = f"（刚才的执行因为模型额度或登录的问题停下了，已经做完的仍然有效；接着完成上面的要求。{WHOLE_REPLY}）"
SWITCH_NOTE = "换个环境接着做"  # The line in 执行过程 when the hook gives none.
# One model request of the conversation answered NOT_FOUND (code 404), or INVALID_ARGUMENT (code 400) with no reason, by
# Antigravity's server (backends/agy/errors.py lost_midway, LOST_WHAT says which): the conversation and its steps are
# whole, so it goes on once in the same conversation.
LOST_WHAT = {"not_found": "NOT_FOUND（404）", "bare_400": "INVALID_ARGUMENT（400，没说原因）"}
LOST_RESUMED = ("（刚才那次模型请求被 Antigravity 的服务端回了 {what}，只丢了这一次请求，Bridge 在同一个会话里接着做："
                f"已经做完的仍然有效，没有命令被打断；上一条回复如果已经写完，把它完整地再写一遍。{WHOLE_REPLY}）")
LOST_NOTE = "Antigravity 服务端对一次模型请求回了 {what}，在同一个会话里接着做"
# agy missed its model mapping once (backends/agy/errors.py is_transient_model_map) after it had taken the words in.
MAP_RESUMED = ("（刚才那次模型请求 Antigravity 偶发没找到模型映射，Bridge 在同一个会话里接着做：已经做完的仍然有效，"
               f"没有命令被打断；上一条回复如果已经写完，把它完整地再写一遍。{WHOLE_REPLY}）")
STALL_RESUMED = ("（刚才那次模型请求{quiet}没有任何回应，Bridge 停下了它，在同一个会话里接着做：已经做完的仍然有效，"
                 "没有命令被打断。{subagents}上一条回复如果已经写完，把它完整地再写一遍。最后的回复要写完整的结论。）")
# A subagent sent off in the background was stopped with its process (StreamRows.subagents_out).
SUBAGENTS_CUT = "在后台跑的子 Agent 也一起停了，还要它的结果就重新派。"
STALL_NOTE = "模型请求{quiet}没有回应，已停下这次请求，在同一个会话里接着做（第 {n} 次）"
STALL_SAID = "Antigravity 的模型请求连续 {n} 次{quiet}没有回应"
STALL_SAID_ONCE = "Antigravity 的模型请求{quiet}没有回应"  # It failed at the first: a supplement waited, the words not taken.


def quiet_words(seconds) -> str:
    """" 10 分钟" (" 30 秒" under a minute): how long a hung request said nothing, as STALL_RESUMED says it."""
    return f" {round(seconds / 60)} 分钟" if seconds >= 60 else f" {round(seconds)} 秒"


def stall_words(rows, argv, stdin, seconds, message=""):
    """The argv and words of the process that goes on after ``rows``' one hung: in its conversation when it said one;
    STALL_RESUMED, then the supplements held (``message``), when agy had taken the words in (its ``user_input`` step),
    else the same words again."""
    if rows.sid is not None:
        argv = resume_argv(argv, rows.sid)
    if "user_input" in rows.kinds.values():
        words = STALL_RESUMED.format(quiet=quiet_words(seconds), subagents=SUBAGENTS_CUT if rows.subagents_out else "")
        return argv, user_line(words + (f"\n\n{message}" if message else ""))
    return argv, stdin


def resume_argv(argv, session_id):
    """``argv`` resuming ``session_id``: its --conversation set to it."""
    argv = list(argv)
    if "--conversation" in argv:
        argv[argv.index("--conversation") + 1] = session_id
        return argv
    return [*argv, "--conversation", session_id]


def user_line(text):
    return json.dumps({"event": "user", "message": {"content": text}}, ensure_ascii=False) + "\n"


def next_words(rows, argv, stdin, resumed=SWITCH_RESUMED):
    """The argv and words of the process that goes on after ``rows``' one failed: in its conversation when it said
    one; ``resumed`` (SWITCH_RESUMED, LOST_RESUMED) when agy had taken its words in (its ``user_input`` step), else the
    same words again."""
    if rows.sid is not None:
        argv = resume_argv(argv, rows.sid)
    if "user_input" in rows.kinds.values():
        return argv, user_line(resumed)
    return argv, stdin
