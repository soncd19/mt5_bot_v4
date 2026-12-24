# -*- coding: utf-8 -*-
"""
mt5_bot_v4/strategies/pullback_market.py

Plugin 1 — PullbackMarketStrategy (Magic 202611):
Kế thừa trực tiếp lõi V3 đã kiểm chứng OOS bền vững trên Vàng (XAUUSDm) và Bitcoin (BTCUSDm):
- XAUUSDm: H4 Close vs EMA21 + H1 FastFlip (Close > E21 & E50, E9 > E21) + M15 Pullback ADX >= 18
           + Lực đóng cửa nến IBS >= 0.70 (V4.3) -> Market, SL [5.0, 13.0], TP 2.0R, Hold-to-TP.
- BTCUSDm: H4 Strict + H1 Strict + DI thuận chiều + M15 Pullback (ADX >= 18) hoặc 1-Way EMA9 (ADX >= 25) -> Market,
           SL kẹp max 650 (<$150) / 800, reject > max_sl + 550, TP 3.5R, Chandelier H1 2.2 ATR từ +1.2R.
"""

import logging
from typing import Optional

import pandas as pd

from config.settings import BOT_MAGIC_V4_PB
from config.strategy_matrix import EXIT_BTC_CHANDELIER, EXIT_HOLD_TO_TP, EXIT_OIL_BE_1R
from config.symbols import SymbolConfig
from core.mt5_client import AccountState, LiveSymbolQuote
from market.indicators import calculate_adx, calculate_atr
from strategies.base import BaseStrategy, MarketDataBundle, StrategyOrder

logger = logging.getLogger(__name__)


class PullbackMarketStrategy(BaseStrategy):
    """Chiến thuật vào lệnh Market khi giá hồi về EMA21 (hoặc EMA9 1 chiều trên BTC)."""

    name = "pullback_market"
    magic = BOT_MAGIC_V4_PB
    requires_h4 = True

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
        is_btc = "BTC" in sym_u
        is_oil = "OIL" in sym_u
        is_xau = "XAU" in sym_u
        h4_strict = is_btc or ("ETH" in sym_u)

        h4_buy, h4_sell, _, _, _ = self.htf_trend(df_h4, strict=h4_strict)
        if is_xau:
            # V4.3: H1 FastFlip trên XAU giúp bắt nhịp đảo chiều chữ V sớm hơn (không trễ 10-15h chờ E21 cắt E50)
            h1_c = float(df_h1["close"].iloc[-1])
            h1_e9 = self.last_ema(df_h1["close"], 9)
            h1_e21 = self.last_ema(df_h1["close"], 21)
            h1_e50 = self.last_ema(df_h1["close"], 50)
            h1_buy = (h1_c > h1_e21) and (h1_c > h1_e50) and (h1_e9 > h1_e21)
            h1_sell = (h1_c < h1_e21) and (h1_c < h1_e50) and (h1_e9 < h1_e21)
        else:
            h1_buy, h1_sell, h1_c, h1_e21, _ = self.htf_trend(df_h1, strict=True)
        if not ((h4_buy and h1_buy) or (h4_sell and h1_sell)):
            return None

        if is_oil:
            h1_atr = float(calculate_atr(df_h1, 14).iloc[-1])
            if pd.isna(h1_atr) or h1_atr <= 0 or abs(h1_c - h1_e21) > 2.0 * h1_atr:
                return None

        e9 = self.last_ema(df_m15["close"], 9)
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

        use_di = not is_xau
        di_buy = (pdi > mdi) if use_di else True
        di_sell = (mdi > pdi) if use_di else True
        b = self.last_bar(df_m15)

        direction: Optional[str] = None
        setup_tag = "PB"
        sl_raw = 0.0
        sl_mult = 1.80 if is_oil else 1.40
        bar_rng = max(1e-9, b.h - b.l)
        ibs_val = 0.0

        if h4_buy and h1_buy and di_buy and self.is_pullback_confirmation("BUY", b, e21, e50, atr):
            ibs_val = (b.c - b.l) / bar_rng
            if is_xau and ibs_val < 0.70:
                logger.info(
                    f"🚫 [{sym}] [pullback_market] V4.3 Nến BUY đóng cửa yếu (IBS={ibs_val * 100:.0f}% < 70%)"
                )
                return None
            direction = "BUY"
            sl_raw = max(sl_mult * atr, self.pullback_struct_sl("BUY", b, b.c, atr))
        elif h4_sell and h1_sell and di_sell and self.is_pullback_confirmation("SELL", b, e21, e50, atr):
            ibs_val = (b.h - b.c) / bar_rng
            if is_xau and ibs_val < 0.70:
                logger.info(
                    f"🚫 [{sym}] [pullback_market] V4.3 Nến SELL đóng cửa yếu (IBS={ibs_val * 100:.0f}% < 70%)"
                )
                return None
            direction = "SELL"
            sl_raw = max(sl_mult * atr, self.pullback_struct_sl("SELL", b, b.c, atr))
        elif is_btc and adx >= 25.0:
            # Sóng 1 chiều mạnh trên BTC: hồi nông EMA9
            if (
                h4_buy and h1_buy and (pdi > mdi)
                and (e9 > e21 > e50)
                and (b.l <= e9 + 0.15 * atr)
                and (b.c > e9) and (b.c > b.o)
                and ((b.c - b.o) >= 0.35 * atr)
            ):
                direction = "BUY"
                setup_tag = "E9"
                sl_raw = max(1.40 * atr, b.c - e21)
            elif (
                h4_sell and h1_sell and (mdi > pdi)
                and (e9 < e21 < e50)
                and (b.h >= e9 - 0.15 * atr)
                and (b.c < e9) and (b.c < b.o)
                and ((b.o - b.c) >= 0.35 * atr)
            ):
                direction = "SELL"
                setup_tag = "E9"
                sl_raw = max(1.40 * atr, e21 - b.c)

        if direction is None:
            return None

        if is_btc:
            max_sl_eff = 650.0 if account.balance < 150.0 else symbol_cfg.max_sl_points
            if sl_raw < symbol_cfg.min_sl_points or sl_raw > (max_sl_eff + 550.0):
                logger.info(
                    f"🚫 [{sym}] [pullback_market] SL BTC {sl_raw:.1f} ngoài ngưỡng "
                    f"[{symbol_cfg.min_sl_points:.0f}, {max_sl_eff + 550.0:.0f}]"
                )
                return None
            sl_dist = min(sl_raw, max_sl_eff)
            rr = 3.5
            policy = EXIT_BTC_CHANDELIER
            comment = f"V4_BTC_{setup_tag}"
        else:
            if sl_raw < symbol_cfg.min_sl_points or sl_raw > symbol_cfg.max_sl_points:
                logger.info(
                    f"🚫 [{sym}] [pullback_market] SL {sl_raw:.3f} ngoài ngưỡng "
                    f"[{symbol_cfg.min_sl_points:.2f}, {symbol_cfg.max_sl_points:.2f}]"
                )
                return None
            sl_dist = sl_raw
            rr = 2.0
            policy = EXIT_OIL_BE_1R if is_oil else EXIT_HOLD_TO_TP
            sym_tag = "OIL" if is_oil else ("XAU" if is_xau else sym_u[:4])
            comment = f"V4_{sym_tag}_PB"

        entry_price = quote.ask if direction == "BUY" else quote.bid
        slip_err = self.check_live_slippage(direction, entry_price, b.c, atr)
        if slip_err:
            logger.info(f"🚫 [{sym}] [pullback_market] {slip_err}")
            return None

        h1_tag = "FastFlip" if is_xau else "Strict"
        ibs_suffix = f", IBS={ibs_val * 100:.0f}%" if is_xau else ""
        reasons = (
            f"Plugin: PullbackMarket ({comment})",
            f"HTF: H4={'Strict' if h4_strict else 'E21'} & H1={h1_tag} thuận {direction}",
            f"M15: ADX={adx:.1f} (+DI={pdi:.1f}/-DI={mdi:.1f}), ATR={atr:.3f}{ibs_suffix}",
            f"Risk: SL={sl_dist:.3f}, RR=1:{rr:.1f}, Exit={policy.mode}",
        )
        return self.build_order(
            symbol_cfg=symbol_cfg,
            account=account,
            quote=quote,
            direction=direction,
            order_type=direction,
            entry_price=entry_price,
            sl_dist=sl_dist,
            rr_ratio=rr,
            comment=comment,
            bar_ts=bundle.bar_ts,
            exit_policy=policy,
            reasons=reasons,
            ttl_minutes=0.0,
        )
