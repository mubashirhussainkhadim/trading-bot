"""
Trading Bot — Production Entry Point
"""
import signal
import sys
import time
import asyncio
import os
import threading
import logging
import requests

if __package__ is None or __package__ == "":
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from trading_bot.config import settings
from trading_bot.core.exchange import Exchange
from trading_bot.core.data_feed import DataFeed
from trading_bot.core.risk_manager import RiskManager
from trading_bot.core.order_manager import OrderManager
from trading_bot.core.portfolio import Portfolio
from trading_bot.utils.database import Database
from trading_bot.utils.notifier import Notifier
from trading_bot.utils.logger import setup_logger
from trading_bot.strategies.ema_crossover import EMACrossover
from trading_bot.strategies.rsi_mean_revert import RSIMeanReversion
from trading_bot.strategies.breakout import BreakoutStrategy
from trading_bot.utils.feature_engineering import add_technical_indicators, add_advanced_features, detect_regime
from trading_bot.ai.sentiment_analyzer import MarketInsightAI
from trading_bot.ai.memory import BotMemory
from trading_bot.ai.rag_engine import RAGEngine
from trading_bot.utils.report_generator import ReportGenerator
from trading_bot.core.health import HealthMonitor

logger = setup_logger("TradingBot")

DASHBOARD_URL = "http://localhost:8000"

# ── Async event loop running in a dedicated thread ──────────────────────────
_loop = asyncio.new_event_loop()

def _start_loop(loop):
    asyncio.set_event_loop(loop)
    loop.run_forever()

threading.Thread(target=_start_loop, args=(_loop,), daemon=True, name="AsyncLoop").start()


def run_async(coro):
    """Run a coroutine on the dedicated async loop from any thread."""
    future = asyncio.run_coroutine_threadsafe(coro, _loop)
    try:
        res = future.result(timeout=settings.OLLAMA_TIMEOUT_SECONDS + 5)
        # Ensure we ALWAYS return a dict for AI responses
        if isinstance(res, dict):
            return res
        return {
            "decision": "WAIT",
            "confidence": 0,
            "reason": f"AI returned non-dict response: {type(res)}",
            "risk_level": "HIGH",
        }
    except Exception as exc:
        logger.error("Async call failed: %s", exc)
        return {
            "decision": "WAIT",
            "confidence": 0,
            "reason": f"Async execution failed: {exc}",
            "risk_level": "HIGH",
        }

def _validate_live_safety_settings():
    """Fail fast if critical live-trading protections are misconfigured."""
    if settings.TRADING_MODE != "LIVE" or settings.WATCH_ONLY:
        return

    issues = []
    if settings.DEMO_MODE or settings.TESTNET_MODE:
        issues.append("LIVE mode cannot run with DEMO_MODE/TESTNET_MODE enabled.")
    if not settings.BINANCE_API_KEY or not settings.BINANCE_API_SECRET:
        issues.append("LIVE_API_KEY and LIVE_API_SECRET must be configured.")
    if settings.RISK_PER_TRADE > 0.05:
        issues.append(f"RISK_PER_TRADE={settings.RISK_PER_TRADE:.3f} is too high for live mode (max 0.05).")
    if settings.DAILY_LOSS_LIMIT > 0.10:
        issues.append(f"DAILY_LOSS_LIMIT={settings.DAILY_LOSS_LIMIT:.3f} is too high for live mode (max 0.10).")
    if settings.MAX_DRAWDOWN > 0.20:
        issues.append(f"MAX_DRAWDOWN={settings.MAX_DRAWDOWN:.3f} is too high for live mode (max 0.20).")

    if issues:
        raise RuntimeError("Live safety preflight failed: " + " | ".join(issues))

def _log_startup_safety_summary():
    """Print an explicit startup safety checklist before bot initialization."""
    if settings.DEMO_MODE:
        endpoint = "BINANCE_DEMO"
    elif settings.TESTNET_MODE:
        endpoint = "BINANCE_TESTNET"
    else:
        endpoint = "BINANCE_LIVE"

    mode = settings.TRADING_MODE
    execution_state = "WATCH_ONLY" if settings.WATCH_ONLY else "EXECUTION_ENABLED"
    auto_pairs = "ON" if settings.AUTO_DISCOVER_PAIRS else "OFF"
    pairs_label = "AUTO" if settings.AUTO_DISCOVER_PAIRS else ",".join(settings.TRADING_PAIRS[:10])
    if not pairs_label:
        pairs_label = "NONE"
    if not settings.AUTO_DISCOVER_PAIRS and len(settings.TRADING_PAIRS) > 10:
        pairs_label = f"{pairs_label},..."

    logger.info("=== Startup Safety Checklist ===")
    logger.info("Mode: %s | Execution: %s | Endpoint: %s", mode, execution_state, endpoint)
    logger.info(
        "Risk Limits: risk_per_trade=%.3f | daily_loss_limit=%.3f | max_drawdown=%.3f | consecutive_loss_limit=%d",
        settings.RISK_PER_TRADE, settings.DAILY_LOSS_LIMIT, settings.MAX_DRAWDOWN, settings.CONSECUTIVE_LOSS_LIMIT
    )
    logger.info(
        "Pairs: auto_discovery=%s | configured_pairs=%s | max_open_trades=%d | timeframe=%s",
        auto_pairs, pairs_label, settings.MAX_OPEN_TRADES, settings.TIMEFRAME
    )
    logger.info(
        "Credentials: api_key=%s | api_secret=%s",
        "SET" if settings.BINANCE_API_KEY else "MISSING",
        "SET" if settings.BINANCE_API_SECRET else "MISSING",
    )
    logger.info(
        "Data Store: active_db=%s",
        str(settings.DB_PATH),
    )
    logger.info("================================")


def post_notification(msg_type: str, message: str):
    """Non-blocking dashboard notification — never raises."""
    def _post():
        try:
            from datetime import datetime
            requests.post(
                f"{DASHBOARD_URL}/api/notifications",
                json={"type": msg_type, "message": message,
                      "timestamp": datetime.now().strftime("%H:%M:%S")},
                timeout=2,
            )
        except Exception:
            pass
    threading.Thread(target=_post, daemon=True, name="Notify").start()


# ════════════════════════════════════════════════════════════════════════════
class TradingBot:

    def __init__(self):
        self.db            = Database()
        self.notifier      = Notifier()
        self.exchange      = Exchange()
        self.data_feed     = DataFeed(self.exchange)
        self.risk_manager  = RiskManager(self.db)
        self.order_manager = OrderManager(self.exchange)
        self.portfolio     = Portfolio(self.exchange, self.db)

        # ── Memory + RAG + Self-Improvement ──────────────────────────────
        self.bot_memory    = BotMemory()
        self.rag_engine    = RAGEngine(self.bot_memory)
        self.ai_insight = MarketInsightAI(rag_engine=self.rag_engine)
        self.report_gen = ReportGenerator(self.bot_memory)
        self.health     = HealthMonitor(self.exchange, self.ai_insight)

        self.ema_strategy      = EMACrossover()
        self.rsi_strategy      = RSIMeanReversion()
        self.breakout_strategy = BreakoutStrategy()

        self._trades_lock  = threading.Lock()   # protects active_trades
        self.active_trades: dict = {}
        self.active_pairs:  list = []
        # symbol → memory row ID so we can close the episode on exit
        self._memory_ids:   dict = {}

        self._running      = True
        self._last_hb      = 0.0
        self._last_memory_push = 0.0
        self._start_time   = time.time()      # for uptime reporting
        self._signals_proc = 0                # total signals processed
        self._gemini_last  = 0.0              # rate limiter: last Gemini API call time
        self._gemini_wait  = 60.0             # min seconds between Gemini calls
        self._pair_statuses: dict = {}        # symbol → latest signal/regime/conf
        self._exit_retry_seconds = 20         # cooldown between failed exit retries per symbol
        self._near_miss_count = 0
        self._near_miss_last_reason = ""
        self._near_miss_last_symbol = ""
        self._runtime_watch_only = False
        self._critical_error_times = []

        # ── Stablecoins/cash tokens to skip during position recovery
        self._CASH_TOKENS = {'USDT','USDC','BUSD','TUSD','FDUSD','RLUSD','USD1',
                             'USDP','USDD','DAI','FRAX','GUSD','BNB'}

        # Real-time SL/TP monitor runs in its own thread
        self._sl_thread = threading.Thread(
            target=self._sl_monitor_loop, daemon=True, name="SLMonitor"
        )

    def _is_watch_only(self) -> bool:
        return settings.WATCH_ONLY or self._runtime_watch_only

    def _record_critical_failure(self, reason: str):
        now = time.time()
        window = settings.DEGRADE_ERROR_WINDOW_SECONDS
        self._critical_error_times = [t for t in self._critical_error_times if now - t <= window]
        self._critical_error_times.append(now)
        if self._runtime_watch_only:
            return
        if len(self._critical_error_times) >= settings.DEGRADE_MAX_CRITICAL_ERRORS:
            self._runtime_watch_only = True
            logger.error(
                "Safety degrade activated: switching to WATCH_ONLY behavior after %d critical errors in %ds. Last=%s",
                len(self._critical_error_times), window, reason
            )
            post_notification(
                "alert",
                f"🛑 Safety mode enabled (WATCH_ONLY runtime): {len(self._critical_error_times)} critical errors/{window}s. Last: {reason}"
            )

    # ── Strategy selector ───────────────────────────────────────────────────
    def _select_strategy(self, regime: str):
        if regime == "TRENDING":
            return self.ema_strategy
        if regime == "HIGH_VOLATILITY":
            return self.breakout_strategy
        return self.rsi_strategy

    # ── Dashboard health/pair-status push helpers ────────────────────────────
    def _push_pair_statuses(self):
        """POST current pair heatmap to dashboard."""
        try:
            requests.post(
                f"{DASHBOARD_URL}/api/pair-status",
                json={"pairs": self._pair_statuses},
                timeout=2,
            )
        except Exception:
            pass

    def _recover_positions(self):
        """
        On startup, scan the exchange for any crypto balances > $1 and reconstruct
        them in active_trades so the SL monitor, equity calc, and dashboard track them.
        """
        try:
            account = self.exchange.get_account() or {}
            balances = account.get('balances', [])
            recovered = []
            for b in balances:
                asset = b['asset'].upper()
                qty   = float(b.get('free', 0)) + float(b.get('locked', 0))
                if asset in self._CASH_TOKENS or qty <= 0:
                    continue
                sym = asset + 'USDT'
                try:
                    ticker = self.exchange.get_symbol_ticker(symbol=sym)
                    if not ticker:
                        continue
                    price  = float(ticker['price'])
                except Exception:
                    continue
                value = qty * price
                if value < 1.0:   # skip dust < $1
                    continue
                # Try to get original entry price from DB
                db_trade = self.db.get_open_trade(sym)
                entry    = db_trade['entry_price'] if db_trade else price
                sl       = entry * 0.97   # 3% fallback SL
                tp       = entry * 1.04   # 4% fallback TP
                trade_id = db_trade['id'] if db_trade else None
                with self._trades_lock:
                    self.active_trades[sym] = {
                        'trade_id':    trade_id,
                        'qty':         qty,
                        'entry':       entry,
                        'sl':          sl,
                        'tp':          tp,
                        'ai_conf':     db_trade.get('ai_confidence', 0.5) if db_trade else 0.5,
                        'regime':      db_trade.get('regime', 'UNKNOWN')  if db_trade else 'UNKNOWN',
                        'original_sl': sl,
                    }
                recovered.append(f"{sym}({qty:.4f}@${price:.4f})")
                logger.info("[Recovery] Restored position: %s qty=%.4f entry=%.6f value=$%.2f",
                            sym, qty, entry, value)
            if recovered:
                post_notification("alert",
                    f"🔄 Recovered {len(recovered)} open positions: {', '.join(recovered)}")
            else:
                logger.info("[Recovery] No open positions found on exchange.")
        except Exception:
            logger.exception("Position recovery error")

    def _push_health(self):
        """POST bot health metrics to dashboard."""
        try:
            uptime_s = int(time.time() - self._start_time)
            with self._trades_lock:
                open_trades     = len(self.active_trades)
                trades_snapshot = dict(self.active_trades)
            cash         = self.portfolio.get_current_balance()
            total_equity = self.portfolio.get_total_equity(trades_snapshot)
            in_positions = round(total_equity - cash, 2)
            requests.post(
                f"{DASHBOARD_URL}/api/health",
                json={
                    "uptime_s":    uptime_s,
                    "pairs_active": len(self.active_pairs),
                    "signals_proc": self._signals_proc,
                    "open_trades":  open_trades,
                    "near_miss_count": self._near_miss_count,
                    "near_miss_last_reason": self._near_miss_last_reason,
                    "near_miss_last_symbol": self._near_miss_last_symbol,
                    "balance":      round(cash, 2),
                    "total_equity": round(total_equity, 2),
                    "in_positions": in_positions,
                    "ai_status":    f"Ollama ({settings.OLLAMA_MODEL})" if self.ai_insight.use_ollama else "Gemini",
                    "status":       "running" if self._running else "stopped",
                },
                timeout=2,
            )
        except Exception:
            pass

    def _push_memory_report(self):
        """POST current self-improvement report to dashboard."""
        try:
            report = self.rag_engine.get_self_improvement_report()
            requests.post(
                f"{DASHBOARD_URL}/api/memory-report",
                json=report,
                timeout=2,
            )
        except Exception:
            pass

    async def _heartbeat_loop(self):
        """Broadcast health metrics and balance periodically."""
        while self._running:
            try:
                # 1. Health Status
                stats = await self.health.get_status()
                
                # 2. Performance Summary
                perf = self.portfolio.get_performance_summary(self.active_trades)
                
                payload = {
                    "health": stats,
                    "performance": perf,
                    "pairs": len(self.active_pairs),
                    "open_trades": len(self.active_trades)
                }
                
                logger.info("Heartbeat | pairs=%d | open_trades=%d | balance=%.2f | latency=%dms",
                            len(self.active_pairs), len(self.active_trades),
                            perf['current_balance'], stats['api_latency_ms'])
                            
                await self.notifier.broadcast("health_update", payload)
            except Exception as e:
                logger.error(f"Heartbeat loop error: {e}")
            await asyncio.sleep(60)

    # ── Candle callback (called from WebSocket thread per symbol) ───────────
    def on_candle(self, symbol: str, df):
        if not self._running:
            return
        try:
            self._process_signal(symbol, df)
        except Exception:
            logger.exception("Unhandled error in on_candle for %s", symbol)

    def _process_signal(self, symbol: str, df):
        df = add_technical_indicators(df)
        df = add_advanced_features(df)
        if df.empty or len(df) < 50:
            logger.warning("Insufficient data for %s — skipping.", symbol)
            return

        regime   = detect_regime(df)
        strategy = self._select_strategy(regime)

        # Circuit breakers — use total equity (cash + positions) not just cash
        with self._trades_lock:
            trades_snapshot = dict(self.active_trades)
        summary = self.portfolio.get_performance_summary(trades_snapshot)
        triggered, reason = self.risk_manager.check_circuit_breakers(
            summary["daily_pnl"], summary["current_balance"], summary["peak_balance"]
        )
        if triggered:
            logger.warning("Circuit breaker: %s — halting.", reason)
            self.notifier.alert_circuit_breaker(reason)
            self.stop()
            return

        signal_data = strategy.generate_signal(df)
        sig        = signal_data.get("signal", "HOLD")
        confidence = signal_data.get("confidence", 0.0)
        signal_reason = signal_data.get("reason", "")

        logger.info("[%s] %s | strategy=%s | regime=%s | conf=%.2f",
                    symbol, sig, strategy.name, regime, confidence)

        # ── Update pair status for live heatmap/list ─────────────────────
        self._signals_proc += 1
        
        last_row = df.iloc[-1]
        rsi_val = round(last_row['rsi'], 2) if 'rsi' in last_row else 50.0
        curr_price = last_row['close']
        
        # EMA trend direction
        ema20 = last_row['ema_fast'] if 'ema_fast' in last_row else curr_price
        ema50 = last_row['ema_slow'] if 'ema_slow' in last_row else curr_price
        ema_trend = "UP" if ema20 > ema50 else "DOWN" if ema20 < ema50 else "FLAT"

        # Volume profile
        vol_mean = df['volume'].tail(20).mean()
        curr_vol = last_row['volume']
        volume_profile = "HIGH" if curr_vol > vol_mean * 1.5 else "LOW" if curr_vol < vol_mean * 0.5 else "NORMAL"

        self._pair_statuses[symbol] = {
            "symbol":   symbol,
            "signal":   sig,
            "strategy": strategy.name,
            "regime":   regime,
            "conf":     round(confidence, 3),
            "price":    curr_price,
            "rsi":      rsi_val,
            "ema":      ema_trend,
            "vol":      volume_profile,
            "ts":       time.strftime("%H:%M:%S"),
        }
        # Fire-and-forget push of full pair grid to dashboard
        threading.Thread(
            target=self._push_pair_statuses, daemon=True
        ).start()

        post_notification("signal",
            f"{symbol} {sig} | {strategy.name} | conf={confidence:.2f} | {regime}")

        # ── AI Filter Pre-Check ──────────────────────────────────────────
        with self._trades_lock:
            already_open = symbol in self.active_trades

        # Skip AI evaluation if it's a SELL signal and we don't own it
        if sig == "SELL" and not already_open:
            return

        # Track near-misses so dashboard can explain skipped opportunities.
        if sig == "HOLD" and " but " in str(signal_reason).lower():
            self._near_miss_count += 1
            self._near_miss_last_reason = str(signal_reason)
            self._near_miss_last_symbol = symbol

        # Skip AI evaluation if it's HOLD
        if sig == "HOLD":
            return

        # ── AI Risk Filter Evaluation ────────────────────────────────────
        ai_data = {
            "symbol": symbol,
            "signal": sig,
            "regime": regime,
            "strategy": strategy.name,
            "rsi": rsi_val,
            "ema_trend": ema_trend,
            "volume_profile": volume_profile,
            "timeframe": settings.TIMEFRAME,
            "confidence": int(confidence * 100)
        }

        # Run the AI risk filter evaluation (RAG context injected inside)
        ai_eval = run_async(self.ai_insight.evaluate_signal(ai_data))
        
        # Double-check type because run_async might have failed or returned garbage
        if not isinstance(ai_eval, dict):
            ai_eval = {"decision": "REJECT", "reason": "AI Error", "confidence": 0}

        decision   = ai_eval.get("decision", "REJECT")
        decision   = str(decision).upper().strip()
        if decision not in {"APPROVE", "REJECT", "WAIT"}:
            decision = "WAIT"
            
        ai_reason  = ai_eval.get("reason", "AI evaluation failed or rejected.")
        risk_level = ai_eval.get("risk_level", "HIGH")
        ai_confidence = ai_eval.get("confidence", 0) / 100.0

        logger.info("[%s] AI FILTER: %s | Risk: %s | Reason: %s",
                    symbol, decision, risk_level, ai_reason)

        # ── Record AI decision to memory (non-blocking) ───────────────────
        threading.Thread(
            target=self.bot_memory.record_ai_decision,
            kwargs=dict(
                symbol=symbol, signal=sig, strategy=strategy.name,
                regime=regime, rsi=rsi_val, ema_trend=ema_trend,
                vol_profile=volume_profile, decision=decision,
                confidence=ai_confidence, reason=ai_reason,
                context=ai_eval.get("rag_context", ""),
            ),
            daemon=True, name="MemWrite",
        ).start()

        if decision != "APPROVE":
            # Log rejection and notify dashboard
            self.db.log_signal(symbol, strategy.name, sig, confidence, {
                "ai_decision": decision,
                "ai_reason": ai_reason,
                "regime": regime,
                "risk_level": risk_level
            })
            
            ctx_summary = f" [Memory: {ai_eval.get('rag_context', 'none')[:200]}...]" if ai_eval.get('rag_context') else ""
            msg = f"{'⏳' if decision == 'WAIT' else '🚫'} {symbol} {sig} {decision}: {ai_reason}{ctx_summary}"
            post_notification("alert", msg)
            return

        with self._trades_lock:
            n_open         = len(self.active_trades)
            slot_available = n_open < settings.MAX_OPEN_TRADES
            already_open   = symbol in self.active_trades

        if sig == "BUY" and not already_open and slot_available:
            self._execute_buy(symbol, strategy.name, df, ai_confidence, regime)
        elif sig == "SELL" and already_open:
            self._execute_sell(symbol, "strategy_exit")

        # If approved, log the approval and proceed
        self.db.log_signal(symbol, strategy.name, sig, confidence, {
            "ai_confidence": ai_confidence,
            "regime": regime,
            "ai_reason": ai_reason,
            "risk_level": risk_level,
        })
        
        ctx_summary = f" [Memory: {ai_eval.get('rag_context', 'none')[:200]}...]" if ai_eval.get('rag_context') else ""
        post_notification("alert", f"✅ {symbol} {sig} APPROVED: {ai_reason}{ctx_summary}")

    # ── Order execution ─────────────────────────────────────────────────────
    def _execute_buy(self, symbol, strategy_name, df, ai_confidence, regime):
        entry_price = float(df["close"].iloc[-1])
        balance     = self.portfolio.get_current_balance()
        stop_loss   = self.risk_manager.get_atr_stop_loss(df, entry_price, side="BUY")
        take_profit = entry_price + (entry_price - stop_loss) * 2  # 1:2 RR

        if not self.risk_manager.validate_risk_reward(entry_price, stop_loss, [take_profit]):
            logger.warning("[%s] Trade rejected — poor R:R.", symbol)
            return

        quantity = self.risk_manager.calculate_position_size(
            balance, entry_price, stop_loss, ai_confidence
        )
        if quantity <= 0:
            logger.warning("[%s] Calculated quantity=0, skipping.", symbol)
            return

        if self._is_watch_only():
            logger.info("[%s] WATCH_ONLY mode: skipping real BUY execution.", symbol)
            post_notification("alert", f"👀 WATCH_ONLY: {symbol} BUY signal ignored (Live Feed Only)")
            return
        order = self.order_manager.execute_market_order(symbol, "BUY", quantity)
        if not order:
            self._record_critical_failure(f"buy_order_failed_{symbol}")
            return

        fill_price = self._extract_fill_price(order, entry_price)
        trade_id   = self.db.log_trade(
            symbol, "BUY", quantity, fill_price, strategy_name,
            ai_confidence=ai_confidence, regime=regime,
        )

        with self._trades_lock:
            self.active_trades[symbol] = {
                "trade_id": trade_id,
                "qty":      quantity,
                "entry":    fill_price,
                "sl":       stop_loss,
                "tp":       take_profit,
                "ai_conf":  ai_confidence,
                "regime":   regime,
            }

        # ── Record to episodic memory ─────────────────────────────────────
        last_row     = df.iloc[-1]
        rsi_val      = float(last_row.get("rsi", 50))
        ema_fast     = float(last_row.get("ema_fast", fill_price))
        ema_slow     = float(last_row.get("ema_slow", fill_price))
        ema_trend    = "UP" if ema_fast > ema_slow else "DOWN"
        vol_mean     = df["volume"].tail(20).mean()
        curr_vol     = float(last_row.get("volume", vol_mean))
        vol_profile  = "HIGH" if curr_vol > vol_mean * 1.5 else "LOW" if curr_vol < vol_mean * 0.5 else "NORMAL"
        mem_id = self.bot_memory.record_trade_open(
            symbol=symbol, side="BUY", strategy=strategy_name, regime=regime,
            rsi=rsi_val, ema_trend=ema_trend, vol_profile=vol_profile,
            ai_decision="APPROVE", ai_conf=ai_confidence, entry_price=fill_price,
        )
        self._memory_ids[symbol] = mem_id

        logger.info("[%s] BUY filled @ %.6f | qty=%.6f | SL=%.6f | TP=%.6f | mem_id=%d",
                    symbol, fill_price, quantity, stop_loss, take_profit, mem_id)
        self.notifier.alert_trade_opened(
            symbol, "BUY", fill_price, quantity, stop_loss, take_profit,
            extra_info=f"AI={ai_confidence:.2f} regime={regime}",
        )
        post_notification("trade_open",
            f"BUY {symbol} @ {fill_price:.4f} | qty={quantity} | SL={stop_loss:.4f} | TP={take_profit:.4f}")
        threading.Thread(target=self._push_health, daemon=True).start()  # sync count immediately

    def _get_available_symbol_qty(self, symbol: str) -> float:
        base = symbol.replace("USDT", "")
        try:
            bal = self.exchange.get_asset_balance(asset=base)
            free = float((bal or {}).get("free", 0) or 0)
            locked = float((bal or {}).get("locked", 0) or 0)
            return max(0.0, free + locked)
        except Exception:
            return 0.0

    def _execute_sell(self, symbol: str, reason: str):
        with self._trades_lock:
            trade = self.active_trades.get(symbol)
            if not trade:
                return
            retry_at = float(trade.get("next_exit_retry_at", 0) or 0)
            if time.time() < retry_at:
                return

        if self._is_watch_only():
            logger.info("[%s] WATCH_ONLY mode: skipping real SELL execution.", symbol)
            post_notification("alert", f"👀 WATCH_ONLY: {symbol} SELL signal ignored (Live Feed Only)")
            with self._trades_lock:
                self.active_trades.pop(symbol, None) # Clear local state if we were tracking it
            return
        try:
            self.exchange.cancel_open_orders(symbol=symbol)
        except Exception:
            pass

        available_qty = self._get_available_symbol_qty(symbol)
        if available_qty <= 0:
            logger.warning("[%s] No on-exchange balance found; dropping stale local position.", symbol)
            if trade.get("trade_id"):
                self.db.update_trade_exit(trade["trade_id"], trade["entry"], 0.0, status="CLOSED_NO_BALANCE")
            with self._trades_lock:
                self.active_trades.pop(symbol, None)
            threading.Thread(target=self._push_health, daemon=True).start()
            return

        sell_qty = min(float(trade["qty"]), available_qty * 0.999)
        if sell_qty <= 0:
            with self._trades_lock:
                if symbol in self.active_trades:
                    self.active_trades[symbol]["next_exit_retry_at"] = time.time() + self._exit_retry_seconds
            return

        order = self.order_manager.execute_market_order(symbol, "SELL", sell_qty)
        if not order:
            self._record_critical_failure(f"sell_order_failed_{symbol}")
            # Check if it was rejected due to size (notional value)
            try:
                info = self.exchange.get_symbol_info(symbol)
                min_notional = 5.0
                if info:
                    nf = next((f for f in info['filters'] if f['filterType'] in ('NOTIONAL', 'MIN_NOTIONAL')), None)
                    if nf: min_notional = float(nf.get('minNotional', 5.0))
                
                ticker = self.exchange.get_symbol_ticker(symbol=symbol)
                if not ticker:
                    self._record_critical_failure(f"sell_ticker_failed_{symbol}")
                    return
                curr_px = float(ticker['price'])
                if (sell_qty * curr_px) < min_notional:
                    logger.warning("[%s] Position value $%.2f < $%.2f min notional. Clearing DUST locally.", 
                                   symbol, sell_qty * curr_px, min_notional)
                    if trade.get("trade_id"):
                        pnl = (curr_px - trade["entry"]) * sell_qty
                        pnl_pct = (curr_px / trade["entry"] - 1) * 100
                        self.db.update_trade_exit(trade["trade_id"], curr_px, pnl, status="CLOSED_DUST")
                        # Close in episodic memory too
                        mem_id = self._memory_ids.pop(symbol, None)
                        if mem_id:
                            self.bot_memory.record_trade_close(mem_id, curr_px, pnl, pnl_pct)

                    with self._trades_lock:
                        self.active_trades.pop(symbol, None)
                    threading.Thread(target=self._push_health, daemon=True).start()
                    return
            except Exception as e:
                logger.error("[%s] Error checking dust status: %s", symbol, e)

            with self._trades_lock:
                if symbol in self.active_trades:
                    self.active_trades[symbol]["next_exit_retry_at"] = time.time() + self._exit_retry_seconds
            return

        exit_price = self._extract_fill_price(order, trade["entry"])
        filled_qty = float(order.get("executedQty", sell_qty) or sell_qty)
        pnl        = (exit_price - trade["entry"]) * filled_qty
        pnl_pct    = (exit_price / trade["entry"] - 1) * 100

        if trade.get("trade_id"):
            self.db.update_trade_exit(trade["trade_id"], exit_price, pnl)

        with self._trades_lock:
            remaining = max(0.0, available_qty - filled_qty)
            if remaining > 0:
                # Partial exit: keep trade open with reduced quantity.
                self.active_trades[symbol]["qty"] = remaining
                self.active_trades[symbol]["next_exit_retry_at"] = time.time() + self._exit_retry_seconds
            else:
                self.active_trades.pop(symbol, None)

        # ── Close episodic memory episode ─────────────────────────────────
        mem_id = self._memory_ids.pop(symbol, None)
        if mem_id:
            self.bot_memory.record_trade_close(mem_id, exit_price, pnl, pnl_pct)

        logger.info("[%s] SELL filled @ %.6f | PnL=%.2f (%.2f%%) | reason=%s",
                    symbol, exit_price, pnl, pnl_pct, reason)
        self.notifier.alert_trade_closed(symbol, pnl, pnl_pct, reason)
        post_notification("trade_close",
            f"SELL {symbol} @ {exit_price:.4f} | PnL=${pnl:.2f} ({pnl_pct:.2f}%) | {reason}")
        threading.Thread(target=self._push_health, daemon=True).start()  # sync count immediately

    # ── Real-time SL/TP monitor ─────────────────────────────────────────────
    def _sl_monitor_loop(self):
        """
        Poll live prices every 5 seconds.
        - Hard stop-loss:   exit immediately if price <= sl
        - Trailing stop:    once unrealised gain >= TRAIL_START_PCT, ratchet sl up
                            so we lock in at least TRAIL_LOCK_PCT of the move
        - Partial TP:       sell half the position at TP1; then trail the rest
        """
        TRAIL_START_PCT = 0.01   # start trailing after 1% move in our favour
        TRAIL_LOCK_PCT  = 0.008  # trail stop stays 0.8% below recent high (wider for 1m noise)

        logger.info("SL/TP monitor started (trailing stop enabled).")
        while self._running:
            try:
                # 1. Bulk fetch all prices to avoid serial API lag
                all_prices = self.exchange.get_all_prices()
                
                with self._trades_lock:
                    positions = list(self.active_trades.items())

                for symbol, trade in positions:
                    try:
                        price = all_prices.get(symbol)
                        if price is None:
                            continue # Skip if price not available in this cycle
                        
                        entry  = trade["entry"]

                        # ── Trailing stop ratchet ────────────────────────
                        gain_pct = (price - entry) / entry
                        if gain_pct >= TRAIL_START_PCT:
                            trail_sl = price * (1 - TRAIL_LOCK_PCT)
                            if trail_sl > trade["sl"]:
                                with self._trades_lock:
                                    if symbol in self.active_trades:
                                        self.active_trades[symbol]["sl"] = trail_sl
                                logger.info("[%s] Trailing SL ratcheted to %.4f (price=%.4f)",
                                            symbol, trail_sl, price)

                        # ── Hard stop-loss ────────────────────────────────
                        if price <= trade["sl"]:
                            logger.warning("[%s] Stop-loss triggered @ %.4f (SL=%.4f)",
                                           symbol, price, trade["sl"])
                            self._execute_sell(symbol, "stop_loss")

                        # ── Take-profit ───────────────────────────────────
                        elif price >= trade["tp"]:
                            logger.info("[%s] Take-profit triggered @ %.4f (TP=%.4f)",
                                        symbol, price, trade["tp"])
                            self._execute_sell(symbol, "take_profit")

                    except Exception:
                        logger.exception("SL monitor error on %s", symbol)

                # ── Push live positions to dashboard ──────────────────────
                try:
                    with self._trades_lock:
                        snapshot = {}
                        for sym, t in self.active_trades.items():
                            live_px = all_prices.get(sym, t["entry"])
                            unreal_pnl = (live_px - t["entry"]) * t["qty"]
                            unreal_pct = (live_px / t["entry"] - 1) * 100
                            snapshot[sym] = {
                                "symbol":         sym,
                                "entry":          round(t["entry"], 6),
                                "qty":            round(t["qty"], 6),
                                "current_price":  round(live_px, 6),
                                "sl":             round(t["sl"], 6),
                                "tp":             round(t["tp"], 6),
                                "unrealized_pnl": round(unreal_pnl, 4),
                                "unrealized_pct": round(unreal_pct, 3),
                                "ai_conf":        t.get("ai_conf", 0),
                                "regime":         t.get("regime", ""),
                                "trailing":       t["sl"] > t.get("original_sl", t["sl"] - 1),
                            }
                    requests.post(
                        f"{DASHBOARD_URL}/api/positions",
                        json={"positions": snapshot},
                        timeout=2,
                    )
                except Exception:
                    pass  # never let dashboard push crash the monitor

            except Exception:
                logger.exception("SL monitor loop error")

            time.sleep(5)

        logger.info("SL/TP monitor stopped.")




    # ── Fill price extraction ───────────────────────────────────────────────
    @staticmethod
    def _extract_fill_price(order: dict, fallback: float) -> float:
        try:
            fills = order.get("fills") or []
            if fills:
                prices = [float(f["price"]) for f in fills if f.get("price")]
                qtys   = [float(f.get("qty", 0)) for f in fills if f.get("price")]
                if prices and qtys and sum(qtys) > 0:
                    return sum(p * q for p, q in zip(prices, qtys)) / sum(qtys)
                if prices:
                    return prices[-1]
            exec_qty   = float(order.get("executedQty", 0) or 0)
            quote_qty  = float(order.get("cummulativeQuoteQty", 0) or 0)
            if exec_qty > 0 and quote_qty > 0:
                return quote_qty / exec_qty
        except Exception:
            pass
        return float(fallback)

    # ── Startup ─────────────────────────────────────────────────────────────
    def start(self):
        logger.info("=== Trading Bot starting ===")

        # Initial pair discovery
        self._discover_and_subscribe()

        # Recover any positions that were open before restart
        logger.info("Scanning exchange for pre-existing positions...")
        self._recover_positions()

        # Push initial health immediately so dashboard shows data right away
        threading.Thread(target=self._push_health, daemon=True).start()

        # Start real-time SL/TP monitor
        self._sl_thread.start()

        # Launch background pair re-discovery thread
        self._rediscover_thread = threading.Thread(
            target=self._rediscover_loop, daemon=True, name="PairRediscover"
        )
        self._rediscover_thread.start()

        # Start Heartbeat in async loop
        asyncio.run_coroutine_threadsafe(self._heartbeat_loop(), _loop)

        # Main thread keep-alive + heartbeat
        while self._running:
            now = time.time()
            if now - self._last_hb >= 10:   # push health every 10s for accurate counts
                with self._trades_lock:
                    n_open = len(self.active_trades)
                logger.info("Heartbeat | pairs=%d | open_trades=%d | balance=%.2f",
                            len(self.active_pairs), n_open,
                            self.portfolio.get_current_balance())
                self._last_hb = now
                threading.Thread(target=self._push_health, daemon=True).start()

            if now - self._last_memory_push >= 300: # push memory report every 5m
                self._last_memory_push = now
                threading.Thread(target=self._push_memory_report, daemon=True).start()
            time.sleep(1)

    def _discover_and_subscribe(self):
        """Fetch top pairs and subscribe to any that are new."""
        if settings.AUTO_DISCOVER_PAIRS or not settings.TRADING_PAIRS:
            logger.info("Discovering USDT pairs from exchange...")
            new_pairs = self.exchange.get_active_usdt_pairs(
                min_volume_usdt=settings.MIN_PAIR_VOLUME_USDT,
                max_pairs=settings.MAX_PAIRS,
            )
        else:
            new_pairs = list(settings.TRADING_PAIRS)

        current = set(self.active_pairs)

        if not current:
            # First run — subscribe to everything at once
            self.active_pairs = new_pairs
            logger.info("Trading %d pairs: %s%s",
                        len(self.active_pairs),
                        ", ".join(self.active_pairs[:10]),
                        "..." if len(self.active_pairs) > 10 else "")
            self.data_feed.start(
                symbols=self.active_pairs,
                interval=settings.TIMEFRAME,
                callback=self.on_candle,
            )
            post_notification("alert",
                f"Bot started — monitoring {len(self.active_pairs)} pairs")
            return

        # Subsequent runs — diff and only subscribe new pairs
        added   = [s for s in new_pairs if s not in current]
        removed = [s for s in current   if s not in set(new_pairs)]

        if added:
            logger.info("New pairs found: +%d → %s", len(added), ", ".join(added))
            self.data_feed.start(
                symbols=added,
                interval=settings.TIMEFRAME,
                callback=self.on_candle,
            )
        if removed:
            logger.info("Pairs dropped: -%d → %s", len(removed), ", ".join(removed))
            with self._trades_lock:
                for sym in removed:
                    if sym in self.active_trades:
                        threading.Thread(
                            target=self._execute_sell,
                            args=(sym, "pair_delisted"),
                            daemon=True,
                        ).start()

        self.active_pairs = new_pairs

        if added:
            for sym in added:
                post_notification("alert",
                    f"➕ New pair joined: {sym}")
        if removed:
            for sym in removed:
                post_notification("alert",
                    f"❎ Pair dropped: {sym}")
        if added or removed:
            post_notification("alert",
                f"🔄 Pairs refreshed: {len(self.active_pairs)} active "
                f"(+{len(added)} new, -{len(removed)} dropped)")


    def _rediscover_loop(self):
        """Re-discover pairs on configured cadence to catch new trending coins."""
        interval = max(60, int(settings.PAIR_REDISCOVER_HOURS * 3600))
        logger.info("Pair re-discovery running every %.2f hours.", settings.PAIR_REDISCOVER_HOURS)
        while self._running:
            time.sleep(interval)
            if not self._running:
                break
            logger.info("Scanning exchange for new/dropped pairs...")
            try:
                self._discover_and_subscribe()
            except Exception:
                logger.exception("Pair re-discovery error")


    # ── Shutdown ────────────────────────────────────────────────────────────
    def stop(self):
        if not self._running:
            return
        logger.info("=== Stopping Trading Bot ===")
        
        # Generate final performance report
        try:
            path = self.report_gen.generate_session_report()
            if path:
                logger.info(f"Session performance report generated: {path}")
        except Exception as e:
            logger.error(f"Failed to generate report: {e}")

        self._running = False
        try:
            self.exchange.stop_streams()
        except Exception:
            logger.exception("Error stopping streams")
        _loop.call_soon_threadsafe(_loop.stop)
        logger.info("Bot stopped cleanly.")


# ── Entry point ──────────────────────────────────────────────────────────────
if __name__ == "__main__":
    _log_startup_safety_summary()
    _validate_live_safety_settings()
    bot = TradingBot()
    # Use threading to avoid 'reentrant call' logging errors during signal handling
    signal.signal(signal.SIGINT,  lambda s, f: threading.Thread(target=bot.stop, daemon=True).start())
    signal.signal(signal.SIGTERM, lambda s, f: threading.Thread(target=bot.stop, daemon=True).start())
    bot.start()
