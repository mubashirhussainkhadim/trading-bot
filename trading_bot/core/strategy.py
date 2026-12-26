from abc import ABC, abstractmethod
import pandas as pd
from trading_bot.utils.feature_engineering import add_technical_indicators, add_advanced_features, detect_regime
from trading_bot.ai.model import SignalEnhancerModel

class Strategy(ABC):
    def __init__(self, name: str):
        self.name = name
        self.ai_model = SignalEnhancerModel()

    @abstractmethod
    def generate_signal(self, df: pd.DataFrame) -> dict:
        """
        Returns: { 'signal': 'BUY'|'SELL'|'HOLD', 'confidence': 0.0-1.0, 'reason': str }
        """
        pass

    def prepare_data(self, ohlcv: list) -> pd.DataFrame:
        df = pd.DataFrame(ohlcv, columns=['timestamp', 'open', 'high', 'low', 'close', 'volume', 'close_time', 'quote_av', 'trades', 'tb_base_av', 'tb_quote_av', 'ignore'])
        df['timestamp'] = pd.to_datetime(df['timestamp'], unit='ms')
        for col in ['open', 'high', 'low', 'close', 'volume']:
            df[col] = df[col].astype(float)
        
        # Add AI features
        df = add_technical_indicators(df)
        df = add_advanced_features(df)
        return df

    def get_ai_confidence(self, df: pd.DataFrame) -> float:
        """Returns the AI model's confidence in the trade."""
        return self.ai_model.predict(df)

    def get_market_regime(self, df: pd.DataFrame) -> str:
        """Returns the current market regime."""
        return detect_regime(df)
