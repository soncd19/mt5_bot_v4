# -*- coding: utf-8 -*-
"""
mt5_bot_v4/strategies/donchian_breakout.py

Plugin 3 — DonchianBreakoutStrategy (Magic 202613):
Động cơ phá vỡ trực giao (Orthogonal Breakout Engine) giải bài toán "đứng ngoài nhìn sóng 1 chiều không hồi về EMA21":
- KHÔNG cần khung H4 cho JP225m (tiết kiệm RPC MT5); riêng USOILm yêu cầu thêm đồng pha H4 Close vs EMA21 (V4.1).
- Điều kiện: H1 Strict (Close vs EMA21 vs EMA50) + H1 ADX >= 20 + |H1_C - H1_E21| <= 2.0 ATR_H1 (V4.1 Anti-Chase)
             + M15 ADX >= 20 + DI thuận chiều
             + Nến M15 đóng cửa phá vỡ Donchian(20) của 20 nến trước đó
             + Thân nến >= 0.40 ATR + Volume >= 1.10 * MA20(Volume).
- SL = max(1.50 * ATR, |Close - EMA21|), RR = 3.0R, Trailing Chandelier H1 2.0 ATR từ +1.3R.
- Áp dụng trên USOILm (V4.1 WR ~49%, PF cao OOS) và JP225m (Phiên Á, WR ~47% OOS).
"""

import logging
from typing import Optional

import pandas as pd

from config.settings import BOT_MAGIC_V4_BRK
from config.strategy_matrix import EXIT_BRK_CHANDELIER
from config.symbols import SymbolConfig
from core.mt5_client import AccountState, LiveSymbolQuote
from core.risk_manager import RiskManager
from market.indicators import calculate_adx, calculate_atr
from strategies.base import BaseStrategy, MarketDataBundle, StrategyOrder

logger = logging.getLogger(__name__)


class DonchianBreakoutStrategy(BaseStrategy):
    """Chiến thuật đánh bùng nổ phá vỡ Donchian(20) M15 thuận xu hướng H1."""

    name = "donchian_breakout"
    magic = BOT_MAGIC_V4_BRK
    requires_h4 = False

    def __init__(
        self,
        risk_manager: RiskManager,
        donchian_period: int = 20,
        min_h1_adx: float = 20.0,
        min_m15_adx: float = 20.0,
        min_body_atr: float = 0.40,
        min_vol_ratio: float = 1.10,
        sl_atr_mult: float = 1.50,
        rr_ratio: float = 3.0,
        max_h1_ext_atr: float = 2.0,
    ):
        super().__init__(risk_manager)
        self.donchian_period = donchian_period
        self.min_h1_adx = min_h1_adx
        self.min_m15_adx = min_m15_adx
        self.min_body_atr = min_body_atr
        self.min_vol_ratio = min_vol_ratio
        self.sl_atr_mult = sl_atr_mult
        self.rr_ratio = rr_ratio
        self.max_h1_ext_atr = max_h1_ext_atr

    def needs_h4(self, symbol: str) -> bool:
        """Chỉ tải khung H4 cho Dầu (USOILm); JP225m giữ nguyên không cần H4."""
        return "OIL" in (symbol or "").upper()

    def evaluate(
        self,
        bundle: MarketDataBundle,
        symbol_cfg: SymbolConfig,
        account: AccountState,
        quote: LiveSymbolQuote,
    ) -> Optional[StrategyOrder]:
        df_m15, df_h1 = bundle.df_m15, bundle.df_h1
        if df_m15 is None or df_h1 is None:
            return None
        if len(df_m15) < max(60, self.donchian_period + 2) or len(df_h1) < 60:
            return None

        sym = symbol_cfg.symbol
        sym_u = sym.upper()
        is_oil = "OIL" in sym_u

        h1_buy, h1_sell, h1_c, h1_e21, _ = self.htf_trend(df_h1, strict=True)
        if not (h1_buy or h1_sell):
            return None

        # V4.1 Anti-Chase: Riêng Dầu yêu cầu đồng pha H4 Close vs EMA21 để tránh phá vỡ giả ngược sóng lớn
        if is_oil:
            df_h4 = bundle.df_h4
            if df_h4 is None or len(df_h4) < 60:
                return None
            h4_buy, h4_sell, _, _, _ = self.htf_trend(df_h4, strict=False)
            h1_buy = h1_buy and h4_buy
            h1_sell = h1_sell and h4_sell
            if not (h1_buy or h1_sell):
                return None

        h1_adx = float(calculate_adx(df_h1, 14)[0].iloc[-1])
        if pd.isna(h1_adx) or h1_adx < self.min_h1_adx:
            return None

        # V4.1 Anti-Chase: Chặn breakout muộn khi H1 đã giãn quá xa EMA21 (> 2.0 ATR_H1)
        h1_atr = float(calculate_atr(df_h1, 14).iloc[-1])
        if pd.isna(h1_atr) or h1_atr <= 0 or abs(h1_c - h1_e21) > self.max_h1_ext_atr * h1_atr:
            return None

        e21 = self.last_ema(df_m15["close"], 21)
        atr = float(calculate_atr(df_m15, 14).iloc[-1])
        adx_s, pdi_s, mdi_s = calculate_adx(df_m15, 14)
        adx = float(adx_s.iloc[-1])
        pdi = float(pdi_s.iloc[-1])
        mdi = float(mdi_s.iloc[-1])
        if pd.isna(atr) or atr <= 0 or pd.isna(adx) or adx < self.min_m15_adx:
            return None

        don_hi = float(df_m15["high"].iloc[-(self.donchian_period + 1):-1].max())
        don_lo = float(df_m15["low"].iloc[-(self.donchian_period + 1):-1].min())
        vol_last = float(df_m15["volume"].iloc[-1])
        vol_avg = float(df_m15["volume"].iloc[-self.donchian_period:].mean())
        if pd.isna(vol_avg) or vol_avg <= 0 or vol_last < self.min_vol_ratio * vol_avg:
            return None

        b = self.last_bar(df_m15)
        direction: Optional[str] = None
        if h1_buy and (pdi > mdi) and (b.c > don_hi) and ((b.c - b.o) >= self.min_body_atr * atr):
            direction = "BUY"
            sl_dist = max(self.sl_atr_mult * atr, b.c - e21)
        elif h1_sell and (mdi > pdi) and (b.c < don_lo) and ((b.o - b.c) >= self.min_body_atr * atr):
            direction = "SELL"
            sl_dist = max(self.sl_atr_mult * atr, e21 - b.c)
        else:
            return None

        if sl_dist < symbol_cfg.min_sl_points or sl_dist > symbol_cfg.max_sl_points:
            logger.info(
                f"🚫 [{sym}] [donchian_breakout] SL {sl_dist:.3f} ngoài ngưỡng "
                f"[{symbol_cfg.min_sl_points:.2f}, {symbol_cfg.max_sl_points:.2f}]"
            )
            return None

        entry_price = quote.ask if direction == "BUY" else quote.bid
        slip_err = self.check_live_slippage(direction, entry_price, b.c, atr)
        if slip_err:
            logger.info(f"🚫 [{sym}] [donchian_breakout] {slip_err}")
            return None

        sym_tag = "OIL" if "OIL" in sym_u else ("JP225" if "JP225" in sym_u else sym_u[:5])
        comment = f"V4_{sym_tag}_BRK"
        vol_ratio = vol_last / vol_avg

        reasons = (
            f"Plugin: DonchianBreakout ({comment})",
            f"H1 Strict {direction} | H1_ADX={h1_adx:.1f} | M15_ADX={adx:.1f}",
            f"Phá vỡ Donchian({self.donchian_period}) {'High' if direction == 'BUY' else 'Low'} | Vol={vol_ratio:.2f}x",
            f"SL={sl_dist:.3f} | RR=1:{self.rr_ratio:.1f} | Trail Chandelier 2.0 ATR_H1 (>=1.3R)",
        )
        return self.build_order(
            symbol_cfg=symbol_cfg,
            account=account,
            quote=quote,
            direction=direction,
            order_type=direction,
            entry_price=entry_price,
            sl_dist=sl_dist,
            rr_ratio=self.rr_ratio,
            comment=comment,
            bar_ts=bundle.bar_ts,
            exit_policy=EXIT_BRK_CHANDELIER,
            reasons=reasons,
            ttl_minutes=0.0,
        )
