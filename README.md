# Mubashir AI Trading Bot

A Binance trading bot in Python with a live dashboard.

> **Risk warning:** this is a software project, not financial advice, and it promises no profit. Crypto trading can lose your money. It starts in **TEST** mode; switch to live trading only at your own risk.

## What it does

- Live market data over WebSocket
- Three strategies picked by market state: EMA crossover, RSI mean reversion and breakout
- AI review of each signal before an order (Google Gemini or a local Ollama model)
- Risk controls: position sizing, ATR stop loss, take profit, trailing stop, daily loss limit and maximum drawdown
- A web dashboard, health checks and Telegram messages

Full details: [trading_bot/README.md](trading_bot/README.md)

## Run

1. Put your settings in `trading_bot/config/.env` (never commit this file):

```
TRADING_MODE=TEST
TEST_API_KEY=
TEST_API_SECRET=
GEMINI_API_KEY=
# or a local model:
USE_OLLAMA=true
OLLAMA_MODEL=llama3
```

2. Start the bot and the dashboard:

```bash
python3 run.py
```

It creates its own virtual environment and installs what it needs.

## My services

I'm **Mubashir Hussain**, a forward deployed engineer in Lahore, working remotely with businesses worldwide. I build:

- **AI agents and chatbots** that answer customers, quote jobs and book appointments from your real data, with a person approving anything sensitive
- **WhatsApp Business API** setups: shared inbox, approved templates and an AI assistant
- **MCP servers and connectors**, so Claude, ChatGPT and other assistants can use your data safely
- **API and CRM/ERP integrations**, so data moves between your systems by itself
- **AI workflow automation** for documents, follow-ups and lead routing
- **Custom web apps**: booking systems, dashboards, customer portals and business websites

[Book a free call](https://mubashirhussain.com/book) · [Services and prices](https://mubashirhussain.com/services) · [Work](https://mubashirhussain.com/projects) · [hello@mubashirhussain.com](mailto:hello@mubashirhussain.com)
