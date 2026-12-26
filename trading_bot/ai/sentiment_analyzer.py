"""
MarketInsightAI — AI sentiment & signal evaluation with Memory + RAG injection.

Changes from previous version:
  - Accepts an optional `rag_engine` at construction time
  - `evaluate_signal()` calls rag_engine.get_context_for_signal() and prepends
    the retrieved context to the Ollama prompt so the model can reason about
    similar past trades and self-improvement advisories
  - `get_market_sentiment()` similarly gains a memory-augmented preamble
"""
from __future__ import annotations

import asyncio
import json
from typing import Optional, Dict, Any

try:
    from google import genai
    HAS_GEMINI = True
except ImportError:
    HAS_GEMINI = False

from langchain_ollama import ChatOllama
from langchain_core.prompts import ChatPromptTemplate
from langchain_core.output_parsers import JsonOutputParser

from trading_bot.config import settings
from trading_bot.utils.logger import setup_logger

logger = setup_logger("AI_Insight")

# ── Semaphore: Ollama is single-threaded ──────────────────────────────────────
_OLLAMA_SEMAPHORE = asyncio.Semaphore(1)


class MarketInsightAI:
    def __init__(self, rag_engine=None):
        self.use_ollama = settings.USE_OLLAMA
        self.is_active = False
        self.gemini_client = None
        self.rag_engine = rag_engine
        self.model_name = settings.OLLAMA_MODEL

        if self.use_ollama:
            logger.info("LangChain: Using local Ollama model: %s", self.model_name)
            self.llm = ChatOllama(
                model=self.model_name,
                temperature=0.1,
                format="json",
                num_ctx=settings.OLLAMA_NUM_CTX,
                timeout=settings.OLLAMA_TIMEOUT_SECONDS,
                client_kwargs={"timeout": settings.OLLAMA_TIMEOUT_SECONDS},
            )
            self.is_active = True
        elif settings.GEMINI_API_KEY and HAS_GEMINI:
            try:
                self.gemini_client = genai.Client(api_key=settings.GEMINI_API_KEY)
                self.is_active = True
                logger.info("Using Gemini AI for market insights.")
            except Exception as e:
                logger.error("Failed to init Gemini: %s", e)
        else:
            logger.warning("No AI service configured.")

    def _get_rag_context(self, ai_data: dict) -> str:
        if self.rag_engine is None:
            return ""
        try:
            return self.rag_engine.get_context_for_signal(ai_data)
        except Exception as e:
            logger.debug("RAG context fetch failed: %s", e)
            return ""

    async def get_market_sentiment(self, symbol: str, df) -> tuple[str, float, str]:
        """Analyze price action using LangChain + Ollama."""
        if not self.is_active or df is None or df.empty:
            return "Neutral", 0.5, "AI inactive or no data."

        try:
            last = df.tail(5)
            price_data = last[['close', 'rsi', 'macd']].round(4).to_dict(orient='records')

            rag_ctx = self._get_rag_context({"symbol": symbol})
            
            prompt = ChatPromptTemplate.from_template(
                "Analyze the following price data for {symbol}:\n{data}\n\n"
                "Past context:\n{context}\n\n"
                "Return JSON: {{\"sentiment\": \"Bullish|Bearish|Neutral\", \"score\": 0.0-1.0, \"commentary\": \"string\"}}"
            )

            chain = prompt | self.llm | JsonOutputParser()

            async with _OLLAMA_SEMAPHORE:
                result = await asyncio.wait_for(
                    chain.ainvoke({
                        "symbol": symbol,
                        "data": json.dumps(price_data),
                        "context": rag_ctx
                    }),
                    timeout=settings.OLLAMA_TIMEOUT_SECONDS,
                )

            return (
                result.get("sentiment", "Neutral"),
                float(result.get("score", 0.5)),
                result.get("commentary", "")
            )

        except Exception as e:
            logger.error("AI Sentiment Error: %s", e)
            return "Neutral", 0.5, f"Error: {e}"

    async def evaluate_signal(self, data: dict) -> Dict[str, Any]:
        """LangChain-powered Signal Filter."""
        if not self.is_active:
            return {"decision": "APPROVE", "confidence": 100, "reason": "AI disabled."}

        try:
            rag_context = self._get_rag_context(data)

            prompt = ChatPromptTemplate.from_template(
                "Trading Signal Evaluation for {symbol}:\n"
                "- Signal: {signal}\n"
                "- Strategy: {strategy}\n"
                "- Regime: {regime}\n"
                "- RSI: {rsi}\n"
                "- Vol: {vol}\n\n"
                "Context from past trades:\n{rag_context}\n\n"
                "Instructions: REJECT if Vol=LOW. TRENDING+BUY needs EMA=UP. "
                "Use past context to avoid repeating losses.\n"
                "Return JSON: {{\"decision\": \"APPROVE|REJECT|WAIT\", \"confidence\": 0-100, "
                "\"reason\": \"string\", \"risk_level\": \"LOW|MEDIUM|HIGH\"}}"
            )

            chain = prompt | self.llm | JsonOutputParser()

            async with _OLLAMA_SEMAPHORE:
                result = await asyncio.wait_for(
                    chain.ainvoke({
                        "symbol": data.get("symbol"),
                        "signal": data.get("signal"),
                        "strategy": data.get("strategy"),
                        "regime": data.get("regime"),
                        "rsi": data.get("rsi"),
                        "vol": data.get("volume_profile"),
                        "rag_context": rag_context
                    }),
                    timeout=settings.OLLAMA_TIMEOUT_SECONDS,
                )

            result["rag_context"] = rag_context
            return result

        except Exception as e:
            logger.error("AI Signal Evaluation Error: %s", e)
            return {"decision": "APPROVE", "confidence": 50,
                    "reason": f"AI error — bypassed: {e}", "risk_level": "MEDIUM"}
