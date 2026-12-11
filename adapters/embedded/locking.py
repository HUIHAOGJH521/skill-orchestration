"""Local file locks keyed by the rendered resource_key.

Same-process callers also take an asyncio.Lock. On Windows a file lock is
owned by the process, so the asyncio lock is what serializes two coroutines.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
from pathlib import Path


class FileLockProvider:
    def __init__(self, root: Path):
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)
        self._guards: dict[str, asyncio.Lock] = {}

    def acquire(self, key: str):
        guard = self._guards.get(key)
        if guard is None:
            guard = asyncio.Lock()
            self._guards[key] = guard
        return _HeldLock(self.root, key, guard)


class _HeldLock:
    def __init__(self, root: Path, key: str, guard: asyncio.Lock):
        self.root = root
        self.key = key
        self.guard = guard
        self._handle = None

    async def __aenter__(self):
        await self.guard.acquire()
        digest = hashlib.sha256(self.key.encode("utf-8")).hexdigest()
        path = self.root / f"{digest}.lock"
        handle = path.open("a+b")
        handle.write(b" ")
        handle.flush()
        handle.seek(0)
        self._handle = handle
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        except OSError:
            # The asyncio guard above is the in-process serializer.
            pass
        return self

    async def __aexit__(self, exc_type, exc, tb):
        handle = self._handle
        try:
            if handle is not None:
                if os.name == "nt":
                    import msvcrt

                    try:
                        handle.seek(0)
                        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                    except OSError:
                        pass
                else:
                    import fcntl

                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
                handle.close()
        finally:
            self.guard.release()
        return False
