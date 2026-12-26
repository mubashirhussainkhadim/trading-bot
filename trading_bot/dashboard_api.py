# ── Self-sufficient path bootstrap ───────────────────────────────────────────
import sys, os as _os
if __package__ is None or __package__ == "":
    sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))
# ─────────────────────────────────────────────────────────────────────────────

import warnings
import urllib3
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
warnings.filterwarnings("ignore", message=".*InsecureRequestWarning.*")

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.middleware.cors import CORSMiddleware
from contextlib import asynccontextmanager
import os
import json
import asyncio
import httpx
import csv
import io
import sqlite3
from datetime import datetime
from typing import List
from pydantic import BaseModel
from trading_bot.config import settings

# ─────────────────────────────────────────────────────────────────────────────
_state: dict         = {}   # exchange / db / portfolio — set in lifespan
notifications: list  = []   # last N notifications kept in memory
signals_cache: list  = []   # live signals pushed by the bot
positions_cache: dict = {}  # symbol → position dict pushed by the bot
pair_status_cache: dict = {}# symbol → {signal, regime, conf, strategy, ts}
health_cache: dict   = {}   # bot health metrics
MAX_CACHED_EVENTS    = 200
_ticker_cache: dict = {"ts": 0.0, "data": {}}
_positions_cache_ttl: dict = {"ts": 0.0, "data": {}}
_last_error_log: dict = {}


def _log_throttled(key: str, level: str, message: str, *args, cooldown: float = 30.0):
    import logging
    now = datetime.now().timestamp()
    if now - _last_error_log.get(key, 0.0) < cooldown:
        return
    _last_error_log[key] = now
    logger = logging.getLogger("dashboard_api")
    if level == "warning":
        logger.warning(message, *args)
    else:
        logger.error(message, *args)


def _timeframe_to_seconds(tf: str) -> int:
    tf = (tf or "").strip().lower()
    try:
        if tf.endswith("m"):
            return int(float(tf[:-1]) * 60)
        if tf.endswith("h"):
            return int(float(tf[:-1]) * 3600)
        if tf.endswith("d"):
            return int(float(tf[:-1]) * 86400)
    except ValueError:
        pass
    return 60


@asynccontextmanager
async def lifespan(application: "FastAPI"):
    """Initialise heavy singletons once the server is ready."""
    from trading_bot.utils.database import Database
    from trading_bot.core.exchange import Exchange
    from trading_bot.core.portfolio import Portfolio
    try:
        _state["db"]        = Database()
        _state["exchange"]  = Exchange()
        _state["portfolio"] = Portfolio(_state["exchange"], _state["db"])
    except Exception as exc:
        import logging
        logging.getLogger("dashboard_api").error("Startup error: %s", exc)
        _state.setdefault("db",        None)
        _state.setdefault("exchange",  None)
        _state.setdefault("portfolio", None)
    yield


app = FastAPI(title="Trading Bot API", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ── WebSocket connection manager ──────────────────────────────────────────────
class ConnectionManager:
    def __init__(self):
        self.connections: List[WebSocket] = []

    async def connect(self, ws: WebSocket):
        await ws.accept()
        self.connections.append(ws)

    def disconnect(self, ws: WebSocket):
        if ws in self.connections:
            self.connections.remove(ws)

    async def broadcast(self, payload: str):
        dead = []
        for ws in self.connections:
            try:
                await ws.send_text(payload)
            except Exception:
                dead.append(ws)
        for ws in dead:
            if ws in self.connections:
                self.connections.remove(ws)


manager = ConnectionManager()


# ── Models ────────────────────────────────────────────────────────────────────
class Notification(BaseModel):
    type:      str
    message:   str
    timestamp: str = ""


# ═════════════════════════════════════════════════════════════════════════════
# Routes
# ═════════════════════════════════════════════════════════════════════════════

@app.get("/")
async def root():
    return FileResponse(os.path.join(os.path.dirname(__file__), "dashboard", "index.html"))


@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    ws.scope["headers"] = [
        (k, v) for k, v in ws.scope.get("headers", [])
        if k.lower() != b"origin"
    ]
    await manager.connect(ws)
    try:
        while True:
            await ws.receive_text()
    except WebSocketDisconnect:
        manager.disconnect(ws)


@app.post("/api/notifications")
async def push_notification(notif: Notification):
    data = notif.model_dump()
    if not data.get("timestamp"):
        data["timestamp"] = datetime.now().strftime("%H:%M:%S")
    notifications.append(data)
    if len(notifications) > MAX_CACHED_EVENTS:
        notifications.pop(0)
    if data.get("type") == "signal":
        signals_cache.append(data)
        if len(signals_cache) > MAX_CACHED_EVENTS:
            signals_cache.pop(0)
    await manager.broadcast(json.dumps(data))
    return {"status": "ok"}


@app.get("/api/stats")
async def get_stats():
    db        = _state.get("db")
    exchange  = _state.get("exchange")
    portfolio = _state.get("portfolio")

    # Bot-reported values from health_cache take priority (authoritative source)
    balance       = float(health_cache.get("balance", 0.0))
    active_trades = int(health_cache.get("open_trades", 0))
    daily_pnl     = 0.0
    ai_confidence = None
    regime        = "UNKNOWN"
    win_rate      = None
    total_pnl     = None
    total_trades  = 0

    try:
        if balance == 0.0 and exchange:
            balance = exchange.get_account_balance("USDT")
        if portfolio:
            summary   = portfolio.get_performance_summary()
            daily_pnl = summary.get("daily_pnl", 0.0)
            if balance == 0.0:
                balance = summary.get("current_balance", 0.0)
        if db:
            total_trades = db.get_trade_count()
            latest = db.get_latest_signal_snapshot()
            if latest:
                ai_confidence = latest.get("confidence")
                regime = latest.get("indicators", {}).get("regime", regime)
            closed = db.get_recent_trades(limit=1000)
            closed = [t for t in closed if t.get("pnl") is not None]
            if closed:
                wins      = [t for t in closed if (t.get("pnl") or 0) > 0]
                win_rate  = round(len(wins) / len(closed) * 100, 1)
                total_pnl = round(sum((t.get("pnl") or 0) for t in closed), 4)
    except Exception as exc:
        import logging
        logging.getLogger("dashboard_api").warning("Stats error: %s", exc)

    return {
        "balance":       balance,
        "daily_pnl":     daily_pnl,
        "active_trades": active_trades,
        "total_trades":  total_trades,
        "ai_confidence": ai_confidence,
        "regime":        regime,
        "win_rate":      win_rate,
        "total_pnl":     total_pnl,
        "signal_count":  len(signals_cache),
    }


@app.get("/api/trades")
async def get_trades():
    db = _state.get("db")
    try:
        trades = db.get_recent_trades(limit=100) if db else []
        return [{**t, "price": t.get("entry_price")} for t in trades]
    except Exception:
        return []


@app.get("/api/signals")
async def get_signals():
    """Last N live signals shown in the dashboard."""
    return list(reversed(signals_cache[-50:]))


@app.post("/api/positions")
async def push_positions(payload: dict):
    """Bot pushes open positions every 5s from the SL monitor."""
    positions_cache.clear()
    positions_cache.update(payload.get("positions", {}))
    await manager.broadcast(json.dumps({
        "type": "positions_update",
        "positions": positions_cache,
    }))
    return {"status": "ok", "count": len(positions_cache)}


@app.get("/api/positions")
async def get_positions():
    """
    Build live positions from the exchange account balance.
    Merges with the bot's SL/TP cache for richer data.
    Falls back to positions_cache if exchange is unavailable.
    """
    SKIP = {'USDT','USDC','BUSD','TUSD','FDUSD','RLUSD','USD1',
            'USDP','USDD','DAI','FRAX','GUSD','BNB'}
    exchange = _state.get("exchange")
    if not exchange or not exchange.client:
        return positions_cache   # fallback

    try:
        now = datetime.now().timestamp()
        if now - _positions_cache_ttl["ts"] < 4 and _positions_cache_ttl["data"]:
            return _positions_cache_ttl["data"]
        # 1. Fetch account balances
        account = exchange.client.get_account(recvWindow=10000)
        balances = account.get("balances", [])
        
        # 2. Bulk fetch all prices
        all_prices = exchange.get_all_prices()
        
        live: dict = {}
        for b in balances:
            asset = b["asset"].upper()
            qty   = float(b.get("free", 0)) + float(b.get("locked", 0))
            if asset in SKIP or qty <= 0:
                continue
                
            sym = asset + "USDT"
            price = all_prices.get(sym)
            if price is None:
                continue
                
            value = qty * price
            if value < 1.0: # Filter out dust
                continue
                
            # Enrich with SL/TP from bot cache if available
            cached = positions_cache.get(sym, {})
            entry  = cached.get("entry", price)
            sl     = cached.get("sl",    price * 0.97)
            tp     = cached.get("tp",    price * 1.04)
            unreal_pnl = (price - entry) * qty
            unreal_pct = (price / entry - 1) * 100 if entry else 0
            
            live[sym] = {
                "symbol":         sym,
                "qty":            round(qty, 6),
                "entry":          round(entry, 6),
                "current_price":  round(price, 6),
                "sl":             round(sl, 6),
                "tp":             round(tp, 6),
                "unrealized_pnl": round(unreal_pnl, 4),
                "unrealized_pct": round(unreal_pct, 3),
                "ai_conf":        cached.get("ai_conf", 0),
                "regime":         cached.get("regime", ""),
                "trailing":       cached.get("trailing", False),
            }
        _positions_cache_ttl["ts"] = now
        _positions_cache_ttl["data"] = live
        return live
    except Exception as e:
        _log_throttled("get_positions_error", "error", "get_positions error: %s", e, cooldown=20.0)
        return positions_cache   # fallback to cache on any error


@app.post("/api/pair-status")
async def push_pair_status(payload: dict):
    """Bot pushes full pair heatmap after each candle cycle."""
    pair_status_cache.clear()
    pair_status_cache.update(payload.get("pairs", {}))
    await manager.broadcast(json.dumps({
        "type": "pair_status_update",
        "pairs": pair_status_cache,
    }))
    return {"status": "ok", "count": len(pair_status_cache)}


@app.post("/api/toggle-mode")
async def toggle_mode(payload: dict):
    mode = payload.get("mode", "TEST").upper()
    # Find .env relative to this file
    env_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config", ".env")
    
    if not os.path.exists(env_path):
        return {"status": "error", "message": f".env not found at {env_path}"}
        
    with open(env_path, "r") as f:
        lines = f.readlines()
        
    with open(env_path, "w") as f:
        found = False
        for line in lines:
            if line.startswith("TRADING_MODE="):
                f.write(f"TRADING_MODE={mode}\n")
                found = True
            else:
                f.write(line)
        if not found:
            f.write(f"TRADING_MODE={mode}\n")
            
    # Also update settings in-memory (best effort)
    settings.TRADING_MODE = mode
    return {"status": "ok", "mode": mode}


@app.get("/api/pair-status")
async def get_pair_status():
    return pair_status_cache


@app.post("/api/health")
async def push_health(payload: dict):
    """Bot pushes health metrics on startup and every 60s."""
    health_cache.clear()
    health_cache.update(payload)
    health_cache["server_ts"] = datetime.now().strftime("%H:%M:%S")
    await manager.broadcast(json.dumps({"type": "health_update", **health_cache}))
    return {"status": "ok"}


@app.get("/api/health")
async def get_health():
    return health_cache


# ── Memory & Self-Improvement endpoints ──────────────────────────────────────

# In-memory cache pushed from the running bot process
_memory_report_cache: dict = {}


@app.post("/api/memory-report")
async def push_memory_report(payload: dict):
    """Bot pushes self-improvement report every analysis cycle."""
    _memory_report_cache.clear()
    _memory_report_cache.update(payload)
    _memory_report_cache["server_ts"] = datetime.now().strftime("%H:%M:%S")
    await manager.broadcast(json.dumps({"type": "memory_report", **_memory_report_cache}))
    return {"status": "ok"}


@app.get("/api/memory-report")
async def get_memory_report():
    """
    Returns the latest self-improvement report.
    Falls back to reading bot_memory.db directly if the bot hasn't pushed yet.
    """
    if _memory_report_cache:
        return _memory_report_cache

    # Fallback: read directly from the memory DB
    try:
        mem_db = settings.BASE_DIR / "data" / "bot_memory.db"
        if not mem_db.exists():
            return {"status": "no_data", "message": "No memory data yet — trade some first!"}

        with sqlite3.connect(str(mem_db), timeout=1.0) as conn:
            conn.row_factory = sqlite3.Row
            cur = conn.cursor()
            cur.execute("""
                SELECT
                    COUNT(*) AS total,
                    SUM(CASE WHEN outcome='WIN'  THEN 1 ELSE 0 END) AS wins,
                    SUM(CASE WHEN outcome='LOSS' THEN 1 ELSE 0 END) AS losses,
                    ROUND(SUM(COALESCE(pnl,0)), 2)                 AS total_pnl,
                    ROUND(AVG(CASE WHEN outcome='WIN'  THEN pnl ELSE NULL END), 2) AS avg_win,
                    ROUND(AVG(CASE WHEN outcome='LOSS' THEN pnl ELSE NULL END), 2) AS avg_loss
                FROM trade_memory WHERE outcome IN ('WIN','LOSS')
            """)
            r = dict(cur.fetchone())
            total = r["total"] or 0
            wins  = r["wins"]  or 0
            r["win_rate"] = round(wins / total * 100, 1) if total else 0.0

            # Most recent AI decisions
            cur.execute("""
                SELECT symbol, signal, decision, confidence, reason, timestamp
                FROM ai_memory ORDER BY timestamp DESC LIMIT 10
            """)
            recent_decisions = [dict(row) for row in cur.fetchall()]

        return {
            "performance": r,
            "recent_ai_decisions": recent_decisions,
            "recommendations": {},
            "status": "ok",
        }
    except Exception as exc:
        return {"status": "error", "message": str(exc)}


@app.get("/api/ticker")
async def get_ticker():
    """Proxy live 24h ticker for active/top dashboard pairs."""
    result  = {}
    exchange = _state.get("exchange")
    
    if exchange and exchange.client:
        try:
            now = datetime.now().timestamp()
            if now - _ticker_cache["ts"] < 8 and _ticker_cache["data"]:
                return _ticker_cache["data"]
            loop = asyncio.get_event_loop()
            tickers = await loop.run_in_executor(None, exchange.client.get_ticker)
            ticker_map = {t["symbol"]: t for t in tickers if t.get("symbol", "").endswith("USDT")}

            symbols = list(pair_status_cache.keys())[:8]
            if not symbols:
                symbols = settings.TRADING_PAIRS[:8] if settings.TRADING_PAIRS else []
            if not symbols:
                ranked = sorted(
                    ticker_map.values(),
                    key=lambda x: float(x.get("quoteVolume", 0) or 0),
                    reverse=True
                )
                symbols = [t["symbol"] for t in ranked[:8]]

            for sym in symbols:
                d = ticker_map.get(sym)
                if d:
                    result[sym] = {
                        "price":  d.get("lastPrice", "0"),
                        "change": d.get("priceChangePercent", "0"),
                    }
            _ticker_cache["ts"] = now
            _ticker_cache["data"] = result
        except Exception as exc:
            _log_throttled("ticker_proxy_error", "warning", "Ticker proxy error: %s", exc, cooldown=20.0)
            if _ticker_cache["data"]:
                return _ticker_cache["data"]
    return result


@app.get("/api/notifications")
async def get_notifications():
    return list(reversed(notifications[-MAX_CACHED_EVENTS:]))

@app.get("/api/safeguards")
async def get_safeguards():
    """Expose active risk/safety configuration for dashboard visibility."""
    return {
        "risk_per_trade_pct": round(settings.RISK_PER_TRADE * 100, 2),
        "daily_loss_limit_pct": round(settings.DAILY_LOSS_LIMIT * 100, 2),
        "max_drawdown_pct": round(settings.MAX_DRAWDOWN * 100, 2),
        "consecutive_loss_limit": settings.CONSECUTIVE_LOSS_LIMIT,
        "min_rr_ratio": settings.MIN_RR_RATIO,
        "rediscover_hours": settings.PAIR_REDISCOVER_HOURS,
    }


@app.get("/api/meta")
async def get_meta():
    mode = "demo" if settings.DEMO_MODE else ("testnet" if settings.TESTNET_MODE else "live")
    return {
        "bot_name": "Mubashir AI Trading Bot",
        "timeframe": settings.TIMEFRAME,
        "candle_seconds": _timeframe_to_seconds(settings.TIMEFRAME),
        "rediscover_hours": settings.PAIR_REDISCOVER_HOURS,
        "mode": mode,
        "watch_only": settings.WATCH_ONLY,
    }


@app.get("/api/portfolio-history")
async def get_portfolio_history(range: str = "ALL"):
    """
    Build a simple equity curve from closed-trade cumulative PnL and latest equity snapshot.
    Returns points suitable for chart rendering.
    """
    db = _state.get("db")
    portfolio = _state.get("portfolio")
    if not db or not portfolio:
        return {"points": [], "latest_equity": 0.0}

    try:
        # Use a short-lived read connection so dashboard queries don't block on bot writes.
        with sqlite3.connect(settings.DB_PATH, timeout=0.5) as conn:
            conn.execute("PRAGMA busy_timeout = 500")
            cursor = conn.cursor()
            cursor.execute('''
                SELECT timestamp, pnl
                FROM trades
                WHERE status = 'CLOSED' AND pnl IS NOT NULL
                ORDER BY timestamp ASC
                LIMIT 2000
            ''')
            rows = cursor.fetchall()

        equity = float(portfolio.initial_balance or 0.0)
        points = []
        if not rows:
            latest = float(health_cache.get("total_equity", equity))
            return {
                "points": [{"ts": datetime.now().isoformat(), "equity": round(latest, 4)}],
                "latest_equity": round(latest, 4),
                "start_equity": round(latest, 4),
                "range": range.upper(),
            }

        r = (range or "ALL").upper()
        if r == "1D":
            rows = rows[-96:]
        elif r == "1W":
            rows = rows[-400:]
        elif r == "1M":
            rows = rows[-1200:]

        for ts, pnl in rows:
            equity += float(pnl or 0.0)
            points.append({"ts": str(ts), "equity": round(equity, 4)})

        latest_equity = float(health_cache.get("total_equity", equity))
        start_equity = float(points[0]["equity"]) if points else latest_equity
        last_ts = points[-1]["ts"] if points else datetime.now().isoformat()
        if abs(latest_equity - equity) > 1e-6:
            points.append({"ts": str(last_ts), "equity": round(latest_equity, 4)})

        trimmed = points[-500:]
        return {
            "points": trimmed,
            "latest_equity": round(latest_equity, 4),
            "start_equity": round(start_equity, 4),
            "range": r,
        }
    except Exception:
        return {"points": [], "latest_equity": 0.0, "start_equity": 0.0, "range": (range or "ALL").upper()}


@app.get("/api/benchmark-history")
async def get_benchmark_history(symbol: str = "BTCUSDT", range: str = "1D"):
    """Return normalized benchmark series to compare against portfolio."""
    exchange = _state.get("exchange")
    if not exchange or not exchange.client:
        return {"symbol": symbol, "points": [], "range": (range or "1D").upper()}

    try:
        r = (range or "1D").upper()
        interval = "15m" if r in ("1D", "1W") else "1h"
        limit_map = {"1D": 96, "1W": 7 * 24 * 4, "1M": 30 * 24, "ALL": 500}
        limit = limit_map.get(r, 200)

        loop = asyncio.get_event_loop()
        klines = await loop.run_in_executor(
            None,
            lambda: exchange.client.get_klines(symbol=symbol, interval=interval, limit=limit)
        )
        if not klines:
            return {"symbol": symbol, "points": [], "range": r}

        closes = []
        for k in klines:
            ts_ms = int(k[0])
            close = float(k[4])
            closes.append((ts_ms, close))

        base = closes[0][1] if closes else 0.0
        if base <= 0:
            return {"symbol": symbol, "points": [], "range": r}

        points = [{
            "ts": datetime.fromtimestamp(ts_ms / 1000).isoformat(),
            "norm": round((px / base) * 100.0, 4)
        } for ts_ms, px in closes]
        return {"symbol": symbol, "points": points, "range": r}
    except Exception:
        return {"symbol": symbol, "points": [], "range": (range or "1D").upper()}


@app.get("/api/portfolio-history.csv")
async def get_portfolio_history_csv(range: str = "ALL"):
    data = await get_portfolio_history(range=range)
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["timestamp", "equity"])
    for p in data.get("points", []):
        writer.writerow([p.get("ts", ""), p.get("equity", 0)])
    return PlainTextResponse(
        output.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="portfolio-history-{(range or "ALL").upper()}.csv"'}
    )


@app.get("/api/portfolio-live")
async def get_portfolio_live():
    """Lightweight live equity point for high-frequency UI updates."""
    portfolio = _state.get("portfolio")
    exchange = _state.get("exchange")
    equity = float(health_cache.get("total_equity", 0.0) or 0.0)
    if equity <= 0 and portfolio:
        try:
            equity = float(portfolio.get_total_equity())
        except Exception:
            equity = 0.0
    cash = float(health_cache.get("balance", 0.0) or 0.0)
    if cash <= 0 and exchange:
        try:
            cash = float(exchange.get_account_balance("USDT"))
        except Exception:
            cash = 0.0
    return {
        "ts": datetime.now().isoformat(),
        "equity": round(equity, 4),
        "cash": round(cash, 4),
    }


@app.get("/api/benchmark-history.csv")
async def get_benchmark_history_csv(symbol: str = "BTCUSDT", range: str = "1D"):
    data = await get_benchmark_history(symbol=symbol, range=range)
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["timestamp", "normalized_value"])
    for p in data.get("points", []):
        writer.writerow([p.get("ts", ""), p.get("norm", 0)])
    safe_symbol = "".join(ch for ch in symbol if ch.isalnum() or ch in ("_", "-"))
    return PlainTextResponse(
        output.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="benchmark-{safe_symbol}-{(range or "1D").upper()}.csv"'}
    )


# ── Static files ──────────────────────────────────────────────────────────────
_static = os.path.join(os.path.dirname(__file__), "dashboard")
app.mount("/static", StaticFiles(directory=_static), name="static")


def start_dashboard():
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000, log_level="warning")


if __name__ == "__main__":
    start_dashboard()
