import pytest
import pandas as pd
import numpy as np
from trading_bot.strategies.ema_crossover import EMACrossover
from trading_bot.strategies.rsi_mean_revert import RSIMeanReversion
from trading_bot.main import TradingBot

def create_mock_data(n=100):
    data = {
        'timestamp': pd.date_range(start='2024-01-01', periods=n, freq='15min'),
        'open': np.random.uniform(50000, 60000, n),
        'high': np.random.uniform(60000, 61000, n),
        'low': np.random.uniform(49000, 50000, n),
        'close': np.random.uniform(50000, 60000, n),
        'volume': np.random.uniform(10, 100, n)
    }
    return pd.DataFrame(data)

def test_ema_crossover_signal():
    strategy = EMACrossover()
    df = create_mock_data(100)
    
    # Force a crossover
    df.loc[df.index[-2], 'close'] = 50000
    df.loc[df.index[-1], 'close'] = 60000
    
    signal = strategy.generate_signal(df)
    assert 'signal' in signal
    assert signal['signal'] in ['BUY', 'SELL', 'HOLD']

def test_rsi_mean_revert_signal():
    strategy = RSIMeanReversion()
    df = create_mock_data(300) # Needs 200 EMA
    
    signal = strategy.generate_signal(df)
    assert 'signal' in signal
    assert isinstance(signal['confidence'], float)


def test_rsi_strategy_name_matches_selector():
    assert RSIMeanReversion().name == "RSI Mean Reversion"


def test_extract_fill_price_uses_fills_when_available():
    order = {
        "fills": [
            {"price": "100.0", "qty": "1.0"},
            {"price": "110.0", "qty": "1.0"},
        ]
    }
    assert TradingBot._extract_fill_price(order, 0.0) == pytest.approx(105.0)


def test_extract_fill_price_falls_back_to_order_totals():
    order = {
        "executedQty": "2.0",
        "cummulativeQuoteQty": "210.0",
    }
    assert TradingBot._extract_fill_price(order, 0.0) == pytest.approx(105.0)
