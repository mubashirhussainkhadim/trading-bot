import time
import math
from binance.exceptions import BinanceAPIException
from trading_bot.utils.logger import setup_logger

logger = setup_logger(__name__)

class OrderManager:
    def __init__(self, exchange):
        self.exchange = exchange

    def _floor_step(self, value, step_size):
        """Floor quantity to exchange step size to avoid oversizing/rejects."""
        if step_size <= 0:
            return float(value)
        return math.floor(float(value) / step_size) * step_size

    def format_quantity(self, symbol, quantity):
        info = self.exchange.get_symbol_info(symbol)
        if not info:
            return None
        lot_size_filter = next(f for f in info['filters'] if f['filterType'] == 'LOT_SIZE')
        min_qty = float(lot_size_filter.get('minQty', 0))
        step_size = float(lot_size_filter['stepSize'])
        qty = self._floor_step(quantity, step_size)

        notional_filter = next((f for f in info['filters'] if f['filterType'] in ('NOTIONAL', 'MIN_NOTIONAL')), None)
        min_notional = float((notional_filter or {}).get('minNotional', 0))
        if min_notional > 0:
            ticker = self.exchange.get_symbol_ticker(symbol)
            if not ticker:
                return None
            px = float(ticker['price'])
            if qty * px < min_notional:
                return None

        if qty < min_qty:
            return None
        precision = max(0, len(str(step_size).split('.')[-1].rstrip('0')))
        return round(qty, precision)

    def format_price(self, symbol, price):
        info = self.exchange.get_symbol_info(symbol)
        if not info:
            return None
        price_filter = next(f for f in info['filters'] if f['filterType'] == 'PRICE_FILTER')
        tick_size = float(price_filter['tickSize'])
        px = self._floor_step(price, tick_size)
        precision = max(0, len(str(tick_size).split('.')[-1].rstrip('0')))
        return round(px, precision)

    def execute_market_order(self, symbol, side, quantity):
        try:
            qty = self.format_quantity(symbol, quantity)
            if not qty or qty <= 0:
                # Get the min notional so user knows how much balance they need
                info = self.exchange.get_symbol_info(symbol)
                min_notional = 0
                if info:
                    nf = next((f for f in info['filters'] if f['filterType'] in ('NOTIONAL', 'MIN_NOTIONAL')), None)
                    if nf:
                        min_notional = float(nf.get('minNotional', 0))
                msg = (f"⚠️ {symbol} {side} skipped: order too small. "
                       f"Need ≥${min_notional:.1f} notional — increase balance or RISK_PER_TRADE in settings.")
                logger.warning(msg)
                # Post to dashboard so user can see why trades aren't going through
                try:
                    import requests
                    from datetime import datetime
                    requests.post(
                        "http://localhost:8000/api/notifications",
                        json={"type": "alert", "message": msg,
                              "timestamp": datetime.now().strftime("%H:%M:%S")},
                        timeout=1,
                    )
                except Exception:
                    pass
                return None
            order = self.exchange.create_order(
                symbol=symbol,
                side=side,
                order_type='MARKET',
                quantity=qty
            )
            logger.info("Market %s order executed for %s: %s", side, symbol, order['orderId'])
            return order
        except BinanceAPIException as e:
            logger.error("Market order failed for %s: %s", symbol, e)
            return None

    def execute_oco_order(self, symbol, side, quantity, target, stop):
        # Binance OCO: SELL side example: target = limit price, stop = stop price, stop_limit = stop limit price
        try:
            qty = self.format_quantity(symbol, quantity)
            price = self.format_price(symbol, target)
            stop_p = self.format_price(symbol, stop)
            
            # Simple OCO implementation via REST client
            order = self.exchange.create_oco_order(
                symbol=symbol,
                side=side,
                quantity=qty,
                price=str(price),
                stopPrice=str(stop_p),
                stopLimitPrice=str(stop_p),
                stopLimitTimeInForce='GTC'
            )
            logger.info(f"OCO {side} order placed for {symbol}: {order['orderListId']}")
            return order
        except BinanceAPIException as e:
            logger.error(f"OCO order failed: {e}")
            return None

    def poll_order_status(self, symbol, order_id, timeout=30):
        start_time = time.time()
        while time.time() - start_time < timeout:
            order = self.exchange.get_order_status(symbol, order_id)
            if order and order['status'] == 'FILLED':
                return order
            time.sleep(2)
        return None
