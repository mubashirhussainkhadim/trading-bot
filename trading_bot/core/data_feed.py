import pandas as pd
from trading_bot.utils.logger import setup_logger

logger = setup_logger(__name__)

class DataFeed:
    def __init__(self, exchange):
        self.exchange = exchange
        self.ohlcv_data = {}

    def handle_kline_message(self, msg, callback):
        """
        Callback from WebSocket
        msg format: { 'e': 'kline', 'k': { 's': 'BTCUSDT', 'i': '15m', 'o': '...', 'c': '...', 'x': True (closed) } }
        """
        if msg['e'] == 'error':
            logger.error(f"WebSocket Error: {msg['m']}")
            return

        kline = msg['k']
        symbol = kline.get('s') or msg.get('s')
        if not symbol:
            logger.warning("Kline message missing symbol: %s", msg)
            return
        is_closed = kline['x']

        if is_closed:
            logger.info(f"New closed candle for {symbol}")
            # Refresh data from REST for accuracy (avoid missing candles)
            ohlcv = self.exchange.get_historical_ohlcv(symbol, kline['i'], limit=300)
            df = self.prepare_df(ohlcv)
            callback(symbol, df)

    def prepare_df(self, ohlcv):
        df = pd.DataFrame(ohlcv, columns=['timestamp', 'open', 'high', 'low', 'close', 'volume', 'close_time', 'quote_av', 'trades', 'tb_base_av', 'tb_quote_av', 'ignore'])
        df['timestamp'] = pd.to_datetime(df['timestamp'], unit='ms')
        df.set_index('timestamp', inplace=True)
        for col in ['open', 'high', 'low', 'close', 'volume']:
            df[col] = df[col].astype(float)
        return df

    def start(self, symbols, interval, callback):
        for symbol in symbols:
            self.exchange.start_ohlcv_stream(
                callback=lambda msg, cb=callback: self.handle_kline_message(msg, cb),
                symbol=symbol,
                interval=interval
            )
