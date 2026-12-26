import pandas as pd
import ta
from trading_bot.core.strategy import Strategy
from trading_bot.config import settings

class BreakoutStrategy(Strategy):
    def __init__(self):
        super().__init__("Breakout")

    def generate_signal(self, df: pd.DataFrame) -> dict:
        if len(df) < settings.DONCHIAN_PERIOD:
            return {'signal': 'HOLD', 'confidence': 0.0, 'reason': 'Insufficient data'}

        high_channel = df['high'].rolling(window=settings.DONCHIAN_PERIOD).max().shift(1)
        low_channel = df['low'].rolling(window=settings.DONCHIAN_PERIOD).min().shift(1)
        avg_volume = df['volume'].rolling(window=20).mean()

        curr_price = df['close'].iloc[-1]
        curr_high_channel = high_channel.iloc[-1]
        curr_low_channel = low_channel.iloc[-1]
        curr_volume = df['volume'].iloc[-1]
        curr_avg_vol = avg_volume.iloc[-1]

        # Entry: price breaks above upper channel + Volume confirmation
        if curr_price > curr_high_channel and curr_volume > (curr_avg_vol * settings.VOLUME_FACTOR):
            return {'signal': 'BUY', 'confidence': 0.85, 'reason': 'Donchian Breakout + Volume Spike'}

        # Exit: price breaks below lower channel
        if curr_price < curr_low_channel:
            return {'signal': 'SELL', 'confidence': 0.85, 'reason': 'Donchian Breakdown'}

        return {'signal': 'HOLD', 'confidence': 0.0, 'reason': 'Consolidating'}
