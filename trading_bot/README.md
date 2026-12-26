# Mubashir AI Trading Bot

Production-oriented Binance trading bot with:
- live WebSocket market feed,
- multi-strategy signal engine,
- AI-assisted trade filtering,
- strict risk controls,
- real-time dashboard,
- and runtime safety degradation.

---

## How It Works

The bot pipeline:

`Market Data (WebSocket + REST refresh) -> Strategy Engine -> AI Filter -> Risk Manager -> Order Execution -> Monitoring/Reporting`

Core flow:
- `DataFeed` streams candles per symbol and refreshes OHLCV snapshots.
- Strategy is selected by detected regime:
  - `EMA Crossover` for trending markets
  - `RSI Mean Reversion` for ranging markets
  - `Breakout` for high-volatility markets
- AI layer reviews signals (with memory context) and can approve/reject/wait.
- Risk manager validates position size and circuit breakers.
- Orders are executed through Binance with formatting + min-notional checks.
- Portfolio, health, notifications, and dashboard stay in sync continuously.

---

## Safety Features

- Position sizing based on `RISK_PER_TRADE`
- ATR-based stop loss + risk/reward validation
- Take profit and trailing stop logic
- Daily loss limit, max drawdown, consecutive-loss circuit breaker
- Max open trades limit
- Startup safety checklist and live-mode preflight validation
- Open-position recovery on restart
- Partial-fill handling
- Runtime fail-safe mode:
  - auto-switches to watch-only behavior after repeated critical errors

---

## Binance Reliability Controls

- Server time synchronization to prevent timestamp drift issues
- Signed requests with `recvWindow`
- Centralized API wrapper for exchange calls
- Rolling request-weight throttling (rate-limit protection)
- Network backoff and log throttling for noisy failures

---

## AI + RAG Layer

- Ollama/Gemini support via `MarketInsightAI`
- Memory-aware context via `RAGEngine` + `BotMemory`
- Timeout-guarded async AI calls (non-blocking safety behavior)
- Optional semantic embeddings path (configurable)
- Session self-improvement report generation

---

## Dashboard + Reporting

- Live health heartbeat (uptime, equity, open trades, latency)
- Pair status grid and signal feed
- Position monitoring
- Risk settings visibility
- Session HTML report generation on shutdown

---

## Project Structure

```text
trading_bot/
├── ai/               # AI insight, memory, RAG
├── backtester/       # Historical strategy backtesting tools
├── config/           # Environment + settings
├── core/             # Exchange, data feed, risk, order, portfolio, health
├── dashboard/        # Frontend assets
├── strategies/       # Strategy implementations
├── utils/            # DB, notifier, reports, logging
├── dashboard_api.py  # Dashboard backend API
└── main.py           # Bot entrypoint
```

---

## Setup

1. Create virtualenv and activate:
```bash
python3 -m venv venv
source venv/bin/activate
```

2. Install dependencies:
```bash
pip install -r trading_bot/requirements.txt
```

3. Configure environment:
- Edit `trading_bot/config/.env`
- Set API keys and mode (`LIVE` or `TEST`)
- Review risk controls before running live

---

## Run

From project root:

```bash
python run.py
```

This launcher installs requirements, validates environment, starts dashboard API, and starts the trading bot.

---

## Backtesting

```bash
python trading_bot/backtester/engine.py
```

---

## Important Environment Flags

- `TRADING_MODE=LIVE|TEST`
- `WATCH_ONLY=true|false`
- `RISK_PER_TRADE`
- `DAILY_LOSS_LIMIT`
- `MAX_DRAWDOWN`
- `MAX_OPEN_TRADES`
- `OLLAMA_MODEL`
- `OLLAMA_NUM_CTX`
- `OLLAMA_TIMEOUT_SECONDS`
- `BINANCE_RATE_LIMIT_WEIGHT_PER_MINUTE`
- `DEGRADE_MAX_CRITICAL_ERRORS`

---

## Disclaimer

This software is provided for educational/research purposes. Live trading carries significant financial risk. Use only with capital you can afford to lose.
