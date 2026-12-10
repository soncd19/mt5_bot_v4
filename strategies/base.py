# -*- coding: utf-8 -*-
"""
mt5_bot_v4/strategies/base.py

Lớp cơ sở và cấu trúc dữ liệu chuẩn cho mọi Strategy Plugin của Bot V4.
Mọi plugin đều nhận cùng bộ dữ liệu M15/H1/H4 đã tải 1 lần từ PortfolioRouter (tiết kiệm tối đa RPC MT5).
"""

import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Optional, Tuple

import pandas as pd

from config.strategy_matrix import ExitPolicy
from config.symbols import SymbolConfig
from core.mt5_client import AccountState, LiveSymbolQuote
from core.risk_manager import RiskManager
from market.indicators import calculate_ema

logger = logging.getLogger(__name__)

FRESHNESS_MAX_DELAY_MIN = 3.0
MAX_LIVE_SLIP_ATR = 0.50


@dataclass(frozen=True)
class BarSnapshot:
    o: float
    h: float
    l: float
    c: float
    h_prev: float
    l_prev: float


@dataclass(frozen=True)
class MarketDataBundle:
    """Bộ nến đã đóng M15/H1/H4 dùng chung cho các plugin trên cùng 1 symbol."""
    symbol: str
    bar_ts: str
    df_m15: pd.DataFrame
    df_h1: pd.DataFrame
    df_h4: Optional[pd.DataFrame] = None


@dataclass(frozen=True)
class StrategyOrder:
    """Kế hoạch lệnh chuẩn hóa trả ra từ mọi V4 Strategy Plugin."""
    symbol: str
    direction: str              # 'BUY' hoặc 'SELL'
    order_type: str             # 'BUY', 'SELL' (Market) hoặc 'BUY_LIMIT', 'SELL_LIMIT'
    lot: float
    price: float
    sl: float
    tp: float
    risk_usd: float
    rr_ratio: float
    comment: str
    strategy_name: str          # 'pullback_market', 'retrace_limit', 'donchian_breakout'
    magic: int
    timeframe: str
    signal_bar_ts: str
    exit_policy: ExitPolicy
    ttl_minutes: float = 0.0
    reasons: Tuple[str, ...] = ()
    is_approved: bool = True
    rejection_reason: str = ""


class BaseStrategy(ABC):
    """Giao diện chuẩn cho tất cả V4 Strategy Plugins."""

    name: str = "base"
    magic: int = 0
    requires_h4: bool = True

    def __init__(self, risk_manager: RiskManager):
        self.risk_manager = risk_manager

    def needs_h4(self, symbol: str) -> bool:
        """Cho biết plugin này có cần khung H4 cho symbol cụ thể hay không."""
        return self.requires_h4

    @abstractmethod
    def evaluate(
        self,
        bundle: MarketDataBundle,
        symbol_cfg: SymbolConfig,
        account: AccountState,
        quote: LiveSymbolQuote,
    ) -> Optional[StrategyOrder]:
        """Đánh giá tín hiệu trên cây nến M15 vừa đóng và trả về StrategyOrder nếu đạt chuẩn."""

    # ── Tiện ích dùng chung cho các plugin ────────────────────────────────────

    @staticmethod
    def parse_utc_timestamp(ts_val: Any) -> Optional[datetime]:
        if ts_val is None or (isinstance(ts_val, (int, float)) and ts_val < 1_000_000_000):
            return None
        try:
            if isinstance(ts_val, (int, float)):
                return datetime.fromtimestamp(float(ts_val), tz=timezone.utc)
            ts = pd.Timestamp(ts_val)
            if pd.isna(ts):
                return None
            if ts.tzinfo is None:
                return ts.to_pydatetime().replace(tzinfo=timezone.utc)
            return ts.tz_convert(timezone.utc).to_pydatetime()
        except Exception:
            return None

    @classmethod
    def is_bar_fresh(
        cls,
        bar_open_raw: Any,
        tf_minutes: int = 15,
        now_utc: Optional[datetime] = None,
        max_delay_minutes: float = FRESHNESS_MAX_DELAY_MIN,
    ) -> Tuple[bool, float]:
        bar_open_utc = cls.parse_utc_timestamp(bar_open_raw)
        if bar_open_utc is None:
            return True, 0.0
        cur_utc = now_utc or datetime.now(timezone.utc)
        if cur_utc.tzinfo is None:
            cur_utc = cur_utc.replace(tzinfo=timezone.utc)
        bar_close_utc = bar_open_utc + timedelta(minutes=tf_minutes)
        delay_sec = (cur_utc - bar_close_utc).total_seconds()
        return (0.0 <= delay_sec <= max_delay_minutes * 60.0), delay_sec

    @staticmethod
    def get_bar_times(df: pd.DataFrame) -> list:
        return list(df["time"]) if "time" in df.columns else list(df.index)

    @classmethod
    def extract_bar_ts(cls, df: pd.DataFrame) -> str:
        times = cls.get_bar_times(df)
        return str(times[-1]) if times else str(len(df))

    @staticmethod
    def last_ema(series: pd.Series, period: int) -> float:
        return float(calculate_ema(series, period).iloc[-1])

    @classmethod
    def htf_trend(cls, df: pd.DataFrame, strict: bool) -> Tuple[bool, bool, float, float, float]:
        close = float(df["close"].iloc[-1])
        e21 = cls.last_ema(df["close"], 21)
        if not strict:
            return close > e21, close < e21, close, e21, float("nan")
        e50 = cls.last_ema(df["close"], 50)
        return (close > e21) and (e21 > e50), (close < e21) and (e21 < e50), close, e21, e50

    @staticmethod
    def last_bar(df: pd.DataFrame) -> BarSnapshot:
        return BarSnapshot(
            o=float(df["open"].iloc[-1]),
            h=float(df["high"].iloc[-1]),
            l=float(df["low"].iloc[-1]),
            c=float(df["close"].iloc[-1]),
            h_prev=float(df["high"].iloc[-2]),
            l_prev=float(df["low"].iloc[-2]),
        )

    @staticmethod
    def is_pullback_confirmation(direction: str, b: BarSnapshot, e21: float, e50: float, atr: float) -> bool:
        if direction == "BUY":
            return (
                e21 > e50
                and min(b.l, b.l_prev) <= e21 + 0.25 * atr
                and b.c > e21 and b.c > b.o and b.c > b.h_prev
                and (b.c - b.o) >= 0.35 * atr
            )
        return (
            e21 < e50
            and max(b.h, b.h_prev) >= e21 - 0.25 * atr
            and b.c < e21 and b.c < b.o and b.c < b.l_prev
            and (b.o - b.c) >= 0.35 * atr
        )

    @staticmethod
    def pullback_struct_sl(direction: str, b: BarSnapshot, ref_price: float, atr: float) -> float:
        if direction == "BUY":
            return (ref_price - min(b.l, b.l_prev)) + 0.25 * atr
        return (max(b.h, b.h_prev) - ref_price) + 0.25 * atr

    @staticmethod
    def check_live_slippage(direction: str, entry_price: float, bar_close: float, atr: float) -> Optional[str]:
        if atr <= 0:
            return None
        slip_away = (entry_price - bar_close) if direction == "BUY" else (bar_close - entry_price)
        if slip_away > MAX_LIVE_SLIP_ATR * atr:
            return (
                f"Trượt giá {slip_away:.3f} > {MAX_LIVE_SLIP_ATR:.2f} ATR ({MAX_LIVE_SLIP_ATR * atr:.3f}) "
                f"(live={entry_price:.3f}, close={bar_close:.3f})"
            )
        return None

    def build_order(
        self,
        symbol_cfg: SymbolConfig,
        account: AccountState,
        quote: LiveSymbolQuote,
        direction: str,
        order_type: str,
        entry_price: float,
        sl_dist: float,
        rr_ratio: float,
        comment: str,
        bar_ts: str,
        exit_policy: ExitPolicy,
        reasons: Tuple[str, ...],
        ttl_minutes: float = 0.0,
    ) -> Optional[StrategyOrder]:
        """Chuẩn hóa Entry/SL/TP và tính lot an toàn qua RiskManager."""
        digits = int(getattr(quote, "digits", None) or symbol_cfg.digits or 2)
        ep = round(entry_price, digits)
        if ep <= 0 or sl_dist <= 0:
            return None

        sl_p = round((ep - sl_dist) if direction == "BUY" else (ep + sl_dist), digits)
        tp_p = round((ep + sl_dist * rr_ratio) if direction == "BUY" else (ep - sl_dist * rr_ratio), digits)

        lot_res = self.risk_manager.calculate_lot_size(
            account=account,
            quote=quote,
            symbol_cfg=symbol_cfg,
            entry_price=ep,
            sl_price=sl_p,
        )
        if not lot_res.allowed or lot_res.lot <= 0:
            logger.info(f"🚫 [{symbol_cfg.symbol}] [{self.name}] {lot_res.reason}")
            return None

        return StrategyOrder(
            symbol=symbol_cfg.symbol,
            direction=direction,
            order_type=order_type,
            lot=lot_res.lot,
            price=ep,
            sl=sl_p,
            tp=tp_p,
            risk_usd=lot_res.risk_usd,
            rr_ratio=round(rr_ratio, 2),
            comment=comment,
            strategy_name=self.name,
            magic=self.magic,
            timeframe="M15",
            signal_bar_ts=str(bar_ts),
            exit_policy=exit_policy,
            ttl_minutes=ttl_minutes,
            reasons=reasons,
            is_approved=True,
            rejection_reason="",
        )
