"""Stop one identity-checked task tree, including children with their own sessions.

Freeze before discovery so an old runner cannot deliver success while being stopped.
Use pidfds, never process names or an unverified/recycled PID. No network operations.
"""
import os
from pathlib import Path
import signal
import time

from covey.core.procfs import all_ppids, stat
from covey.core.process import process_identity


def _stop_tree_posix(expected, *, timeout=8, before_kill=None):
    """Identity-checked tree freeze and kill on systems without ``pidfd_open`` / ``/proc`` (macOS)."""
    frozen = []
    deadline = time.monotonic() + timeout

    def freeze(pid, expected_identity=None, parent=None):
        before = process_identity(pid)
        if expected_identity is not None and before != expected_identity:
            raise RuntimeError('identity_changed')
        if before is None:
            return
        row = stat(pid)
        if parent is not None and (row is None or row.ppid != parent):
            return
        os.kill(pid, signal.SIGSTOP)
        after = process_identity(pid)
        if after is not None and after != before:
            try:
                os.kill(pid, signal.SIGCONT)
            except OSError:
                pass
            raise RuntimeError('identity_changed')
        frozen.append(before)
        while time.monotonic() < deadline:
            row = stat(pid)
            if row is None or row.state in {'T', 't', 'Z'}:
                return
            time.sleep(.005)
        raise RuntimeError('freeze_unconfirmed')

    try:
        freeze(expected['pid'], expected)
        index = 0
        while index < len(frozen):
            if time.monotonic() > deadline or len(frozen) > 2048:
                raise RuntimeError('tree_budget')
            pid = frozen[index]['pid']
            index += 1
            seen = {r['pid'] for r in frozen}
            children_map = {}
            for cpid, ppid in all_ppids().items():
                children_map.setdefault(ppid, []).append(cpid)
            for child in children_map.get(pid, ()):
                if child not in seen:
                    try:
                        freeze(child, parent=pid)
                    except ProcessLookupError:
                        pass
                    seen.add(child)
        if before_kill is not None:
            before_kill(frozen)
        for row in reversed(frozen):
            rpid = row['pid']
            after = process_identity(rpid)
            if after == row or after is None:
                try:
                    if os.getpgid(rpid) == rpid:
                        os.killpg(rpid, signal.SIGKILL)
                    else:
                        os.kill(rpid, signal.SIGKILL)
                except OSError:
                    pass
        while time.monotonic() < deadline:
            if all(process_identity(row['pid']) != row for row in frozen):
                return {'confirmed': True, 'reason': 'owned_tree_stopped', 'processes': frozen}
            time.sleep(.02)
        return {'confirmed': False, 'reason': 'cleanup_unconfirmed', 'processes': frozen}
    except (OSError, RuntimeError) as exc:
        for row in reversed(frozen):
            after = process_identity(row['pid'])
            if after == row or after is None:
                try:
                    os.kill(row['pid'], signal.SIGKILL)
                except OSError:
                    pass
        return {'confirmed': False, 'reason': type(exc).__name__, 'processes': frozen}


def stop_tree(identity, *, timeout=8, before_kill=None):
    expected = {k: identity.get(k) for k in ('pid', 'start_ticks', 'boot_id')}
    if not expected.get('pid') or process_identity(expected['pid']) != expected:
        return {'confirmed': False, 'reason': 'runner_identity_mismatch', 'processes': []}
    if not hasattr(os, 'pidfd_open') or not os.path.isdir('/proc'):
        return _stop_tree_posix(expected, timeout=timeout, before_kill=before_kill)
    frozen, handles = [], []
    deadline = time.monotonic() + timeout

    def freeze(pid, expected_identity=None, parent=None):
        before = process_identity(pid)
        if expected_identity is not None and before != expected_identity:
            raise RuntimeError('identity_changed')
        if before is None:
            return
        row = stat(pid)  # None when gone or unreadable, as process_identity takes it.
        if parent is not None and (row is None or row.ppid != parent):
            return  # The child exited/reparented; never act on a recycled PID.
        fd = os.pidfd_open(pid)
        if process_identity(pid) != before:
            os.close(fd)
            raise RuntimeError('identity_changed')
        handles.append(fd)
        signal.pidfd_send_signal(fd, signal.SIGSTOP)
        frozen.append(before)
        while time.monotonic() < deadline:
            row = stat(pid)
            if row is None or row.state in {'T', 't', 'Z'}:
                return
            time.sleep(.001)
        raise RuntimeError('freeze_unconfirmed')

    try:
        freeze(expected['pid'], expected)
        index = 0
        while index < len(frozen):
            if time.monotonic() > deadline or len(frozen) > 2048:
                raise RuntimeError('tree_budget')
            pid = frozen[index]['pid']
            index += 1
            seen = {r['pid'] for r in frozen}
            for thread in (Path('/proc') / str(pid) / 'task').iterdir():
                try:
                    children = (thread / 'children').read_text().split()
                except FileNotFoundError:
                    continue
                for value in children:
                    child = int(value)
                    if child not in seen:
                        try:
                            freeze(child, parent=pid)
                        except ProcessLookupError:
                            pass
                        seen.add(child)
        # Descendants first, runner last; all were frozen, none can spawn replacements.
        if before_kill is not None:
            before_kill(frozen)
        for fd in reversed(handles):
            try:
                signal.pidfd_send_signal(fd, signal.SIGKILL)
            except ProcessLookupError:
                pass
        while time.monotonic() < deadline:
            if all(process_identity(row['pid']) != row for row in frozen):
                return {'confirmed': True, 'reason': 'owned_tree_stopped', 'processes': frozen}
            time.sleep(.02)
        return {'confirmed': False, 'reason': 'cleanup_unconfirmed', 'processes': frozen}
    except (OSError, RuntimeError) as exc:
        # A partial failure must not leave an unreported, permanently frozen tree.
        for fd in reversed(handles):
            try:
                signal.pidfd_send_signal(fd, signal.SIGKILL)
            except OSError:
                pass
        return {'confirmed': False, 'reason': type(exc).__name__, 'processes': frozen}
    finally:
        for fd in handles:
            os.close(fd)
