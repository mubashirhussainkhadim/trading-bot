import pandas as pd
import numpy as np
import ta

def add_technical_indicators(df: pd.DataFrame) -> pd.DataFrame:
    """Add core technical indicators for AI features."""
    df = df.copy()
    
    # Trend
    df['ema_fast'] = ta.trend.ema_indicator(df['close'], window=20)
    df['ema_slow'] = ta.trend.ema_indicator(df['close'], window=50)
    df['macd'] = ta.trend.macd_diff(df['close'])
    df['adx'] = ta.trend.adx(df['high'], df['low'], df['close'])
    
    # Momentum
    df['rsi'] = ta.momentum.rsi(df['close'], window=14)
    df['roc'] = ta.momentum.roc(df['close'], window=10)
    
    # Volatility
    df['atr'] = ta.volatility.average_true_range(df['high'], df['low'], df['close'], window=14)
    df['bb_width'] = ta.volatility.bollinger_wband(df['close'])
    
    # Volume
    df['volume_mfi'] = ta.volume.money_flow_index(df['high'], df['low'], df['close'], df['volume'])
    
    return df

def add_advanced_features(df: pd.DataFrame) -> pd.DataFrame:
    """Add lag features and rolling statistics."""
    df = df.copy()
    
    # Lag features (previous 1-5 candles)
    for i in range(1, 6):
        df[f'close_lag_{i}'] = df['close'].shift(i)
        df[f'rsi_lag_{i}'] = df['rsi'].shift(i)
    
    # Rolling stats
    df['rolling_mean_20'] = df['close'].rolling(window=20).mean()
    df['rolling_std_20'] = df['close'].rolling(window=20).std()
    
    # Volatility measures
    df['daily_return'] = df['close'].pct_change()
    df['volatility_30'] = df['daily_return'].rolling(window=30).std() * np.sqrt(252) # Annualized simplified
    
    # Target variable (for training): 1 if price goes up by X% in next Y periods, else 0
    # For simplicity: 1 if close in 5 periods > current close
    df['target'] = (df['close'].shift(-5) > df['close']).astype(int)
    
    return df.dropna()

def detect_regime(df: pd.DataFrame) -> str:
    """
    Detect market regime based on ADX and ATR.
    Returns: 'TRENDING', 'RANGING', 'HIGH_VOLATILITY'
    """
    last_row = df.iloc[-1]
    adx = last_row['adx']
    atr_norm = last_row['atr'] / last_row['close']
    
    if adx > 25:
        return 'TRENDING'
    elif atr_norm > 0.02: # Threshold for high volatility (2%)
        return 'HIGH_VOLATILITY'
    else:
        return 'RANGING'
