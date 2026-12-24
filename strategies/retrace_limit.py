# -*- coding: utf-8 -*-
"""
mt5_bot_v4/strategies/retrace_limit.py

Plugin 2 — RetraceLimitStrategy (Magic 202612):
Săn Pullback xác nhận trên M15 và ĐẶT LỆNH CHỜ LIMIT hồi lại thân nến (TTL 30 phút = 2 nến M15):
- Khắc phục chi phí spread/slippage trên Dầu (USOILm) & Ethereum (ETHUSDm), nâng RR lên 2.5R.
- USOILm : H4 Close vs EMA21 + H1 Strict + H1 ADX >= 20 + |H1_C - E21| <= 2.0 ATR_H1 + M15 ADX >= 20 + DI align
           + |M15_C - E21| <= 2.2 ATR_M15 (V4.1 Anti-Chase) + V4.3 hồi nông 25% LIMIT & sàn SL cứng >= 0.30 -> TP 2.5R, BE >= +1.0R.
- ETHUSDm: H4 Strict + H1 Strict + |H1_C - E21| <= 2.0 ATR_H1 (V4.3 Anti-Chase) + M15 ADX >= 18 + DI align -> 40% LIMIT (SL >= 7.0), TP 2.5R, Hold-to-TP (rủi ro 0.10L ~$1.4-$4.5).
"""

import logging
from typing import Optional

import pandas as pd

from config.settings import BOT_MAGIC_V4_LIM
from config.strategy_matrix import EXIT_HOLD_TO_TP, EXIT_OIL_BE_1R
from config.symbols import SymbolConfig
from core.mt5_client import AccountState, LiveSymbolQuote
from core.risk_manager import RiskManager
from market.indicators import calculate_adx, calculate_atr
from strategies.base import BaseStrategy, MarketDataBundle, StrategyOrder

logger = logging.getLogger(__name__)


class RetraceLimitStrategy(BaseStrategy):
    """Chiến thuật đặt lệnh chờ LIMIT hồi 40% thân nến xác nhận Pullback (TTL 30 phút)."""

    name = "retrace_limit"
    magic = BOT_MAGIC_V4_LIM
    requires_h4 = True

    def __init__(
        self,
        risk_manager: RiskManager,
        retrace_ratio: float = 0.40,
        oil_retrace_ratio: float = 0.25,
        ttl_minutes: float = 30.0,
        rr_ratio: float = 2.5,
    ):
        super().__init__(risk_manager)
        self.retrace_ratio = retrace_ratio
        self.oil_retrace_ratio = oil_retrace_ratio
        self.ttl_minutes = ttl_minutes
        self.rr_ratio = rr_ratio

    def evaluate(
        self,
        bundle: MarketDataBundle,
        symbol_cfg: SymbolConfig,
        account: AccountState,
        quote: LiveSymbolQuote,
    ) -> Optional[StrategyOrder]:
        df_m15, df_h1, df_h4 = bundle.df_m15, bundle.df_h1, bundle.df_h4
        if df_m15 is None or df_h1 is None or df_h4 is None:
            return None
        if len(df_m15) < 60 or len(df_h1) < 60 or len(df_h4) < 60:
            return None

        sym = symbol_cfg.symbol
        sym_u = sym.upper()
        is_oil = "OIL" in sym_u
        is_crypto = symbol_cfg.asset_class == "crypto"
        h4_strict = is_crypto

        h4_buy, h4_sell, _, _, _ = self.htf_trend(df_h4, strict=h4_strict)
        h1_buy, h1_sell, h1_c, h1_e21, _ = self.htf_trend(df_h1, strict=True)
        if not ((h4_buy and h1_buy) or (h4_sell and h1_sell)):
            return None

        # V4.3 Anti-Chase đồng bộ cho toàn bộ RetraceLimit (USOILm & ETHUSDm): chặn buy đỉnh / sell đáy khi H1 giãn > 2.0 ATR_H1
        h1_atr = float(calculate_atr(df_h1, 14).iloc[-1])
        if pd.isna(h1_atr) or h1_atr <= 0 or abs(h1_c - h1_e21) > 2.0 * h1_atr:
            return None

        if is_oil:
            # V4.1 Anti-Chase: Yêu cầu H1 thực sự có xu hướng (chặn phiên Á / sideway H1 ADX yếu)
            h1_adx = float(calculate_adx(df_h1, 14)[0].iloc[-1])
            if pd.isna(h1_adx) or h1_adx < 20.0:
                return None

        e21 = self.last_ema(df_m15["close"], 21)
        e50 = self.last_ema(df_m15["close"], 50)
        atr = float(calculate_atr(df_m15, 14).iloc[-1])
        adx_s, pdi_s, mdi_s = calculate_adx(df_m15, 14)
        adx = float(adx_s.iloc[-1])
        pdi = float(pdi_s.iloc[-1])
        mdi = float(mdi_s.iloc[-1])
        if pd.isna(atr) or atr <= 0 or pd.isna(adx):
            return None

        min_adx = 20.0 if is_oil else 18.0
        if adx < min_adx:
            return None

        b = self.last_bar(df_m15)
        # V4.1 Anti-Chase trên Dầu: Chặn nến xả/đẩy quá giãn xa EMA21 M15 (> 2.2 ATR) tránh sell đáy / buy đỉnh
        if is_oil and abs(b.c - e21) > 2.2 * atr:
            logger.info(
                f"🚫 [{sym}] [retrace_limit] V4.1 Anti-Chase: |Close-E21| = {abs(b.c - e21)/atr:.2f} ATR > 2.20 ATR"
            )
            return None

        eff_retrace = self.oil_retrace_ratio if is_oil else self.retrace_ratio
        direction: Optional[str] = None
        if h4_buy and h1_buy and (pdi > mdi) and self.is_pullback_confirmation("BUY", b, e21, e50, atr):
            direction = "BUY"
            limit_ep = b.c - eff_retrace * (b.c - b.o)
            sl_raw = min(b.l, b.l_prev) - 0.25 * atr
            sl_dist = max(1.25 * atr, abs(limit_ep - sl_raw))
        elif h4_sell and h1_sell and (mdi > pdi) and self.is_pullback_confirmation("SELL", b, e21, e50, atr):
            direction = "SELL"
            limit_ep = b.c + eff_retrace * (b.o - b.c)
            sl_raw = max(b.h, b.h_prev) + 0.25 * atr
            sl_dist = max(1.25 * atr, abs(sl_raw - limit_ep))
        else:
            return None

        # V4.3: Riêng USOILm giữ sàn cứng min_sl_points (0.30) tránh SL siêu mỏng < 0.30 và bẫy nhân lot 0.03L
        min_sl_lim = symbol_cfg.min_sl_points if is_oil else (symbol_cfg.min_sl_points * 0.70)
        max_sl_lim = symbol_cfg.max_sl_points
        if sl_dist < min_sl_lim or sl_dist > max_sl_lim:
            logger.info(
                f"🚫 [{sym}] [retrace_limit] SL {sl_dist:.3f} ngoài ngưỡng "
                f"[{min_sl_lim:.3f}, {max_sl_lim:.3f}]"
            )
            return None

        digits = int(getattr(quote, "digits", None) or symbol_cfg.digits or 2)
        ep_r = round(limit_ep, digits)
        stops_dist = getattr(quote, "stops_level", 0) * quote.point
        if direction == "BUY":
            if ep_r >= quote.bid or ep_r >= quote.ask or (stops_dist > 0 and (quote.ask - ep_r) < stops_dist):
                logger.info(
                    f"🚫 [{sym}] [retrace_limit] Giá BUY LIMIT {ep_r} không thấp hơn thị trường "
                    f"(Bid={quote.bid}, Ask={quote.ask})"
                )
                return None
        else:
            if ep_r <= quote.ask or ep_r <= quote.bid or (stops_dist > 0 and (ep_r - quote.bid) < stops_dist):
                logger.info(
                    f"🚫 [{sym}] [retrace_limit] Giá SELL LIMIT {ep_r} không cao hơn thị trường "
                    f"(Bid={quote.bid}, Ask={quote.ask})"
                )
                return None

        policy = EXIT_OIL_BE_1R if is_oil else EXIT_HOLD_TO_TP
        sym_tag = "OIL" if is_oil else ("ETH" if "ETH" in sym_u else sym_u[:4])
        comment = f"V4_{sym_tag}_LIM"
        order_type = "BUY_LIMIT" if direction == "BUY" else "SELL_LIMIT"

        reasons = (
            f"Plugin: RetraceLimit ({comment})",
            f"HTF: H4={'Strict' if h4_strict else 'E21'} & H1 Strict thuận {direction}",
            f"M15: ADX={adx:.1f} (+DI={pdi:.1f}/-DI={mdi:.1f}), hồi {int(eff_retrace * 100)}% thân nến",
            f"LIMIT @ {ep_r:.{digits}f} | TTL={self.ttl_minutes:.0f}p | SL={sl_dist:.3f} | RR=1:{self.rr_ratio:.1f}",
        )
        return self.build_order(
            symbol_cfg=symbol_cfg,
            account=account,
            quote=quote,
            direction=direction,
            order_type=order_type,
            entry_price=ep_r,
            sl_dist=sl_dist,
            rr_ratio=self.rr_ratio,
            comment=comment,
            bar_ts=bundle.bar_ts,
            exit_policy=policy,
            reasons=reasons,
            ttl_minutes=self.ttl_minutes,
        )
