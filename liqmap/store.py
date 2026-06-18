"""SQLite persistence for harvested addresses and their position snapshots.

The store grows more useful the longer it runs: harvesting accumulates a
population of active addresses, sampling fills in their current liquidation
prices. Both are public data. Coverage is always a *sample*, never the whole
book - the rest of the tool is honest about that.
"""
from __future__ import annotations

import sqlite3
from typing import Iterable, Optional

SCHEMA = """
CREATE TABLE IF NOT EXISTS addresses (
    address    TEXT PRIMARY KEY,
    first_seen INTEGER NOT NULL,
    last_seen  INTEGER NOT NULL,
    trades     INTEGER NOT NULL DEFAULT 0,
    sampled_at INTEGER
);
CREATE TABLE IF NOT EXISTS positions (
    address       TEXT NOT NULL,
    coin          TEXT NOT NULL,
    size          REAL NOT NULL,
    side          TEXT NOT NULL,
    liq_px        REAL,
    entry_px      REAL,
    notional      REAL,
    account_value REAL,
    sampled_at    INTEGER NOT NULL,
    PRIMARY KEY (address, coin)
);
CREATE INDEX IF NOT EXISTS idx_positions_coin ON positions(coin);
"""


class Store:
    def __init__(self, path: str = "liqmap.db") -> None:
        self.path = path
        # check_same_thread stays True (the default): we never touch this
        # connection from the websocket thread - addresses are buffered in
        # memory and flushed from the main thread.
        self.conn = sqlite3.connect(path)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    # -- addresses --------------------------------------------------------

    def record_address_counts(self, counts: dict[str, int], ts: int) -> None:
        """Upsert a batch of {address: trade_count_delta}. Called from main thread."""
        if not counts:
            return
        self.conn.executemany(
            """
            INSERT INTO addresses(address, first_seen, last_seen, trades)
            VALUES(?, ?, ?, ?)
            ON CONFLICT(address) DO UPDATE SET
                last_seen = excluded.last_seen,
                trades    = trades + excluded.trades
            """,
            [(a, ts, ts, c) for a, c in counts.items()],
        )
        self.conn.commit()

    def addresses_to_sample(
        self,
        limit: Optional[int] = None,
        resample_after_ms: Optional[int] = None,
        now: Optional[int] = None,
    ) -> list[str]:
        """Addresses worth sampling: never-sampled first, then most active.

        If ``resample_after_ms`` is given, addresses sampled longer ago than
        that are eligible again; otherwise already-sampled addresses are kept
        only when no fresh ones remain (ordered last).
        """
        q = "SELECT address FROM addresses"
        params: list = []
        if resample_after_ms is not None and now is not None:
            q += " WHERE sampled_at IS NULL OR sampled_at < ?"
            params.append(now - resample_after_ms)
        q += " ORDER BY (sampled_at IS NULL) DESC, trades DESC, last_seen DESC"
        if limit:
            q += " LIMIT ?"
            params.append(limit)
        return [r["address"] for r in self.conn.execute(q, params)]

    # -- positions --------------------------------------------------------

    def save_positions(
        self, address: str, positions: Iterable[dict], account_value: Optional[float], ts: int
    ) -> None:
        """Replace an address's stored positions with a fresh snapshot.

        Always stamps ``sampled_at`` (even with zero positions) so empty
        accounts are not resampled on the next pass.
        """
        cur = self.conn.cursor()
        cur.execute("DELETE FROM positions WHERE address = ?", (address,))
        for p in positions:
            cur.execute(
                """
                INSERT OR REPLACE INTO positions
                    (address, coin, size, side, liq_px, entry_px, notional, account_value, sampled_at)
                VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    address,
                    p["coin"],
                    p["size"],
                    p["side"],
                    p["liq_px"],
                    p["entry_px"],
                    p["notional"],
                    account_value,
                    ts,
                ),
            )
        cur.execute("UPDATE addresses SET sampled_at = ? WHERE address = ?", (ts, address))
        self.conn.commit()

    def positions_for_coin(self, coin: str) -> list[dict]:
        return [dict(r) for r in self.conn.execute(
            "SELECT * FROM positions WHERE coin = ?", (coin.upper(),)
        )]

    # -- reporting --------------------------------------------------------

    def stats(self) -> dict:
        a = self.conn.execute(
            "SELECT COUNT(*) n, SUM(sampled_at IS NOT NULL) s FROM addresses"
        ).fetchone()
        p = self.conn.execute(
            "SELECT COUNT(*) n, COUNT(DISTINCT coin) c FROM positions"
        ).fetchone()
        return {
            "addresses": a["n"] or 0,
            "sampled": a["s"] or 0,
            "positions": p["n"] or 0,
            "coins": p["c"] or 0,
        }

    def coin_counts(self) -> list[tuple[str, int]]:
        return [
            (r["coin"], r["n"])
            for r in self.conn.execute(
                "SELECT coin, COUNT(*) n FROM positions GROUP BY coin ORDER BY n DESC"
            )
        ]

    def close(self) -> None:
        self.conn.close()
