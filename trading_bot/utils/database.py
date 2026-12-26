import sqlite3
import json
from datetime import datetime
from trading_bot.config import settings

class Database:
    def __init__(self):
        self.conn = sqlite3.connect(settings.DB_PATH, check_same_thread=False)
        self.conn.execute('PRAGMA journal_mode=WAL')
        self.create_tables()

    def create_tables(self):
        cursor = self.conn.cursor()
        
        # Trades Table
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS trades (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                symbol TEXT,
                side TEXT,
                quantity REAL,
                entry_price REAL,
                exit_price REAL,
                pnl REAL,
                strategy TEXT,
                status TEXT,
                ai_confidence REAL,
                regime TEXT,
                timestamp DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        ''')

        # Signals Table
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS signals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                symbol TEXT,
                strategy TEXT,
                signal TEXT,
                confidence REAL,
                indicators_snapshot TEXT,
                timestamp DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        ''')

        # Errors Table
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS errors (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                error_type TEXT,
                message TEXT,
                context TEXT,
                timestamp DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        ''')
        self.conn.commit()

    def log_trade(self, symbol, side, quantity, entry_price, strategy, status='OPEN', ai_confidence=0.0, regime=''):
        cursor = self.conn.cursor()
        cursor.execute('''
            INSERT INTO trades (symbol, side, quantity, entry_price, strategy, status, ai_confidence, regime)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ''', (symbol, side, quantity, entry_price, strategy, status, ai_confidence, regime))
        self.conn.commit()
        return cursor.lastrowid

    def update_trade_exit(self, trade_id, exit_price, pnl, status='CLOSED'):
        cursor = self.conn.cursor()
        cursor.execute('''
            UPDATE trades 
            SET exit_price = ?, pnl = ?, status = ?, timestamp = CURRENT_TIMESTAMP
            WHERE id = ?
        ''', (exit_price, pnl, status, trade_id))
        self.conn.commit()

    def log_signal(self, symbol, strategy, signal, confidence, indicators):
        cursor = self.conn.cursor()
        cursor.execute('''
            INSERT INTO signals (symbol, strategy, signal, confidence, indicators_snapshot)
            VALUES (?, ?, ?, ?, ?)
        ''', (symbol, strategy, signal, confidence, json.dumps(indicators)))
        self.conn.commit()

    def log_error(self, error_type, message, context):
        cursor = self.conn.cursor()
        cursor.execute('''
            INSERT INTO errors (error_type, message, context)
            VALUES (?, ?, ?)
        ''', (error_type, message, context))
        self.conn.commit()

    def get_daily_pnl(self):
        cursor = self.conn.cursor()
        cursor.execute('''
            SELECT SUM(pnl) FROM trades 
            WHERE timestamp >= date('now', 'start of day') AND status = 'CLOSED'
        ''')
        return cursor.fetchone()[0] or 0.0

    def get_consecutive_losses(self):
        cursor = self.conn.cursor()
        cursor.execute('''
            SELECT pnl FROM trades 
            WHERE status = 'CLOSED' 
            ORDER BY timestamp DESC 
            LIMIT 100
        ''')
        pnls = [row[0] for row in cursor.fetchall() if row and row[0] is not None]
        streak = 0
        for pnl in pnls:
            if pnl < 0:
                streak += 1
                if streak >= settings.CONSECUTIVE_LOSS_LIMIT:
                    return streak
            else:
                break
        return streak
    def get_trade_count(self):
        cursor = self.conn.cursor()
        cursor.execute('SELECT COUNT(*) FROM trades')
        return cursor.fetchone()[0]

    def get_open_trade_count(self):
        cursor = self.conn.cursor()
        cursor.execute("SELECT COUNT(*) FROM trades WHERE status = 'OPEN'")
        return cursor.fetchone()[0]

    def get_open_trade(self, symbol: str):
        """Return the most recent OPEN trade for a symbol, or None."""
        cursor = self.conn.cursor()
        cursor.execute('''
            SELECT id, symbol, side, quantity, entry_price, ai_confidence, regime
            FROM trades
            WHERE symbol = ? AND status = 'OPEN'
            ORDER BY timestamp DESC
            LIMIT 1
        ''', (symbol,))
        row = cursor.fetchone()
        if not row:
            return None
        return {
            "id": row[0], "symbol": row[1], "side": row[2],
            "quantity": row[3], "entry_price": row[4],
            "ai_confidence": row[5], "regime": row[6],
        }


    def get_recent_trades(self, limit=10):
        cursor = self.conn.cursor()
        cursor.execute('''
            SELECT id, symbol, side, quantity, entry_price, exit_price, pnl, strategy, status, ai_confidence, regime, timestamp
            FROM trades
            ORDER BY timestamp DESC
            LIMIT ?
        ''', (limit,))
        rows = cursor.fetchall()
        return [
            {
                "id": r[0],
                "symbol": r[1],
                "side": r[2],
                "quantity": r[3],
                "entry_price": r[4],
                "exit_price": r[5],
                "pnl": r[6],
                "strategy": r[7],
                "status": r[8],
                "ai_confidence": r[9],
                "regime": r[10],
                "timestamp": r[11],
            }
            for r in rows
        ]

    def get_latest_signal_snapshot(self):
        cursor = self.conn.cursor()
        cursor.execute('''
            SELECT confidence, indicators_snapshot
            FROM signals
            ORDER BY timestamp DESC
            LIMIT 1
        ''')
        row = cursor.fetchone()
        if not row:
            return None
        confidence, indicators_raw = row
        indicators = {}
        try:
            indicators = json.loads(indicators_raw) if indicators_raw else {}
        except Exception:
            indicators = {}
        return {
            "confidence": confidence,
            "indicators": indicators
        }
