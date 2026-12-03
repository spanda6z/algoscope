import json
import logging
import sqlite3
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)


class Storage:
    """Small SQLite persistence layer; mount a persistent Railway volume at /data."""

    def __init__(self, database_path: str):
        self.database_path = database_path
        if database_path != ":memory:":
            parent = Path(database_path).expanduser().resolve().parent
            parent.mkdir(parents=True, exist_ok=True)
            log.info("SQLite database path=%s parent_exists=%s parent_writable=%s",
                     Path(database_path).expanduser().resolve(), parent.exists(),
                     __import__("os").access(parent, __import__("os").W_OK))
        try:
            self._initialize()
        except sqlite3.OperationalError as exc:
            raise RuntimeError(
                f"Cannot initialize SQLite database at {database_path!r}; "
                "verify DATABASE_PATH matches the mounted Railway volume path "
                "and that the process can write to that mount."
            ) from exc

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.database_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _initialize(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS detected_assets (
                    asset_id INTEGER PRIMARY KEY,
                    created_at TEXT NOT NULL,
                    creator TEXT,
                    name TEXT,
                    unit_name TEXT,
                    announced_at TEXT
                );
                CREATE TABLE IF NOT EXISTS detected_pools (
                    app_id INTEGER PRIMARY KEY,
                    protocol TEXT NOT NULL,
                    created_round INTEGER NOT NULL,
                    asset_a INTEGER NOT NULL,
                    asset_b INTEGER NOT NULL,
                    details_json TEXT NOT NULL,
                    announced_at TEXT
                );
                CREATE TABLE IF NOT EXISTS detected_swaps (
                    txid TEXT PRIMARY KEY,
                    pool_app_id INTEGER NOT NULL,
                    confirmed_round INTEGER NOT NULL,
                    round_time INTEGER,
                    sender TEXT,
                    details_json TEXT NOT NULL,
                    announced_at TEXT
                );
                CREATE TABLE IF NOT EXISTS detected_tinyman_pools (
                    pool_address TEXT PRIMARY KEY,
                    created_round INTEGER NOT NULL,
                    asset_a INTEGER NOT NULL,
                    asset_b INTEGER NOT NULL,
                    details_json TEXT NOT NULL,
                    announced_at TEXT
                );
                CREATE TABLE IF NOT EXISTS detected_tinyman_swaps (
                    txid TEXT PRIMARY KEY,
                    pool_address TEXT NOT NULL,
                    confirmed_round INTEGER NOT NULL,
                    round_time INTEGER,
                    sender TEXT,
                    details_json TEXT NOT NULL,
                    announced_at TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_detected_tinyman_swaps_pending
                    ON detected_tinyman_swaps(announced_at, confirmed_round);
                CREATE INDEX IF NOT EXISTS idx_detected_swaps_pending
                    ON detected_swaps(announced_at, confirmed_round);
                CREATE TABLE IF NOT EXISTS watchlist (
                    asset_id INTEGER PRIMARY KEY,
                    added_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                """
            )

    def get_setting(self, key: str) -> str | None:
        with self._connect() as conn:
            row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
            return row["value"] if row else None

    def set_setting(self, key: str, value: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO settings(key,value) VALUES(?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value),
            )

    def save_detected_asset(self, asset: dict[str, Any]) -> bool:
        with self._connect() as conn:
            cur = conn.execute(
                """INSERT OR IGNORE INTO detected_assets
                   (asset_id, created_at, creator, name, unit_name)
                   VALUES (?, ?, ?, ?, ?)""",
                (asset["asset_id"], asset.get("created_at", ""), asset.get("creator", ""),
                 asset.get("name", ""), asset.get("unit_name", "")),
            )
            return cur.rowcount == 1

    def get_unannounced_assets(self, limit: int = 100) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM detected_assets WHERE announced_at IS NULL ORDER BY asset_id LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(row) for row in rows]

    def mark_announced(self, asset_id: int) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE detected_assets SET announced_at=CURRENT_TIMESTAMP WHERE asset_id=?",
                (asset_id,),
            )

    def save_detected_pool(self, pool: dict[str, Any]) -> bool:
        details = dict(pool)
        with self._connect() as conn:
            cur = conn.execute(
                """INSERT OR IGNORE INTO detected_pools
                   (app_id, protocol, created_round, asset_a, asset_b, details_json)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (int(pool["app_id"]), str(pool["protocol"]), int(pool["created_round"]),
                 int(pool["asset_a"]), int(pool["asset_b"]),
                 json.dumps(details, sort_keys=True)),
            )
            return cur.rowcount == 1

    def get_unannounced_pools(self, limit: int = 100) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM detected_pools WHERE announced_at IS NULL ORDER BY created_round, app_id LIMIT ?",
                (limit,),
            ).fetchall()
            result = []
            for row in rows:
                item = dict(row)
                item.update(json.loads(item.pop("details_json")))
                result.append(item)
            return result

    def mark_pool_announced(self, app_id: int) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE detected_pools SET announced_at=CURRENT_TIMESTAMP WHERE app_id=?",
                (app_id,),
            )

    def get_detected_pools(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM detected_pools ORDER BY created_round, app_id").fetchall()
            result = []
            for row in rows:
                item = dict(row)
                item.update(json.loads(item.pop("details_json")))
                result.append(item)
            return result

    def save_detected_swap(self, event: dict[str, Any]) -> bool:
        txid = str(event.get("txid", ""))
        if not txid:
            raise ValueError("Swap event must include a transaction ID")
        with self._connect() as conn:
            cur = conn.execute(
                """INSERT OR IGNORE INTO detected_swaps
                   (txid, pool_app_id, confirmed_round, round_time, sender, details_json)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (txid, int(event["pool_app_id"]), int(event["confirmed_round"]),
                 event.get("round_time"), str(event.get("sender", "")),
                 json.dumps(event, sort_keys=True)),
            )
            return cur.rowcount == 1

    def get_unannounced_swaps(self, limit: int = 100) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM detected_swaps WHERE announced_at IS NULL ORDER BY confirmed_round, txid LIMIT ?",
                (limit,),
            ).fetchall()
            result = []
            for row in rows:
                item = dict(row)
                item.update(json.loads(item.pop("details_json")))
                result.append(item)
            return result

    def mark_swap_announced(self, txid: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE detected_swaps SET announced_at=CURRENT_TIMESTAMP WHERE txid=?",
                (txid,),
            )

    def add_watch(self, asset_id: int) -> None:
        with self._connect() as conn:
            conn.execute("INSERT OR IGNORE INTO watchlist(asset_id) VALUES(?)", (asset_id,))

    def remove_watch(self, asset_id: int) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM watchlist WHERE asset_id=?", (asset_id,))

    def get_watchlist(self) -> list[int]:
        with self._connect() as conn:
            return [int(r["asset_id"]) for r in conn.execute(
                "SELECT asset_id FROM watchlist ORDER BY added_at DESC"
            ).fetchall()]

    def get_recent_assets(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM detected_assets ORDER BY asset_id DESC LIMIT ?", (limit,)
            ).fetchall()
            return [dict(row) for row in rows]


    def save_detected_tinyman_pool(self, pool: dict[str, Any]) -> bool:
        """Persist a Tinyman pool by its LogicSig address, not a fabricated app ID."""
        details = dict(pool)
        with self._connect() as conn:
            cur = conn.execute(
                """INSERT OR IGNORE INTO detected_tinyman_pools
                   (pool_address, created_round, asset_a, asset_b, details_json)
                   VALUES (?, ?, ?, ?, ?)""",
                (str(pool["pool_address"]), int(pool["created_round"]),
                 int(pool["asset_a"]), int(pool["asset_b"]),
                 json.dumps(details, sort_keys=True)),
            )
            return cur.rowcount == 1

    def get_unannounced_tinyman_pools(self, limit: int = 100) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """SELECT * FROM detected_tinyman_pools
                   WHERE announced_at IS NULL ORDER BY created_round, pool_address LIMIT ?""",
                (limit,),
            ).fetchall()
            result = []
            for row in rows:
                item = dict(row)
                item.update(json.loads(item.pop("details_json")))
                result.append(item)
            return result

    def mark_tinyman_pool_announced(self, pool_address: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE detected_tinyman_pools SET announced_at=CURRENT_TIMESTAMP WHERE pool_address=?",
                (str(pool_address),),
            )


    def get_detected_tinyman_pools(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM detected_tinyman_pools ORDER BY created_round, pool_address"
            ).fetchall()
            result = []
            for row in rows:
                item = dict(row)
                item.update(json.loads(item.pop("details_json")))
                result.append(item)
            return result

    def save_detected_tinyman_swap(self, event: dict[str, Any]) -> bool:
        txid = str(event.get("txid", ""))
        if not txid:
            raise ValueError("Tinyman swap event must include a transaction ID")
        with self._connect() as conn:
            cur = conn.execute(
                """INSERT OR IGNORE INTO detected_tinyman_swaps
                   (txid, pool_address, confirmed_round, round_time, sender, details_json)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (txid, str(event["pool_address"]), int(event["confirmed_round"]),
                 event.get("round_time"), str(event.get("sender", "")),
                 json.dumps(event, sort_keys=True)),
            )
            return cur.rowcount == 1

    def get_unannounced_tinyman_swaps(self, limit: int = 100) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """SELECT * FROM detected_tinyman_swaps
                   WHERE announced_at IS NULL
                   ORDER BY confirmed_round, txid LIMIT ?""",
                (limit,),
            ).fetchall()
            result = []
            for row in rows:
                item = dict(row)
                item.update(json.loads(item.pop("details_json")))
                result.append(item)
            return result

    def mark_tinyman_swap_announced(self, txid: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE detected_tinyman_swaps SET announced_at=CURRENT_TIMESTAMP WHERE txid=?",
                (str(txid),),
            )
