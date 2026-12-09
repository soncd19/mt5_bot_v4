# -*- coding: utf-8 -*-
"""
mt5_bot_v4/core/portfolio_router.py

Bộ Điều Phối Chiến Thuật Đa Tài Sản V4 (PortfolioRouter):
- Áp dụng cơ chế M15-first short-circuit: chỉ gọi MT5 lấy H1/H4 khi cây nến M15 vừa đóng (< 3 phút) và chưa chạy.
- Tự động bỏ qua RPC khung H4 cho các tài sản không dùng H4 (như JP225m Donchian Breakout).
- Chạy lần lượt các Strategy Plugin theo thứ tự ưu tiên trong STRATEGY_MATRIX (vd USOILm: retrace_limit -> donchian_breakout).
- Quản lý sổ cái nến đã khớp nguyên tử (data/v4_bar_ledger.json) chống trùng lặp tín hiệu khi restart bot.
"""

import json
import logging
import os
from datetime import datetime
from typing import Dict, Optional, Tuple

from config.strategy_matrix import STRATEGY_MATRIX
from config.symbols import SymbolConfig
from core.mt5_client import AccountState, LiveSymbolQuote, MT5Client
from core.risk_manager import RiskManager
from strategies.base import BaseStrategy, MarketDataBundle, StrategyOrder
from strategies.donchian_breakout import DonchianBreakoutStrategy
from strategies.pullback_market import PullbackMarketStrategy
from strategies.retrace_limit import RetraceLimitStrategy

logger = logging.getLogger(__name__)


class PortfolioRouter:
    """Điều phối dữ liệu M15-first và chấm điểm plugin theo STRATEGY_MATRIX cho Bot V4."""

    def __init__(
        self,
        risk_manager: RiskManager,
        strategy_matrix: Optional[Dict[str, Tuple[str, ...]]] = None,
        ledger_path: Optional[str] = "data/v4_bar_ledger.json",
        limit_ttl_minutes: float = 30.0,
    ):
        self.risk_manager = risk_manager
        self.strategy_matrix: Dict[str, Tuple[str, ...]] = (
            dict(strategy_matrix) if strategy_matrix is not None else dict(STRATEGY_MATRIX)
        )
        self.ledger_path = ledger_path
        self.plugins: Dict[str, BaseStrategy] = {
            "pullback_market": PullbackMarketStrategy(risk_manager),
            "retrace_limit": RetraceLimitStrategy(risk_manager, ttl_minutes=limit_ttl_minutes),
            "donchian_breakout": DonchianBreakoutStrategy(risk_manager),
        }
        self._bar_ledger: Dict[str, str] = {}
        self.load_ledger()

    # ── Quản lý sổ cái nến đã khớp (atomic) ───────────────────────────────────

    def load_ledger(self) -> None:
        if not self.ledger_path or not os.path.exists(self.ledger_path):
            return
        try:
            with open(self.ledger_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                self._bar_ledger = {str(k): str(v) for k, v in data.items()}
        except Exception as e:
            logger.warning(f"⚠️ [PortfolioRouter] Không thể đọc {self.ledger_path}: {e}")

    def save_ledger(self) -> None:
        if not self.ledger_path:
            return
        try:
            parent = os.path.dirname(self.ledger_path)
            if parent:
                os.makedirs(parent, exist_ok=True)
            tmp_path = f"{self.ledger_path}.tmp"
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(self._bar_ledger, f, indent=2, ensure_ascii=False)
            os.replace(tmp_path, self.ledger_path)
        except Exception as e:
            logger.warning(f"⚠️ [PortfolioRouter] Lỗi lưu ledger atomic: {e}")

    def is_bar_executed(self, symbol: str, bar_ts: str) -> bool:
        return bool(bar_ts) and self._bar_ledger.get(symbol) == str(bar_ts)

    def record_executed_bar(self, symbol: str, bar_ts: str) -> None:
        if not bar_ts:
            return
        self._bar_ledger[symbol] = str(bar_ts)
        self.save_ledger()

    # ── Quét tín hiệu đa plugin ───────────────────────────────────────────────

    def evaluate_bundle(
        self,
        bundle: MarketDataBundle,
        symbol_cfg: SymbolConfig,
        account: AccountState,
        quote: LiveSymbolQuote,
    ) -> Optional[StrategyOrder]:
        """Chạy lần lượt các plugin đã cấu hình trên 1 MarketDataBundle theo thứ tự ưu tiên."""
        plugin_names = self.strategy_matrix.get(symbol_cfg.symbol, ())
        for name in plugin_names:
            plugin = self.plugins.get(name)
            if plugin is None:
                logger.warning(f"⚠️ [PortfolioRouter] Plugin chưa đăng ký: {name}")
                continue
            order = plugin.evaluate(bundle, symbol_cfg, account, quote)
            if order is not None and order.is_approved:
                return order
        return None

    def scan_symbol(
        self,
        mt5_client: MT5Client,
        symbol_cfg: SymbolConfig,
        account: AccountState,
        quote: LiveSymbolQuote,
        now_utc: Optional[datetime] = None,
    ) -> Optional[StrategyOrder]:
        """
        Tải dữ liệu tối ưu M15-first và đánh giá toàn bộ plugin gắn cho symbol.
        Ngắt sớm trước khi tải H1/H4 nếu cây M15 đã xử lý hoặc đã quá 3 phút sau giờ đóng.
        """
        sym = symbol_cfg.symbol
        plugin_names = self.strategy_matrix.get(sym, ())
        if not plugin_names:
            return None

        # 1. Luôn tải M15 trước để short-circuit (~78% chu kỳ không cần tải H1/H4)
        df_m15 = mt5_client.get_historical_bars(sym, "M15", count=150)
        if df_m15 is None or len(df_m15) < 60:
            return None

        bar_ts = BaseStrategy.extract_bar_ts(df_m15)
        if self.is_bar_executed(sym, bar_ts):
            return None

        times = BaseStrategy.get_bar_times(df_m15)
        is_fresh, _ = BaseStrategy.is_bar_fresh(times[-1], tf_minutes=15, now_utc=now_utc)
        if not is_fresh:
            return None

        # 2. Chỉ tải H1 (và H4 nếu có plugin yêu cầu H4) khi cây M15 mới tinh vừa đóng
        df_h1 = mt5_client.get_historical_bars(sym, "H1", count=150)
        if df_h1 is None or len(df_h1) < 60:
            return None

        needs_h4 = any(
            self.plugins[p].requires_h4 for p in plugin_names if p in self.plugins
        )
        df_h4 = None
        if needs_h4:
            df_h4 = mt5_client.get_historical_bars(sym, "H4", count=150)
            if df_h4 is None or len(df_h4) < 60:
                return None

        bundle = MarketDataBundle(
            symbol=sym,
            bar_ts=bar_ts,
            df_m15=df_m15,
            df_h1=df_h1,
            df_h4=df_h4,
        )
        return self.evaluate_bundle(bundle, symbol_cfg, account, quote)
