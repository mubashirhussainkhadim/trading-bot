import pandas as pd
import ta
from trading_bot.core.strategy import Strategy
from trading_bot.config import settings

class EMACrossover(Strategy):
    def __init__(self):
        super().__init__("EMA Crossover")

    def generate_signal(self, df: pd.DataFrame) -> dict:
        if len(df) < 50: # Need enough for 5m resample and indicators
            return {'signal': 'HOLD', 'confidence': 0.0, 'reason': 'Insufficient data'}

        # 1. Calculate 1m indicators
        ema_fast = ta.trend.ema_indicator(df['close'], window=settings.EMA_FAST)
        ema_slow = ta.trend.ema_indicator(df['close'], window=settings.EMA_SLOW)
        rsi = ta.momentum.rsi(df['close'], window=settings.RSI_PERIOD)
        
        # MACD
        macd_hist = ta.trend.macd_diff(df['close'], window_fast=settings.MACD_FAST, window_slow=settings.MACD_SLOW, window_sign=settings.MACD_SIGNAL)
        
        # Bollinger Bands
        bb_upper = ta.volatility.bollinger_hband(df['close'], window=settings.BB_PERIOD, window_dev=settings.BB_STD)
        bb_lower = ta.volatility.bollinger_lband(df['close'], window=settings.BB_PERIOD, window_dev=settings.BB_STD)

        # 2. Calculate 5m trend via resampling
        # Note: df must have datetime index
        df_5m = df['close'].resample('5min').last().dropna()
        if len(df_5m) >= 20:
            ema_5m = ta.trend.ema_indicator(df_5m, window=20)
            last_5m_close = df_5m.iloc[-1]
            last_ema_5m = ema_5m.iloc[-1]
            trend_5m = "UP" if last_5m_close > last_ema_5m else "DOWN"
        else:
            trend_5m = "UNKNOWN"

        # Latest values
        curr_price = df['close'].iloc[-1]
        curr_fast = ema_fast.iloc[-1]
        prev_fast = ema_fast.iloc[-2]
        curr_slow = ema_slow.iloc[-1]
        prev_slow = ema_slow.iloc[-2]
        curr_rsi = rsi.iloc[-1]
        curr_macd_hist = macd_hist.iloc[-1]
        curr_bb_upper = bb_upper.iloc[-1]
        curr_bb_lower = bb_lower.iloc[-1]

        # 3. Signal Logic with Multi-Confluence
        
        # --- CALL (BUY) ---
        # Rule: Fast crosses above Slow
        if prev_fast <= prev_slow and curr_fast > curr_slow:
            # Confirmations
            if trend_5m != "UP":
                return {'signal': 'HOLD', 'confidence': 0.0, 'reason': 'CALL cross but 5m trend is DOWN'}
            if not (settings.EMA_BUY_RSI_MIN <= curr_rsi <= settings.EMA_BUY_RSI_MAX):
                return {'signal': 'HOLD', 'confidence': 0.0, 'reason': f'CALL cross but RSI={curr_rsi:.1f} (want {settings.EMA_BUY_RSI_MIN:.0f}-{settings.EMA_BUY_RSI_MAX:.0f})'}
            if settings.REQUIRE_MACD_CONFIRMATION and curr_macd_hist <= 0:
                return {'signal': 'HOLD', 'confidence': 0.0, 'reason': 'CALL cross but MACD momentum is bearish'}
            if settings.REQUIRE_BB_FILTER and curr_price >= curr_bb_upper:
                return {'signal': 'HOLD', 'confidence': 0.0, 'reason': 'CALL cross but price at upper Bollinger band'}
            
            return {'signal': 'BUY', 'confidence': 0.85, 'reason': 'EMA cross setup aligned with trend and RSI filter'}

        # --- PUT (SELL) ---
        # Rule: Fast crosses below Slow
        if prev_fast >= prev_slow and curr_fast < curr_slow:
            # Confirmations
            if trend_5m != "DOWN":
                return {'signal': 'HOLD', 'confidence': 0.0, 'reason': 'PUT cross but 5m trend is UP'}
            if not (settings.EMA_SELL_RSI_MIN <= curr_rsi <= settings.EMA_SELL_RSI_MAX):
                return {'signal': 'HOLD', 'confidence': 0.0, 'reason': f'PUT cross but RSI={curr_rsi:.1f} (want {settings.EMA_SELL_RSI_MIN:.0f}-{settings.EMA_SELL_RSI_MAX:.0f})'}
            if settings.REQUIRE_MACD_CONFIRMATION and curr_macd_hist >= 0:
                return {'signal': 'HOLD', 'confidence': 0.0, 'reason': 'PUT cross but MACD momentum is bullish'}
            if settings.REQUIRE_BB_FILTER and curr_price <= curr_bb_lower:
                return {'signal': 'HOLD', 'confidence': 0.0, 'reason': 'PUT cross but price at lower Bollinger band'}

            return {'signal': 'SELL', 'confidence': 0.85, 'reason': 'EMA cross setup aligned with trend and RSI filter'}

        return {'signal': 'HOLD', 'confidence': 0.0, 'reason': 'No confluence crossover'}
