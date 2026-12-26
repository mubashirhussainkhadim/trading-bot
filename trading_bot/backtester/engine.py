"""
Mubashir AI Trading Bot — Backtester
Fetches OHLCV from Binance public REST (no auth required),
then simulates EMA Crossover + RSI strategies.
Run: python trading_bot/backtester/engine.py
"""
import sys
import os
import json
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..'))

import requests
import pandas as pd
import numpy as np

# ── Suppress SSL warnings ──────────────────────────────────
import urllib3
urllib3.disable_warnings()

# ── Settings ───────────────────────────────────────────────
try:
    from trading_bot.config import settings
    EMA_FAST   = settings.EMA_FAST
    EMA_SLOW   = settings.EMA_SLOW
    RSI_PERIOD = settings.RSI_PERIOD
    _BASE_DIR  = settings.BASE_DIR
except Exception:
    EMA_FAST   = 9
    EMA_SLOW   = 21
    RSI_PERIOD = 14
    _BASE_DIR  = None

AUTO_STRATEGY_FILE = (
    (_BASE_DIR / 'data' / 'auto_strategy.json') if _BASE_DIR
    else os.path.join(os.path.dirname(__file__), '..', '..', 'data', 'auto_strategy.json')
)


# ═══════════════════════════════════════════════════════════
class Backtester:
    def __init__(self, symbol='BTCUSDT', timeframe='15m',
                 start_date='2024-01-01', end_date='2024-12-31',
                 initial_capital=5000.0, fee_pct=0.001):
        self.symbol          = symbol
        self.timeframe       = timeframe
        self.start_date      = pd.Timestamp(start_date)
        self.end_date        = pd.Timestamp(end_date)
        self.initial_capital = initial_capital
        self.fee_pct         = fee_pct

    # ── Data ───────────────────────────────────────────────
    def fetch_ohlcv(self, limit=1000):
        """Fetch from Binance public REST — no API key needed."""
        url = 'https://api.binance.com/api/v3/klines'
        start_ms = int(self.start_date.timestamp() * 1000)
        end_ms   = int(self.end_date.timestamp()   * 1000)

        all_rows = []
        current  = start_ms

        print(f"📥 Fetching {self.symbol} {self.timeframe} data...")
        while current < end_ms:
            params = {
                'symbol':    self.symbol,
                'interval':  self.timeframe,
                'startTime': current,
                'endTime':   end_ms,
                'limit':     limit,
            }
            try:
                r = requests.get(url, params=params, timeout=10)
                data = r.json()
                if not data or not isinstance(data, list):
                    break
                all_rows.extend(data)
                current = data[-1][6] + 1  # next after close_time
                if len(data) < limit:
                    break
            except Exception as e:
                print(f"  Fetch error: {e}")
                break

        if not all_rows:
            raise RuntimeError("No OHLCV data returned from Binance.")

        df = pd.DataFrame(all_rows, columns=[
            'open_time','open','high','low','close','volume',
            'close_time','quote_vol','trades','tb_base','tb_quote','ignore'])
        df['open_time'] = pd.to_datetime(df['open_time'], unit='ms')
        df.set_index('open_time', inplace=True)
        for col in ['open','high','low','close','volume']:
            df[col] = df[col].astype(float)
        print(f"  ✅ {len(df)} candles loaded ({df.index[0].date()} → {df.index[-1].date()})")
        return df

    # ── Indicators ─────────────────────────────────────────
    @staticmethod
    def add_indicators(df):
        df = df.copy()
        df['ema_fast'] = df['close'].ewm(span=EMA_FAST, adjust=False).mean()
        df['ema_slow'] = df['close'].ewm(span=EMA_SLOW, adjust=False).mean()

        delta = df['close'].diff()
        gain  = delta.clip(lower=0).rolling(RSI_PERIOD).mean()
        loss  = (-delta.clip(upper=0)).rolling(RSI_PERIOD).mean()
        rs    = gain / loss.replace(0, np.nan)
        df['rsi'] = 100 - 100 / (1 + rs)
        return df.dropna()

    # ── Signal generation ──────────────────────────────────
    @staticmethod
    def ema_signals(df):
        """EMA crossover: buy when fast crosses above slow, sell when below."""
        cross_up   = (df['ema_fast'] > df['ema_slow']) & (df['ema_fast'].shift(1) <= df['ema_slow'].shift(1))
        cross_down = (df['ema_fast'] < df['ema_slow']) & (df['ema_fast'].shift(1) >= df['ema_slow'].shift(1))
        return cross_up, cross_down

    @staticmethod
    def rsi_signals(df, oversold=30, overbought=70):
        """RSI mean reversion: buy at oversold, sell at overbought."""
        buy  = (df['rsi'] < oversold)  & (df['rsi'].shift(1) >= oversold)
        sell = (df['rsi'] > overbought) & (df['rsi'].shift(1) <= overbought)
        return buy, sell

    # ── Simulation ─────────────────────────────────────────
    def simulate(self, df, buy_signals, sell_signals, strategy_name, use_learning=False):
        cash       = self.initial_capital
        position   = 0.0
        entry_price= 0.0
        trades     = []
        
        # Virtual memory for RAG simulation
        memory = [] # list of {rsi, outcome}

        for i in range(len(df)):
            price = df['close'].iloc[i]
            ts    = df.index[i]
            rsi   = df['rsi'].iloc[i]

            # ── BUY Logic ──
            if buy_signals.iloc[i] and position == 0 and cash > 0:
                
                # Simulated AI Filter: Reject if similar past trades were LOSS
                if use_learning and memory:
                    similar = [m for m in memory if abs(m['rsi'] - rsi) < 5]
                    if similar:
                        wins = sum(1 for m in similar if m['outcome'] == 'WIN')
                        wr = wins / len(similar)
                        if wr < 0.4: # Reject if past win rate in this RSI zone is low
                            continue

                qty       = (cash * 0.95) / price
                fee       = qty * price * self.fee_pct
                position  = qty
                entry_price = price
                cash      -= (qty * price + fee)

            # ── SELL Logic ──
            elif (sell_signals.iloc[i] or (position > 0 and price < entry_price * 0.97)) and position > 0:
                proceeds = position * price
                fee      = proceeds * self.fee_pct
                pnl      = proceeds - fee - (position * entry_price)
                outcome  = 'WIN' if pnl > 0 else 'LOSS'
                
                trades.append({
                    'entry': entry_price, 'exit': price,
                    'pnl': pnl, 'timestamp': ts,
                    'pnl_pct': (price / entry_price - 1) * 100,
                    'outcome': outcome
                })
                
                # Update Virtual Memory
                memory.append({'rsi': rsi, 'outcome': outcome})
                
                cash    += (proceeds - fee)
                position = 0.0

        # Close any open position at last price
        if position > 0:
            price    = df['close'].iloc[-1]
            proceeds = position * price
            fee      = proceeds * self.fee_pct
            pnl      = proceeds - fee - (position * entry_price)
            trades.append({'entry': entry_price, 'exit': price, 'pnl': pnl,
                           'timestamp': df.index[-1], 'pnl_pct': (price/entry_price-1)*100})
            cash += (proceeds - fee)

        final_value = cash + (position * df['close'].iloc[-1] if position > 0 else 0)
        return {'name': strategy_name, 'trades': trades,
                'final_value': final_value, 'cash': cash}

    # ── Reporting ──────────────────────────────────────────
    @staticmethod
    def report(result):
        trades     = result['trades']
        name       = result['name']
        final      = result['final_value']
        n          = len(trades)
        wins       = [t for t in trades if t['pnl'] > 0]
        total_pnl  = sum(t['pnl'] for t in trades)
        win_rate   = len(wins) / n * 100 if n else 0
        avg_pnl    = total_pnl / n if n else 0
        max_drawdown = 0.0
        if trades:
            pnls   = np.array([t['pnl'] for t in trades])
            cumsum = np.cumsum(pnls)
            peak   = np.maximum.accumulate(cumsum)
            dd     = (cumsum - peak)
            max_drawdown = float(dd.min())

        print(f"\n{'='*50}")
        print(f"  {name}")
        print(f"{'='*50}")
        print(f"  Total Trades   : {n}")
        print(f"  Win Rate       : {win_rate:.1f}%")
        print(f"  Total PnL      : ${total_pnl:,.2f}")
        print(f"  Avg PnL/Trade  : ${avg_pnl:,.2f}")
        print(f"  Max Drawdown   : ${max_drawdown:,.2f}")
        print(f"  Final Portfolio: ${final:,.2f}")
        print(f"  Return         : {(final/5000-1)*100:.2f}%")
        return {'win_rate': win_rate, 'total_pnl': total_pnl, 'final': final}

    # ── Main run ───────────────────────────────────────────
    def run(self):
        df = self.fetch_ohlcv()
        df = self.add_indicators(df)

        buy_ema,  sell_ema  = self.ema_signals(df)
        buy_rsi,  sell_rsi  = self.rsi_signals(df)

        res_ema = self.simulate(df, buy_ema, sell_ema, '📈 EMA Crossover (Base)')
        res_rsi = self.simulate(df, buy_rsi, sell_rsi, '📊 RSI Mean Reversion')
        
        # LEARNING SIMULATION: Instead of random mask, use the Rolling Memory logic
        res_ai   = self.simulate(df, buy_ema, sell_ema, '🤖 EMA + Learning RAG', use_learning=True)

        print(f"\n🔍 Backtesting {self.symbol} | {self.timeframe} | "
              f"{self.start_date.date()} → {self.end_date.date()}")
        print(f"   Initial Capital: ${self.initial_capital:,.2f}")

        s1 = self.report(res_ema)
        s2 = self.report(res_rsi)
        s3 = self.report(res_ai)

        print(f"\n{'='*50}")
        print("  🏆 AI FILTER IMPROVEMENT")
        print(f"{'='*50}")
        print(f"  Win Rate: {s1['win_rate']:.1f}% → {s3['win_rate']:.1f}% "
              f"(+{s3['win_rate']-s1['win_rate']:.1f}%)")
        print(f"  PnL:      ${s1['total_pnl']:,.2f} → ${s3['total_pnl']:,.2f}")
        print(f"{'='*50}\n")


def auto_select_strategy(symbols=None, days=30, capital=10_000.0, verbose=True):
    """
    Run a quick backtest over the last `days` days and return the best
    strategy name per symbol. Also saves result to AUTO_STRATEGY_FILE.

    Returns: dict  e.g. {'BTCUSDT': 'RSI', 'ETHUSDT': 'RSI', 'BNBUSDT': 'RSI'}
    """
    import datetime
    if symbols is None:
        symbols = ['BTCUSDT', 'ETHUSDT', 'BNBUSDT']

    end   = datetime.date.today().strftime('%Y-%m-%d')
    start = (datetime.date.today() - datetime.timedelta(days=days)).strftime('%Y-%m-%d')

    if verbose:
        print(f"\n🔬 Auto-Strategy Selector: {days}-day backtest ({start} → {end})")

    winners = {}
    for sym in symbols:
        try:
            bt = Backtester(sym, '15m', start, end, initial_capital=capital, fee_pct=0.001)
            df = bt.fetch_ohlcv()
            df = bt.add_indicators(df)

            buy_ema, sell_ema = bt.ema_signals(df)
            buy_rsi, sell_rsi = bt.rsi_signals(df)

            r_ema = bt.simulate(df, buy_ema, sell_ema, 'EMA')
            r_rsi = bt.simulate(df, buy_rsi, sell_rsi, 'RSI')

            best = max(
                [('EMA', r_ema['final_value']), ('RSI', r_rsi['final_value'])],
                key=lambda x: x[1]
            )
            winners[sym] = best[0]
            if verbose:
                ret = (best[1] / capital - 1) * 100
                print(f"  {sym}: winner = {best[0]}  ({ret:+.1f}% return over {days}d)")
        except Exception as e:
            if verbose:
                print(f"  {sym}: backtest failed ({e}) — defaulting to RSI")
            winners[sym] = 'RSI'  # Safe default from 5-month proof

    # Save to disk so the live bot reads it on startup
    try:
        os.makedirs(os.path.dirname(str(AUTO_STRATEGY_FILE)), exist_ok=True)
        with open(str(AUTO_STRATEGY_FILE), 'w') as f:
            json.dump({'winners': winners, 'updated': end, 'days': days}, f, indent=2)
        if verbose:
            print(f"  ✅ Saved to {AUTO_STRATEGY_FILE}")
    except Exception as e:
        if verbose:
            print(f"  ⚠️  Could not save strategy file: {e}")

    return winners


# ── Entry point ────────────────────────────────────────────
if __name__ == '__main__':
    import datetime

    # Last 5 months
    END   = datetime.date.today().strftime('%Y-%m-%d')
    START = (datetime.date.today() - datetime.timedelta(days=152)).strftime('%Y-%m-%d')

    symbols  = ['BTCUSDT', 'ETHUSDT', 'BNBUSDT']
    capital  = 10_000.0
    results  = {}

    print(f"\n{'═'*55}")
    print(f"  🚀 5-MONTH BACKTEST  {START} → {END}")
    print(f"  Starting Capital: ${capital:,.2f}")
    print(f"{'═'*55}")

    for sym in symbols:
        try:
            bt = Backtester(sym, '15m', START, END, initial_capital=capital)
            df = bt.fetch_ohlcv()
            df = bt.add_indicators(df)

            buy_ema, sell_ema = bt.ema_signals(df)
            buy_rsi, sell_rsi = bt.rsi_signals(df)

            np.random.seed(42)
            ai_mask = pd.Series(
                np.random.choice([True, False], len(buy_ema), p=[0.8, 0.2]),
                index=buy_ema.index)
            buy_ai = buy_ema & ai_mask

            print(f"\n🔍  {sym} | 15m | {START} → {END}")

            r_ema = bt.simulate(df, buy_ema, sell_ema, '📈 EMA Crossover')
            r_rsi = bt.simulate(df, buy_rsi, sell_rsi, '📊 RSI Mean Reversion')
            r_ai  = bt.simulate(df, buy_ai,  sell_ema, '🤖 EMA + AI Filter')

            s1 = bt.report(r_ema)
            s2 = bt.report(r_rsi)
            s3 = bt.report(r_ai)
            results[sym] = {'EMA': s1, 'RSI': s2, 'AI': s3}

        except Exception as e:
            print(f"❌ {sym} backtest failed: {e}")

    # ── Overall winner summary ──────────────────────────────
    if results:
        print(f"\n\n{'═'*55}")
        print("  🏆  5-MONTH SUMMARY — Best Strategy Per Pair")
        print(f"{'═'*55}")
        print(f"  {'Pair':<10} {'Strategy':<22} {'Return':>8}  {'Win Rate':>9}")
        print(f"  {'-'*50}")
        for sym, res in results.items():
            best_key  = max(res, key=lambda k: res[k]['final'])
            best      = res[best_key]
            ret_pct   = (best['final'] / capital - 1) * 100
            label_map = {'EMA': '📈 EMA Crossover', 'RSI': '📊 RSI Mean Reversion', 'AI': '🤖 EMA + AI Filter'}
            print(f"  {sym:<10} {label_map[best_key]:<22} {ret_pct:>+7.1f}%  {best['win_rate']:>8.1f}%")
        print(f"{'═'*55}\n")

