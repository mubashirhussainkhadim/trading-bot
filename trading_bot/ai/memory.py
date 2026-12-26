"""
BotMemory — Episodic Memory for the Trading Bot.

Stores trade events, AI decisions, and market contexts in SQLite.
Used by the RAG engine to retrieve semantically similar past experiences
and inject them into Ollama prompts to improve decision quality.
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Optional

from trading_bot.config import settings
from trading_bot.utils.logger import setup_logger

logger = setup_logger("BotMemory")

_MEMORY_DB_PATH = settings.BASE_DIR / "data" / "bot_memory.db"


class BotMemory:
    """
    Thread-safe episodic memory store.

    Stores:
    - Trade outcomes  (symbol, strategy, regime, PnL, AI decision)
    - AI evaluations  (approve/reject/wait decisions with context)
    - Market episodes (regime + indicator snapshots)

    Provides similarity-based retrieval via the RAG engine.
    """

    def __init__(self, db_path: Optional[Path] = None):
        self._db_path = str(db_path or _MEMORY_DB_PATH)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(self._db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._create_tables()
        logger.info("BotMemory initialised → %s", self._db_path)

    # ── Schema ───────────────────────────────────────────────────────────────

    def _create_tables(self):
        with self._lock:
            cur = self._conn.cursor()
            cur.executescript("""
                CREATE TABLE IF NOT EXISTS trade_memory (
                    id          INTEGER PRIMARY KEY AUTOINCREMENT,
                    symbol      TEXT    NOT NULL,
                    side        TEXT    NOT NULL,
                    strategy    TEXT,
                    regime      TEXT,
                    rsi         REAL,
                    ema_trend   TEXT,
                    vol_profile TEXT,
                    ai_decision TEXT,
                    ai_conf     REAL,
                    entry_price REAL,
                    exit_price  REAL,
                    pnl         REAL,
                    pnl_pct     REAL,
                    outcome     TEXT,          -- WIN / LOSS / OPEN
                    context_text TEXT,         -- human-readable summary for embedding
                    timestamp   DATETIME DEFAULT CURRENT_TIMESTAMP
                );

                CREATE TABLE IF NOT EXISTS ai_memory (
                    id          INTEGER PRIMARY KEY AUTOINCREMENT,
                    symbol      TEXT    NOT NULL,
                    signal      TEXT,
                    strategy    TEXT,
                    regime      TEXT,
                    rsi         REAL,
                    ema_trend   TEXT,
                    vol_profile TEXT,
                    decision    TEXT,
                    confidence  REAL,
                    reason      TEXT,
                    context     TEXT,
                    context_text TEXT,
                    timestamp   DATETIME DEFAULT CURRENT_TIMESTAMP
                );

                CREATE TABLE IF NOT EXISTS memory_embeddings (
                    id          INTEGER PRIMARY KEY AUTOINCREMENT,
                    source_table TEXT   NOT NULL,  -- trade_memory / ai_memory
                    source_id   INTEGER NOT NULL,
                    embedding   TEXT    NOT NULL,  -- JSON array of floats
                    UNIQUE(source_table, source_id)
                );

                CREATE INDEX IF NOT EXISTS idx_trade_sym  ON trade_memory (symbol);
                CREATE INDEX IF NOT EXISTS idx_trade_out  ON trade_memory (outcome);
                CREATE INDEX IF NOT EXISTS idx_ai_sym     ON ai_memory    (symbol);
                CREATE INDEX IF NOT EXISTS idx_ai_dec     ON ai_memory    (decision);
            """)
            self._conn.commit()

    # ── Write helpers ─────────────────────────────────────────────────────────

    def record_trade_open(
        self,
        symbol: str,
        side: str,
        strategy: str,
        regime: str,
        rsi: float,
        ema_trend: str,
        vol_profile: str,
        ai_decision: str,
        ai_conf: float,
        entry_price: float,
    ) -> int:
        """Call when a trade is opened. Returns the memory row ID."""
        ctx = (
            f"Opened {side} on {symbol}. Strategy={strategy}, Regime={regime}, "
            f"RSI={rsi:.1f}, EMA={ema_trend}, Vol={vol_profile}, "
            f"AI={ai_decision}(conf={ai_conf:.2f}), Entry={entry_price:.6f}."
        )
        with self._lock:
            cur = self._conn.cursor()
            cur.execute(
                """INSERT INTO trade_memory
                   (symbol, side, strategy, regime, rsi, ema_trend, vol_profile,
                    ai_decision, ai_conf, entry_price, outcome, context_text)
                   VALUES (?,?,?,?,?,?,?,?,?,?,'OPEN',?)""",
                (symbol, side, strategy, regime, rsi, ema_trend, vol_profile,
                 ai_decision, ai_conf, entry_price, ctx),
            )
            self._conn.commit()
            row_id = cur.lastrowid
        logger.debug("Memory: trade_open recorded id=%d for %s", row_id, symbol)
        return row_id

    def record_trade_close(
        self,
        memory_id: int,
        exit_price: float,
        pnl: float,
        pnl_pct: float,
    ):
        """Update a previously recorded trade with its outcome."""
        outcome = "WIN" if pnl >= 0 else "LOSS"
        with self._lock:
            cur = self._conn.cursor()
            cur.execute("SELECT context_text FROM trade_memory WHERE id=?", (memory_id,))
            row = cur.fetchone()
            old_ctx = row["context_text"] if row else ""
            new_ctx = (
                old_ctx.rstrip(".")
                + f". Closed at {exit_price:.6f}. PnL=${pnl:.2f} ({pnl_pct:.2f}%). Outcome={outcome}."
            )
            cur.execute(
                """UPDATE trade_memory
                   SET exit_price=?, pnl=?, pnl_pct=?, outcome=?, context_text=?
                   WHERE id=?""",
                (exit_price, pnl, pnl_pct, outcome, new_ctx, memory_id),
            )
            self._conn.commit()
        logger.debug("Memory: trade_close updated id=%d outcome=%s", memory_id, outcome)

    def record_ai_decision(
        self,
        symbol: str,
        signal: str,
        strategy: str,
        regime: str,
        rsi: float,
        ema_trend: str,
        vol_profile: str,
        decision: str,
        confidence: float,
        reason: str,
        context: str = ""
    ) -> int:
        """Record every AI evaluate_signal call for future retrieval."""
        ctx = (
            f"AI {decision} for {symbol} {signal}. Strategy={strategy}, Regime={regime}, "
            f"RSI={rsi:.1f}, EMA={ema_trend}, Vol={vol_profile}, Conf={confidence:.2f}. "
            f"Reason: {reason}"
        )
        with self._lock:
            cur = self._conn.cursor()
            cur.execute(
                """INSERT INTO ai_memory
                   (symbol, signal, strategy, regime, rsi, ema_trend, vol_profile,
                    decision, confidence, reason, context, context_text)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                (symbol, signal, strategy, regime, rsi, ema_trend, vol_profile,
                 decision, confidence, reason, context, ctx),
            )
            self._conn.commit()
            row_id = cur.lastrowid
        return row_id

    def store_embedding(self, source_table: str, source_id: int, embedding: list[float]):
        """Persist an embedding vector alongside its source row."""
        with self._lock:
            cur = self._conn.cursor()
            cur.execute(
                """INSERT OR REPLACE INTO memory_embeddings (source_table, source_id, embedding)
                   VALUES (?,?,?)""",
                (source_table, source_id, json.dumps(embedding)),
            )
            self._conn.commit()

    # ── Read helpers ──────────────────────────────────────────────────────────

    def get_recent_trades(self, limit: int = 20) -> list[dict]:
        with self._lock:
            cur = self._conn.cursor()
            cur.execute(
                """SELECT * FROM trade_memory ORDER BY timestamp DESC LIMIT ?""",
                (limit,),
            )
            return [dict(r) for r in cur.fetchall()]

    def get_trade_history_for_symbol(self, symbol: str, limit: int = 5) -> list[dict]:
        with self._lock:
            cur = self._conn.cursor()
            cur.execute(
                """SELECT * FROM trade_memory WHERE symbol=? AND outcome != 'OPEN'
                   ORDER BY timestamp DESC LIMIT ?""",
                (symbol, limit),
            )
            return [dict(r) for r in cur.fetchall()]

    def get_recent_ai_decisions(self, limit: int = 50) -> list[dict]:
        with self._lock:
            cur = self._conn.cursor()
            cur.execute(
                """SELECT * FROM ai_memory ORDER BY timestamp DESC LIMIT ?""",
                (limit,),
            )
            return [dict(r) for r in cur.fetchall()]

    def get_all_embeddings(self) -> list[dict]:
        """Return all stored embeddings with their source context text."""
        with self._lock:
            cur = self._conn.cursor()
            cur.execute("""
                SELECT e.source_table, e.source_id, e.embedding,
                       CASE e.source_table
                           WHEN 'trade_memory' THEN t.context_text
                           WHEN 'ai_memory'    THEN a.context_text
                           ELSE ''
                       END AS context_text
                FROM memory_embeddings e
                LEFT JOIN trade_memory t ON e.source_table='trade_memory' AND e.source_id=t.id
                LEFT JOIN ai_memory    a ON e.source_table='ai_memory'    AND e.source_id=a.id
            """)
            rows = []
            for r in cur.fetchall():
                rows.append({
                    "source_table": r["source_table"],
                    "source_id":    r["source_id"],
                    "embedding":    json.loads(r["embedding"]),
                    "context_text": r["context_text"] or "",
                })
            return rows

    def get_performance_summary(self) -> dict:
        """Aggregate stats from memory for dashboard / AI context."""
        with self._lock:
            cur = self._conn.cursor()
            cur.execute("""
                SELECT
                    COUNT(*)                                       AS total,
                    SUM(CASE WHEN outcome='WIN'  THEN 1 ELSE 0 END) AS wins,
                    SUM(CASE WHEN outcome='LOSS' THEN 1 ELSE 0 END) AS losses,
                    ROUND(SUM(CASE WHEN pnl IS NOT NULL THEN pnl ELSE 0 END), 2) AS total_pnl,
                    ROUND(AVG(CASE WHEN outcome='WIN'  THEN pnl ELSE NULL END), 2) AS avg_win,
                    ROUND(AVG(CASE WHEN outcome='LOSS' THEN pnl ELSE NULL END), 2) AS avg_loss
                FROM trade_memory
                WHERE outcome IN ('WIN','LOSS')
            """)
            r = cur.fetchone()
            total  = r["total"]  or 0
            wins   = r["wins"]   or 0
            losses = r["losses"] or 0
            return {
                "total_closed": total,
                "wins":         wins,
                "losses":       losses,
                "win_rate":     round(wins / total * 100, 1) if total else 0.0,
                "total_pnl":    r["total_pnl"]  or 0.0,
                "avg_win":      r["avg_win"]    or 0.0,
                "avg_loss":     r["avg_loss"]   or 0.0,
            }
