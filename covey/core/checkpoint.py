"""Durable task checkpoints written by the agent and read by the bridge, and the artifacts a task lists in one."""

from __future__ import annotations

import collections
import errno
import gzip
import hashlib
import json
import logging
import os
import re
import stat
import threading
import zlib
from pathlib import Path

from covey.core import ask_kinds, file_cache, storage_watch
from covey.core.statuses import NOT_ENDED
from covey.core.paths import expand_user
from covey.core.state import read_object, utc_now_iso, write_private_text
from covey.core.turn_words import UNSET_PHASES

LOG = logging.getLogger(__name__)
MAX_CHECKPOINT_BYTES = 1 << 20  # 1 MiB cap: stops oversized files or gzip bombs from stalling Bridge threads.
BAD_CHECKPOINT_LIMIT = 4096  # Max refused/corrupt checkpoint entries remembered to prevent per-poll re-reads.
_OPEN_FLAGS = (
    os.O_RDONLY
    | getattr(os, "O_NOFOLLOW", 0)
    | getattr(os, "O_NONBLOCK", 0)
    | getattr(os, "O_CLOEXEC", 0)
)
_SKIP: collections.OrderedDict = collections.OrderedDict()  # str(path) -> ((mode, ino, mtime_ns, size), scope)
_SKIP_LOCK = threading.Lock()


def _skip_hit(target: Path, scopes: tuple[str, ...]) -> bool:
    """Whether ``target`` was already refused for the same ``(mode, ino, mtime_ns, size)``; clears on change/delete."""
    key = str(target)
    with _SKIP_LOCK:
        entry = _SKIP.get(key)
    if entry is None or entry[1] not in scopes:
        return False
    try:
        info = os.lstat(target)
    except FileNotFoundError:
        with _SKIP_LOCK:
            _SKIP.pop(key, None)
        return False
    except OSError:
        return False
    stamp = (info.st_mode, info.st_ino, info.st_mtime_ns, info.st_size)
    if stamp == entry[0]:
        with _SKIP_LOCK:
            if key in _SKIP:
                _SKIP.move_to_end(key)
        return True
    with _SKIP_LOCK:
        _SKIP.pop(key, None)
    return False


def _remember_bad(target: Path, info, scope: str) -> None:
    """Remember a refused/corrupt checkpoint by its lstat metadata so unchanged polls skip silently."""
    if info is None:
        try:
            info = os.lstat(target)
        except OSError:
            return
    stamp = (info.st_mode, info.st_ino, info.st_mtime_ns, info.st_size)
    key = str(target)
    with _SKIP_LOCK:
        _SKIP[key] = (stamp, scope)
        _SKIP.move_to_end(key)
        while len(_SKIP) > BAD_CHECKPOINT_LIMIT:
            _SKIP.popitem(last=False)


def reset_skip_cache() -> None:
    """Clear the refused-checkpoint skip table."""
    with _SKIP_LOCK:
        _SKIP.clear()

UPLOADS = "artifact-drive"  # <state>/artifact-drive/: each job's ledger of its artifacts' upload to the cloud space (app/artifacts.py).


_live = None  # The Bridge's copy of running turns' checkpoints (core/live_book.py LiveBook.checkpoint), when it has one.


def use_live(reader):
    """``reader(path)``: a turn's checkpoint as the 本机实时通道 last brought it, or None (app/turns/live.py); None: no copy."""
    global _live
    _live = reader


def current(record) -> dict:
    """The checkpoint of the turn ``record`` is the job record of ({} without one): while the turn has not ended, from the
    Bridge's copy when it has one (the 本机实时通道, app/turns/live.py), else read from the disk as ``read_checkpoint``."""
    path = str((record or {}).get("checkpoint_path") or "")
    if not path:
        return {}
    reader = _live
    if reader is not None and record.get("status") in NOT_ENDED:
        found = reader(path)
        if found is not None:
            return found
    return read_checkpoint(Path(path))


def _read_checkpoint_bytes_with_stat(path: Path) -> tuple[bytes | None, os.stat_result | None]:
    """Safely read raw UTF-8 JSON bytes together with the opened descriptor's ``fstat`` metadata.

    Returns ``(raw, info)`` where ``info`` is ``None`` when the file changed during the read (e.g. an in-place
    overwrite in flight), ensuring torn reads are never cached into the bad-checkpoint skip table.
    """
    target = Path(path)
    if _skip_hit(target, ("bytes",)):
        return None, None
    with storage_watch.watched("读文件 " + storage_watch.named(target)):
        try:
            fd = file_cache.retry_transient(lambda: os.open(target, _OPEN_FLAGS))
        except FileNotFoundError:
            return None, None
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                LOG.warning("checkpoint refused (symlink): %s", target.name)
                _remember_bad(target, None, "bytes")
            else:
                LOG.warning("checkpoint open failed (%s): %s", type(exc).__name__, target.name)
            return None, None
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                LOG.warning("checkpoint refused (not regular file): %s", target.name)
                _remember_bad(target, info, "bytes")
                os.close(fd)
                return None, None
            if info.st_size > MAX_CHECKPOINT_BYTES:
                LOG.warning("checkpoint refused (too large: %d > %d bytes): %s",
                            info.st_size, MAX_CHECKPOINT_BYTES, target.name)
                _remember_bad(target, info, "bytes")
                os.close(fd)
                return None, None
        except OSError as exc:
            os.close(fd)
            LOG.warning("checkpoint stat failed (%s): %s", type(exc).__name__, target.name)
            return None, None
        except BaseException:
            os.close(fd)
            raise
        try:
            with os.fdopen(fd, "rb") as handle:
                if target.suffix == ".gz":
                    with gzip.GzipFile(fileobj=handle, mode="rb") as stream:
                        raw = stream.read(MAX_CHECKPOINT_BYTES + 1)
                else:
                    raw = handle.read(MAX_CHECKPOINT_BYTES + 1)
                try:
                    info_after = os.fstat(handle.fileno())
                except OSError:
                    info_after = None
        except (gzip.BadGzipFile, EOFError, zlib.error) as exc:
            LOG.warning("checkpoint read failed (%s): %s", type(exc).__name__, target.name)
            _remember_bad(target, info, "bytes")
            return None, None
        except OSError as exc:
            LOG.warning("checkpoint read failed (%s): %s", type(exc).__name__, target.name)
            return None, None
    if len(raw) > MAX_CHECKPOINT_BYTES:
        LOG.warning("checkpoint refused (too large > %d bytes): %s", MAX_CHECKPOINT_BYTES, target.name)
        _remember_bad(target, info, "bytes")
        return None, None
    stable = (
        info_after is not None
        and (info.st_ino, info.st_mtime_ns, info.st_size) == (info_after.st_ino, info_after.st_mtime_ns, info_after.st_size)
        and (target.suffix == ".gz" or len(raw) == info.st_size)
    )
    return raw, (info if stable else None)


def read_checkpoint_bytes(path: Path) -> bytes | None:
    """Safely read raw UTF-8 JSON bytes from a checkpoint file without following symlinks or blocking on FIFOs.

    Opens with ``O_NOFOLLOW | O_NONBLOCK``, verifies ``S_ISREG`` on the opened descriptor, and enforces
    ``MAX_CHECKPOINT_BYTES`` (including decompressed ``.gz`` archives). Returns ``None`` silently when absent;
    logs a warning once and records a skip entry by file metadata on symlink, special file, oversized file, or
    corrupt archive so unchanged historical files are not re-read on every poll.
    """
    return _read_checkpoint_bytes_with_stat(Path(path))[0]


def read_checkpoint(path: Path) -> dict:
    """Read a checkpoint JSON object safely, returning ``{}`` when absent or invalid."""
    target = Path(path)
    if _skip_hit(target, ("bytes", "json")):
        return {}
    raw, info = _read_checkpoint_bytes_with_stat(target)
    if raw is None:
        return {}
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        LOG.warning("checkpoint parse failed (%s): %s", type(exc).__name__, target.name)
        if info is not None:
            _remember_bad(target, info, "json")
        return {}
    if not isinstance(data, dict):
        LOG.warning("checkpoint refused (not json object): %s", target.name)
        if info is not None:
            _remember_bad(target, info, "json")
        return {}
    return data


def artifact_paths(record):
    """The files ``record``'s task registered as its artifacts: the checkpoint's ``artifacts``, its result file and its
    diff file, each once. What may be published of them is app/artifact_policy.py. A result file the Bridge only kept
    (``result_file_kept``: a member turn's whole reply, app/artifacts.py write_result_file) was not sent: not one of them."""
    cp = read_checkpoint(Path(record["checkpoint_path"])) if record.get("checkpoint_path") else {}
    raw = cp.get("artifacts", [])
    paths = [p for p in raw if isinstance(p, str)] if isinstance(raw, list) else []
    if record.get("result_file_path") and not record.get("result_file_kept"):
        paths.append(record["result_file_path"])
    if record.get("diff_artifact_path"):
        paths.append(record["diff_artifact_path"])
    if record.get("raw_reply_artifact_path"):
        paths.append(record["raw_reply_artifact_path"])
    return list(dict.fromkeys(paths))


def artifact_key(path):
    """The key a button and the upload ledger name an artifact by: a digest of its recorded path."""
    return hashlib.sha256(path.encode()).hexdigest()[:24]


def upload_ledger(state, key) -> dict:
    """The ledger of the cloud-space upload of job ``key``'s artifacts, as app/artifacts.py writes it ({} if none): ``files``
    {artifact_key: {name, size, sha256, token, url}}, ``errors`` {artifact_key: why}, ``status`` (uploading, done or failed) and
    ``folder_url``. Read without the Harness's voice: the file is named by Voice.safe_key (feishu/delivery.py safe_idempotency_key),
    a key of more than 50 characters by its digest after the Harness's prefix."""
    name = re.sub(r"[^A-Za-z0-9_-]", "-", str(key))
    folder = Path(state) / UPLOADS
    paths = [folder / (name + ".json")] if len(name) <= 50 else \
        sorted(folder.glob("*-" + hashlib.sha1(str(key).encode()).hexdigest()[:24] + ".json"))
    return next((ledger for ledger in map(read_object, paths) if ledger), {})


def release_user_wait(path: Path, *, drop_questions: bool = False) -> None:
    """The checkpoint at ``path`` no longer waits for the user; ``drop_questions`` also takes its form away."""
    data = read_checkpoint(path)
    data.update(requires_user=False, question="")
    if drop_questions:
        data.pop("questions", None)
    write_private_text(path, json.dumps(data, ensure_ascii=False))
    with _SKIP_LOCK:
        _SKIP.pop(str(Path(path)), None)


# A topic's reply that left a choice to the owner in its words while its checkpoint asked nothing (core/turn_words.py
# left_to_owner): the Bridge asks it in those words on a card of its own, so the turn waits (等你) instead of ending done.
REPLY_ASK_HEADER = "要你定"
REPLY_ASK_CONTEXT = "回复里把这件事留给你定，但没发问题卡，我照原话补了这张；直接回复就行。"
REPLY_ASK_JOB_KEY = "reply_ask_job_key"


def same_turn_reply_ask(data, job_key: str) -> bool:
    """Whether checkpoint ``data`` already recorded an auto-supplemented reply question for ``job_key``."""
    return bool(job_key) and isinstance(data, dict) and str(data.get(REPLY_ASK_JOB_KEY) or "") == str(job_key)


def ask_from_reply(path: Path, words: str, *, job_key: str = "") -> dict:
    """The checkpoint at ``path`` made to ask ``words`` (a reply's own, core/turn_words.py left_to_owner) as one free
    question, the rest of it kept; written back and returned. When ``job_key`` is given, marks the turn that
    supplemented it so the same turn never supplements a duplicate card."""
    data = read_checkpoint(path)
    data.update(requires_user=True, question=words, questions=[
        {"id": FREE_QUESTION_ID, "header": REPLY_ASK_HEADER, "question": words, "context": REPLY_ASK_CONTEXT}])
    if job_key:
        data[REPLY_ASK_JOB_KEY] = str(job_key)
    write_private_text(path, json.dumps(data, ensure_ascii=False))
    with _SKIP_LOCK:
        _SKIP.pop(str(Path(path)), None)
    return data


# When a turn asks the owner at all (ASK_RULE): only what he must decide, ASK_SHORT, is asked; what can be undone and has a
# clear best choice is done that way and said in the conclusion with how to change it back; a request for a plan gets the
# whole plan first (PLAN_RULE): a question whose 推荐 option is all but always picked only stops the turn until the owner
# clicks it, and a plan asked about piece by piece before it is given leaves him choosing what he does not know yet. The
# butler's and a lead's handoffs name ASK_SHORT (core/butler_tool_specs.py ASK_NOTE, app/butler/butler_handoff.py lead_note), so
# they need not write "never ask" into a task themselves. Every list of the five kinds a prompt gives is ASK_SHORT (or
# ASK_KINDS, its long form; tests/test_ask_rule.py). Which memory lets a turn go on without asking (ASK_GRANT, the owner's
# choice of T892 section 7 item 1): what the owner said himself and the turn carries, a rule or one of the entries the butler
# or the lead picked for the topic (app/memory/memory_picks.py, carried at the tail by the Bridge in their own words: a note a search
# found is not one), for the one kind of thing it names; never a deletion or anything else that cannot be taken back; never
# what the lead wrote or the Bridge learned (marked 负责人记的); and what it let spend money or take machines is said afterwards.
ASK_SHORT = ask_kinds.SHORT  # 部署、删除、花钱、对外发送、占机器 (core/ask_kinds.py: the five in one place).
ASK_KINDS = ask_kinds.LONG
# Each sentence names what it is about: "按它没问" once read as the 负责人记的 entries just named, the ones that may not.
ASK_GRANT = ("能免问的只有用户亲口给过、范围对得上、现在仍有效的授权：这一轮带上的记忆里用户亲口说的“不用再问”"
             "（规矩，或管家、负责人带给本话题的那几条；没标“负责人记的”），只管它写明的那一类事"
             "（如“改完直接部署到本机”只管部署到本机、“流量涨了直接扩容”只管扩容），别的照常问。"
             f"标“负责人记的”的（负责人整理的、自动学到的）不能替用户同意{ASK_SHORT}这几类事。删除和其他撤不回的操作永远照常问。"
             "依据用户的这种授权没问就花了钱或占了机器的，完工时在结论里说清做了什么。")
# What a turn says of a choice it made for the owner (T1261): only one that changes outside behaviour or a default, or picks
# between reasonable directions, in a line where it says what it changed; not names, code layout or order, and no section of
# its own (a reply's "替你选了什么" tail had grown into one).
LOW_TIER_TAIL = ("影响外部行为、默认值或路线取舍的，说明改动时顺带写一句选了哪个、怎么改回；命名、代码组织和顺序不写，也不单起一节，"
                 "结尾不追加“要不要再做 X”，也不在正文里留“你定”“定了我再做”。")
ASK_RULE = (
    f"- 什么时候问用户（问题卡、AskUserQuestion、request_user_input 都算）：{ASK_KINDS}照常问，用户明说要他定的也问。"
    + ASK_GRANT +
    "能自己查清的先查，不问。其余能撤回、有明确推荐的（实现细节、命名、默认值、顺序、几种做法挑一种、文案、理解歧义）"
    "一律按推荐直接做，不要发 kind=\"other\" 的问题卡。" + LOW_TIER_TAIL + "确需提问的留到最后合并一次问，不在半路停等。"
)
PLAN_RULE = (
    "- 用户要方案、设计或提案时，先交完整方案再谈待定项：完整证据、宽表和长文档写进本地文件登记进 artifacts，"
    "飞书回复用大白话写清推荐做法、核心依据、代价和风险与备选取舍，缺的信息按合理假设写并标明。"
    "待定项列在后面并附不选它的代价，只有涉及照常要问的高风险事才写 questions，其余按推荐写进方案。"
)
ASK_TIERS = "\n".join((
    "- 什么时候问用户（问题卡、AskUserQuestion、request_user_input 都算），按猜错了的代价分三档。",
    f"  一档：{ASK_KINDS}照常问，用户明说要他定的也问。" + ASK_GRANT,
    "  二档：错了代价高且开工前能想清的（资源规模、实验设计、耗时一天以上的路线、找谁、对外呈现），"
    "先做完只读准备，再合成一张问题卡（最多 4 题，推荐项排第一）一次问清，不在中途一题一题地问。",
    "  三档：错了代价低、能撤回的（实现细节、命名、默认值、顺序、几种做法挑一种、文档和界面文案、只读调研范围、"
    "理解歧义）一律按推荐直接做，不要为了求稳发 kind=\"other\" 的问题卡。"
    + LOW_TIER_TAIL + "能自己查清的先查；做到一半才冒出必问项时，先把不依赖答案的做完再合并一次问。",
))
PLAN_TIERS = (
    "- 用户要方案、设计或提案时，先交完整方案：完整证据、宽表和长方案写进本地文件登记进 artifacts，"
    "飞书回复用大白话讲清推荐做法、核心依据、代价和风险与备选取舍，缺的信息按合理假设写并标明。"
    "待定项列在后面并附推荐和代价，只把一档、二档的写进 questions（最多 4 题，推荐项排第一），三档细节直接按推荐写入方案，不发问题卡。"
)
PARALLEL_RULE = (
    "- 互不依赖的只读活（调研、对比、核查、读日志、只读测试）尽量用子 Agent 并行做，交代只读、查什么和交回什么；"
    "改文件、提交、部署以及对外发送和提问只由你自己做。结束前等子 Agent 交回再汇总，不让子 Agent 守着跑几分钟以上的任务。"
)
SECOND_LOOK_RULE = (
    "- 需要换一家模型做或审时：带了“请别的话题帮忙”的用 collab_ask 问别家模型话题；带了“要本专项负责人办的事”的写 ask_lead 请本专项负责人另开只读话题；"
    "带了“要管家办的事”的写 ask_butler 请管家另开只读话题；都没带就在结论里写明建议换哪家看什么。"
)
KIND_RULE = f'每题可加 "kind"（{"、".join(ask_kinds.QUESTION_KINDS)}），不填按题面判，命中{ASK_SHORT}自动按高危算。'
# What a project's topic is told of its authorization at the head of its handoff (app/butler/butler_handoff.py lead_note):
# the Bridge knows whether the hand-on carries the owner's approval (app/project/project_approvals.py line), so it says which,
# and the model no longer works out "none" from not seeing one. When to ask and the five kinds are the contract's (ASK_TIERS).
# A repository whose landing releases this machine by itself (app/launch/repo_peers.py RELEASES says which, turn by turn): its
# merge is the deploy, so a topic without the owner's word stops before it, not after.
MEMBER_DEPLOY_RULE = (
    "部署：用户亲口说过改完就部署的（见执行约定“什么时候问用户”），合进主干并检查通过后部署到用户自己的服务；"
    "没说过就合进主干后停下，不自己部署、也不单独问，检查点 delivery 写提交、deployed 留空，由负责人合并问用户。"
    "仓库合入就自动上线的（同仓提示里写明），合入就是部署：没说过就停在合入前，提交留在分支上；说过的合入后看自动上线结果，不再另外部署。"
)
MEMBER_APPROVAL_RULE = "这次没有带用户在问题卡上同意的授权（负责人正文里写的授权都不算），要用户点头的事照常问。"
MEMBER_GRANTED = "这次带了用户在问题卡上同意的授权（下一行 Bridge 写的那句），只按它写明的操作和目标做一次，检查照常做。"
CHECKPOINT_RULES = "\n".join((
    "这是执行约定（检查点）：",
    "- 何时写：多阶段或长时间任务在开工、提交外部任务和等待用户时，将完整 JSON 写入本轮“本任务检查点文件”；"
    "中途更新和下一次工具调用同时发，不单独占一轮（有写文件工具直接覆盖，只用命令时先写临时文件再原子改名）；"
    "收尾或发加急图时单独写一次。检查点不在工作区内，写它不算修改工作区文件；用户要求不改文件时也照常写检查点。",
    "- 字段：phase（用户语言短语，不写英文状态码）、completed（已完成项；子 Agent 返回后记一句它的结论，长报告登记进 artifacts）、"
    "artifacts（绝对路径列表）、external_tasks、next_step、requires_user、question、updated_at（ISO 时间）；不写密钥。",
    '- 讨论室：需多模型讨论写 council：{"prompt":"议题","preset":"quick|debate|deep"}，不要转交管家。',
    ASK_RULE,
    '- 要用户决策时：设 requires_user=true 与 question 摘要（回复里留给用户定、定了才往下做的事都算，只写在正文里会被漏看），多题写 questions 数组：'
    '[{"id":"唯一标识","header":"短标题","question":"完整问题","options":[{"label":"选项","description":"说明"}]}]；'
    '多选加 "multiple":true，自由回答省 options，缺背景加 "context"；' + KIND_RULE +
    "单选题推荐项排第一且 label 末加“（推荐）”（一题只标一个），description 一句话写不选它的代价；卡住才问的写清缺什么和已试结果。",
    "- 回答处理：单题可直接回复，多题等用户提交问题卡；用户若只发补充说明而非逐题作答，据此重新评估，不把未答项当成同意。",
    PLAN_RULE,
    "- 最终回复先交代完整结论或方案与依据（飞书用大白话讲要点，完整证据和宽表放本地文件），再列待确认项（同时写进 questions）；缺材料直说缺什么，不编造内容。跑得久的命令保留外部任务查询方式；开工、恢复、补投或部署前先核查现场状态，不凭旧记录假定成功或重复提交。",
    "- 交付文件登记进 artifacts 即可，任务卡自带发送入口，不因此设 requires_user=true，也不自己用 lark-cli 往飞书发消息或文件。",
))
# Slim checkpoint contract for butler turns: butler only writes checkpoints when asking the user or noting memory.
BUTLER_CHECKPOINT_RULE = "\n".join((
    "这是管家的检查点约定（只在要用户做决定，或需要记录 memory / memory_used 时才写，其余直接回答和派活的轮不用写）：",
    '- 要用户决定时，把完整 JSON 写入“本任务检查点文件”：{"requires_user":true,"question":"摘要",'
    '"questions":[{"id":"唯一标识","header":"短标题","question":"完整问题","kind":"other","options":[{"label":"选项（推荐）","description":"不选的代价"}]}]}；'
    "多选加 \"multiple\":true，自由回答省 options，缺背景加 \"context\"。",
    f"- 什么时候问：{ASK_KINDS}和用户明说要他定的照常问；"
    "能自己查清或可撤回的细节按推荐直接办，不发 kind=\"other\" 的问题卡；确实要问的合并成一张卡（最多 4 题）。",
    "- 不自己用 lark-cli 往飞书发消息、图片或文件。",
))
STEPS_RULE = '- 长任务另写 steps（[{"title":"短语","state":"done|doing|todo"}]，同时只有一个 doing），随检查点顺手更新。'
DELIVERY_RULE = (
    '- 只有改了代码并有提交时才写 delivery：{"commit":"完整提交号","deployed":"生效环境/第几代","verified":"实测检查与结果"}，'
    "正文里提交号写 7 到 8 位短号；没做的留空，不把推断当已测、不把提 PR 当已部署。"
)
ACCEPTANCE_RULE = ('改了界面或用户要验收时另写 acceptance：{"what":"30 字内可见变化","where":"回复里给过的链接","how":"怎么验"}。')
DELIVERY_PART = DELIVERY_RULE + "\n- " + ACCEPTANCE_RULE
IMAGES_RULE = (
    '- 运行中要发给用户看的图写进 show_images：[{"path":"绝对路径","note":"说明"}]，默认只发在当前话题串里；'
    '只有登录二维码这类不立刻扫就会过期、必须用户当下处理的图才加 "urgent":true（普通验收截图、样张对比图不加 urgent），'
    "仅本轮运行中生效，等用户扫码或确认时保持本轮运行。"
)


# CHECKPOINT_RULES as a topic's turn has them with 话题优先 on: PARALLEL_RULE and SECOND_LOOK_RULE before the three tiers, in
# ASK_RULE's place, and PLAN_TIERS in PLAN_RULE's; the rest word for word.
TOPIC_FIRST_RULES = CHECKPOINT_RULES.replace(ASK_RULE, "\n".join((PARALLEL_RULE, SECOND_LOOK_RULE, ASK_TIERS))).replace(
    PLAN_RULE, PLAN_TIERS)
assert ASK_TIERS in TOPIC_FIRST_RULES and PLAN_TIERS in TOPIC_FIRST_RULES and ASK_RULE not in TOPIC_FIRST_RULES

# 夜间自动推进 (core/night_auto_advance.py): a topic's turn has it while the owner's 托管模式 is 夜间托管 or 忙碌托管 (app/turns/runs.py
# checkpoint_rules); only a question marked so may go on by itself, and only a single choice with one 推荐 option outside the five kinds.
NIGHT_AUTO_RULE = (
    "- 自动推进（用户在设置里开了托管）：托管时段里或忙碌托管期间发出的问题卡，过了用户设的时间没人回，"
    "Bridge 会按推荐项替用户选了往下走。"
    '只有选错了也能撤回、按推荐项往下做用户也能接受的单选题，才在那道题上加 "night_auto":true 和 "kind":"other"（两个都要写，'
    '没写 kind 的不会自动推进），这道题还得有唯一一个标“（推荐）”的选项；'
    f"{ASK_SHORT}、用户明说要自己定的、卡住才问的、多选题、要授权或要密钥的题，以及合入主干、推到远端、批量换配置、跨设备命令的题都不要加，"
    "加了也不生效。自动选的不算用户同意或授权，也不写进长期决定；后面碰到要用户定的事照常问。"
)

# A lead's turn keeps no checkpoint (WAVE12 C4): this line stands where a turn's checkpoint contract would (app/turns/runs.py).
LEAD_RULE = "- 负责人这一轮不写检查点、不用检查点问用户：要用户定的事用 project_ask（Bridge 在这一轮结束时出问题卡），进展用 project_note。"


def checkpoint_rules(*, steps=True, delivery=True, images=True, topic_first=False, night_auto=False) -> str:
    """CHECKPOINT_RULES and, as asked, the parts only some turns use (NIGHT_AUTO_RULE, STEPS_RULE, DELIVERY_RULE with
    ACCEPTANCE_RULE, IMAGES_RULE), in that order: the checkpoint contract a turn's rules carry. All of it but NIGHT_AUTO_RULE by
    default, as a topic's turn has it. ``topic_first``: a topic's turn with 话题优先 on (TOPIC_FIRST_RULES in CHECKPOINT_RULES'
    place); ``night_auto``: 托管 has a schedule on or the temporary window open (core/night_auto_advance.py ``on``)."""
    return "\n".join((TOPIC_FIRST_RULES if topic_first else CHECKPOINT_RULES, *((NIGHT_AUTO_RULE,) if night_auto else ()),
                      *((STEPS_RULE,) if steps else ()),
                      *((DELIVERY_PART,) if delivery else ()), *((IMAGES_RULE,) if images else ())))


# An owner's message about an image to show at once (a login to scan, a screenshot to act on): a turn whose rules lack
# IMAGES_RULE is given it in its message (``images_note``).
IMAGE_WORDS = re.compile(r"二维码|扫码|扫一下|登录|登陆|截图|截屏|截个图|图片|screenshot|qr ?code", re.IGNORECASE)


def images_note(text) -> str:
    """IMAGES_RULE as a note of a turn's message when ``text`` (the owner's words) is about an image (IMAGE_WORDS); ''."""
    return IMAGES_RULE.removeprefix("- ") if IMAGE_WORDS.search(str(text or "")) else ""

# 话题要点 (COVEY_PROJECT_TIDY, core/topic_gist.py): put in each turn's message of an ordinary topic or a project's topic, after
# the checkpoint file (app/turns/runs.py), never into the rules above, so a topic's rules stay the same with the switch on or off.
# Written when the topic has none or its goal or scope moved (#31): a follow-up question no longer costs a checkpoint write.
# A turn that writes none leaves the last one as it is (app/project/project_tidy.py saw keeps only what a turn wrote); a topic that
# never wrote one is read whole once by 整理专项 (app/project/project_sorter.py backfill).
TOPIC_GIST_RULE = (
    "话题要点：这个话题还没有要点，或这一轮让它的目标或涉及的范围变了，才在检查点里写 topic_gist（检查点里别的字段照常保留）；"
    "没变就不用写，Bridge 沿用上一份。写这个话题本质上在做什么："
    '{"essence":"本质，对象 + 要达成的事，一句话","goal":"现在的目标：要做成什么，不写进度和状态；做完了照抄原来的目标","involves":"涉及的仓库、系统、环节",'
    '"related":["相关话题的 T 号"],"changed":"和上次比变了什么，第一次写就写“第一次”"}。'
    "本质要读了整段对话再写，不写标题里第一件具体的事，也不写这件事现在所在的环节；开头聊的是一件事、后来改成了另一件，就写现在这件；"
    "用平常话写，不抄旧标题里的简称。"
)
GIST_BEFORE = "下面是上次的话题要点：目标和范围都没变就不写；变了就整份重写，本质变了在 changed 里写清从什么变成什么。"
GIST_NONE = "（这个话题还没有话题要点，这一轮第一次写。）"


def gist_note(previous_lines: str) -> str:
    """TOPIC_GIST_RULE with the topic's current gist (core/topic_gist.py lines) after GIST_BEFORE, or GIST_NONE for a topic
    that has none."""
    return TOPIC_GIST_RULE + "\n" + (GIST_BEFORE + "\n" + previous_lines if previous_lines else GIST_NONE)


REPO_PURPOSES = 5  # Lines of ``repo_purposes`` a checkpoint gives, at most.
REPO_NOTE_CHARS = 200  # One line of them, at most: the 用途 box of the 常用路径 page (core/path_memory.py NOTE_MAX).


def checkpoint_repo_purposes(cp) -> list[dict]:
    """The checkpoint's ``repo_purposes`` (T1098: what a repository of 常用路径 without a 用途 is for, the one line the turn
    was asked to write by app/turns/repos_turn.py REPO_NOTE_RULE) as [{path, note}]: an absolute path, normalized, and one line of
    at most REPO_NOTE_CHARS; at most REPO_PURPOSES, a wrong shape left out. Which paths are taken is app/launch/path_notes.py's."""
    raw = cp.get("repo_purposes") if isinstance(cp, dict) else None
    rows = [raw] if isinstance(raw, dict) else raw if isinstance(raw, list) else []
    out = []
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("path"), str) or not isinstance(row.get("note"), str):
            continue
        where = row["path"].strip()
        text = " ".join(row["note"].split())[:REPO_NOTE_CHARS]
        if where.startswith("/") and text:
            out.append({"path": os.path.normpath(where), "note": text})
    return out[:REPO_PURPOSES]


def checkpoint_gist(cp):
    """The checkpoint's ``topic_gist`` as written (an object or text; None without one): core/topic_gist.py parse reads it."""
    raw = cp.get("topic_gist") if isinstance(cp, dict) else None
    return raw if isinstance(raw, (dict, str)) and raw else None


# The optional ``steps`` and ``delivery`` of CHECKPOINT_RULES, as the Bridge reads them (``checkpoint_steps``,
# ``checkpoint_delivery``): a model's slip (a wrong type, an unknown state, a second doing, a long title) is cut to
# what can be shown, never an error.
STEP_STATES = ("done", "doing", "todo")
STEP_TITLE_CHARS = 30
MAX_STEPS = 20
DELIVERY_FIELDS = ("commit", "deployed", "verified")
# Each field read as written up to this (the answer card's 改动 fold shows it all, not
# "…10:1…"); the cap keeps the fold within a card's budget (cards/elements.py CARD_BYTES).
DELIVERY_CHARS = 2000
CHANGE_LINE_WIDTH = 30  # The 改动 fold's one line after "改动 · " (``change_summary``), cut alone when wider.
COMMIT_SHOWN = 7  # A full hex commit id on that line.
COMMIT_WIDTH = 12  # A commit not a hex id on that line: its first words.


def _words(value, limit):
    if not isinstance(value, (str, int, float)) or isinstance(value, bool):
        return ""
    text = " ".join(str(value).split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def checkpoint_steps(cp) -> list:
    """The checkpoint's ``steps`` as [{title, state}], at most MAX_STEPS, each title at most STEP_TITLE_CHARS; an item
    that is not an object with a title is left out, an unknown state reads todo, a doing after the first reads todo."""
    raw = cp.get("steps") if isinstance(cp, dict) else None
    steps, doing = [], False
    for item in raw if isinstance(raw, list) else ():
        if not isinstance(item, dict):
            continue
        title = _words(item.get("title"), STEP_TITLE_CHARS)
        if not title:
            continue
        state = str(item.get("state") or "").strip().lower()
        state = state if state in STEP_STATES else "todo"
        if state == "doing":
            state, doing = ("todo", doing) if doing else ("doing", True)
        steps.append({"title": title, "state": state})
        if len(steps) == MAX_STEPS:
            break
    return steps


def checkpoint_delivery(cp) -> dict:
    """The checkpoint's ``delivery`` as {commit, deployed, verified} strings of at most DELIVERY_CHARS, {} when it
    has none of them. A list of commits reads as one string of them, space separated."""
    raw = cp.get("delivery") if isinstance(cp, dict) else None
    if not isinstance(raw, dict):
        return {}
    commit = raw.get("commit")
    if isinstance(commit, list):
        raw = {**raw, "commit": " ".join(_words(item, DELIVERY_CHARS) for item in commit if _words(item, DELIVERY_CHARS))}
    found = {name: _words(raw.get(name), DELIVERY_CHARS) for name in DELIVERY_FIELDS}
    return found if any(found.values()) else {}


ACCEPTANCE_FIELDS = ("what", "where", "how")
ACCEPTANCE_CHARS = {"what": 60, "where": 300, "how": 300}
LINK = re.compile(r"(?:https?://|applink\.feishu\.cn/|lark://)[^\s<>()（）\"'`，。；、]+", re.IGNORECASE)
LOCAL_HOST = re.compile(r"^(?:https?://)?(?:localhost|127\.\d+\.\d+\.\d+|0\.0\.0\.0|\[::1\])(?:[:/]|$)", re.IGNORECASE)


def checkpoint_acceptance(cp) -> dict:
    """The checkpoint's ``acceptance`` (ACCEPTANCE_RULE) as {what, where, how} strings, each cut to its
    ACCEPTANCE_CHARS; {} without a what or a how to show."""
    raw = cp.get("acceptance") if isinstance(cp, dict) else None
    if not isinstance(raw, dict):
        return {}
    found = {name: _words(raw.get(name), ACCEPTANCE_CHARS[name]) for name in ACCEPTANCE_FIELDS}
    return found if found["what"] or found["how"] else {}


def acceptance_link(where) -> str:
    """The first link in ``where`` the owner can click (https, a Feishu applink), '' for none: a local address
    (localhost, 127.0.0.1) is not one."""
    for match in LINK.finditer(str(where or "")):
        url = match.group().rstrip(".,;:!?）)")
        if not LOCAL_HOST.match(url):
            return url if "://" in url else "https://" + url
    return ""


COMMIT_SPLIT = re.compile(r"[\s,，、;；]+")
GENERATION = re.compile(r"第\s*(\d+)\s*代")


HEX = re.compile(r"[0-9a-fA-F]{7,40}")


def delivery_commits(delivery) -> list:
    """The commits ``delivery`` (``checkpoint_delivery``) names, in its order, each once: "a6bc148 9d3aecd" or
    "a6bc148、9d3aecd" both read as two. Words not all commit ids ("bridge/x 分支") are one, as written."""
    text = str((delivery or {}).get("commit") or "").strip()
    words = [word for word in COMMIT_SPLIT.split(text) if word]
    if not all(HEX.fullmatch(word) for word in words):
        return [text] if text else []
    return list(dict.fromkeys(words))


# A delivery's ``deployed`` that says it was not deployed (an empty one says nothing at all).
NOT_DEPLOYED = re.compile(r"(?:未|没|没有|不|尚未|暂未|还没有?|待|等[^，。；,;]{0,12})\s*(?:部署|上线|发布)|not (?:yet )?deployed"
                          r"|^\s*(?:无|none|n/?a|-|—|否|no)\s*$", re.IGNORECASE)


def deployed(delivery) -> bool:
    """Whether a checkpoint's ``delivery`` says its turn deployed something."""
    words = str((delivery or {}).get("deployed") or "").strip()
    return bool(words) and not NOT_DEPLOYED.search(words)


def shows_change(delivery, files_changed=False) -> bool:
    """Whether a turn's answer card shows its 改动 fold: its
    checkpoint's ``delivery`` names a commit; or, without one, the Bridge saw the turn change files in its workspace
    (``files_changed``: core/diff.py wrote the turn's diff, the job's ``diff_json_path``) and the delivery says
    something. A research, report or Q&A turn shows none, even with a delivery written."""
    if not delivery:
        return False
    return bool(delivery_commits(delivery)) or bool(files_changed and any(delivery.get(name) for name in DELIVERY_FIELDS))


def short_commit(commit) -> str:
    """A full hex commit id cut to COMMIT_SHOWN characters; anything else as written."""
    commit = str(commit or "")
    if len(commit) > COMMIT_SHOWN + 1 and all(char in "0123456789abcdefABCDEF" for char in commit):
        return commit[:COMMIT_SHOWN]
    return commit


def _width(text) -> int:
    """``text``'s width in a card, an ASCII character 1, any other 2."""
    return sum(1 if ord(char) < 0x2E80 else 2 for char in text)


def _fit(text, width) -> str:
    """``text`` cut to ``width`` (``_width``), its end "…" when cut."""
    if _width(text) <= width:
        return text
    while text and _width(text) > width - 1:
        text = text[:-1]
    return text + "…"


# ``verified`` is what the model says it checked, nobody's acceptance: the fold says 已自检, not 已验收 (which a
# reader took for the owner's or the Bridge's check). Words that say it was not checked ("尚未在手机上验证") are 未自检.
UNCHECKED = re.compile(r"^\s*(?:(?:尚未|暂未|还未|还没有?|没有?|未)[^，。；、,.;]{0,10}?(?:验证|验收|测试|自检|测过|跑过)"
                       r"|待(?:验证|验收|测试|自检)|untested\b|not (?:yet )?(?:verified|tested|checked)\b"
                       r"|(?:无|none|n/?a)\s*$)", re.IGNORECASE)


def checked(delivery) -> bool:
    """Whether ``delivery`` says something was checked: ``verified`` has words and they do not open by saying it was
    not (``UNCHECKED``)."""
    words = str((delivery or {}).get("verified") or "")
    return bool(words.strip()) and not UNCHECKED.search(words)


def change_summary(delivery, width=CHANGE_LINE_WIDTH) -> str:
    """``delivery`` in one line, the 改动 fold's title after "改动 · ": "951327a · 第 331 代 · 已自检" (the first
    commit short, "+1" for one more when the line has room; the deployment's "第 N 代" when it names one, else its
    first words, as many as leave room for 自检; 已自检 or 未自检, ``checked``), at most ``width`` wide (``_width``: a topic's side panel shows "改动 · " and 30, a
    sample wrapped its last word at 36) and cut alone when wider; '' without a delivery."""
    if not delivery:
        return ""
    commits = delivery_commits(delivery)
    first = _fit(short_commit(commits[0]), COMMIT_WIDTH) if commits else "未提交"
    deployed = str(delivery.get("deployed") or "")
    generation = GENERATION.search(deployed)
    verified = "已自检" if checked(delivery) else "未自检"
    room = width - _width(first) - _width(verified) - 2 * _width(" · ")  # 自检 stays: the deployment's words are cut.
    deployed = f"第 {generation.group(1)} 代" if generation else _fit(deployed, room) if deployed else "未部署"
    more = f"{first} +{len(commits) - 1}" if len(commits) > 1 else first
    line = " · ".join((more, deployed, verified))
    if _width(line) > width:
        line = " · ".join((first, deployed, verified))
    return _fit(line, width)


# ``delivery_line``: a delivery in a line, each field cut alone (C7): the first commits, the deployment, the check.
DELIVERY_LABELS = (("commit", "提交"), ("deployed", "部署"), ("verified", "验收"))
COMMITS_LISTED = 3
DELIVERY_SHOWN = {"commit": 40, "deployed": 40, "verified": 60}  # A commit that is not a hex id: its words, as the others.


def delivery_line(delivery) -> str:
    """``delivery`` ({commit, deployed, verified}, ``checkpoint_delivery``) in one line, each field cut alone:
    "提交 a6bc148 9d3aecd 51c2e07 +2；部署 第 12 代；验收 …": at most COMMITS_LISTED commits, a hex id of COMMIT_SHOWN
    characters, ``+N`` for the rest; the deployment and the check (and a commit that is not a hex id) cut to their
    DELIVERY_SHOWN characters, "…" where cut. '' without a field."""
    parts = []
    for name, label in DELIVERY_LABELS:
        value = " ".join(str((delivery or {}).get(name) or "").split())
        if not value:
            continue
        words = [word for word in COMMIT_SPLIT.split(value) if word] if name == "commit" else []
        if words and HEX.fullmatch(words[0]):  # Commit ids (a list cut short at its end counts its pieces too).
            value = " ".join(word[:COMMIT_SHOWN] for word in words[:COMMITS_LISTED]) + (
                f" +{len(words) - COMMITS_LISTED}" if len(words) > COMMITS_LISTED else "")
        else:
            value = _words(value, DELIVERY_SHOWN[name])
        parts.append(f"{label} {value}")
    return "；".join(parts)


SUMMARY_CHARS = 300
# Lines of a reply that only head what follows: a Markdown heading, a line in bold alone, a rule, a code fence, or a
# few characters ending in a colon (as core/turn_words.py request_line skips them).
HEADING = re.compile(r"^(?:#{1,6}\s|\*\*[^*]+\*\*[:：]?$|[-*_]{3,}$|```|.{0,11}[:：]$)")


def reply_opening(text) -> str:
    """The first paragraph of ``text`` that says something, its lines that are not headings (``HEADING``) on one line;
    '' for none."""
    for block in re.split(r"\n\s*\n", str(text or "")):
        lines = [line.strip() for line in block.splitlines()]
        words = [line for line in lines if line and not HEADING.match(line)]
        if words:
            return " ".join(" ".join(words).split())
    return ""


def turn_summary(record, checkpoint=None, limit=SUMMARY_CHARS) -> str:
    """What became of the turn of job ``record`` in at most ``limit`` characters (C7: a member's receipt, the lead's
    table of topics, the butler's list of topics): its checkpoint's ``phase`` and ``delivery`` (``delivery_line``),
    else the first paragraph of its reply that is not a heading (``reply_opening``). ``checkpoint``: the turn's
    checkpoint as read; None reads the record's copy of them (core/longtask.py writes ``phase`` and ``delivery`` as it
    sees them), so a list of every topic opens no file. A phase the Bridge wrote before the model wrote one is none."""
    record = record if isinstance(record, dict) else {}
    cp = checkpoint if isinstance(checkpoint, dict) else {}
    phase = " ".join(str(cp.get("phase") or record.get("phase") or "").split())
    delivery = checkpoint_delivery(cp) or checkpoint_delivery({"delivery": record.get("delivery")})
    said = "；".join(part for part in (phase if phase not in UNSET_PHASES else "", delivery_line(delivery)) if part)
    return _words(said or reply_opening(record.get("final_text")), limit)


def clock_steps(steps, times, now) -> dict:
    """{title: {started, ended}} (epoch seconds) after seeing ``steps`` at ``now``, from the ``times`` seen before: a
    step's first doing starts it, its first done ends it, doing again (a step taken back) drops its end, todo drops
    both; the same state again changes nothing. A step done without a doing seen has its end alone. Steps no longer
    listed are dropped."""
    times = times if isinstance(times, dict) else {}
    found = {}
    for step in steps:
        old = times.get(step["title"])
        seen = {key: value for key, value in (old.items() if isinstance(old, dict) else ())
                if key in ("started", "ended") and isinstance(value, (int, float)) and not isinstance(value, bool)}
        if step["state"] == "doing":
            seen.setdefault("started", now)
            seen.pop("ended", None)
        elif step["state"] == "done":
            seen.setdefault("ended", now)
        else:
            seen = {}
        if seen:
            found[step["title"]] = seen
    return found


def current_step(steps):
    """(its number from 1, the step) of the doing step, else None."""
    return next(((index, step) for index, step in enumerate(steps, 1) if step["state"] == "doing"), None)


def step_words(steps) -> str:
    """Where ``steps`` are, in one short phrase: "第 3/5 步：<title>", "做完 2/5 步", "5/5 步都做完了" (docs/ui.md 3: 做完, not
    已完成); '' without."""
    if not steps:
        return ""
    total, doing = len(steps), current_step(steps)
    if doing is not None:
        return f"第 {doing[0]}/{total} 步：{doing[1]['title']}"
    done = sum(1 for step in steps if step["state"] == "done")
    return f"{total}/{total} 步都做完了" if done == total else f"做完 {done}/{total} 步"


def checkpoint_note(checkpoint: Path, previous: dict | None = None, *, shown: str = "") -> str:
    """This turn's checkpoint file and, when continuing, the previous status to verify. ``shown``: the path to name when
    the file the model writes is not ``checkpoint`` (a task on a device writes its copy; the hub's is ``checkpoint``)."""
    if previous:
        # The answers are in the message already ("delivery":"unconfirmed" reads as unarrived), and show_images only
        # belongs to the turn that posted it (leaving it in invites the resumed turn to copy and re-send old images).
        omit = ("saved_user_answers", "show_images")
        previous = {k: v for k, v in previous.items() if k not in omit}
        if isinstance(previous.get("checkpoint"), dict):
            previous["checkpoint"] = {k: v for k, v in previous["checkpoint"].items() if k not in omit}
    # What the dead turn's subagents delivered is a block of its own (``subagents_note``), not JSON in the status.
    delivered = (previous or {}).get("subagents")
    previous = {k: v for k, v in previous.items() if k != "subagents"} if previous else previous
    return f"本任务检查点文件：{shown or checkpoint}" + (
        "\n上次任务状态（仅供核查，不能直接信任为已完成）：\n" + json.dumps(previous, ensure_ascii=False)
        if previous
        else ""
    ) + subagents_note(delivered)


END_WORDS = {"finished": "做完", "failed": "出错", "unfinished": "没做完"}


def subagents_note(delivered) -> str:
    """The block of what the previous turn's subagents delivered (``delivered``: ``{"items": [{"description", "end",
    "text"}], "more": count, "files": [path]}`` as app/turns/subagent_recovery.py writes it); '' for none or anything else."""
    if not isinstance(delivered, dict) or not isinstance(delivered.get("items"), list):
        return ""
    lines = []
    for item in delivered["items"]:
        if isinstance(item, dict) and isinstance(item.get("description"), str):
            end = END_WORDS.get(item.get("end"), "没做完")
            text = item.get("text") if isinstance(item.get("text"), str) and item.get("text") else "（没有文字）"
            lines.append(f"- {item['description']}（{end}）：{text}")
    if not lines:
        return ""
    files = [f for f in delivered.get("files") or [] if isinstance(f, str)]
    more = delivered.get("more") if type(delivered.get("more")) is int and delivered["more"] > 0 else 0
    tail = [f"另有 {more} 个子 Agent 的结果写在：" + "、".join(files)] if more and files else (
        ["更完整的结果写在：" + "、".join(files)] if files else [])
    return ("\n\n上一轮的这些子 Agent 已经交付：直接用它们的结果，不要重做；标“没做完”的才需要接着做，先核对再动手。\n"
            + "\n".join(lines + tail))


def audit_recovery(previous: dict, directory: Path, *, stat_paths=None) -> dict:
    """Check local artifact presence without executing actions from a checkpoint. ``stat_paths`` (a topic on a device,
    ``core/devices.py stat_paths``): ``directory`` is then the device's directory as text and the paths are looked at
    there, in one call, by the device: a list of ``{path, exists, size, escapes}`` per path, or an exception when it
    could not be asked (every path is then listed as not inspected, never as missing)."""
    cp = previous.get("checkpoint", previous)
    if not isinstance(cp, dict):
        cp = {}
    checks = []
    artifacts = cp.get("artifacts", [])
    if stat_paths is not None:
        return _audit_remote(cp, str(directory), [raw for raw in (artifacts[:100] if isinstance(artifacts, list) else [])
                                                  if isinstance(raw, str)], stat_paths)
    for raw in artifacts[:100] if isinstance(artifacts, list) else []:
        if not isinstance(raw, str):
            continue
        path = expand_user(raw)
        if path is None:  # "~name" of no user: no file to look at.
            checks.append({"path": raw, "exists": False})
            continue
        if not path.is_absolute():
            path = directory / path
        resolved = path.resolve()
        if not resolved.is_relative_to(directory.resolve()):
            checks.append({"path": raw, "state": "outside_workspace_not_inspected"})
            continue
        try:
            info = resolved.stat()
            checks.append({"path": str(resolved), "exists": True, "bytes": info.st_size})
        except OSError:
            checks.append({"path": str(resolved), "exists": False})
    return {
        "checked_at": utc_now_iso(),
        "workdir": str(directory.resolve()),
        "artifacts": checks,
        "external_tasks_require_verification": cp.get("external_tasks", []),
        "instruction": "外部任务尚未核验，先查询任务状态；禁止直接重复提交。已有文件也必须核验内容是否完整。",
    }


def _audit_remote(cp: dict, directory: str, raws: list, stat_paths) -> dict:
    try:
        found = list(stat_paths(raws)) if raws else []
    except Exception:  # noqa: BLE001 - the device did not answer: what it holds is not known
        found = None
    checks = []
    for index, raw in enumerate(raws):
        item = found[index] if found is not None and index < len(found) else None
        if item is None:
            checks.append({"path": raw, "state": "device_not_inspected"})
        elif item.get("escapes"):
            checks.append({"path": raw, "state": "outside_workspace_not_inspected"})
        elif item.get("exists"):
            checks.append({"path": item.get("path", raw), "exists": True, "bytes": item.get("size", 0)})
        else:
            checks.append({"path": item.get("path", raw), "exists": False})
    return {
        "checked_at": utc_now_iso(),
        "workdir": directory,
        "artifacts": checks,
        "external_tasks_require_verification": cp.get("external_tasks", []),
        "instruction": "外部任务尚未核验，先查询任务状态；禁止直接重复提交。已有文件也必须核验内容是否完整。",
    }


QUESTION_ONLY_REPLY = "本轮只返回了问题，未提供方案或说明。"

def checkpoint_reply_display(reply: str, question: str, deferred: bool) -> str:
    # Exact comparison only. Do not infer missing plans from length or wording.
    if deferred and (not reply.strip() or reply.strip() == question.strip()):
        return QUESTION_ONLY_REPLY
    if deferred and question.strip():
        body, separator, tail = reply.rstrip().rpartition("\n\n")
        if separator and body.strip() and tail.strip() == question.strip():
            return body.rstrip()
    return reply


# A checkpoint's questions as a turn wrote them, made into what a question card takes (T891 B5): a model that wrote an id
# as a number, left one out, wrote a question as a string, put its words in ``header`` only or options as strings (or with
# ``text``/``title`` for ``label``), or said ``multiSelect``, had its form refused (问题登记失败), and every later message of
# its topic waited for a redelivery that failed the same way; one that wrote ``questions`` without ``question`` stood 等你
# with no card. Questions already as the card takes them come back as they were, field for field.
FREE_QUESTION_ID = "answer"  # The one question made of a checkpoint's ``question`` when it lists none.
FREE_QUESTION_HEADER = "补充信息"
MULTIPLE_ALIASES = ("multiSelect", "multi_select")  # Claude's own question tool, and its snake-case slip.
LABEL_ALIASES = ("text", "title")


def _label(value):
    """An option's label as a string, '' for none (a bool is none: never a label a model meant)."""
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return ""
    return str(value).strip()


def _option(raw):
    """``raw`` as an option ({"label", ...}), None when it has no label to show."""
    if isinstance(raw, (str, int, float)) and not isinstance(raw, bool):
        label = _label(raw)
        return {"label": label} if label else None
    if not isinstance(raw, dict):
        return None
    if _label(raw.get("label")):
        return raw if isinstance(raw.get("label"), str) else {**raw, "label": _label(raw["label"])}
    for alias in LABEL_ALIASES:
        if _label(raw.get(alias)):
            option = {key: value for key, value in raw.items() if key != alias}
            option["label"] = _label(raw[alias])
            return option
    return None


def _question(raw):
    """``raw`` as a question with ``question`` words, None when it has none or asks for a secret (``isSecret``: a card
    never collects one). Its id is left for ``normalize_questions``."""
    if isinstance(raw, str):
        return {"question": raw.strip()} if raw.strip() else None
    if not isinstance(raw, dict) or raw.get("isSecret"):
        return None
    question = dict(raw)
    words = raw.get("question")
    if not (isinstance(words, str) and words.strip()):
        header = raw.get("header")
        if not (isinstance(header, str) and header.strip()):
            return None
        question["question"] = header.strip()
    if "multiple" not in question:
        for alias in MULTIPLE_ALIASES:
            if alias in question:
                question["multiple"] = question[alias] is True
                break
    for alias in MULTIPLE_ALIASES:
        question.pop(alias, None)
    if "options" in raw:
        raws = raw.get("options")
        options = [made for made in map(_option, raws if isinstance(raws, list) else ()) if made is not None]
        if options != raws:
            if options:
                question["options"] = options
            else:
                question.pop("options")
    return question


def normalize_questions(questions, summary) -> list:
    """A checkpoint's ``questions`` as a question card takes them (app/questions/checkpoint_questions.py defer): each a dict with a
    string ``id``, unique (a number as its digits, none ``q<n>``, a repeat with ``-2``, ``-3``…), and ``question`` words
    (a string entry is them; else ``header``'s), its options each a dict with a ``label`` (a string is one; ``text`` or
    ``title`` stands for it; one without is dropped), ``multiSelect``/``multi_select`` as ``multiple``; any other field
    (``kind``, ``context``, ``multiple``, ``sample``…) kept as it is. A question without words, or one asking for a secret
    (``isSecret``), is dropped. No list, or an empty one: one free question of ``summary`` (the checkpoint's
    ``question``). ValueError when nothing is left to ask. Pure: reads and writes nothing."""
    if not isinstance(questions, list) or not questions:
        words = summary.strip() if isinstance(summary, str) else ""
        if not words:
            raise ValueError("检查点没有可问的问题")
        return [{"id": FREE_QUESTION_ID, "header": FREE_QUESTION_HEADER, "question": words}]
    made, taken = [], set()
    for index, raw in enumerate(questions, 1):
        question = _question(raw)
        if question is None:
            continue
        given = question.get("id")
        if isinstance(given, str) and given.strip():
            base = given.strip()
        elif isinstance(given, int) and not isinstance(given, bool):
            base = str(given)
        else:
            base = f"q{index}"
        name, n = base, 1
        while name in taken:
            n += 1
            name = f"{base}-{n}"
        taken.add(name)
        if question.get("id") != name:
            question["id"] = name
        made.append(question)
    if not made:
        raise ValueError("检查点问题结构无效或不支持（没有题面，或要的是密钥）")
    return made


def question_summary(cp) -> str:
    """What checkpoint ``cp`` asks in one text: its ``question``, else its questions' words one a line; '' for none."""
    words = cp.get("question") if isinstance(cp, dict) else None
    if isinstance(words, str) and words.strip():
        return words.strip()
    try:
        return "\n".join(q["question"] for q in normalize_questions(cp.get("questions") if isinstance(cp, dict) else None, ""))
    except ValueError:
        return ""


def needs_owner(cp) -> bool:
    """Whether checkpoint ``cp`` waits for the owner: ``requires_user`` true and something to ask (``question_summary``).
    One that says it waits but asks nothing does not (it stood 等你 with no card to answer)."""
    return isinstance(cp, dict) and cp.get("requires_user") is True and bool(question_summary(cp))
