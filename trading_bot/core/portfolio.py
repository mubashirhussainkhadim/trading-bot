import time

from trading_bot.utils.logger import setup_logger

logger = setup_logger(__name__)

# Known stablecoins / forex / synthetic base assets to exclude from trading
_EXCLUDE_BASES = {
    'USDC', 'BUSD', 'TUSD', 'FDUSD', 'RLUSD', 'USD1', 'USDP',
    'DAI', 'FRAX', 'USDD', 'GUSD', 'EUR', 'GBP', 'AUD', 'BRL',
    'TRY', 'ZAR', 'PLN', 'RON', 'UAH', 'ARB', 'PAXG',   # PAXG=gold token, illiquid
}

class Portfolio:
    def __init__(self, exchange, db):
        self.exchange        = exchange
        self.db              = db
        
        # Calculate TOTAL equity on startup (Cash + all holdings)
        # to prevent false drawdown/PnL baseline shifts.
        cash = self.exchange.get_account_balance('USDT')
        holdings_value = 0.0
        try:
            # 1. Fetch all balances
            account = self.exchange.client.get_account()
            balances = account.get('balances', [])
            
            # 2. Bulk fetch all prices once
            prices = self.exchange.get_all_prices()
            
            for b in balances:
                asset = b['asset'].upper()
                qty   = float(b.get('free', 0)) + float(b.get('locked', 0))
                if asset in {'USDT', 'USDC', 'BUSD', 'BNB'} or qty <= 0:
                    continue
                
                sym = asset + 'USDT'
                price = prices.get(sym)
                if price:
                    val = qty * price
                    if val > 0.50:  # Ignore dust worth less than $0.50
                        holdings_value += val
                else:
                    # Filter out dust if no price found
                    continue
        except Exception as e:
            logger.error(f"Portfolio init balancing failed: {e}")
            pass
            
        self.initial_balance = cash + holdings_value
        self.peak_equity     = self.initial_balance
        self._last_spike_log_ts = 0.0
        self._pending_spike_equity = 0.0
        self._pending_spike_count = 0
        self._last_holdings_refresh = 0.0
        self._cached_holdings_value = holdings_value
        logger.info("Portfolio initialised. Total Equity: $%.2f (Cash: $%.2f, Holdings: $%.2f)",
                    self.initial_balance, cash, holdings_value)

    def get_current_balance(self) -> float:
        """Returns available USDT cash."""
        return self.exchange.get_account_balance('USDT')

    def _get_non_cash_holdings_value(self, ttl_seconds: float = 8.0) -> float:
        """
        Mark-to-market non-cash spot holdings from account balances.
        Cached briefly to avoid excessive API load.
        """
        now = time.time()
        if now - self._last_holdings_refresh < ttl_seconds:
            return self._cached_holdings_value
        try:
            account = self.exchange.client.get_account()
            balances = account.get("balances", [])
            prices = self.exchange.get_all_prices()
            holdings_value = 0.0
            for b in balances:
                asset = b["asset"].upper()
                qty = float(b.get("free", 0)) + float(b.get("locked", 0))
                if asset in {'USDT', 'USDC', 'BUSD', 'BNB'} or qty <= 0:
                    continue
                sym = asset + "USDT"
                px = prices.get(sym)
                if px is None:
                    continue
                value = qty * px
                if value > 0.50:
                    holdings_value += value
            self._cached_holdings_value = holdings_value
            self._last_holdings_refresh = now
            return holdings_value
        except Exception:
            # Keep last known holdings value during transient API/network failures.
            return self._cached_holdings_value

    def get_total_equity(self, active_trades: dict | None = None) -> float:
        """
        Total portfolio value = USDT cash + mark-to-market value of open positions.
        Uses bulk ticker fetching to avoid timeouts.
        """
        cash = self.get_current_balance()
        holdings_value = self._get_non_cash_holdings_value()
        if not active_trades:
            return cash + holdings_value
            
        position_value = 0.0
        try:
            # Try bulk fetch first (much faster)
            prices = self.exchange.get_all_prices()
            for sym, t in active_trades.items():
                price = prices.get(sym)
                if price is not None:
                    position_value += price * t['qty']
                else:
                    # Fallback for specific symbol
                    try:
                        ticker = self.exchange.client.get_symbol_ticker(symbol=sym)
                        position_value += float(ticker['price']) * t['qty']
                    except:
                        position_value += t['entry'] * t['qty']
        except Exception:
            # Full fallback to entry prices
            for sym, t in active_trades.items():
                position_value += t['entry'] * t['qty']
                
        # Add non-cash holdings seen on account balance (includes manually-held spot assets).
        # Subtract any active-trade notional to avoid obvious double counting where possible.
        active_notional = 0.0
        for t in active_trades.values():
            active_notional += float(t.get("qty", 0)) * float(t.get("entry", 0))
        net_holdings = max(0.0, holdings_value - active_notional)
        return cash + position_value + net_holdings

    def get_performance_summary(self, active_trades: dict | None = None):
        equity    = self.get_total_equity(active_trades)
        daily_pnl = self.db.get_daily_pnl()
        total_pnl = equity - self.initial_balance
        
        # Sanity check: don't update peak if equity looks like a glitch (e.g. > 50% jump in 1m)
        if equity > self.peak_equity:
            if self.peak_equity == 0 or equity < self.peak_equity * 1.5:
                self.peak_equity = equity
                self._pending_spike_count = 0
                self._pending_spike_equity = 0.0
            else:
                # Accept sustained spikes after repeated confirmations (e.g. real deposit/manual spot buy).
                if abs(equity - self._pending_spike_equity) <= max(1.0, equity * 0.01):
                    self._pending_spike_count += 1
                else:
                    self._pending_spike_equity = equity
                    self._pending_spike_count = 1
                if self._pending_spike_count >= 3:
                    self.peak_equity = equity
                    self._pending_spike_count = 0
                    self._pending_spike_equity = 0.0
                    logger.info("Accepted sustained equity repricing at $%.2f.", equity)
                    return {
                        'current_balance': equity,          # equity, not just cash
                        'daily_pnl':       daily_pnl,
                        'total_pnl':       total_pnl,
                        'peak_balance':    self.peak_equity,
                    }
                now = time.time()
                if now - self._last_spike_log_ts >= 60:
                    self._last_spike_log_ts = now
                    logger.warning(
                        "Ignoring suspicious equity spike: $%.2f (Current Peak: $%.2f)",
                        equity,
                        self.peak_equity,
                    )
        return {
            'current_balance': equity,          # equity, not just cash
            'daily_pnl':       daily_pnl,
            'total_pnl':       total_pnl,
            'peak_balance':    self.peak_equity,
        }
