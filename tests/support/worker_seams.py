"""What app/worker.py does around a turn besides running it and delivering the reply, left out
for tests that drive whole turns: one place instead of the same dotted patches in each driver."""
from __future__ import annotations

from unittest import mock

from covey.app import one_min_pages, turn_delivery, worker

# Taken before any test replaces them (a driver may install twice in one test): the fakes copy their signatures.
SNAPSHOT, IMAGES, CLOSE = worker.capture_job_diff_snapshot, turn_delivery.prepare_outgoing_markdown_images, \
    turn_delivery.close_streaming_reply_async
DECISION_UPLOAD, DELIVERY_PAGE = one_min_pages.schedule_decision_page_upload, one_min_pages.may_need_delivery_page
START, STOP = worker.TaskMonitor.start, worker.TaskMonitor.stop


def leave_out_side_work(stack, *, diff=True, images=True, closing=True, monitor=True, pages=True):
    """Replace, for the rest of ``stack``, the worker's side work: the workspace diff snapshot (Git),
    uploading a reply's Markdown images to Feishu (the text goes as written), closing the streaming
    card on a background thread, async 1-minute page background uploads, and the TaskMonitor thread.
    Each is replaced where the worker looks it up (app/worker.py, app/turn_delivery.py or
    app/one_min_pages.py), with its signature, so a call with other arguments still fails."""
    fakes = {(worker, "capture_job_diff_snapshot"): diff and mock.create_autospec(SNAPSHOT, return_value=None),
             (turn_delivery, "prepare_outgoing_markdown_images"):
                 images and mock.create_autospec(IMAGES, side_effect=lambda text, **_: text),
             (turn_delivery, "close_streaming_reply_async"): closing and mock.create_autospec(CLOSE),
             (one_min_pages, "schedule_decision_page_upload"):
                 pages and mock.create_autospec(DECISION_UPLOAD, return_value=False),
             (one_min_pages, "may_need_delivery_page"):
                 pages and mock.create_autospec(DELIVERY_PAGE, return_value=False)}
    for (module, name), fake in fakes.items():
        if fake:
            stack.enter_context(mock.patch.object(module, name, fake))
    if monitor:
        stack.enter_context(mock.patch.object(worker.TaskMonitor, "start", mock.create_autospec(START)))
        stack.enter_context(mock.patch.object(worker.TaskMonitor, "stop", mock.create_autospec(STOP)))
