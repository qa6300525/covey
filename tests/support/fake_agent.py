#!/usr/bin/env python3
"""A scripted stand-in for a stream-json Agent, run as a real child by the device process tests.

Every stdin line is JSON. ``{"say": <object>}`` prints the object as one line of its own (a ``control_request``, a
JSON-RPC request, anything); ``{"exit": N}`` ends with code N; any other line is echoed back as ``{"echo": <line>}``.
The first line printed is ``{"ready": <pid>}``. ``--count N`` also prints ``{"n": i}`` every ``--delay`` seconds.
"""
import argparse
import json
import os
import select
import sys
import time


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--count", type=int, default=0)
    parser.add_argument("--delay", type=float, default=0.05)
    parser.add_argument("--max-seconds", type=float, default=float(os.environ.get("TEST_FAKE_HARNESS_MAX_SECONDS", "900")))
    args = parser.parse_args()
    deadline = time.monotonic() + args.max_seconds if args.max_seconds > 0 else None
    out = sys.stdout.buffer

    def emit(value):
        out.write(json.dumps(value).encode() + b"\n")
        out.flush()

    emit({"ready": os.getpid()})
    number, next_at, reading = 0, time.time(), True
    inbuf = bytearray()
    while True:
        if deadline is not None and time.monotonic() >= deadline:
            return 0
        if args.count and number >= args.count:
            return 0  # The count is done: end like an Agent that finished its turn.
        if not reading and not args.count:
            return 0
        wait = max(0.0, next_at - time.time()) if args.count else 0.2
        if reading and (b"\n" in inbuf or select.select([0], [], [], wait)[0]):
            if b"\n" not in inbuf:
                chunk = os.read(0, 65536)
                if not chunk:
                    reading = False
                    if not inbuf:
                        continue
                    line = bytes(inbuf)
                    inbuf.clear()
                else:
                    inbuf.extend(chunk)
                    if b"\n" not in inbuf:
                        continue
                    idx = inbuf.index(b"\n")
                    line = bytes(inbuf[:idx + 1])
                    del inbuf[:idx + 1]
            else:
                idx = inbuf.index(b"\n")
                line = bytes(inbuf[:idx + 1])
                del inbuf[:idx + 1]
            text = line.decode("utf-8", "replace").rstrip("\n")
            try:
                command = json.loads(text)
            except ValueError:
                command = None
            if isinstance(command, dict) and "exit" in command:
                return int(command["exit"])
            if isinstance(command, dict) and "say" in command:
                emit(command["say"])
            else:
                emit({"echo": text})
        elif not reading:
            time.sleep(wait)
        if number < args.count and time.time() >= next_at:
            emit({"n": number})
            number += 1
            next_at = time.time() + args.delay


if __name__ == "__main__":
    sys.exit(main())
