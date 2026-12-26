import time
import psutil
import asyncio
from trading_bot.utils.logger import setup_logger

logger = setup_logger("HealthMonitor")

class HealthMonitor:
    """
    Tracks system vitals and bot health metrics.
    """
    def __init__(self, exchange, ai_insight):
        self.exchange = exchange
        self.ai = ai_insight
        self.start_time = time.time()
        self._last_ping = 0.0
        self._ping_ms = 0
        
    async def get_status(self) -> dict:
        """Returns a snapshot of system health."""
        uptime = time.time() - self.start_time
        
        # 1. API Latency (Binance Ping)
        try:
            start = time.time()
            self.exchange.client.ping()
            self._ping_ms = int((time.time() - start) * 1000)
            api_status = "Connected"
        except Exception:
            api_status = "Disconnected"
            self._ping_ms = -1

        # 2. Memory/CPU
        process = psutil.Process()
        mem_mb = process.memory_info().rss / (1024 * 1024)
        cpu_pct = psutil.cpu_percent()

        # 3. AI Status
        ai_status = "Active" if self.ai.is_active else "Disabled"
        
        return {
            "uptime_seconds": int(uptime),
            "api_status": api_status,
            "api_latency_ms": self._ping_ms,
            "memory_mb": round(mem_mb, 1),
            "cpu_pct": cpu_pct,
            "ai_status": ai_status,
            "timestamp": time.strftime("%H:%M:%S")
        }
