"""Read-only peer-node query tools for the primary node's butler and project leads (docs/web.md): peer_nodes,
peer_topics, peer_topic_read and peer_search. Enabled only when COVEY_WEB=1 with a primary-node web.json; reuses
app/web/web_push_client.py Client with a short timeout, runs outside record locks, and never writes to peers.
"""
from __future__ import annotations

import re
from urllib.parse import quote, urlencode

from covey.app.butler.butler_env import arg_text, reply
from covey.app.web.web_push_client import Client, WebError
from covey.core import web_sync

PEER_TIMEOUT = 8  # Short timeout (5-10s) so peer lookups never block the main loop.
TURN_CHARS = 1200
SNIPPET_CHARS = 240
NODE_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
T_NUMBER_RE = re.compile(r"^[tT]?(\d+)$")


def _clamp_int(value, default: int, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return default
    return max(low, min(high, value))


def _require_node(args: dict) -> str:
    node = arg_text(args.get("node"), 64).lower()
    if not node or not NODE_RE.match(node):
        raise ValueError("node 必须是合法的副节点机器名（小写字母、数字、- 和 _，不超过 32 字）；不确定可先调 peer_nodes。")
    return node


def _require_client(env):
    if not web_sync.enabled():
        raise ValueError("未开启网页工作台同步（COVEY_WEB!=1），无法只读查询副节点。")
    if not web_sync.primary_configured():
        raise ValueError("未配置主节点 web.json（COVEY_WEB_CONFIG），或当前机器是副节点，无法查询副节点。")
    return env.web_client if env.web_client is not None else Client()


def _get(client, path: str) -> dict:
    try:
        data = client.request("GET", path, timeout=PEER_TIMEOUT)
    except WebError as exc:
        if exc.status == 401:
            raise ValueError("网页服务端拒绝了主节点凭证（HTTP 401），请检查 web.json 的 key_file。") from exc
        if exc.status == 403:
            raise ValueError("网页服务端拒绝了本次副节点查询（HTTP 403）：请确认使用的是主节点密钥且目标话题确属对应副节点。") from exc
        if exc.status == 404:
            raise ValueError("未在网页服务端找到对应的副节点或话题（HTTP 404），可能尚未同步或服务端版本尚未更新。") from exc
        raise ValueError(f"查询网页服务端失败（{exc}），已快速放弃，不影响本地任务。") from exc
    return data if isinstance(data, dict) else {}


def _cut(text, limit: int) -> tuple[str, bool]:
    s = str(text or "").strip()
    if len(s) <= limit:
        return s, False
    return s[:limit].rstrip() + "…", True


def _sync_note(synced_at) -> str:
    val = str(synced_at or "").strip()
    return f"最近同步：{val}" if val else "最近同步：未知（该副节点尚未推送同步时间）"


def _topic_tag(topic: dict) -> str:
    num = topic.get("number")
    key = str(topic.get("key") or "")
    return f"T{num}" if isinstance(num, int) else (key[:16] or "?")


def peer_nodes(env, request) -> dict:
    client = _require_client(env)
    data = _get(client, "/sync/nodes")
    raw_nodes = data.get("nodes") if isinstance(data.get("nodes"), list) else []
    nodes = [item for item in raw_nodes if isinstance(item, dict) and str(item.get("node") or "").strip()]
    if not nodes:
        return reply(True, "当前网页服务端还没有已同步的副节点记录。", count=0, nodes=[])
    lines = [f"已同步副节点（共 {len(nodes)} 台，仅只读查询）："]
    out = []
    for item in nodes:
        node = str(item.get("node") or "").strip()
        label = str(item.get("label") or node).strip()
        at = str(item.get("at") or "").strip() or "未知"
        lines.append(f"- {node}（{label}）｜最近同步：{at}")
        out.append({"node": node, "label": label, "at": at})
    return reply(True, "\n".join(lines), count=len(out), nodes=out)


def peer_topics(env, request) -> dict:
    client = _require_client(env)
    args = request.args or {}
    node = _require_node(args)
    query = arg_text(args.get("query"), 120)
    limit = _clamp_int(args.get("limit"), 20, 1, 50)
    params = {"node": node, "limit": str(limit)}
    if query:
        params["q"] = query
    data = _get(client, f"/sync/peers/topics?{urlencode(params)}")
    topics = [t for t in (data.get("topics") or []) if isinstance(t, dict)]
    questions = [q for q in (data.get("questions") or []) if isinstance(q, dict)]
    total = data.get("total") if isinstance(data.get("total"), int) else len(topics)
    truncated = bool(data.get("truncated")) or total > len(topics)
    synced_at = data.get("synced_at")
    q_by_topic = {str(q.get("topic_key") or ""): q for q in questions}

    header = f"副节点 {node} 话题列表（{_sync_note(synced_at)}；仅只读）"
    if query:
        header += f"｜筛选：{query}"
    if not topics:
        return reply(True, f"{header}\n没有匹配的话题。", node=node, synced_at=synced_at, total=total, shown=0, truncated=False)

    lines = [header]
    for topic in topics:
        tag = _topic_tag(topic)
        key = str(topic.get("key") or "")
        title = str(topic.get("title") or "（无标题）").strip()
        state = str(topic.get("state") or "").strip() or "未知"
        ws = str(topic.get("workspace") or "").strip()
        model = str(topic.get("model_name") or topic.get("model") or topic.get("harness") or "").strip()
        meta = [state]
        if ws:
            meta.append(ws)
        if model:
            meta.append(model)
        if key in q_by_topic:
            meta.append("有待答问题")
        latest, _ = _cut(topic.get("latest") or "", 100)
        line = f"- {tag} [{key}] {title}（{' / '.join(meta)}）"
        if latest:
            line += f"：{latest}"
        lines.append(line)
    if truncated:
        lines.append(f"（共 {total} 个，只列了前 {len(topics)} 个；可传 query 或调大 limit 查看更多）")
    return reply(True, "\n".join(lines), node=node, synced_at=synced_at, total=total, shown=len(topics), truncated=truncated)


def _resolve_peer_topic_key(client, node: str, raw_topic: str) -> str:
    matched = T_NUMBER_RE.match(raw_topic)
    if not matched:
        return raw_topic
    target_num = int(matched.group(1))
    data = _get(client, f"/sync/peers/topics?{urlencode({'node': node, 'number': str(target_num), 'limit': '5'})}")
    for topic in data.get("topics") or []:
        if isinstance(topic, dict) and topic.get("number") == target_num and topic.get("key"):
            return str(topic["key"])
    raise ValueError(f"副节点 {node} 上没有找到 T{target_num}，请先用 peer_topics 确认。")


def peer_topic_read(env, request) -> dict:
    client = _require_client(env)
    args = request.args or {}
    node = _require_node(args)
    raw_topic = arg_text(args.get("topic"), 128)
    if not raw_topic:
        raise ValueError("topic 不能为空，请提供副节点话题的 T 号（如 T12）或 key。")
    want_turns = _clamp_int(args.get("turns"), 3, 1, 10)
    topic_key = _resolve_peer_topic_key(client, node, raw_topic)
    path = f"/sync/peers/topics/{quote(topic_key, safe='')}/turns?{urlencode({'node': node})}"
    data = _get(client, path)
    topic = data.get("topic") if isinstance(data.get("topic"), dict) else {}
    all_turns = [t for t in (data.get("turns") or []) if isinstance(t, dict)]
    returned_turns = len(all_turns)
    total_turns = data.get("total_turns") if isinstance(data.get("total_turns"), int) and data.get("total_turns") >= returned_turns else returned_turns
    server_truncated = bool(data.get("turns_truncated")) or total_turns > returned_turns
    question = data.get("question") if isinstance(data.get("question"), dict) else None
    synced_at = data.get("synced_at")

    tag = _topic_tag(topic)
    title = str(topic.get("title") or "（无标题）").strip()
    state = str(topic.get("state") or "未知").strip()
    ws = str(topic.get("workspace") or "").strip()
    model = str(topic.get("model_name") or topic.get("model") or topic.get("harness") or "").strip()
    lines = [
        f"副节点 {node} 话题 {tag}「{title}」（仅只读）",
        f"key：{topic_key}｜状态：{state}" + (f"｜工作区：{ws}" if ws else "") + (f"｜模型：{model}" if model else ""),
        _sync_note(synced_at),
    ]
    if question and question.get("state") == "open":
        q_items = question.get("questions") if isinstance(question.get("questions"), list) else []
        lines.append(f"当前待答问题：{len(q_items)} 题（仅只读，不可跨节点代答）")

    shown_turns = all_turns[-want_turns:] if all_turns else []
    cut_any = False
    if not shown_turns:
        lines.append("（该话题暂无已同步的轮次正文）")
    else:
        if server_truncated:
            lines.append(f"最近 {len(shown_turns)} 轮（本次返回最近 {returned_turns} 轮，已同步共 {total_turns} 轮，更早轮次已在服务端截断）：")
        else:
            lines.append(f"最近 {len(shown_turns)} 轮（本次返回 {returned_turns} 轮，已同步共 {total_turns} 轮）：")
        for turn in shown_turns:
            seq = turn.get("seq", "?")
            role = str(turn.get("role") or "?").strip()
            status = str(turn.get("status") or "").strip()
            body, cut = _cut(turn.get("body") or turn.get("display") or "", TURN_CHARS)
            cut_any = cut_any or cut
            head = f"--- 第 {seq} 轮 [{role}" + (f" / {status}" if status else "") + "] ---"
            lines.append(head)
            lines.append(body or "（空）")
    notes = []
    if server_truncated:
        notes.append(f"服务端单次最多返回最近 {returned_turns} 轮，已同步总计 {total_turns} 轮")
    if returned_turns > len(shown_turns):
        notes.append(f"本次返回中已省略更早的 {returned_turns - len(shown_turns)} 轮，可调大 turns（最多 10）")
    if cut_any:
        notes.append(f"单轮超过 {TURN_CHARS} 字的正文已截断")
    if notes:
        lines.append("（" + "；".join(notes) + "）")
    return reply(True, "\n".join(lines), node=node, topic_key=topic_key, synced_at=synced_at,
                 total_turns=total_turns, returned_turns=returned_turns, shown_turns=len(shown_turns),
                 server_truncated=server_truncated, truncated=cut_any or server_truncated or returned_turns > len(shown_turns))


def peer_search(env, request) -> dict:
    client = _require_client(env)
    args = request.args or {}
    node = _require_node(args)
    query = arg_text(args.get("query"), 160)
    if not query:
        raise ValueError("query 不能为空。")
    limit = _clamp_int(args.get("limit"), 10, 1, 30)
    path = f"/sync/peers/search?{urlencode({'node': node, 'q': query, 'limit': str(limit)})}"
    data = _get(client, path)
    hits = [h for h in (data.get("hits") or []) if isinstance(h, dict)]
    synced_at = data.get("synced_at")
    header = f"副节点 {node} 搜索「{query}」（{_sync_note(synced_at)}；仅只读）"
    if not hits:
        return reply(True, f"{header}\n没有命中。", node=node, synced_at=synced_at, count=0)
    lines = [header]
    for hit in hits:
        num = hit.get("number")
        key = str(hit.get("topic_key") or "")
        tag = f"T{num}" if isinstance(num, int) else (key[:16] or "?")
        title = str(hit.get("title") or "（无标题）").strip()
        seq = hit.get("seq")
        where = f"第 {seq} 轮" if isinstance(seq, int) else (str(hit.get("source") or "标题/要点"))
        snippet, _ = _cut(hit.get("snippet") or "", SNIPPET_CHARS)
        lines.append(f"- {tag} [{key}] {title}（{where}）：{snippet}")
    if len(hits) >= limit:
        lines.append(f"（最多返回前 {limit} 条命中；可换更具体的关键词缩小范围）")
    return reply(True, "\n".join(lines), node=node, synced_at=synced_at, count=len(hits))


TOOLS = {
    "peer_nodes": peer_nodes,
    "peer_topics": peer_topics,
    "peer_topic_read": peer_topic_read,
    "peer_search": peer_search,
}
