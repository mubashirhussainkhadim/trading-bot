"""
RAG Engine — Retrieval-Augmented Generation for Trading Decisions.

Uses LangChain FAISS + OllamaEmbeddings for semantic retrieval,
with optional Self-Improvement analysis for strategy tuning.
"""
from __future__ import annotations

import threading
import time
from collections import defaultdict
from typing import Optional

from langchain_community.vectorstores import FAISS
from langchain_ollama import OllamaEmbeddings
from langchain_core.documents import Document

from trading_bot.config import settings
from trading_bot.utils.logger import setup_logger

logger = setup_logger("RAGEngine")


# ── Self-Improvement Analyser ─────────────────────────────────────────────────

class SelfImprover:
    """
    Analyses trade memory to auto-tune strategy parameters.
    Recommendations are logged and surfaced to the dashboard/AI prompt.
    """

    def __init__(self):
        self.recommendations: dict = {}
        self._last_run = 0.0
        self._interval = 300   # re-analyse every 5 minutes

    def maybe_analyse(self, memory) -> Optional[dict]:
        """Run analysis if enough time has passed. Returns recs or None."""
        if time.time() - self._last_run < self._interval:
            return None
        self._last_run = time.time()
        return self.analyse(memory)

    def analyse(self, memory) -> dict:
        """Full analysis pass. Returns a dict of recommendations."""
        trades = memory.get_recent_trades(limit=200)
        closed = [t for t in trades if t.get("outcome") in ("WIN", "LOSS")]
        if len(closed) < 5:
            return {}

        recs: dict = {}

        # 1. Confidence floor
        low_conf_losses = [
            t for t in closed
            if t.get("outcome") == "LOSS" and (t.get("ai_conf") or 0) < 0.65
        ]
        if len(low_conf_losses) / len(closed) > 0.4:
            recs["min_confidence"] = 0.70
            recs["confidence_note"] = f"{len(low_conf_losses)}/{len(closed)} losses came from low-confidence signals. Raise confidence floor to 0.70."

        # 2. Volume filter
        low_vol_trades = [t for t in closed if t.get("vol_profile") == "LOW"]
        if low_vol_trades:
            low_vol_losses = [t for t in low_vol_trades if t.get("outcome") == "LOSS"]
            low_vol_loss_rate = len(low_vol_losses) / len(low_vol_trades)
            if low_vol_loss_rate > 0.55:
                recs["avoid_low_volume"] = True
                recs["volume_note"] = f"LOW-volume trades lose {low_vol_loss_rate*100:.0f}% of the time. skip LOW-volume signals."

        # 3. Regime-strategy win-rate
        regime_stats: dict[str, dict[str, list]] = defaultdict(lambda: defaultdict(list))
        for t in closed:
            r = t.get("regime", "UNKNOWN")
            win = 1 if t.get("outcome") == "WIN" else 0
            regime_stats[r][t.get("strategy", "UNKNOWN")].append(win)

        best_strategy_per_regime: dict[str, str] = {}
        for regime, strats in regime_stats.items():
            best = max(strats, key=lambda s: sum(strats[s]) / len(strats[s]) if strats[s] else 0)
            if (sum(strats[best]) / len(strats[best])) > 0.5:
                best_strategy_per_regime[regime] = best
        if best_strategy_per_regime:
            recs["best_strategy_per_regime"] = best_strategy_per_regime
            recs["regime_note"] = "Recent best patterns: " + ", ".join(f"{r}→{s}" for r, s in best_strategy_per_regime.items())

        # 4. Adaptive RSI Sweet-spots
        rsi_buckets: dict[str, list] = defaultdict(list)
        for t in closed:
            rsi = t.get("rsi") or 50
            bucket = f"{int(rsi // 10) * 10}-{int(rsi // 10) * 10 + 10}"
            rsi_buckets[bucket].append(1 if t.get("outcome") == "WIN" else 0)

        best_rsi_bucket, best_wr = None, 0.0
        for bucket, results in rsi_buckets.items():
            if len(results) >= 3:
                wr = sum(results) / len(results)
                if wr > best_wr:
                    best_wr, best_rsi_bucket = wr, bucket
        if best_rsi_bucket:
            recs["best_rsi_range"] = best_rsi_bucket
            recs["rsi_note"] = f"Highest win-rate ({best_wr*100:.0f}%) in RSI range {best_rsi_bucket}. Bias entries toward this range."

        total_wins = sum(1 for t in closed if t.get("outcome") == "WIN")
        recs["overall_win_rate"] = round(total_wins / len(closed) * 100, 1)
        recs["total_analysed"]   = len(closed)

        self.recommendations = recs
        return recs

    def to_prompt_snippet(self) -> str:
        recs = self.recommendations
        if not recs: return ""
        lines = ["[Bot self-analysis]:"]
        if "confidence_note" in recs: lines.append(f"- {recs['confidence_note']}")
        if "volume_note" in recs: lines.append(f"- {recs['volume_note']}")
        if "regime_note" in recs: lines.append(f"- {recs['regime_note']}")
        if "rsi_note" in recs: lines.append(f"- {recs['rsi_note']}")
        win_rate = recs.get("overall_win_rate")
        if win_rate is not None:
            lines.append(f"- Session win-rate: {win_rate}% over {recs.get('total_analysed')} trades.")
        return "\n".join(lines)


# ── LangChain RAG Engine ──────────────────────────────────────────────────────

class RAGEngine:
    """
    RAG Engine using LangChain FAISS and Ollama Embeddings.
    """

    def __init__(self, memory):
        self._memory = memory
        self._vector_store: Optional[FAISS] = None
        self._embeddings = None
        self._semantic_enabled = settings.OLLAMA_ENABLE_EMBEDDINGS
        if self._semantic_enabled:
            try:
                self._embeddings = OllamaEmbeddings(model=settings.OLLAMA_MODEL)
            except Exception as exc:
                self._semantic_enabled = False
                logger.warning("Semantic embeddings disabled: %s", exc)
        self._improver = SelfImprover()
        self._lock = threading.Lock()
        self._last_rebuild = 0.0
        self._rebuild_interval = 300  # Rebuild every 5 mins

        # Initial build
        threading.Thread(target=self._rebuild_index, daemon=True, name="RAGRefresher").start()
        logger.info("LangChain RAGEngine initialised.")

    def _rebuild_index(self):
        """Build FAISS index from trade memory."""
        if not self._semantic_enabled or self._embeddings is None:
            return
        try:
            docs = []
            
            # 1. Past Trades
            for t in self._memory.get_recent_trades(limit=500):
                ctx = t.get("context_text")
                if ctx:
                    docs.append(Document(
                        page_content=ctx,
                        metadata={
                            "type": "trade",
                            "outcome": t.get("outcome"),
                            "symbol": t.get("symbol"),
                            "pnl": t.get("pnl")
                        }
                    ))

            # 2. AI Decisions
            for a in self._memory.get_recent_ai_decisions(limit=200):
                ctx = a.get("context_text")
                if ctx:
                    docs.append(Document(
                        page_content=ctx,
                        metadata={
                            "type": "decision",
                            "decision": a.get("decision"),
                            "symbol": a.get("symbol")
                        }
                    ))

            if not docs:
                logger.debug("No memory documents to index.")
                return

            # Create new vector store
            new_vs = FAISS.from_documents(docs, self._embeddings)
            
            with self._lock:
                self._vector_store = new_vs
                self._last_rebuild = time.time()
                
            logger.info("FAISS Index rebuilt with %d documents.", len(docs))
        except Exception as e:
            logger.error("FAISS build failed: %s", e)

    def _maybe_rebuild(self):
        if time.time() - self._last_rebuild > self._rebuild_interval:
            threading.Thread(target=self._rebuild_index, daemon=True).start()

    def get_context_for_signal(self, ai_data: dict, top_k: int = 4) -> str:
        """Retrieve similar past experiences using semantic search."""
        self._maybe_rebuild()
        
        query = f"Signal={ai_data.get('signal')} Symbol={ai_data.get('symbol')} " \
                f"Strategy={ai_data.get('strategy')} Regime={ai_data.get('regime')} " \
                f"RSI={ai_data.get('rsi')} Vol={ai_data.get('volume_profile')}"

        parts = []
        
        # 1. Semantic hits from FAISS
        if self._vector_store:
            try:
                hits = self._vector_store.similarity_search(query, k=top_k)
                if hits:
                    lines = ["[Similar past experiences]:"]
                    for h in hits:
                        m = h.metadata
                        if m["type"] == "trade":
                            lines.append(f"  • {m['symbol']} trade outcome: {m['outcome']} (PnL=${m.get('pnl',0):.2f})")
                        else:
                            lines.append(f"  • AI previously {m['decision']} on {m['symbol']}")
                    parts.append("\n".join(lines))
            except Exception as e:
                logger.debug("Semantic search failed: %s", e)

        # 2. Symbol-specific recent history (Exact match, always helpful)
        sym = ai_data.get("symbol")
        hist = self._memory.get_trade_history_for_symbol(sym, limit=3)
        if hist:
            lines = [f"[{sym} recent history]:"]
            for t in hist:
                lines.append(f"  • {t.get('strategy')} {t.get('side')} → {t.get('outcome')} PnL=${t.get('pnl',0):.2f}")
            parts.append("\n".join(lines))

        # 3. Self-Improvement Analysis
        threading.Thread(target=self._improver.maybe_analyse, args=(self._memory,), daemon=True).start()
        advisory = self._improver.to_prompt_snippet()
        if advisory:
            parts.append(advisory)

        if not parts:
            return ""

        return "\n".join(parts)

    def get_self_improvement_report(self) -> dict:
        """Return current self-improvement recommendations for the dashboard."""
        recs = self._improver.recommendations
        perf = self._memory.get_performance_summary()
        return {"recommendations": recs, "performance": perf}
