import os
from pathlib import Path
from dotenv import load_dotenv

# Path to project root (TradingBot/) and package dir (trading_bot/)
PKG_DIR  = Path(__file__).resolve().parent.parent   # .../TradingBot/trading_bot
BASE_DIR = PKG_DIR.parent                           # .../TradingBot

# Load environment variables
load_dotenv(PKG_DIR / 'config' / '.env', override=True)

# Exchange Settings
TRADING_MODE = os.getenv('TRADING_MODE', 'TEST').upper()
WATCH_ONLY   = os.getenv('WATCH_ONLY', 'False').lower() == 'true'

if TRADING_MODE == 'LIVE' and not WATCH_ONLY:
    BINANCE_API_KEY = os.getenv('LIVE_API_KEY')
    BINANCE_API_SECRET = os.getenv('LIVE_API_SECRET')
    TESTNET_MODE = False
    DEMO_MODE = False
else:
    BINANCE_API_KEY = os.getenv('TEST_API_KEY')
    BINANCE_API_SECRET = os.getenv('TEST_API_SECRET')
    # Default to Demo API for TEST mode (more stable than Testnet)
    TESTNET_MODE = False
    DEMO_MODE = True

GEMINI_API_KEY = os.getenv('GEMINI_API_KEY') or os.getenv('Gemini-API')
USE_OLLAMA = os.getenv('USE_OLLAMA', 'False').lower() == 'true'
OLLAMA_MODEL = os.getenv('OLLAMA_MODEL', 'llama3')
OLLAMA_TIMEOUT_SECONDS = int(os.getenv('OLLAMA_TIMEOUT_SECONDS', '60'))
OLLAMA_NUM_CTX = int(
    os.getenv(
        'OLLAMA_NUM_CTX',
        '2048' if OLLAMA_MODEL.lower().startswith('phi') else '4096'
    )
)
OLLAMA_ENABLE_EMBEDDINGS = os.getenv('OLLAMA_ENABLE_EMBEDDINGS', 'False').lower() == 'true'

# Exchange API safety controls
BINANCE_RATE_LIMIT_WEIGHT_PER_MINUTE = int(os.getenv('BINANCE_RATE_LIMIT_WEIGHT_PER_MINUTE', '1000'))
BINANCE_RATE_LIMIT_SAFETY_MARGIN = int(os.getenv('BINANCE_RATE_LIMIT_SAFETY_MARGIN', '100'))

# Runtime degrade-to-watch-only controls
DEGRADE_MAX_CRITICAL_ERRORS = int(os.getenv('DEGRADE_MAX_CRITICAL_ERRORS', '5'))
DEGRADE_ERROR_WINDOW_SECONDS = int(os.getenv('DEGRADE_ERROR_WINDOW_SECONDS', '180'))

# Trading Settings
_raw_pairs = os.getenv('TRADING_PAIRS', 'AUTO').strip().upper()
if _raw_pairs == 'AUTO':
    # Dynamic discovery at runtime via exchange.get_active_usdt_pairs()
    TRADING_PAIRS = []          # Empty = auto-discover on bot startup
    AUTO_DISCOVER_PAIRS = True
else:
    TRADING_PAIRS = [p.strip().upper() for p in _raw_pairs.split(',') if p.strip()]
    AUTO_DISCOVER_PAIRS = False

TIMEFRAME      = os.getenv('TIMEFRAME', '1m')    # 1-min candles → signal every minute

MAX_OPEN_TRADES = int(os.getenv('MAX_OPEN_TRADES', '3'))

# Pair discovery tuning (only used when AUTO_DISCOVER_PAIRS=True)
MIN_PAIR_VOLUME_USDT = float(os.getenv('MIN_PAIR_VOLUME_USDT', '10000000'))  # $10M daily vol
MAX_PAIRS            = int(os.getenv('MAX_PAIRS', '50'))
PAIR_REDISCOVER_HOURS = float(os.getenv('PAIR_REDISCOVER_HOURS', '4'))  # re-scan every 4h

# Risk Management
RISK_PER_TRADE = float(os.getenv('RISK_PER_TRADE', '0.02'))      # Default 2% risk per trade for live safety
DAILY_LOSS_LIMIT = float(os.getenv('DAILY_LOSS_LIMIT', '0.05'))  # 5% max daily loss
MAX_DRAWDOWN = float(os.getenv('MAX_DRAWDOWN', '0.10'))          # 10% max portfolio drawdown
CONSECUTIVE_LOSS_LIMIT = 3    # Pause after 3 losses
MIN_RR_RATIO = 2.0            # Min Risk/Reward ratio

# Strategy Parameters — tuned for 1m candles
EMA_FAST = 9          # User optimized spans
EMA_SLOW = 21         # User optimized spans
RSI_PERIOD = 14       # Standard RSI per article
RSI_OVERBOUGHT = 70   # Restored for strategy compatibility
RSI_OVERSOLD = 30     # Restored for strategy compatibility
MACD_FAST = 12        # Standard MACD
MACD_SLOW = 26
MACD_SIGNAL = 9
BB_PERIOD = 20        # Bollinger Bands
BB_STD = 2.0
EMA_FILTER = 20       # 5m Trend Filter span
DONCHIAN_PERIOD = 10  
VOLUME_FACTOR = 1.2   

# Strategy profile tuning
# BALANCED = more opportunities, STRICT = tighter filtering
SIGNAL_PROFILE = os.getenv('SIGNAL_PROFILE', 'BALANCED').strip().upper()
if SIGNAL_PROFILE not in {"BALANCED", "STRICT"}:
    SIGNAL_PROFILE = "BALANCED"

if SIGNAL_PROFILE == "BALANCED":
    EMA_BUY_RSI_MIN = float(os.getenv('EMA_BUY_RSI_MIN', '35'))
    EMA_BUY_RSI_MAX = float(os.getenv('EMA_BUY_RSI_MAX', '75'))
    EMA_SELL_RSI_MIN = float(os.getenv('EMA_SELL_RSI_MIN', '25'))
    EMA_SELL_RSI_MAX = float(os.getenv('EMA_SELL_RSI_MAX', '65'))
    REQUIRE_MACD_CONFIRMATION = os.getenv('REQUIRE_MACD_CONFIRMATION', 'False').lower() == 'true'
    REQUIRE_BB_FILTER = os.getenv('REQUIRE_BB_FILTER', 'False').lower() == 'true'
    RSI_ENTRY_OVERSOLD = float(os.getenv('RSI_ENTRY_OVERSOLD', '35'))
    RSI_EXIT_OVERBOUGHT = float(os.getenv('RSI_EXIT_OVERBOUGHT', '65'))
else:
    EMA_BUY_RSI_MIN = float(os.getenv('EMA_BUY_RSI_MIN', '40'))
    EMA_BUY_RSI_MAX = float(os.getenv('EMA_BUY_RSI_MAX', '70'))
    EMA_SELL_RSI_MIN = float(os.getenv('EMA_SELL_RSI_MIN', '30'))
    EMA_SELL_RSI_MAX = float(os.getenv('EMA_SELL_RSI_MAX', '60'))
    REQUIRE_MACD_CONFIRMATION = os.getenv('REQUIRE_MACD_CONFIRMATION', 'True').lower() == 'true'
    REQUIRE_BB_FILTER = os.getenv('REQUIRE_BB_FILTER', 'True').lower() == 'true'
    RSI_ENTRY_OVERSOLD = float(os.getenv('RSI_ENTRY_OVERSOLD', str(RSI_OVERSOLD)))
    RSI_EXIT_OVERBOUGHT = float(os.getenv('RSI_EXIT_OVERBOUGHT', str(RSI_OVERBOUGHT)))

# Telegram Settings
TELEGRAM_BOT_TOKEN = os.getenv('TELEGRAM_BOT_TOKEN')
TELEGRAM_CHAT_ID = os.getenv('TELEGRAM_CHAT_ID')

# Database (stored at project root, separated by mode)
if TRADING_MODE == 'LIVE' and not WATCH_ONLY:
    _db_name = 'trading_bot_live.db'
else:
    _db_name = 'trading_bot_test.db'
DB_PATH = BASE_DIR / 'data' / _db_name
os.makedirs(BASE_DIR / 'data',  exist_ok=True)
os.makedirs(BASE_DIR / 'logs',  exist_ok=True)

# Logging
LOG_LEVEL = 'INFO'
LOG_FORMAT = "%(asctime)s - %(name)s - %(levelname)s - %(message)s"
