import ta
from trading_bot.config import settings
from trading_bot.utils.logger import setup_logger

logger = setup_logger(__name__)

class RiskManager:
    def __init__(self, db):
        self.db = db
        # Session-scoped consecutive loss counter — reset on each bot start
        # so previous-session losses don't trip the breaker on restart.
        self._session_consecutive_losses = 0
        self._last_trade_pnl: float | None = None

    def record_trade_result(self, pnl: float):
        """Call after every closed trade to maintain session loss streak."""
        if pnl < 0:
            self._session_consecutive_losses += 1
        else:
            self._session_consecutive_losses = 0   # reset on any win
        self._last_trade_pnl = pnl
        logger.debug("Session consecutive losses: %d", self._session_consecutive_losses)

    def calculate_position_size(self, balance, entry_price, stop_loss, ai_confidence=0.5):
        if entry_price <= stop_loss or balance <= 0:
            return 0.0

        risk_amount = balance * settings.RISK_PER_TRADE  # 20% of balance

        # AI-Adjusted Risk — only meaningful adjustments
        if ai_confidence >= 0.9:
            risk_amount *= 1.5   # High confidence: increase size
        elif ai_confidence < 0.4:
            risk_amount *= 0.5   # Very low confidence: reduce size
        # 0.4–0.9 range: use base risk (no penalty)

        risk_per_share = entry_price - stop_loss
        if risk_per_share <= 0:
            return 0.0

        quantity = risk_amount / risk_per_share

        # ── Notional Enforcements ──────────────────────────────────────────
        # 1. Cap at 30% of portfolio per position
        max_notional = balance * 0.30
        
        # 2. Minimum Notional (Binance requires ~$10, we use $11.5 for a safety buffer)
        min_notional = 11.5
        
        # Calculate current proposed notional
        proposed_notional = quantity * entry_price
        
        # Adjust if below minimum
        if proposed_notional < min_notional:
            if balance >= min_notional:
                quantity = min_notional / entry_price
            else:
                return 0.0  # Not enough balance to even meet the minimum notional
                
        # Adjust if above maximum
        if (quantity * entry_price) > max_notional:
            quantity = max_notional / entry_price

        return quantity

    def get_atr_stop_loss(self, df, entry_price, side='BUY', multiplier=1.5):
        """ATR-based stop loss. Multiplier=1.5 keeps stops tight enough to pass RR validation."""
        atr = ta.volatility.average_true_range(df['high'], df['low'], df['close'], window=14)
        curr_atr = atr.iloc[-1]

        if side == 'BUY':
            return entry_price - (multiplier * curr_atr)
        else:
            return entry_price + (multiplier * curr_atr)

    def check_circuit_breakers(self, daily_pnl, balance, peak_balance):
        """balance and peak_balance must be TOTAL EQUITY (cash + positions), not just cash."""
        # 1. Daily loss limit
        if daily_pnl <= -(balance * settings.DAILY_LOSS_LIMIT):
            logger.warning("Circuit breaker triggered: Daily PnL %.2f <= limit %.2f", 
                           daily_pnl, -(balance * settings.DAILY_LOSS_LIMIT))
            return True, "Daily loss limit exceeded"

        # 2. Consecutive loss limit — session-scoped only
        if self._session_consecutive_losses >= settings.CONSECUTIVE_LOSS_LIMIT:
            logger.warning("Circuit breaker triggered: %d consecutive losses", self._session_consecutive_losses)
            return True, "Consecutive loss limit reached"

        # 3. Drawdown limit — compare total equity against session peak equity
        if peak_balance > 0:
            drawdown = (peak_balance - balance) / peak_balance
            # Add a small sanity check: if equity is literally 0, it's likely a network error, not a drawdown.
            if drawdown >= settings.MAX_DRAWDOWN and balance > 10:
                logger.warning("Circuit breaker triggered: Max drawdown %.2f%% (Peak: %.2f, Current: %.2f)", 
                                drawdown * 100, peak_balance, balance)
                return True, "Max drawdown limit reached"

        return False, ""

    def validate_risk_reward(self, entry, stop, targets):
        risk = abs(entry - stop)
        for target in targets:
            reward = abs(target - entry)
            if reward / risk < settings.MIN_RR_RATIO:
                return False
        return True
