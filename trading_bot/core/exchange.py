import time
import uuid
import threading

from binance.client import Client
from binance.exceptions import BinanceAPIException
from binance import ThreadedWebsocketManager
from trading_bot.config import settings
from trading_bot.utils.logger import setup_logger

logger = setup_logger(__name__)

# Binance Demo Mode API endpoints (per official docs)
DEMO_REST_URL  = 'https://demo-api.binance.com/api'
DEMO_STREAM_URL = 'wss://demo-stream.binance.com/ws'


class Exchange:
    def __init__(self):
        if not settings.BINANCE_API_KEY or not settings.BINANCE_API_SECRET:
            raise ValueError("Missing Binance API credentials. Set BINANCE_API_KEY and BINANCE_API_SECRET in config/.env.")

        if settings.DEMO_MODE and settings.TESTNET_MODE:
            logger.warning("Both DEMO_MODE and TESTNET_MODE are enabled; DEMO_MODE will be used for REST endpoint override.")

        # ── Point the client at the correct endpoint BEFORE init makes any request ──
        if settings.DEMO_MODE:
            Client.API_URL = DEMO_REST_URL

        self.client = Client(
            settings.BINANCE_API_KEY,
            settings.BINANCE_API_SECRET,
            testnet=settings.TESTNET_MODE,
            requests_params={'verify': True}
        )

        # Force instance-level override AFTER __init__ (python-binance resets it internally)
        if settings.DEMO_MODE:
            self.client.API_URL = DEMO_REST_URL
            logger.info("Exchange: using Binance DEMO REST endpoint (demo-api.binance.com).")
        elif settings.TESTNET_MODE:
            logger.info("Exchange: using Binance TESTNET endpoint.")
        else:
            logger.info("Exchange: using Binance LIVE endpoint.")

        self._build_twm()
        self._symbol_info = {}
        self._last_time_sync = 0.0
        self._error_backoff_until = 0.0
        self._error_backoff_seconds = 8.0
        self._last_error_log = {}
        self._rate_lock = threading.Lock()
        self._rate_events = []
        self.sync_time()

    def _log_throttled(self, key: str, level: str, message: str, *args, cooldown: float = 30.0):
        """Rate-limit repetitive logs for noisy network failures."""
        now = time.time()
        if now - self._last_error_log.get(key, 0.0) < cooldown:
            return
        self._last_error_log[key] = now
        if level == "warning":
            logger.warning(message, *args)
        elif level == "info":
            logger.info(message, *args)
        else:
            logger.error(message, *args)

    def _can_attempt_network(self) -> bool:
        return time.time() >= self._error_backoff_until

    def _record_network_failure(self):
        self._error_backoff_until = time.time() + self._error_backoff_seconds

    def _throttle_request(self, weight: int = 1):
        max_weight = max(1, settings.BINANCE_RATE_LIMIT_WEIGHT_PER_MINUTE - settings.BINANCE_RATE_LIMIT_SAFETY_MARGIN)
        while True:
            sleep_for = 0.0
            with self._rate_lock:
                now = time.time()
                self._rate_events = [(ts, w) for ts, w in self._rate_events if now - ts < 60.0]
                used = sum(w for _, w in self._rate_events)
                if used + weight <= max_weight:
                    self._rate_events.append((now, weight))
                    return
                oldest_ts = self._rate_events[0][0] if self._rate_events else now
                sleep_for = max(0.05, 60.0 - (now - oldest_ts))
            time.sleep(min(sleep_for, 1.0))

    def _api_call(self, fn, *args, weight: int = 1, **kwargs):
        if not self._can_attempt_network():
            return None
        self._throttle_request(weight=weight)
        try:
            result = fn(*args, **kwargs)
            self._error_backoff_until = 0.0
            return result
        except BinanceAPIException as e:
            self._record_network_failure()
            code = getattr(e, "code", None)
            if code in (-1003, 429):
                self._log_throttled("binance_rate_limit", "warning", "Binance rate limit hit: %s", e, cooldown=10.0)
            else:
                self._log_throttled("binance_api_error", "error", "Binance API call failed: %s", e, cooldown=10.0)
            return None
        except Exception as e:
            self._record_network_failure()
            self._log_throttled("binance_network_error", "error", "Network/API call failed: %s", e, cooldown=10.0)
            return None

    def sync_time(self):
        """Sync local client timestamp offset with Binance server time."""
        if not self._can_attempt_network():
            return
        try:
            payload = self._api_call(self.client.get_server_time, weight=1)
            if not payload:
                return
            server_time = int(payload["serverTime"])
            local_time = int(time.time() * 1000)
            self.client.timestamp_offset = server_time - local_time
            self._last_time_sync = time.time()
            self._error_backoff_until = 0.0
            logger.info("Exchange time synced (offset=%dms).", self.client.timestamp_offset)
        except Exception as e:
            self._record_network_failure()
            self._log_throttled("sync_time_fail", "warning", "Failed to sync exchange time: %s", e, cooldown=20.0)

    def _signed_params(self) -> dict:
        # Periodic resync protects against -1021 timestamp drift.
        if time.time() - self._last_time_sync > 300:
            self.sync_time()
        return {"recvWindow": 10000}

    def _build_twm(self):
        """Create a fresh ThreadedWebsocketManager (not yet started)."""
        self.twm = ThreadedWebsocketManager(
            api_key=settings.BINANCE_API_KEY,
            api_secret=settings.BINANCE_API_SECRET,
            testnet=settings.TESTNET_MODE
        )
        self._twm_started = False

    def get_account_balance(self, asset='USDT'):
        if not self._can_attempt_network():
            return 0.0
        try:
            balance = self._api_call(self.client.get_asset_balance, asset=asset, **self._signed_params(), weight=5)
            if not balance:
                return 0.0
            return float(balance['free'])
        except Exception as e:
            self._record_network_failure()
            self._log_throttled("balance_error", "error", "Error fetching balance: %s", e, cooldown=20.0)
            return 0.0

    def get_all_prices(self):
        """Fetch all symbol prices in a single API call for bulk operations."""
        if not self._can_attempt_network():
            return {}
        try:
            tickers = self._api_call(self.client.get_all_tickers, weight=2)
            if not tickers:
                return {}
            return {t['symbol']: float(t['price']) for t in tickers}
        except Exception as e:
            self._record_network_failure()
            self._log_throttled("all_tickers_error", "error", "Error fetching all tickers: %s", e, cooldown=20.0)
            return {}

    def get_symbol_info(self, symbol):
        if symbol not in self._symbol_info:
            info = self._api_call(self.client.get_symbol_info, symbol, weight=1)
            if info:
                self._symbol_info[symbol] = info
            else:
                return None
        return self._symbol_info[symbol]

    def get_historical_ohlcv(self, symbol, interval, limit=100):
        candles = self._api_call(self.client.get_klines, symbol=symbol, interval=interval, limit=limit, weight=2)
        return candles or []

    def start_ohlcv_stream(self, callback, symbol, interval):
        """Start the TWM only once, then register individual kline sockets."""
        if not self._twm_started:
            self.twm.start()
            self._twm_started = True
        self.twm.start_kline_socket(callback=callback, symbol=symbol, interval=interval)
        logger.info(f"Started WebSocket stream for {symbol} {interval}")

    def stop_streams(self):
        try:
            self.twm.stop()
        except Exception as e:
            logger.warning(f"Error stopping streams: {e}")
        self._build_twm()

    def create_order(self, symbol, side, order_type, quantity, price=None, stop_price=None, client_order_id=None):
        params = {
            'symbol': symbol,
            'side': side,
            'type': order_type,
            'quantity': quantity,
            'recvWindow': self._signed_params()["recvWindow"],
            # Helps protect against accidental duplicate submissions on retries.
            'newClientOrderId': client_order_id or f"tb_{int(time.time() * 1000)}_{uuid.uuid4().hex[:8]}"
        }
        if price:
            params['price'] = price
            params['timeInForce'] = 'GTC'
        if stop_price:
            params['stopPrice'] = stop_price
        return self._api_call(self.client.create_order, weight=1, **params)

    def get_order_status(self, symbol, order_id):
        return self._api_call(self.client.get_order, symbol=symbol, orderId=order_id, **self._signed_params(), weight=1)

    def get_account(self):
        return self._api_call(self.client.get_account, **self._signed_params(), weight=10)

    def get_asset_balance(self, asset):
        return self._api_call(self.client.get_asset_balance, asset=asset, **self._signed_params(), weight=5)

    def get_symbol_ticker(self, symbol):
        return self._api_call(self.client.get_symbol_ticker, symbol=symbol, weight=1)

    def cancel_open_orders(self, symbol):
        return self._api_call(self.client.cancel_open_orders, symbol=symbol, **self._signed_params(), weight=1)

    def create_oco_order(self, **kwargs):
        return self._api_call(self.client.create_oco_order, weight=1, **kwargs)

    def get_active_usdt_pairs(
        self,
        min_volume_usdt: float = 5_000_000,
        max_pairs: int = 50,
        exclude_tokens: tuple = ('UP', 'DOWN', 'BULL', 'BEAR', '3L', '3S'),
    ) -> list:
        """
        Fetch ALL active USDT spot pairs from Binance, ranked by 24h quote volume.
        Filters out:
          - Leveraged/derivative tokens (UP/DOWN/BULL/BEAR)
          - Stablecoins and forex base assets (USDC, FDUSD, EUR, etc.)
          - Non-ASCII symbols (e.g. Chinese character tokens)
          - Pairs below min_volume_usdt
        Returns up to max_pairs symbols.
        """
        # Stablecoins, forex, synthetic assets — never trade these
        _EXCLUDE_BASES = {
            'USDC', 'BUSD', 'TUSD', 'FDUSD', 'RLUSD', 'USD1', 'USDP', 'USDD',
            'DAI', 'FRAX', 'GUSD', 'EUR', 'GBP', 'AUD', 'BRL', 'TRY', 'ZAR',
            'PLN', 'RON', 'UAH', 'PAXG', 'XAUT', 'WBTC',  # gold/wrapped tokens
        }
        try:
            info = self._api_call(self.client.get_exchange_info, weight=10)
            raw_tickers = self._api_call(self.client.get_ticker, weight=40)
            if not info or not raw_tickers:
                raise RuntimeError("Exchange discovery API unavailable")
            tickers = {t['symbol']: float(t['quoteVolume']) for t in raw_tickers}

            pairs = []
            for s in info['symbols']:
                sym    = s['symbol']
                status = s.get('status', '')
                quote  = s.get('quoteAsset', '')
                base   = s.get('baseAsset', '')

                if status != 'TRADING':
                    continue
                if quote != 'USDT':
                    continue
                # Skip leveraged/derivative tokens
                if any(tok in base for tok in exclude_tokens):
                    continue
                # Skip stablecoins and forex
                if base.upper() in _EXCLUDE_BASES:
                    continue
                # Skip anything that looks like a stablecoin (USD prefix/suffix)
                b_up = base.upper()
                if b_up.startswith('USD') or b_up.endswith('USD') or b_up.endswith('USDT'):
                    continue
                # Skip non-ASCII symbols AND non-ASCII base assets (Chinese tokens etc.)
                if not sym.isascii() or not base.isascii():
                    continue
                # Skip symbols with numbers embedded in base (e.g. BROCCOLI714, BROCCOLI, QKC)
                # Only allow purely-alphabetic base assets (real coins)
                if not base.isalpha():
                    continue
                vol = tickers.get(sym, 0)
                if vol < min_volume_usdt:
                    continue
                pairs.append((sym, vol))

            pairs.sort(key=lambda x: x[1], reverse=True)
            result = [p[0] for p in pairs[:max_pairs]]
            logger.info("Dynamic pair discovery: %d pairs found (min vol $%.0fM).",
                        len(result), min_volume_usdt / 1e6)
            return result

        except Exception as e:
            logger.error("get_active_usdt_pairs failed: %s. Falling back to defaults.", e)
            return ['BTCUSDT', 'ETHUSDT', 'BNBUSDT', 'SOLUSDT', 'XRPUSDT']
