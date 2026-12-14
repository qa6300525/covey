"""Read-only, bounded local health snapshots; silence is not a connection failure."""
from __future__ import annotations

import os

from covey.feishu import ws_intake
from covey.feishu.events import consumers_snapshot
from covey.core import keychain, project_memory
from covey.core.loops import degraded_workers
from covey.core.process import process_identity


def bridge_snapshot(runtime, workers, state_dir=None):

    consumers = consumers_snapshot()
    threads = {
        name: bool(thread.is_alive() or getattr(thread, '_run_once_done', False))
        for name, thread in tuple(workers.items())
    }
    required = ('im.message.receive_v1', 'card.action.trigger')
    healthy = (all(consumers.get(key, {}).get('ready') and consumers[key]['handling_seconds'] < 60
                   for key in required) and all(threads.values()))
    connection = runtime.connection_health
    if connection.get('status') in {'stalled', 'disconnected', 'unresponsive'}:
        healthy = False
    availability = runtime.availability_health
    degraded = degraded_workers(runtime)
    resolved_state = state_dir or getattr(runtime, 'state_dir', None)
    memory_health = None
    if resolved_state:
        try:
            diag = project_memory.diagnose_waterline(resolved_state)
            if diag.get('flagged_count'):
                memory_health = diag
        except (OSError, ValueError, TypeError):
            memory_health = None
    transport = {'event_transport': 'sdk'} if ws_intake.enabled() else {}  # Only then: the default snapshot is unchanged.
    kc = keychain.session_info(include_runtime=True)
    return {**transport, 'schema_version': 1, 'process': process_identity(os.getpid()),
            'status': 'ready' if healthy and not runtime.shutdown.is_set() else 'degraded',
            'consumers': consumers, 'workers': threads,
            **({'worker_health': degraded} if degraded else {}),
            **({'project_memory': memory_health} if memory_health else {}),
            **({'keychain': kc} if kc is not None else {}),
            'queued_jobs': runtime.jobs.queue.qsize(),
            'remote_connection': connection or {'status': 'starting'},
            'model_access': availability or 'not_probed'}
