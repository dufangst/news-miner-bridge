from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator


SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    topic_slug TEXT NOT NULL,
    topic_name TEXT NOT NULL,
    trigger TEXT NOT NULL DEFAULT 'manual',
    status TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    evidence_count INTEGER NOT NULL DEFAULT 0,
    report_id INTEGER,
    error TEXT
);

CREATE TABLE IF NOT EXISTS evidence (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    topic_slug TEXT NOT NULL,
    source_id TEXT NOT NULL,
    url TEXT NOT NULL,
    normalized_url TEXT NOT NULL,
    domain TEXT NOT NULL,
    title TEXT NOT NULL,
    author TEXT,
    published_at TEXT,
    fetched_at TEXT NOT NULL,
    language TEXT,
    text TEXT NOT NULL,
    snippet TEXT,
    content_hash TEXT NOT NULL,
    status TEXT NOT NULL,
    status_code INTEGER,
    error TEXT,
    UNIQUE(run_id, source_id)
);

CREATE INDEX IF NOT EXISTS idx_evidence_topic_hash ON evidence(topic_slug, content_hash);
CREATE INDEX IF NOT EXISTS idx_evidence_normalized ON evidence(normalized_url);

CREATE TABLE IF NOT EXISTS reports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    topic_slug TEXT NOT NULL,
    topic_name TEXT NOT NULL,
    title TEXT NOT NULL,
    markdown TEXT NOT NULL,
    verification_json TEXT NOT NULL,
    source_count INTEGER NOT NULL DEFAULT 0,
    domain_count INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS deliveries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    report_id INTEGER NOT NULL REFERENCES reports(id) ON DELETE CASCADE,
    channel TEXT NOT NULL,
    status TEXT NOT NULL,
    detail TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS pushed_items (
    fingerprint TEXT PRIMARY KEY,
    topic_slug TEXT NOT NULL,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    report_id INTEGER
);
"""


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Database:
    def __init__(self, path: Path | str):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as conn:
            conn.executescript(SCHEMA)

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path, timeout=30)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def create_run(self, topic_slug: str, topic_name: str, trigger: str) -> int:
        with self.connect() as conn:
            cursor = conn.execute(
                "INSERT INTO runs(topic_slug, topic_name, trigger, status, started_at) VALUES(?, ?, ?, 'running', ?)",
                (topic_slug, topic_name, trigger, utc_now()),
            )
            return int(cursor.lastrowid)

    def finish_run(
        self,
        run_id: int,
        *,
        status: str,
        evidence_count: int = 0,
        report_id: int | None = None,
        error: str | None = None,
    ) -> None:
        with self.connect() as conn:
            conn.execute(
                "UPDATE runs SET status=?, finished_at=?, evidence_count=?, report_id=?, error=? WHERE id=?",
                (status, utc_now(), evidence_count, report_id, error, run_id),
            )

    def add_evidence(self, run_id: int, item: dict[str, Any]) -> int:
        with self.connect() as conn:
            cursor = conn.execute(
                """
                INSERT INTO evidence(
                    run_id, topic_slug, source_id, url, normalized_url, domain, title, author,
                    published_at, fetched_at, language, text, snippet, content_hash, status,
                    status_code, error
                ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    item["topic_slug"],
                    item["source_id"],
                    item["url"],
                    item["normalized_url"],
                    item["domain"],
                    item["title"],
                    item.get("author"),
                    item.get("published_at"),
                    item["fetched_at"],
                    item.get("language"),
                    item["text"],
                    item.get("snippet"),
                    item["content_hash"],
                    item.get("status", "ok"),
                    item.get("status_code"),
                    item.get("error"),
                ),
            )
            return int(cursor.lastrowid)

    def list_evidence(self, run_id: int) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM evidence WHERE run_id=? ORDER BY source_id", (run_id,)
            ).fetchall()
        return [dict(row) for row in rows]

    def latest_evidence(self, topic_slug: str, *, hours: int = 72, limit: int = 100) -> list[dict[str, Any]]:
        cutoff = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat(timespec="seconds")
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT e.* FROM evidence e
                JOIN runs r ON r.id = e.run_id
                WHERE e.topic_slug = ? AND r.started_at >= ? AND e.status = 'ok'
                ORDER BY e.id DESC LIMIT ?
                """,
                (topic_slug, cutoff, limit),
            ).fetchall()
        return [dict(row) for row in rows]

    def add_report(
        self,
        *,
        run_id: int,
        topic_slug: str,
        topic_name: str,
        title: str,
        markdown: str,
        verification: dict[str, Any],
        source_count: int,
        domain_count: int,
        status: str = "ready",
    ) -> int:
        with self.connect() as conn:
            cursor = conn.execute(
                """
                INSERT INTO reports(run_id, topic_slug, topic_name, title, markdown,
                                    verification_json, source_count, domain_count, status, created_at)
                VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    topic_slug,
                    topic_name,
                    title,
                    markdown,
                    json.dumps(verification, ensure_ascii=False),
                    source_count,
                    domain_count,
                    status,
                    utc_now(),
                ),
            )
            return int(cursor.lastrowid)

    def add_delivery(self, report_id: int, channel: str, status: str, detail: str = "") -> None:
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO deliveries(report_id, channel, status, detail, created_at) VALUES(?, ?, ?, ?, ?)",
                (report_id, channel, status, detail, utc_now()),
            )

    def get_report(self, report_id: int) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT r.*, (SELECT COUNT(*) FROM evidence e WHERE e.run_id=r.run_id) AS evidence_count
                FROM reports r WHERE r.id=?
                """,
                (report_id,),
            ).fetchone()
            if row is None:
                return None
            deliveries = conn.execute(
                "SELECT channel, status, detail, created_at FROM deliveries WHERE report_id=? ORDER BY id",
                (report_id,),
            ).fetchall()
        item = dict(row)
        item["verification"] = json.loads(item.pop("verification_json"))
        item["deliveries"] = [dict(delivery) for delivery in deliveries]
        return item

    def list_reports(self, limit: int = 20) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT id, topic_slug, topic_name, title, source_count, domain_count, status, created_at "
                "FROM reports ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(row) for row in rows]

    def list_runs(self, limit: int = 30) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM runs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [dict(row) for row in rows]

    def recently_pushed(self, fingerprints: list[str], days: int) -> set[str]:
        if not fingerprints:
            return set()
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds")
        placeholders = ",".join("?" for _ in fingerprints)
        with self.connect() as conn:
            rows = conn.execute(
                f"SELECT fingerprint FROM pushed_items WHERE fingerprint IN ({placeholders}) AND last_seen_at >= ?",
                (*fingerprints, cutoff),
            ).fetchall()
        return {row["fingerprint"] for row in rows}

    def mark_pushed(self, fingerprints: list[str], topic_slug: str, report_id: int) -> None:
        if not fingerprints:
            return
        now = utc_now()
        with self.connect() as conn:
            conn.executemany(
                """
                INSERT INTO pushed_items(fingerprint, topic_slug, first_seen_at, last_seen_at, report_id)
                VALUES(?, ?, ?, ?, ?)
                ON CONFLICT(fingerprint) DO UPDATE SET last_seen_at=excluded.last_seen_at, report_id=excluded.report_id
                """,
                [(fingerprint, topic_slug, now, now, report_id) for fingerprint in fingerprints],
            )

    def prune_old_data(self, days: int = 180) -> None:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds")
        with self.connect() as conn:
            conn.execute("DELETE FROM runs WHERE started_at < ?", (cutoff,))
            conn.execute("DELETE FROM pushed_items WHERE last_seen_at < ?", (cutoff,))
