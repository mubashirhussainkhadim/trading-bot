import os
import joblib
import pandas as pd
from trading_bot.utils.logger import setup_logger

logger = setup_logger(__name__)

try:
    import xgboost as xgb
    HAS_XGB = True
except ImportError:
    logger.warning("XGBoost not installed. AI signal enhancement disabled.")
    HAS_XGB = False
except Exception as e:
    logger.warning(f"XGBoost library error (likely missing libomp): {e}. AI signal enhancement disabled.")
    HAS_XGB = False


class SignalEnhancerModel:
    def __init__(self, model_path="models/signal_model.pkl"):
        self.model_path = model_path
        self.model = None
        self.is_ready = False
        self.feature_cols = (
            ['ema_fast', 'ema_slow', 'macd', 'rsi', 'atr', 'adx', 'bb_width', 'volume_mfi', 'roc']
            + [f'close_lag_{i}' for i in range(1, 6)]
            + [f'rsi_lag_{i}' for i in range(1, 6)]
        )

        if HAS_XGB:
            self.model = self._load_model()
            if self.model is not None:
                self.is_ready = True

    def _load_model(self):
        if os.path.exists(self.model_path):
            try:
                return joblib.load(self.model_path)
            except Exception as e:
                logger.error(f"Failed to load model: {e}")
        return None

    def predict(self, features: pd.DataFrame) -> float:
        """Predict probability of trade success. Returns 1.0 (pass-through) if model unavailable."""
        if not self.is_ready or self.model is None:
            return 1.0  # Neutral bypass — let the strategy decide

        try:
            dmatrix = xgb.DMatrix(features[self.feature_cols])
            prob = self.model.predict(dmatrix)
            return float(prob[0])
        except Exception as e:
            logger.error(f"Prediction error: {e}")
            return 0.5  # Default to neutral confidence on error

    def save_model(self, model):
        self.model = model
        os.makedirs(os.path.dirname(self.model_path), exist_ok=True)
        joblib.dump(model, self.model_path)
        logger.info(f"Model saved to {self.model_path}")
