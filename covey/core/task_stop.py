"""The owner's stop of a task in its task runner: the click it goes as, and its way to the runner without the Bridge.

A runner owns its job and takes a stop only as the click on 停止 of the job's card (app/task_controls.py stop_action), so
every stop that is no click there goes as one (``stop_click``). Both the Bridge and external stop callers write the inbox
through core/run_dir.py ``send_click``; when the inbox disk write fails, ``stop_runner`` falls back to ``run_dir.signal_stop``
if the runner advertised ``stop_signal`` in wake.json.
"""
from __future__ import annotations

from pathlib import Path

from covey.core import butler_tracks, run_dir
from covey.core.butler import is_butler_root_or_track
from covey.core.jobs import JOB_STOP_ACTION_KIND
from covey.core.topics import remember_topic_message

STOP_ALIAS = "project-stop-"  # The message a stop's click names, no card's: an alias of its topic.


def _topic_family(topic: str, chat: str) -> tuple[str, ...]:
    if is_butler_root_or_track(topic, chat):
        return butler_tracks.family_ids(chat)
    return (topic,)


def _stop_event(topic: str, chat: str, job_id, message_id: str, *, event_id: str, operator: str, by: str = "",
                why: str = "") -> dict:
    action = {
        "kind": JOB_STOP_ACTION_KIND,
        "job_id": str(job_id),
        "message_id": message_id,
        **({"by": by} if by else {}),
        **({"why": why} if why else {}),
    }
    return {
        "chat_id": chat,
        "message_id": STOP_ALIAS + topic,
        "event_id": event_id,
        "operator_id": operator,
        "action_value": action,
    }


def stop_click(state_dir: Path, topic: str, chat: str, job_id, message_id: str, *, event_id: str, operator: str,
               by: str = "", why: str = "") -> dict:
    """The click on 停止 of job ``job_id`` (its message ``message_id``) of ``topic`` in ``chat``. It names an alias of
    the topic's own, written once (``remember_topic_message``) so older runners still route it to that topic without
    rewriting the alias file on every stop click."""
    remember_topic_message(Path(state_dir), topic, chat, STOP_ALIAS + topic)
    return _stop_event(topic, chat, job_id, message_id, event_id=event_id, operator=operator, by=by, why=why)


def stop_runner(state_dir: Path, key: str, job_id: int, topic: str, *, event_id: str) -> str:
    """Send a stop of job ``job_id`` (its key ``key``) on ``topic`` directly to the job's live task runner.
    Returns '' once sent, else why not. When the inbox disk write fails, falls back to ``run_dir.signal_stop``
    if the runner advertised ``stop_signal`` in wake.json."""
    directory = run_dir.run_dir(state_dir, key)
    try:
        handoff = run_dir.read_steady(directory / run_dir.HANDOFF)
        fields, owner = handoff["job"]["fields"], str(handoff["owner"] or "")
        job_topic, chat, message_id = str(fields["topic_id"]), str(fields["chat_id"]), str(fields["message_id"])
        same_job = int(fields["job_id"]) == job_id
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return f"no handoff to go by ({type(exc).__name__})"
    if not same_job or job_topic not in _topic_family(topic, chat):
        return "the run directory is another job's"
    if not run_dir.runner_here(directory):
        return "no live task runner"
    try:
        click = stop_click(state_dir, job_topic, chat, job_id, message_id, event_id=event_id, operator=owner, by="web")
    except OSError:
        # Alias dir on the network disk failed; runners with memory direct-stop do not need the alias file.
        click = _stop_event(job_topic, chat, job_id, message_id, event_id=event_id, operator=owner, by="web")
    try:
        run_dir.send_click(directory, click)
        return ""
    except OSError as exc:
        if run_dir.signal_stop(directory):
            return ""
        return f"inbox write failed ({type(exc).__name__})"
