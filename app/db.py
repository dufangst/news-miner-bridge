from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator


SCHEMA = """
CREATE TABLE IF NOT EXISTS topics (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    query TEXT NOT NULL,
    schedule TEXT NOT NULL DEFAULT '0 8 * * *',
    channel TEXT NOT NULL DEFAULT 'feishu',
    enabled INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS reports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    topic_id INTEGER,
    topic_name TEXT NOT NULL,
    title TEXT NOT NULL,
    summary TEXT NOT NULL,
    sources TEXT NOT NULL DEFAULT '[]',
    markdown TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    error TEXT,
    created_at TEXT NOT NULL,
    FOREIGN KEY(topic_id) REFERENCES topics(id)
);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Database:
    def __init__(self, path: Path):
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.init()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path, timeout=30)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    def init(self) -> None:
        with self.connect() as conn:
            conn.executescript(SCHEMA)

    def list_topics(self, enabled_only: bool = False) -> list[dict[str, Any]]:
        sql = "SELECT * FROM topics"
        if enabled_only:
            sql += " WHERE enabled = 1"
        sql += " ORDER BY id"
        with self.connect() as conn:
            return [dict(row) for row in conn.execute(sql)]

    def get_topic(self, topic_id: int) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM topics WHERE id = ?", (topic_id,)).fetchone()
            return dict(row) if row else None

    def find_topic_by_name(self, name: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM topics WHERE name = ?", (name,)).fetchone()
            return dict(row) if row else None

    def upsert_topic(
        self,
        name: str,
        query: str,
        schedule: str,
        channel: str,
        enabled: bool = True,
    ) -> dict[str, Any]:
        now = utc_now()
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO topics(name, query, schedule, channel, enabled, created_at, updated_at)
                VALUES(?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(name) DO UPDATE SET
                    query=excluded.query,
                    schedule=excluded.schedule,
                    channel=excluded.channel,
                    enabled=excluded.enabled,
                    updated_at=excluded.updated_at
                """,
                (name, query, schedule, channel, int(enabled), now, now),
            )
            row = conn.execute("SELECT * FROM topics WHERE name = ?", (name,)).fetchone()
            return dict(row)

    def delete_topic(self, topic_id: int) -> bool:
        with self.connect() as conn:
            cur = conn.execute("DELETE FROM topics WHERE id = ?", (topic_id,))
            return cur.rowcount > 0

    def add_report(
        self,
        topic_id: int | None,
        topic_name: str,
        title: str,
        summary: str,
        sources: list[dict[str, str]],
        markdown: str,
        status: str,
        error: str | None = None,
    ) -> int:
        with self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO reports(topic_id, topic_name, title, summary, sources, markdown, status, error, created_at)
                VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    topic_id,
                    topic_name,
                    title,
                    summary,
                    json.dumps(sources, ensure_ascii=False),
                    markdown,
                    status,
                    error,
                    utc_now(),
                ),
            )
            return int(cur.lastrowid)

    def update_report(
        self,
        report_id: int,
        *,
        title: str | None = None,
        summary: str | None = None,
        sources: list[dict[str, str]] | None = None,
        markdown: str | None = None,
        status: str | None = None,
        error: str | None = None,
    ) -> None:
        fields: list[str] = []
        values: list[Any] = []
        for column, value in (
            ("title", title),
            ("summary", summary),
            ("markdown", markdown),
            ("status", status),
            ("error", error),
        ):
            if value is not None:
                fields.append(f"{column} = ?")
                values.append(value)
        if sources is not None:
            fields.append("sources = ?")
            values.append(json.dumps(sources, ensure_ascii=False))
        if not fields:
            return
        values.append(report_id)
        with self.connect() as conn:
            conn.execute(f"UPDATE reports SET {', '.join(fields)} WHERE id = ?", values)

    def list_reports(self, limit: int = 20) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM reports ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        reports = []
        for row in rows:
            item = dict(row)
            try:
                item["sources"] = json.loads(item["sources"])
            except json.JSONDecodeError:
                item["sources"] = []
            reports.append(item)
        return reports

    def get_report(self, report_id: int) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM reports WHERE id = ?", (report_id,)).fetchone()
        if not row:
            return None
        item = dict(row)
        try:
            item["sources"] = json.loads(item["sources"])
        except json.JSONDecodeError:
            item["sources"] = []
        return item

    def get_setting(self, key: str, default: str = "") -> str:
        with self.connect() as conn:
            row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
            return row["value"] if row else default

    def set_setting(self, key: str, value: str) -> None:
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO settings(key, value) VALUES(?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value),
            )
