"""Read-only, bounded local health snapshots; silence is not a connection failure."""
from __future__ import annotations

import logging
import os

from covey.app.turns import live
from covey.feishu import ws_intake
from covey.feishu.events import consumers_snapshot
from covey.core import agy_tools, project_memory, storage_watch
from covey.core.loops import degraded_workers
from covey.core.process import process_identity

LOG = logging.getLogger(__name__)


def bridge_snapshot(runtime, workers, state_dir=None):

    consumers = consumers_snapshot()
    threads = {name: thread.is_alive() for name, thread in dict(workers).items()}
    feishu_enabled = bool(getattr(runtime, 'feishu_enabled', True))
    channels_reg = getattr(runtime, 'channels', None)
    channel_rows = {}
    if channels_reg is not None and hasattr(channels_reg, 'status_snapshot'):
        snap = channels_reg.status_snapshot()
        if isinstance(snap, dict):
            for cid, st in snap.items():
                channel_rows[cid] = {
                    'state': st.state,
                    'ready': bool(st.ready),
                    **({'detail': st.detail} if st.detail else {}),
                    **({'error_code': st.error_code} if st.error_code else {}),
                }
    raw_connection = getattr(runtime, 'connection_health', None)
    connection = raw_connection if isinstance(raw_connection, dict) else {}
    web_sync = getattr(runtime, 'web_sync_health', None)
    if feishu_enabled:
        required = ('im.message.receive_v1', 'card.action.trigger')
        healthy = (all(consumers.get(key, {}).get('ready') and consumers[key]['handling_seconds'] < 60
                       for key in required) and all(threads.values()))
        if connection.get('status') in {'stalled', 'disconnected', 'unresponsive'}:
            healthy = False
        transport = {'event_transport': 'sdk'} if ws_intake.active() else {}  # Only when SDK intake started.
        remote_connection = connection or {'status': 'starting'}
    else:
        healthy = all(threads.values())
        if isinstance(web_sync, dict) and web_sync.get('status') == 'degraded':
            healthy = False
        if any(not row['ready'] for row in channel_rows.values()):
            healthy = False
        transport = {'event_transport': 'none'}
        remote_connection = connection or {'status': 'none'}
    availability = getattr(runtime, 'availability_health', None)
    degraded = degraded_workers(runtime)
    # The state directory's disk (core/storage_watch.py): a refused write, slow locks and reads, only when there are.
    storage = storage_watch.snapshot()
    channel = live.snapshot()  # The 本机实时通道 (app/turns/live.py), only when it is on: the default snapshot is unchanged.
    agy_dropped = agy_tools.active_left_out(state_dir) if state_dir else []
    memory_health = None
    if state_dir:
        try:
            diag = project_memory.diagnose_waterline(state_dir)
            if diag.get('flagged_count'):
                memory_health = diag
        except (OSError, ValueError, TypeError):
            memory_health = None
    # The plugins' processes (app/plugins/supervisor.py), only when there are: a plugin never makes the Bridge degraded.
    manager = getattr(runtime, 'plugins', None)
    plugins = {}
    snapshot_fn = getattr(manager, 'health_snapshot', None)
    if callable(snapshot_fn):
        try:
            raw_plugins = snapshot_fn()
        except Exception as exc:  # noqa: BLE001 - a plugin snapshot failure never degrades Bridge health
            log_fn = getattr(runtime, 'log', None)
            msg = f'plugin health snapshot failed: {type(exc).__name__}: {exc}'
            if callable(log_fn):
                log_fn(msg)
            else:
                LOG.warning('%s', msg)
        else:
            if isinstance(raw_plugins, dict):
                plugins = raw_plugins
    return {**transport, **({'storage': storage} if storage else {}), **({'live': channel} if channel else {}),
            **({'agy_tools_left_out': agy_dropped} if agy_dropped else {}),
            **({'project_memory': memory_health} if memory_health else {}),
            **({'plugins': plugins} if plugins else {}),
            **({'web_sync': dict(web_sync)} if isinstance(web_sync, dict) and web_sync else {}),
            **({'channels': channel_rows} if channel_rows else {}), 'schema_version': 1,
            'process': process_identity(os.getpid()),
            'status': 'ready' if healthy and not runtime.shutdown.is_set() else 'degraded',
            'consumers': consumers, 'workers': threads,
            **({'worker_health': degraded} if degraded else {}),
            'queued_jobs': runtime.jobs.queue.qsize(),
            'remote_connection': remote_connection,
            'model_access': availability or 'not_probed'}
