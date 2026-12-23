"""Transactional, content-addressed run and review storage in SQLite/PostgreSQL."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import sqlite3
import threading
import zlib


def _pack(value):
    # Replay snapshots dominate the JSON payload. Compress once per stored run.
    return zlib.compress(json.dumps(value, separators=(",", ":"), allow_nan=False).encode(), level=3)


def _unpack(raw):
    return json.loads(zlib.decompress(bytes(raw)))


class RunStore:
    def __init__(self, database_url=None, sqlite_path=None):
        self.url = database_url if database_url is not None else os.environ.get("DATABASE_URL", "")
        if self.url and not self.url.startswith(("postgres://", "postgresql://")):
            raise ValueError("DATABASE_URL must be a PostgreSQL URL. Use CAUSALIS_DB_PATH for SQLite.")
        self.sqlite_path = Path(sqlite_path or os.environ.get("CAUSALIS_DB_PATH", ".causalis/runs.sqlite3"))
        self.backend = "postgresql" if self.url else "sqlite"
        self._ready = False
        self._init_lock = threading.Lock()

    @contextmanager
    def _connection(self):
        if self.url:
            try:
                import psycopg
            except ImportError as exc:
                raise RuntimeError("Install psycopg to enable PostgreSQL storage.") from exc
            connection = psycopg.connect(self.url, connect_timeout=5)
        else:
            self.sqlite_path.parent.mkdir(parents=True, exist_ok=True)
            connection = sqlite3.connect(self.sqlite_path, timeout=15)
            connection.execute("PRAGMA foreign_keys=ON")
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def _sql(self, template):
        return template.replace("?", "%s") if self.url else template

    def initialize(self):
        with self._init_lock:
            if self._ready:
                return
            binary = "BYTEA" if self.url else "BLOB"
            with self._connection() as conn:
                if self.url:
                    # Avoid a PostgreSQL catalog race if two fresh workers both
                    # initialize these tables during their first transaction.
                    conn.execute("SELECT pg_advisory_xact_lock(37140216)")
                else:
                    conn.execute("PRAGMA journal_mode=WAL")
                conn.execute(f"""CREATE TABLE IF NOT EXISTS causalis_experiments (
                    cache_key TEXT PRIMARY KEY, base_id TEXT UNIQUE NOT NULL, payload {binary} NOT NULL
                )""")
                conn.execute(f"""CREATE TABLE IF NOT EXISTS causalis_reviews (
                    id TEXT PRIMARY KEY,
                    base_id TEXT NOT NULL REFERENCES causalis_experiments(base_id),
                    payload {binary} NOT NULL
                )""")
            self._ready = True

    def ping(self):
        self.initialize()
        with self._connection() as conn:
            return conn.execute("SELECT 1").fetchone()[0] == 1

    def get_experiment(self, cache_key):
        self.initialize()
        with self._connection() as conn:
            row = conn.execute(self._sql("SELECT payload FROM causalis_experiments WHERE cache_key=?"),
                               (cache_key,)).fetchone()
        return _unpack(row[0]) if row else None

    def put_experiment(self, cache_key, report):
        """Concurrent, identical inserts converge on one complete stored payload."""
        self.initialize()
        with self._connection() as conn:
            inserted = conn.execute(self._sql("""
                INSERT INTO causalis_experiments (cache_key,base_id,payload) VALUES (?,?,?)
                ON CONFLICT (cache_key) DO NOTHING
            """), (cache_key, report["id"], _pack(report))).rowcount
            if not inserted:
                row = conn.execute(self._sql("SELECT payload FROM causalis_experiments WHERE cache_key=?"),
                                   (cache_key,)).fetchone()
                return _unpack(row[0])
        return report

    def put_review(self, view_id, base_id, overlay):
        self.initialize()
        with self._connection() as conn:
            conn.execute(self._sql("""
                INSERT INTO causalis_reviews (id,base_id,payload) VALUES (?,?,?)
                ON CONFLICT (id) DO NOTHING
            """), (view_id, base_id, _pack(overlay)))
        return self.get_report(view_id)

    def get_report(self, report_id):
        self.initialize()
        with self._connection() as conn:
            row = conn.execute(self._sql("""
                SELECT e.payload,r.payload FROM causalis_reviews r
                JOIN causalis_experiments e ON e.base_id=r.base_id WHERE r.id=?
            """), (report_id,)).fetchone()
            if row:
                return {**_unpack(row[0]), **_unpack(row[1])}
            row = conn.execute(self._sql("SELECT payload FROM causalis_experiments WHERE base_id=?"),
                               (report_id,)).fetchone()
        return _unpack(row[0]) if row else None
