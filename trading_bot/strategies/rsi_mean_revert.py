import pandas as pd
import ta
from trading_bot.core.strategy import Strategy
from trading_bot.config import settings

class RSIMeanReversion(Strategy):
    def __init__(self):
        super().__init__("RSI Mean Reversion")

    def generate_signal(self, df: pd.DataFrame) -> dict:
        if len(df) < settings.EMA_FILTER:
            return {'signal': 'HOLD', 'confidence': 0.0, 'reason': 'Insufficient data'}

        rsi = ta.momentum.rsi(df['close'], window=settings.RSI_PERIOD)
        ema_200 = ta.trend.ema_indicator(df['close'], window=settings.EMA_FILTER)

        curr_rsi = rsi.iloc[-1]
        curr_price = df['close'].iloc[-1]
        curr_ema = ema_200.iloc[-1]

        # Long only if price > 200 EMA
        if curr_price > curr_ema and curr_rsi < settings.RSI_ENTRY_OVERSOLD:
            # Higher confidence for extreme oversold conditions
            conf = 0.85 if curr_rsi < (settings.RSI_ENTRY_OVERSOLD - 5) else 0.72
            return {'signal': 'BUY', 'confidence': conf, 'reason': f'RSI {curr_rsi:.1f} Oversold + Above EMA'}
        
        # Sell if RSI Overbought
        if curr_rsi > settings.RSI_EXIT_OVERBOUGHT:
            return {'signal': 'SELL', 'confidence': 0.75, 'reason': 'RSI Overbought'}

        return {'signal': 'HOLD', 'confidence': 0.0, 'reason': 'RSI in neutral zone'}
