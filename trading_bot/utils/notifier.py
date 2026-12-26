from trading_bot.utils.logger import setup_logger
import requests
from datetime import datetime
import time

logger = setup_logger(__name__)

class Notifier:
    def __init__(self):
        # Sending notifications to frontend API
        self.api_url = "http://localhost:8000/api/notifications"
        self.health_url = "http://localhost:8000/api/health"
        self._last_health_push = 0.0

    def send_to_frontend(self, msg_type, message):
        try:
            payload = {
                "type": msg_type,
                "message": message,
                "timestamp": datetime.now().strftime("%H:%M:%S")
            }
            requests.post(self.api_url, json=payload, timeout=5)
        except Exception as e:
            logger.error(f"Failed to send notification to frontend: {e}")
        logger.info(f"NOTIFICATION [{msg_type}]: {message}")

    def alert_trade_opened(self, symbol, side, price, quantity, stop, target, extra_info=""):
        msg = f"Mubashir Bot Opened {side} on {symbol} at {price}"
        if extra_info:
            msg += f" | {extra_info}"
        self.send_to_frontend("SUCCESS", msg)

    def alert_trade_closed(self, symbol, pnl_val, pnl_pct, reason):
        status = "Profit" if pnl_val > 0 else "Loss"
        msg = f"Mubashir Bot Closed {symbol} | {status}: ${pnl_val:.2f} ({pnl_pct:.2f}%) | {reason}"
        self.send_to_frontend("INFO", msg)

    def alert_circuit_breaker(self, reason):
        msg = f"⚠️ CIRCUIT BREAKER TRIGGERED | Reason: {reason}"
        self.send_to_frontend("ERROR", msg)

    def alert_error(self, error_type, message):
        msg = f"🚨 SYSTEM ERROR | Type: {error_type} | Msg: {message}"
        self.send_to_frontend("ERROR", msg)

    async def broadcast(self, msg_type, payload):
        """Async broadcast for heartbeat and health updates."""
        try:
            # Heartbeats can be very frequent; only push health payload and avoid
            # creating noisy notification events for every cycle.
            now = time.time()
            if now - self._last_health_push < 5:
                return
            self._last_health_push = now
            requests.post(self.health_url, json=payload, timeout=5)
        except Exception as e:
            logger.error(f"Broadcast failed: {e}")
