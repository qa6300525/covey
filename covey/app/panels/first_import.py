"""首次导入卡 at the Bridge (core/first_import.py, cards/first_import.py): once the import ./install starts in the background
is done, one card at the top of the owner's private chat says what it took and what one click adds, and takes the clicks.

- The card (record ``<state>/import/card.json``, core/first_import.py ``update_card``): sent once a deployment, after the
  welcome card, by the ``first_import`` thread, which a new deployment (its welcome card still to be sent) or one with an
  import folder starts with and which ends once the card is sent (or no import came within WAIT_SECONDS). Sent the way
  app/panels/welcome.py sends its card: the intent written under the record's lock, the send outside it (rule 1).
- 全部导入 (bot_only: it sends messages the butler takes as the owner's): in a thread of its own, the candidates the
  rules found (core/import_candidates.py) go to the 辅助模型 (app/assist.py IMPORT) once to tell which were left unfinished
  and with what; each repository noted (at most KNOWN_REPOS) once for its 知识条目 (core/knowledge.py ``save``, by
  ``import``); what the owner said again and again once for 规矩, each put in 待审核 (core/memory_gate.py ``write``,
  ``pending``); each project candidate is handed to the butler as a message of the bot's taken as the owner's (as the
  welcome card's examples are: ``hear``), which opens the project with its 负责人 as he would for a typed one.
- 接着做 (bot_only): one unfinished thing handed to the butler the same way, with its summary and where its session is.
- 先不导: nothing more is taken. 撤销已导入的: core/first_import.py ``undo`` (the 常用路径 it noted, the history index), the
  知识条目 it wrote dropped, the 规矩 it put in 待审核 rejected; the projects the butler opened are the owner's to end.

Every click is the owner's (Access.is_owner), taken once (claim_once), on the card sent only."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time

from covey.app import assist
from covey.app.butler import track_judge
from covey.app.card_lanes import after_ack
from covey.app.butler.track_judge import Failed
from covey.cards import first_import as cards
from covey.core import first_import as imports
from covey.core import history_index, import_candidates, knowledge, limits, memory_gate, memory_review, welcome
from covey.core import home as homes
from covey.core.card_sequence import file_card, reserve
from covey.core.state import claim_once, utc_now_iso
from covey.feishu.events import REPLY_CONTEXT
from covey.feishu.messenger import CardWriteOp, deliver_card

FIRST = 20  # Seconds after the start before the first look.
POLL = 30  # How often the thread looks for a finished import.
MAX_BACKOFF = 600  # Cap on exponential backoff after SQLite or filesystem read errors.
WAIT_SECONDS = 3 * 3600  # How long a new deployment waits for its import to appear before the thread ends.
TRIES = 6  # Sends one process makes before it leaves the card to the next start.
KNOWN_REPOS = 5  # Repositories whose 知识条目 one click writes.
ASK_SECONDS = 240
INBOUND = "inbound-messages"  # app/clicks/card_routing.py INBOUND_DIR: one marker per click taken in.
SENDING, SENT, UNCERTAIN = "sending", "sent", "uncertain"
JUDGE_SYSTEM = (
    "你在帮一位开发者整理他本机 Claude Code、Codex 的旧会话。下面每段会话摘录有编号 i、项目、分支、第一句请求、最后一句请求、"
    "最后的回答和规则看到的信号。逐段判断是不是做到一半搁下了：还有没做完的改动、在等一个结论、被打断了。是的话用中文写清做到哪、"
    "还差什么，120 字以内，只写摘录里有的事。再给每个专项候选写一句目标，40 字以内。只输出一行 JSON："
    "{\"unfinished\":[{\"i\":0,\"open\":true,\"summary\":\"…\"}],\"projects\":[{\"i\":0,\"goal\":\"…\"}]}")
KNOWLEDGE_SYSTEM = (
    "下面是一个仓库在会话里常跑的命令（带次数）和几段结论。写最多 4 条以后用得上的知识：怎么跑测试、怎么构建或部署、踩过的坑。"
    "每条一句中文，40 字以内，只写摘录里有依据的，没有就不写。只输出一行 JSON："
    "{\"entries\":[{\"kind\":\"practice\",\"text\":\"…\"}]}，kind 是 practice（做法）、pitfall（坑）或 fact（事实）。")
RULES_SYSTEM = (
    "下面是一位开发者在会话里说过的、像长期要求的话，每句带它出现在几个会话里。合并成最多 5 条规矩：意思相同的合成一条；"
    f"只针对某一次任务的不要，{memory_gate.ENV_PROMPT_WORDS}也不要（它归主目录 AGENTS.md）；"
    f"每条一句中文，{limits.LEARNED_RULE_ZI} 字以内，说清要做什么或不要做什么。只管某个仓库的，在 repo 写仓库名，否则写空。"
    "只输出一行 JSON：{\"rules\":[{\"text\":\"…\",\"repo\":\"\"}]}")


def _answer(raw, name) -> list:
    """The list ``name`` of the model's one-line JSON answer; Failed when it holds none."""
    text = track_judge.answer_text(raw)
    decoder, at = json.JSONDecoder(), str(text or "").find("{")
    while at >= 0:
        try:
            value, _ = decoder.raw_decode(text, at)
        except ValueError:
            value = None
        if isinstance(value, dict) and isinstance(value.get(name), list):
            return [item for item in value[name] if isinstance(item, dict)]
        at = text.find("{", at + 1)
    raise Failed("bad_output")


def _slim(row, keys) -> dict:
    return {key: row.get(key) for key in keys}


def drawn(record) -> dict:
    """The card's view as it is to be drawn now: the one it was sent with, its decision, what a click took."""
    return {**(record.get("view") or {}), "state": record.get("decision") or cards.PENDING,
            "outcome": record.get("outcome") or "", "done": record.get("done") or {}, "resumed": record.get("resumed") or {}}


class FirstImport:
    """``hear(event, ctx)``: the Bridge's entry of a Feishu message (app/clicks/card_routing.py handle_event)."""

    def __init__(self, runtime, messenger, voice, topics, hear) -> None:
        self.runtime, self.messenger, self.voice, self.topics, self.hear = runtime, messenger, voice, topics, hear

    # The thread ------------------------------------------------------------------------------------------------

    def threads(self):
        """The ``first_import`` thread while the card is still to be sent, on a new deployment or one with an import."""
        state = self.runtime.state_dir
        if state is None or imports.read_card(state).get("state") in (SENT, UNCERTAIN):
            return ()
        if imports.folder(state).is_dir() or welcome.read(state).get("state") in (welcome.PENDING, welcome.SENDING):
            return (("first_import", self.run),)
        return ()

    def run(self, ctx) -> None:
        if self.runtime.shutdown.wait(FIRST):
            return
        deadline, tries, errors = time.monotonic() + WAIT_SECONDS, 0, 0
        while tries < TRIES:
            try:
                if imports.read_card(ctx.state_dir).get("state") in (SENT, UNCERTAIN):
                    break
                batch = imports.latest(ctx.state_dir)
                if batch is None and time.monotonic() > deadline:
                    break
                if batch is not None and batch.get("state") in (imports.FAILED, imports.UNDONE):
                    break
                welcomed = welcome.read(ctx.state_dir).get("state") not in (welcome.PENDING, welcome.SENDING)
                if batch is not None and batch.get("state") == imports.DONE and welcomed and self.runtime.owner_open_id:
                    tries += 1
                    if self.send(ctx, batch) in (SENT, UNCERTAIN):
                        break
                errors = 0
            except (sqlite3.Error, OSError) as exc:
                errors += 1
                tries = max(tries, errors)
                wait = min(MAX_BACKOFF, POLL * (2 ** (errors - 1)))
                detail = f": {str(exc)[:120]}" if str(exc) else ""
                tail = f"; retrying in {wait} s" if tries < TRIES else "; giving up until next start"
                self.runtime.log(f"first import send failed ({tries}/{TRIES}): {type(exc).__name__}{detail}{tail}")
                if tries >= TRIES:
                    break
                if self.runtime.shutdown.wait(wait):
                    return
                continue
            if self.runtime.shutdown.wait(POLL):
                return
        self.runtime.shutdown.wait()  # Sent, or never to be: supervised would only start it again.

    # Sending ---------------------------------------------------------------------------------------------------

    def candidates(self, ctx) -> dict:
        home = str(homes.of(ctx))
        state = ctx.state_dir
        return {"unfinished": import_candidates.unfinished(state, home=home),
                "projects": import_candidates.projects(state, home=home),
                "rules": import_candidates.rule_lines(state, home=home)}

    def view(self, ctx, batch, found) -> dict:
        """What the card shows (cards/first_import.py), read here and now: no Feishu call."""
        counts = history_index.counts(ctx.state_dir)
        repos = [item.get("name") for item in batch.get("repos") or [] if item.get("name")]
        known = min(len(repos), KNOWN_REPOS)
        return {"batch": batch["batch"], "days": batch.get("days"), "kept_days": (batch.get("retention") or {}).get("days"),
                "sessions": {"claude": counts.get("claude", 0), "codex": counts.get("codex", 0)},
                "turns": counts.get("turns", 0), "repos": repos, "repos_known": known,
                "unfinished": [_slim(row, ("repo", "branch", "when", "last", "why")) for row in found["unfinished"]],
                "projects": [_slim(row, ("repo", "branch", "days", "turns", "first")) for row in found["projects"]],
                "calls": 1 + known + (1 if found["rules"] else 0)}

    def send(self, ctx, batch) -> str:
        """One send of the card for ``batch``: to the owner's private chat when known, else to his open_id."""
        owner = self.runtime.owner_open_id or ""
        if not owner or imports.read_card(ctx.state_dir).get("state") in (SENT, UNCERTAIN):
            return imports.read_card(ctx.state_dir).get("state") or ""
        found = self.candidates(ctx)
        view = self.view(ctx, batch, found)
        card_id = deliver_card(self.messenger, CardWriteOp.CREATE, ctx.profile,
                               card=cards.card(view)).card_id
        if not card_id:
            self.runtime.log("first import card not created")
            return ""
        chat = self.runtime.access.owner_chat()

        def intent(record):
            if record.get("state") in (SENT, UNCERTAIN):
                return None
            return {**record, "state": SENDING, "batch": batch["batch"], "card_id": card_id, "view": view,
                    "candidates": found, "decision": cards.PENDING, "tries": int(record.get("tries") or 0) + 1,
                    "sending_at": utc_now_iso()}
        record = imports.update_card(ctx.state_dir, intent)
        if record.get("state") != SENDING or record.get("card_id") != card_id:
            return record.get("state") or ""
        # The batch and the card in the key: a record lost (a restore, a hand) and sent again never meets an old key.
        key = self.voice.safe_key(f"first-import-{batch['batch'][-15:]}-{card_id[-12:]}-{record['tries']}")
        if chat:
            sent = deliver_card(self.messenger, CardWriteOp.SEND, ctx.profile,
                                chat_id=chat, card_id=card_id, key=key, voice=self.voice)
        else:
            sent = deliver_card(self.messenger, CardWriteOp.SEND_TO_USER, ctx.profile,
                                open_id=owner, card_id=card_id, key=key)
            chat = sent.chat_id
        message_id, failure = sent.message_id, sent.failure
        if message_id:
            state, fields = SENT, {"message_id": message_id, "chat_id": chat or "", "sequence": 0, "sent_at": utc_now_iso()}
        elif failure is not None and not failure.ambiguous:
            state, fields = "", {"card_id": ""}  # Refused: it did not land; the next look makes a new card.
        else:
            state, fields = UNCERTAIN, {"uncertain_at": utc_now_iso()}
        imports.update_card(ctx.state_dir, lambda saved: {**saved, "state": state, **fields})
        why = f" category={failure.category} code={failure.code or '-'}" if failure is not None and not message_id else ""
        self.runtime.log(f"first import card {state or 'refused'} batch={batch['batch']}{why}")
        return state

    def redraw(self, ctx) -> bool:
        """The card drawn again from its record: one CardKit write, its sequence reserved under the card's lock (rule 3)."""
        state = ctx.state_dir
        record = imports.read_card(state)
        if record.get("state") not in (SENT, UNCERTAIN) or not record.get("card_id"):
            return False
        path = imports.card_path(state)
        with file_card(path, record, shared=False).lock:
            with imports.card_lock(state):
                record = imports.read_card(state)
                sequence = reserve(file_card(path, record, shared=False))
            result = deliver_card(self.messenger, CardWriteOp.PUT, ctx.profile,
                                  card_id=record["card_id"], card=cards.card(drawn(record)), sequence=sequence,
                                  key=f"first-import-{record['card_id'][-16:]}-{sequence}", timeout=10)
        self.runtime.log(f"first import card redrawn ok={result.ok}")
        return result.ok

    # A click ---------------------------------------------------------------------------------------------------

    def matches(self, raw) -> bool:
        return isinstance(raw, dict) and raw.get("kind") in cards.KINDS

    def claim(self, ctx, event, raw, owner):
        """A click on the card (app/unified.py PANELS), else None: the owner's only, once an event, on the card sent."""
        if not self.matches(raw):
            return None
        if not owner:
            return "owner_only"
        event_id = str(event.get("event_id") or "")
        if not event_id or not claim_once(ctx.state_dir / INBOUND,
                                          hashlib.sha256(("first-import:" + event_id).encode()).hexdigest()):
            return "duplicate"
        kind, message = raw["kind"], str(event.get("message_id") or "")
        found = {"outcome": "first_import_stale"}

        def mark(record):
            if record.get("state") not in (SENT, UNCERTAIN) or not message:
                return None
            if record.get("message_id") and record["message_id"] != message:
                return None
            record = {**record, "state": SENT, "message_id": message, "chat_id": record.get("chat_id") or
                      str(event.get("chat_id") or "")}
            decision = record.get("decision") or cards.PENDING
            if kind == cards.ALL and decision in (cards.PENDING, cards.SKIPPED):
                found["outcome"] = "first_import_all"
                return {**record, "decision": cards.RUNNING, "outcome": "正在导入：判断没做完的事、写知识条目、整理规矩。"}
            if kind == cards.SKIP and decision == cards.PENDING:
                found["outcome"] = "first_import_skip"
                return {**record, "decision": cards.SKIPPED,
                        "outcome": "先不导入。历史检索和常用路径照旧能用；以后想导入或撤销，点下面的按钮。"}
            if kind == cards.UNDO and decision in (cards.PENDING, cards.SKIPPED, cards.DONE, cards.FAILED):
                found["outcome"] = "first_import_undo"
                return {**record, "decision": cards.RUNNING, "outcome": "正在撤销。", "undoing": True}
            if kind == cards.RESUME and decision == cards.DONE:
                rows = (record.get("done") or {}).get("unfinished") or []
                try:
                    index = int(raw.get("item"))
                except (TypeError, ValueError):
                    return None
                resumed = dict(record.get("resumed") or {})
                if not 0 <= index < len(rows) or str(index) in resumed:
                    found["outcome"] = "first_import_again"
                    return None
                resumed[str(index)] = "starting"
                found.update(outcome="first_import_resume", index=index, row=rows[index])
                return {**record, "resumed": resumed}
            found["outcome"] = "first_import_done_already"
            return None
        record = imports.update_card(ctx.state_dir, mark)
        outcome = found["outcome"]
        if outcome in ("first_import_all", "first_import_skip", "first_import_undo", "first_import_resume"):
            after_ack(lambda: self.redraw(ctx), beside=True)
        if outcome == "first_import_all":
            after_ack(lambda: self.spawn(self.import_all, ctx))
        elif outcome == "first_import_undo":
            after_ack(lambda: self.spawn(self.undo, ctx))
        elif outcome == "first_import_resume":
            row, chat = found["row"], record.get("chat_id") or str(event.get("chat_id") or "")
            after_ack(lambda: self.resume(ctx, found["index"], row, chat, event_id))
        return outcome

    def spawn(self, work, ctx) -> None:
        threading.Thread(target=work, args=(ctx,), daemon=True, name=f"first-import-{work.__name__}").start()

    # Telling the butler ----------------------------------------------------------------------------------------

    def tell(self, ctx, chat, text, key) -> bool:
        """``text`` into the private chat as a text message of the bot's, taken as the owner's own (``hear``), as the
        welcome card's examples are (app/panels/welcome.py ``start``). Whether it went out."""
        if not chat:
            return False
        message_id = self.messenger.send_text(ctx.profile, chat, text, self.voice.safe_key(key))
        if not message_id:
            return False
        event = {"message_id": message_id, "chat_id": chat, "chat_type": "p2p", "sender_id": self.runtime.owner_open_id or "",
                 "sender_type": "user", "message_type": "text", "content": json.dumps({"text": text}, ensure_ascii=False),
                 REPLY_CONTEXT: True, "create_time": str(int(time.time() * 1000))}
        try:
            self.hear(event, ctx)
        except Exception as exc:  # noqa: BLE001 - the message is in the chat; typed again it is answered
            self.runtime.log(f"first import message not taken in: {type(exc).__name__}")
        return True

    def resume(self, ctx, index, row, chat, event_id) -> None:
        where = f"{row.get('repo')}" + (f"（分支 {row['branch']}）" if row.get("branch") else "")
        text = (f"接着做首次导入找到的事：{where}，目录 {row.get('cwd')}。上次做到：{row.get('summary')}"
                + (f"。原来的会话是 {row['session']}，可以用历史检索查它的细节。" if row.get("session") else "。"))
        sent = self.tell(ctx, chat, text, f"first-import-resume-{event_id}")

        def done(record):
            resumed = dict(record.get("resumed") or {})
            if sent:
                resumed[str(index)] = "sent"
            else:
                resumed.pop(str(index), None)  # Not out: the button again.
            return {**record, "resumed": resumed}
        imports.update_card(ctx.state_dir, done)
        self.runtime.log(f"first import resume {index} sent={sent}")
        self.redraw(ctx)

    # 全部导入 ---------------------------------------------------------------------------------------------------

    def ask(self, ctx, system, data) -> str:
        cwd = imports.folder(ctx.state_dir) / "ask"
        cwd.mkdir(parents=True, exist_ok=True)
        return assist.ask(assist.IMPORT, system, json.dumps(data, ensure_ascii=False), topics=self.topics,
                          limit=ASK_SECONDS, cwd=cwd, manual=True, state=ctx.state_dir, log=self.runtime.log)

    def judge(self, ctx, found) -> tuple[list, dict]:
        """(the unfinished candidates the model says were left, each with its summary; {project index: goal})."""
        rows = found.get("unfinished") or []
        data = {"sessions": [{"i": i, "project": row.get("repo"), "branch": row.get("branch"), "first": row.get("first"),
                              "last": row.get("last"),
                              "answer": import_candidates.last_answer(ctx.state_dir, row.get("session") or ""),
                              "signals": [cards.WHY.get(key, key) for key in row.get("why") or []]}
                             for i, row in enumerate(rows)],
                "projects": [{"i": i, "project": row.get("repo"), "branch": row.get("branch"), "first": row.get("first"),
                              "last": row.get("last")} for i, row in enumerate(found.get("projects") or [])]}
        if not data["sessions"] and not data["projects"]:
            return [], {}
        raw = self.ask(ctx, JUDGE_SYSTEM, data)
        left = []
        for item in _answer(raw, "unfinished"):
            index = item.get("i")
            if isinstance(index, int) and 0 <= index < len(rows) and item.get("open") is True:
                row = rows[index]
                left.append({**_slim(row, ("repo", "branch", "cwd", "session", "src")),
                             "summary": " ".join(str(item.get("summary") or row.get("last") or "").split())[:200]})
        goals = {}
        try:
            for item in _answer(raw, "projects"):
                if isinstance(item.get("i"), int):
                    goals[item["i"]] = " ".join(str(item.get("goal") or "").split())[:80]
        except Failed:
            pass
        return left, goals

    def knowledge_of(self, ctx, repo) -> list:
        found = import_candidates.repo_excerpts(ctx.state_dir, repo["path"])
        if not found["commands"] and not found["finals"]:
            return []
        data = {"repo": repo.get("name"), "commands": [{"command": c, "times": n} for c, n in found["commands"]],
                "conclusions": found["finals"]}
        return _answer(self.ask(ctx, KNOWLEDGE_SYSTEM, data), "entries")[:4]

    def import_all(self, ctx) -> None:
        state = ctx.state_dir
        record = imports.read_card(state)
        found, batch = record.get("candidates") or {}, record.get("batch") or ""
        chat = record.get("chat_id") or ""
        done, undo, notes = {"unfinished": [], "projects": [], "knowledge": 0, "rules": 0}, {"knowledge": [], "reviews": []}, []
        try:
            left, goals = self.judge(ctx, found)
            done["unfinished"] = left
        except (Failed, sqlite3.Error, OSError) as exc:
            left, goals = [], {}
            why = exc.reason if isinstance(exc, Failed) else type(exc).__name__
            notes.append(f"没判断出哪几件没做完（{why}）")
        latest = next((item for item in imports.batches(state) if item.get("batch") == batch), {}) or {}
        for repo in [{"name": item.get("name"), "path": item.get("path")} for item in latest.get("repos") or []][:KNOWN_REPOS]:
            try:
                entries = self.knowledge_of(ctx, repo)
            except (Failed, sqlite3.Error, OSError) as exc:
                why = exc.reason if isinstance(exc, Failed) else type(exc).__name__
                notes.append(f"{repo['name']} 的知识条目没写（{why}）")
                continue
            for entry in entries:
                kind = entry.get("kind") if entry.get("kind") in ("practice", "pitfall", "fact") else "practice"
                text = " ".join(str(entry.get("text") or "").split())[:knowledge.TEXT_LIMIT - 30]
                if not text:
                    continue
                try:
                    saved, new = knowledge.save(state, knowledge.OWNER, kind, f"{repo['name']}：{text}",
                                                why="首次导入从会话里整理", source={"import": batch}, by="import")
                except ValueError:
                    continue
                if new:
                    done["knowledge"] += 1
                    undo["knowledge"].append(saved["id"])
        lines = found.get("rules") or []
        if lines:
            try:
                rules = _answer(self.ask(ctx, RULES_SYSTEM, {"lines": lines}), "rules")[:5]
            except Failed as exc:
                rules = []
                notes.append(f"规矩没整理（{exc.reason}）")
            for rule in rules:
                text = " ".join(str(rule.get("text") or "").split())[:120]
                if not text:
                    continue
                if rule.get("repo"):
                    text = f"在 {str(rule['repo'])[:30]} 里：{text}"
                try:
                    written = memory_gate.write(state, kind="rule", scope="global", text=text, proof=None, by="import",
                                                source="import", pending=True, token=batch)
                except (ValueError, OSError):
                    continue
                if getattr(written, "review", ""):
                    done["rules"] += 1
                    undo["reviews"].append(written.review)
        for index, row in enumerate(found.get("projects") or []):
            goal = goals.get(index) or row.get("first") or ""
            where = f"{row.get('repo')}" + (f"（分支 {row['branch']}）" if row.get("branch") else "")
            text = (f"首次导入：把 {where}{'' if where.endswith('）') else ' '}这段时间的活开成专项，目录 {row.get('path')}。目标：{goal}。"
                    "负责人先整理现状发给我，先不派活。")
            if self.tell(ctx, chat, text, f"first-import-project-{batch}-{index}"):
                done["projects"].append(where)
        outcome = "；".join(notes)

        def finish(record):
            return {**record, "decision": cards.DONE, "done": done, "undo": undo, "outcome": outcome,
                    "finished_at": utc_now_iso()}
        imports.update_card(state, finish)
        self.runtime.log(f"first import all done unfinished={len(done['unfinished'])} projects={len(done['projects'])} "
                         f"knowledge={done['knowledge']} rules={done['rules']}")
        self.redraw(ctx)

    # 撤销已导入的 ------------------------------------------------------------------------------------------------

    def undo(self, ctx) -> None:
        state = ctx.state_dir
        record = imports.read_card(state)
        took = record.get("undo") or {}
        words = []
        try:
            undone = imports.undo(state, record.get("batch") or None)
            words.append(f"去掉了 {len(undone['removed'])} 个常用路径" + ("、删了历史索引" if undone["history"] else ""))
            if undone["kept"]:
                words.append(f"{len(undone['kept'])} 个常用路径后来改过，没去掉")
        except ValueError as why:
            words.append(str(why))
        dropped = 0
        for kid in took.get("knowledge") or []:
            try:
                knowledge.drop(state, kid, "撤销首次导入", by="import")
                dropped += 1
            except ValueError:
                continue
        rejected = 0
        for key in took.get("reviews") or []:
            try:
                memory_review.decide(state, key, "reject")
                rejected += 1
            except (ValueError, KeyError):
                continue
        if dropped:
            words.append(f"作废了 {dropped} 条知识条目")
        if rejected:
            words.append(f"撤回了 {rejected} 条待审核的规矩")
        if (record.get("done") or {}).get("projects"):
            words.append("管家开的专项要在专项卡上点「不要专项」")

        def finish(saved):
            return {**saved, "decision": cards.UNDONE, "outcome": "已撤销：" + "；".join(words) + "。", "undoing": False}
        imports.update_card(state, finish)
        self.runtime.log(f"first import undone knowledge={dropped} reviews={rejected}")
        self.redraw(ctx)

