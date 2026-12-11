"""Private, bounded, best-effort JSONL transaction journal."""
import json
import os
import sys
from datetime import datetime, timezone
from collections import deque
from contextlib import contextmanager
from contextvars import ContextVar
from uuid import uuid4

LIMIT = 1024 * 1024
CURRENT = ContextVar("transaction", default=None)

@contextmanager
def transaction(identifier=None):
    token = CURRENT.set(identifier or uuid4().hex)
    try:
        yield CURRENT.get()
    finally:
        CURRENT.reset(token)

def emit(state, event, **fields):
    # Writers hold the existing switcher lock. Never pass raw command output,
    # configuration contents, environment values or exception messages.
    try:
        record = {"timestamp": datetime.now(timezone.utc).isoformat(),
                  "transaction": CURRENT.get(), "event": event, **fields}
        data = (json.dumps(record, ensure_ascii=False, separators=(",", ":"))+"\n").encode()
        if len(data) > LIMIT:
            return
        path = state/"transactions.jsonl"
        state.mkdir(mode=0o700, parents=True, exist_ok=True)
        if path.exists() and path.stat().st_size+len(data)>LIMIT:
            os.replace(path, state/"transactions.jsonl.1")
        fd = os.open(path, os.O_WRONLY|os.O_CREAT|os.O_APPEND|os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd,"wb") as stream:
            os.fchmod(stream.fileno(),0o600)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
    except (OSError, ValueError, TypeError) as exc:
        # Even a closed stderr must not interfere with profile recovery.
        try:
            print("Transaction journal unavailable: "+type(exc).__name__, file=sys.stderr)
        except OSError:
            pass

def history(state, limit=30):
    records = deque(maxlen=limit)
    for name in ("transactions.jsonl.1","transactions.jsonl"):
        try:
            with (state/name).open(encoding="utf-8",errors="replace") as stream:
                for line in stream:
                    try:
                        record=json.loads(line)
                        if isinstance(record,dict):
                            records.append(record)
                    except ValueError:
                        continue
        except FileNotFoundError:
            continue
    return list(records)
