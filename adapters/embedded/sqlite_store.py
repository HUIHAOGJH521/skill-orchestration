"""SQLite state: trust list, index cache, plans, and receipts."""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path


class SQLiteStateStore:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS trust (
                path TEXT PRIMARY KEY
            );
            CREATE TABLE IF NOT EXISTS index_cache (
                path TEXT PRIMARY KEY,
                sha256 TEXT NOT NULL,
                meta_json TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS plans (
                dag_id TEXT PRIMARY KEY,
                payload_json TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS receipts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id TEXT NOT NULL,
                node_id TEXT NOT NULL,
                payload_json TEXT NOT NULL
            );
            """
        )
        self._conn.commit()

    def get_cached(self, path: str) -> tuple[str, dict] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT sha256, meta_json FROM index_cache WHERE path = ?",
                (path,),
            ).fetchone()
        if row is None:
            return None
        return row[0], json.loads(row[1])

    def put_cached(self, path: str, sha256: str, meta: dict) -> None:
        payload = json.dumps(meta, ensure_ascii=False, sort_keys=True)
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO index_cache (path, sha256, meta_json)
                VALUES (?, ?, ?)
                ON CONFLICT(path) DO UPDATE SET sha256 = excluded.sha256, meta_json = excluded.meta_json
                """,
                (path, sha256, payload),
            )
            self._conn.commit()

    def drop_cached(self, path: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM index_cache WHERE path = ?", (path,))
            self._conn.commit()

    def list_trust(self) -> list[str]:
        with self._lock:
            rows = self._conn.execute("SELECT path FROM trust ORDER BY path").fetchall()
        return [row[0] for row in rows]

    def add_trust(self, path: str) -> None:
        with self._lock:
            self._conn.execute("INSERT OR IGNORE INTO trust (path) VALUES (?)", (path,))
            self._conn.commit()

    def save_plan(self, dag_id: str, payload: dict) -> None:
        encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO plans (dag_id, payload_json)
                VALUES (?, ?)
                ON CONFLICT(dag_id) DO UPDATE SET payload_json = excluded.payload_json
                """,
                (dag_id, encoded),
            )
            self._conn.commit()

    def get_plan(self, dag_id: str) -> dict | None:
        with self._lock:
            row = self._conn.execute("SELECT payload_json FROM plans WHERE dag_id = ?", (dag_id,)).fetchone()
        if row is None:
            return None
        return json.loads(row[0])

    def add_receipt(self, task_id: str, node_id: str, payload: dict) -> None:
        encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        with self._lock:
            self._conn.execute(
                "INSERT INTO receipts (task_id, node_id, payload_json) VALUES (?, ?, ?)",
                (task_id, node_id, encoded),
            )
            self._conn.commit()

    def list_receipts(self, task_id: str | None = None) -> list[dict]:
        with self._lock:
            if task_id is None:
                rows = self._conn.execute(
                    "SELECT payload_json FROM receipts ORDER BY id"
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT payload_json FROM receipts WHERE task_id = ? ORDER BY id",
                    (task_id,),
                ).fetchall()
        return [json.loads(row[0]) for row in rows]

    def close(self) -> None:
        with self._lock:
            self._conn.close()
