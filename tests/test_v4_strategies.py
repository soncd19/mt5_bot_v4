# -*- coding: utf-8 -*-
"""
Kiểm thử toàn bộ 3 Strategy Plugins V4:
- PullbackMarketStrategy (XAUUSDm, BTCUSDm PB + E9 + small-balance clamp)
- RetraceLimitStrategy (USOILm + H1 extension + pre-flight, ETHUSDm 0.10L)
- DonchianBreakoutStrategy (JP225m 3.00L không cần H4, USOILm, lọc volume & slippage)
"""

import os
import sys
import unittest

import numpy as np
import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from config.settings import BOT_MAGIC_V4_BRK, BOT_MAGIC_V4_LIM, BOT_MAGIC_V4_PB, DEFAULT_SETTINGS
from config.strategy_matrix import EXIT_BRK_CHANDELIER, EXIT_BTC_CHANDELIER, EXIT_HOLD_TO_TP, EXIT_OIL_BE_1R
from config.symbols import get_symbol_config
from core.mt5_client import AccountState, LiveSymbolQuote
from core.risk_manager import RiskManager
from market.indicators import calculate_adx, calculate_atr, calculate_ema
from strategies.base import MarketDataBundle
from strategies.donchian_breakout import DonchianBreakoutStrategy
from strategies.pullback_market import PullbackMarketStrategy
from strategies.retrace_limit import RetraceLimitStrategy


def _make_trend_df(
    n: int = 100,
    start: float = 100.0,
    step: float = 1.0,
    spread_hl: float = 1.2,
    vol: float = 1000.0,
    freq: str = "15min",
) -> pd.DataFrame:
    idx = pd.date_range("2026-12-08 00:00:00", periods=n, freq=freq)
    closes = np.array([start + i * step for i in range(n)], dtype=float)
    opens = closes - step * 0.5
    highs = np.maximum(opens, closes) + spread_hl * 0.5
    lows = np.minimum(opens, closes) - spread_hl * 0.5
    return pd.DataFrame(
        {"open": opens, "high": highs, "low": lows, "close": closes, "volume": np.full(n, vol)},
        index=idx,
    )


def _patch_pullback_last_bar(df: pd.DataFrame, direction: str = "BUY", body_atr_mult: float = 0.8) -> pd.DataFrame:
    """Điều chỉnh 2 cây nến cuối của chuỗi có xu hướng mạnh để tạo mẫu Pullback EMA21 chuẩn xác."""
    df = df.copy()
    e21 = float(calculate_ema(df["close"], 21).iloc[-2])
    atr = float(calculate_atr(df, 14).iloc[-2])
    if direction == "BUY":
        # Nến -2 chọc sát về EMA21
        df.iloc[-2, df.columns.get_loc("low")] = e21 - 0.10 * atr
        df.iloc[-2, df.columns.get_loc("high")] = e21 + 0.50 * atr
        df.iloc[-2, df.columns.get_loc("close")] = e21 + 0.30 * atr
        df.iloc[-2, df.columns.get_loc("open")] = e21 + 0.40 * atr
        # Nến -1 bứt phá đóng cửa > EMA21 và > high[-2]
        o_last = e21 + 0.10 * atr
        c_last = e21 + (0.60 + body_atr_mult) * atr
        df.iloc[-1, df.columns.get_loc("open")] = o_last
        df.iloc[-1, df.columns.get_loc("low")] = e21
        df.iloc[-1, df.columns.get_loc("close")] = c_last
        df.iloc[-1, df.columns.get_loc("high")] = c_last + 0.10 * atr
    else:
        df.iloc[-2, df.columns.get_loc("high")] = e21 + 0.10 * atr
        df.iloc[-2, df.columns.get_loc("low")] = e21 - 0.50 * atr
        df.iloc[-2, df.columns.get_loc("close")] = e21 - 0.30 * atr
        df.iloc[-2, df.columns.get_loc("open")] = e21 - 0.40 * atr
        o_last = e21 - 0.10 * atr
        c_last = e21 - (0.60 + body_atr_mult) * atr
        df.iloc[-1, df.columns.get_loc("open")] = o_last
        df.iloc[-1, df.columns.get_loc("high")] = e21
        df.iloc[-1, df.columns.get_loc("close")] = c_last
        df.iloc[-1, df.columns.get_loc("low")] = c_last - 0.10 * atr
    return df


class TestV4Strategies(unittest.TestCase):
    def setUp(self):
        self.rm = RiskManager(settings=dict(DEFAULT_SETTINGS), state_file=None)
        self.acc_small = AccountState(
            login=123456, balance=70.0, equity=70.0, margin=0.0, free_margin=65.0, profit=0.0,
        )
        self.acc_mid = AccountState(
            login=123456, balance=300.0, equity=300.0, margin=0.0, free_margin=280.0, profit=0.0,
        )

    def test_xau_pullback_market_approves(self):
        strat = PullbackMarketStrategy(self.rm)
        df_h4 = _make_trend_df(100, start=2500.0, step=4.0, spread_hl=8.0, freq="4h")
        df_h1 = _make_trend_df(100, start=2600.0, step=2.5, spread_hl=6.0, freq="1h")
        df_m15 = _patch_pullback_last_bar(_make_trend_df(100, start=2700.0, step=2.0, spread_hl=4.5), "BUY")
        last_c = float(df_m15["close"].iloc[-1])

        quote = LiveSymbolQuote(
            symbol="XAUUSDm", bid=last_c, ask=last_c + 0.20, spread_points=20.0,
            digits=3, point=0.001, tick_size=0.001, tick_value=0.1,
            min_lot=0.01, max_lot=100.0, lot_step=0.01,
        )
        bundle = MarketDataBundle("XAUUSDm", str(df_m15.index[-1]), df_m15, df_h1, df_h4)
        order = strat.evaluate(bundle, get_symbol_config("XAUUSDm"), self.acc_small, quote)

        self.assertIsNotNone(order)
        self.assertEqual(order.direction, "BUY")
        self.assertEqual(order.order_type, "BUY")
        self.assertEqual(order.magic, BOT_MAGIC_V4_PB)
        self.assertEqual(order.rr_ratio, 2.0)
        self.assertEqual(order.lot, 0.01)
        self.assertEqual(order.exit_policy, EXIT_HOLD_TO_TP)
        self.assertEqual(order.comment, "V4_XAU_PB")

    def test_btc_e9_continuation_and_small_balance_sl_clamp(self):
        strat = PullbackMarketStrategy(self.rm)
        df_h4 = _make_trend_df(100, start=75000.0, step=180.0, spread_hl=400.0, freq="4h")
        df_h1 = _make_trend_df(100, start=80000.0, step=120.0, spread_hl=300.0, freq="1h")
        df_m15 = _make_trend_df(100, start=85000.0, step=110.0, spread_hl=260.0)

        # Tạo nến hồi nông chạm EMA9 (KHÔNG chạm EMA21) -> phải kích hoạt nhánh V4_BTC_E9
        e9 = float(calculate_ema(df_m15["close"], 9).iloc[-2])
        atr = float(calculate_atr(df_m15, 14).iloc[-2])
        # Kéo nến -2 cao hơn EMA21 để không bị hiểu nhầm là pullback EMA21
        df_m15.iloc[-2, df_m15.columns.get_loc("low")] = e9 + 0.50 * atr
        df_m15.iloc[-1, df_m15.columns.get_loc("low")] = e9
        df_m15.iloc[-1, df_m15.columns.get_loc("open")] = e9 + 0.20 * atr
        df_m15.iloc[-1, df_m15.columns.get_loc("close")] = e9 + 1.00 * atr
        df_m15.iloc[-1, df_m15.columns.get_loc("high")] = e9 + 1.10 * atr

        last_c = float(df_m15["close"].iloc[-1])
        quote = LiveSymbolQuote(
            symbol="BTCUSDm", bid=last_c, ask=last_c + 6.4, spread_points=640.0,
            digits=2, point=0.01, tick_size=0.01, tick_value=0.01,
            min_lot=0.01, max_lot=10.0, lot_step=0.01,
        )
        bundle = MarketDataBundle("BTCUSDm", str(df_m15.index[-1]), df_m15, df_h1, df_h4)
        order = strat.evaluate(bundle, get_symbol_config("BTCUSDm"), self.acc_small, quote)

        self.assertIsNotNone(order)
        self.assertEqual(order.comment, "V4_BTC_E9")
        self.assertEqual(order.rr_ratio, 3.5)
        self.assertEqual(order.exit_policy, EXIT_BTC_CHANDELIER)
        # Tài khoản < $150 luôn kẹp SL <= 650 pts -> Risk <= $6.50
        self.assertLessEqual(abs(order.price - order.sl), 650.01)
        self.assertLessEqual(order.risk_usd, 6.51)

    def test_usoil_retrace_limit_and_h1_extension_filter(self):
        strat = RetraceLimitStrategy(self.rm, retrace_ratio=0.40, ttl_minutes=30.0, rr_ratio=2.5)
        df_h4 = _make_trend_df(100, start=60.0, step=0.20, spread_hl=0.60, freq="4h")
        df_h1 = _make_trend_df(100, start=70.0, step=0.05, spread_hl=0.40, freq="1h")
        df_m15 = _patch_pullback_last_bar(_make_trend_df(100, start=72.0, step=0.08, spread_hl=0.25), "BUY", body_atr_mult=0.9)
        last_c = float(df_m15["close"].iloc[-1])

        quote = LiveSymbolQuote(
            symbol="USOILm", bid=last_c, ask=last_c + 0.014, spread_points=14.0,
            digits=3, point=0.001, tick_size=0.001, tick_value=1.0,
            min_lot=0.01, max_lot=10.0, lot_step=0.01,
        )
        bundle = MarketDataBundle("USOILm", str(df_m15.index[-1]), df_m15, df_h1, df_h4)
        order = strat.evaluate(bundle, get_symbol_config("USOILm"), self.acc_small, quote)

        self.assertIsNotNone(order)
        self.assertEqual(order.order_type, "BUY_LIMIT")
        self.assertEqual(order.magic, BOT_MAGIC_V4_LIM)
        self.assertEqual(order.ttl_minutes, 30.0)
        self.assertEqual(order.rr_ratio, 2.5)
        self.assertEqual(order.exit_policy, EXIT_OIL_BE_1R)
        self.assertLess(order.price, quote.bid)

        # Kiểm tra bộ lọc giãn H1 (> 2.0 ATR_H1) chặn lệnh
        df_h1_ext = df_h1.copy()
        df_h1_ext.iloc[-1, df_h1_ext.columns.get_loc("close")] += 5.0
        bad_bundle = MarketDataBundle("USOILm", str(df_m15.index[-1]), df_m15, df_h1_ext, df_h4)
        self.assertIsNone(strat.evaluate(bad_bundle, get_symbol_config("USOILm"), self.acc_small, quote))

        # V4.1 Anti-Chase: Chặn USOILm khi M15 đã xả/đẩy quá giãn xa EMA21 (> 2.2 ATR)
        df_m15_ext = df_m15.copy()
        atr_m15 = float(calculate_atr(df_m15_ext, 14).iloc[-1])
        df_m15_ext.iloc[-1, df_m15_ext.columns.get_loc("close")] += 2.5 * atr_m15
        df_m15_ext.iloc[-1, df_m15_ext.columns.get_loc("high")] += 2.6 * atr_m15
        ext_c = float(df_m15_ext["close"].iloc[-1])
        ext_q = LiveSymbolQuote(
            symbol="USOILm", bid=ext_c, ask=ext_c + 0.014, spread_points=14.0,
            tick_size=0.001, tick_value=1.0, min_lot=0.01, max_lot=10.0, lot_step=0.01, digits=3, point=0.001,
        )
        self.assertIsNone(
            strat.evaluate(MarketDataBundle("USOILm", str(df_m15_ext.index[-1]), df_m15_ext, df_h1, df_h4),
                           get_symbol_config("USOILm"), self.acc_small, ext_q)
        )

        # V4.1 Anti-Chase: Chặn USOILm khi H1 đi ngang (H1 ADX < 20)
        df_h1_flat = df_h1.copy()
        base = float(df_h1_flat["close"].iloc[45])
        for k in range(46, len(df_h1_flat)):
            up = (k % 2 == 0)
            df_h1_flat.iloc[k, df_h1_flat.columns.get_loc("open")] = base
            df_h1_flat.iloc[k, df_h1_flat.columns.get_loc("close")] = base + (0.05 if up else -0.04)
            df_h1_flat.iloc[k, df_h1_flat.columns.get_loc("high")] = base + (0.45 if up else 0.30)
            df_h1_flat.iloc[k, df_h1_flat.columns.get_loc("low")] = base - (0.30 if up else 0.45)
        df_h1_flat.iloc[-1, df_h1_flat.columns.get_loc("close")] = float(calculate_ema(df_h1_flat["close"], 21).iloc[-1]) + 0.15
        self.assertLess(float(calculate_adx(df_h1_flat, 14)[0].iloc[-1]), 20.0)
        self.assertIsNone(
            strat.evaluate(MarketDataBundle("USOILm", str(df_m15.index[-1]), df_m15, df_h1_flat, df_h4),
                           get_symbol_config("USOILm"), self.acc_small, quote)
        )

        # Kiểm tra pre-flight từ chối nếu Bid đã tụt dưới giá Limit
        low_quote = LiveSymbolQuote(
            symbol="USOILm", bid=order.price - 0.05, ask=order.price - 0.036, spread_points=14.0,
            digits=3, point=0.001, tick_size=0.001, tick_value=1.0,
            min_lot=0.01, max_lot=10.0, lot_step=0.01,
        )
        self.assertIsNone(strat.evaluate(bundle, get_symbol_config("USOILm"), self.acc_small, low_quote))

    def test_eth_retrace_limit_min_lot_0_10(self):
        strat = RetraceLimitStrategy(self.rm)
        df_h4 = _make_trend_df(100, start=2100.0, step=8.0, spread_hl=20.0, freq="4h")
        # H1 tăng đều chưa giãn quá 2.0 ATR_H1 (step=3.0, spread_hl=22.0 -> |C-E21| ~ 30 <= 2.0*23)
        df_h1 = _make_trend_df(100, start=2300.0, step=3.0, spread_hl=22.0, freq="1h")
        df_m15 = _patch_pullback_last_bar(_make_trend_df(100, start=2400.0, step=3.0, spread_hl=10.0), "BUY", body_atr_mult=0.9)
        last_c = float(df_m15["close"].iloc[-1])

        quote = LiveSymbolQuote(
            symbol="ETHUSDm", bid=last_c, ask=last_c + 1.0, spread_points=100.0,
            digits=2, point=0.01, tick_size=0.01, tick_value=0.01,
            min_lot=0.10, max_lot=100.0, lot_step=0.01,
        )
        bundle = MarketDataBundle("ETHUSDm", str(df_m15.index[-1]), df_m15, df_h1, df_h4)
        order = strat.evaluate(bundle, get_symbol_config("ETHUSDm"), self.acc_small, quote)

        self.assertIsNotNone(order)
        self.assertEqual(order.lot, 0.10)
        self.assertEqual(order.order_type, "BUY_LIMIT")
        self.assertEqual(order.exit_policy, EXIT_HOLD_TO_TP)
        self.assertEqual(order.comment, "V4_ETH_LIM")
        self.assertLessEqual(order.risk_usd, 5.0)

        # V4.3 Anti-Chase trên ETHUSDm: chặn buy đỉnh khi H1 đã giãn > 2.0 ATR_H1
        df_h1_stretched = df_h1.copy()
        df_h1_stretched.iloc[-1, df_h1_stretched.columns.get_loc("close")] += 80.0
        self.assertIsNone(
            strat.evaluate(MarketDataBundle("ETHUSDm", str(df_m15.index[-1]), df_m15, df_h1_stretched, df_h4),
                           get_symbol_config("ETHUSDm"), self.acc_small, quote)
        )

        # V4.3: Chặn ETHUSDm khi H1 đi ngang (H1 ADX < 20)
        df_h1_flat = df_h1.copy()
        base_eth = float(df_h1_flat["close"].iloc[45])
        for k in range(46, len(df_h1_flat)):
            up = (k % 2 == 0)
            df_h1_flat.iloc[k, df_h1_flat.columns.get_loc("open")] = base_eth
            df_h1_flat.iloc[k, df_h1_flat.columns.get_loc("close")] = base_eth + (2.0 if up else -1.5)
            df_h1_flat.iloc[k, df_h1_flat.columns.get_loc("high")] = base_eth + (18.0 if up else 12.0)
            df_h1_flat.iloc[k, df_h1_flat.columns.get_loc("low")] = base_eth - (12.0 if up else 18.0)
        df_h1_flat.iloc[-1, df_h1_flat.columns.get_loc("close")] = float(calculate_ema(df_h1_flat["close"], 21).iloc[-1]) + 5.0
        self.assertLess(float(calculate_adx(df_h1_flat, 14)[0].iloc[-1]), 20.0)
        self.assertIsNone(
            strat.evaluate(MarketDataBundle("ETHUSDm", str(df_m15.index[-1]), df_m15, df_h1_flat, df_h4),
                           get_symbol_config("ETHUSDm"), self.acc_small, quote)
        )

    def test_jp225_donchian_breakout_without_h4_and_filters(self):
        strat = DonchianBreakoutStrategy(self.rm)
        # H1 tăng đều nhưng chưa giãn quá 2.0 ATR_H1 (step=20, spread_hl=220 -> |C-E21| ~ 200 <= 2.0*220)
        df_h1 = _make_trend_df(100, start=38000.0, step=20.0, spread_hl=220.0, freq="1h")
        df_m15 = _make_trend_df(100, start=40000.0, step=15.0, spread_hl=50.0, vol=1000.0)
        # Bơm nến phá vỡ Donchian(20) + volume surge 1.6x
        don_hi = float(df_m15["high"].iloc[-21:-1].max())
        atr = float(calculate_atr(df_m15, 14).iloc[-2])
        df_m15.iloc[-1, df_m15.columns.get_loc("open")] = don_hi - 0.10 * atr
        df_m15.iloc[-1, df_m15.columns.get_loc("close")] = don_hi + 0.80 * atr
        df_m15.iloc[-1, df_m15.columns.get_loc("high")] = don_hi + 0.90 * atr
        df_m15.iloc[-1, df_m15.columns.get_loc("volume")] = 1600.0

        last_c = float(df_m15["close"].iloc[-1])
        quote = LiveSymbolQuote(
            symbol="JP225m", bid=last_c, ask=last_c + 6.2, spread_points=62.0,
            digits=1, point=0.1, tick_size=0.1, tick_value=0.0006204,
            min_lot=3.00, max_lot=100.0, lot_step=0.01,
        )
        # Truyền df_h4=None để xác nhận JP225 Donchian KHÔNG phụ thuộc H4
        self.assertFalse(strat.needs_h4("JP225m"))
        self.assertTrue(strat.needs_h4("USOILm"))
        bundle = MarketDataBundle("JP225m", str(df_m15.index[-1]), df_m15, df_h1, df_h4=None)
        order = strat.evaluate(bundle, get_symbol_config("JP225m"), self.acc_small, quote)

        self.assertIsNotNone(order)
        self.assertEqual(order.direction, "BUY")
        self.assertEqual(order.order_type, "BUY")
        self.assertEqual(order.lot, 3.00)
        self.assertEqual(order.magic, BOT_MAGIC_V4_BRK)
        self.assertEqual(order.rr_ratio, 3.0)
        self.assertEqual(order.exit_policy, EXIT_BRK_CHANDELIER)
        self.assertEqual(order.comment, "V4_JP225_BRK")

        # V4.1 Anti-Chase: Chặn Breakout khi H1 đã giãn quá xa EMA21 (> 2.0 ATR_H1)
        df_h1_stretched = df_h1.copy()
        df_h1_stretched.iloc[-1, df_h1_stretched.columns.get_loc("close")] += 800.0
        self.assertIsNone(
            strat.evaluate(MarketDataBundle("JP225m", str(df_m15.index[-1]), df_m15, df_h1_stretched, None),
                           get_symbol_config("JP225m"), self.acc_small, quote)
        )

        # V4.1 Anti-Chase: Riêng USOILm Donchian phải đồng pha H4 (chặn BUY khi H4 giảm)
        oil_h1 = _make_trend_df(100, start=70.0, step=0.05, spread_hl=0.45, freq="1h")
        oil_m15 = _make_trend_df(100, start=75.0, step=0.06, spread_hl=0.22, vol=1000.0)
        oil_don_hi = float(oil_m15["high"].iloc[-21:-1].max())
        oil_atr = float(calculate_atr(oil_m15, 14).iloc[-2])
        oil_m15.iloc[-1, oil_m15.columns.get_loc("open")] = oil_don_hi - 0.05 * oil_atr
        oil_m15.iloc[-1, oil_m15.columns.get_loc("close")] = oil_don_hi + 0.80 * oil_atr
        oil_m15.iloc[-1, oil_m15.columns.get_loc("high")] = oil_don_hi + 0.90 * oil_atr
        oil_m15.iloc[-1, oil_m15.columns.get_loc("volume")] = 1600.0
        oil_c = float(oil_m15["close"].iloc[-1])
        oil_q = LiveSymbolQuote(
            symbol="USOILm", bid=oil_c, ask=oil_c + 0.014, spread_points=14.0,
            digits=3, point=0.001, tick_size=0.001, tick_value=1.0,
            min_lot=0.01, max_lot=10.0, lot_step=0.01,
        )
        oil_h4_down = _make_trend_df(100, start=90.0, step=-0.20, spread_hl=0.60, freq="4h")
        oil_h4_up = _make_trend_df(100, start=60.0, step=0.20, spread_hl=0.60, freq="4h")
        self.assertIsNone(
            strat.evaluate(MarketDataBundle("USOILm", str(oil_m15.index[-1]), oil_m15, oil_h1, oil_h4_down),
                           get_symbol_config("USOILm"), self.acc_small, oil_q)
        )
        oil_order = strat.evaluate(
            MarketDataBundle("USOILm", str(oil_m15.index[-1]), oil_m15, oil_h1, oil_h4_up),
            get_symbol_config("USOILm"), self.acc_small, oil_q,
        )
        self.assertIsNotNone(oil_order)
        self.assertEqual(oil_order.comment, "V4_OIL_BRK")

        # Từ chối khi volume yếu (< 1.1x)
        df_low_vol = df_m15.copy()
        df_low_vol.iloc[-1, df_low_vol.columns.get_loc("volume")] = 500.0
        self.assertIsNone(
            strat.evaluate(MarketDataBundle("JP225m", str(df_low_vol.index[-1]), df_low_vol, df_h1, None),
                           get_symbol_config("JP225m"), self.acc_small, quote)
        )

        # Từ chối khi trượt giá live > 0.50 ATR
        slip_quote = LiveSymbolQuote(
            symbol="JP225m", bid=last_c + 100.0, ask=last_c + 106.2, spread_points=62.0,
            digits=1, point=0.1, tick_size=0.1, tick_value=0.0006204,
            min_lot=3.00, max_lot=100.0, lot_step=0.01,
        )
        self.assertIsNone(strat.evaluate(bundle, get_symbol_config("JP225m"), self.acc_small, slip_quote))

    def test_v43_xau_fast_h1_flip_and_ibs_candle_quality(self):
        """V4.3: XAUUSDm PB chấp nhận H1 FastFlip (C>E21&E50, E9>E21 dù E21<E50) và chặn nến đóng yếu IBS < 0.70."""
        strat = PullbackMarketStrategy(self.rm)
        df_h4 = _make_trend_df(100, start=2500.0, step=4.0, spread_hl=8.0, freq="4h")
        # Tạo H1 vừa đảo chiều chữ V: 93 cây giảm (kéo E21 < E50), 7 cây cuối tăng bật vượt cả E21 lẫn E50 (E9 > E21 nhưng E21 vẫn < E50)
        idx_h1 = pd.date_range("2026-12-08 00:00:00", periods=100, freq="1h")
        closes_h1 = [3700.0 - i * 1.5 for i in range(93)] + [3560.5 + (k + 1) * 14.0 for k in range(7)]
        df_h1 = pd.DataFrame({
            "open": [c - 1.0 for c in closes_h1],
            "high": [c + 3.0 for c in closes_h1],
            "low": [c - 3.0 for c in closes_h1],
            "close": closes_h1,
            "volume": [1000.0] * 100,
        }, index=idx_h1)
        h1_e9 = float(calculate_ema(df_h1["close"], 9).iloc[-1])
        h1_e21 = float(calculate_ema(df_h1["close"], 21).iloc[-1])
        h1_e50 = float(calculate_ema(df_h1["close"], 50).iloc[-1])
        h1_c = float(df_h1["close"].iloc[-1])
        self.assertGreater(h1_c, h1_e21)
        self.assertGreater(h1_c, h1_e50)
        self.assertGreater(h1_e9, h1_e21)
        self.assertLess(h1_e21, h1_e50)  # Xác nhận chưa đạt H1 Strict nhưng đã đạt V4.3 FastFlip!

        df_m15 = _patch_pullback_last_bar(_make_trend_df(100, start=2700.0, step=2.0, spread_hl=4.5), "BUY")
        last_c = float(df_m15["close"].iloc[-1])
        quote = LiveSymbolQuote(
            symbol="XAUUSDm", bid=last_c, ask=last_c + 0.20, spread_points=20.0,
            digits=3, point=0.001, tick_size=0.001, tick_value=0.1,
            min_lot=0.01, max_lot=100.0, lot_step=0.01,
        )
        # 1. Nến đóng cửa khỏe (IBS ~ 0.93 >= 0.70) + H1 FastFlip -> PHẢI DUYỆT
        order = strat.evaluate(MarketDataBundle("XAUUSDm", str(df_m15.index[-1]), df_m15, df_h1, df_h4),
                               get_symbol_config("XAUUSDm"), self.acc_small, quote)
        self.assertIsNotNone(order)
        self.assertIn("FastFlip", " ".join(order.reasons))
        self.assertIn("IBS=", " ".join(order.reasons))

        # 2. Kéo râu trên cực dài khiến IBS < 0.70 (nến BUY đóng dưới nửa trên) -> PHẢI CHẶN
        df_weak = df_m15.copy()
        bar_l = float(df_weak["low"].iloc[-1])
        bar_c = float(df_weak["close"].iloc[-1])
        df_weak.iloc[-1, df_weak.columns.get_loc("high")] = bar_c + (bar_c - bar_l) * 1.2  # IBS ~ 0.45 < 0.70
        self.assertIsNone(
            strat.evaluate(MarketDataBundle("XAUUSDm", str(df_weak.index[-1]), df_weak, df_h1, df_h4),
                           get_symbol_config("XAUUSDm"), self.acc_small, quote)
        )

    def test_v43_usoil_25pct_retrace_and_hard_min_sl_030(self):
        """V4.3: USOILm LIM hồi nông 25% thân nến (ETH giữ 40%) và khóa sàn SL cứng >= 0.30 (chặn SL mỏng 0.25)."""
        strat = RetraceLimitStrategy(self.rm)
        df_h4 = _make_trend_df(100, start=60.0, step=0.20, spread_hl=0.60, freq="4h")
        df_h1 = _make_trend_df(100, start=70.0, step=0.05, spread_hl=0.40, freq="1h")
        df_m15 = _patch_pullback_last_bar(_make_trend_df(100, start=72.0, step=0.08, spread_hl=0.28), "BUY", body_atr_mult=0.9)
        o_last = float(df_m15["open"].iloc[-1])
        c_last = float(df_m15["close"].iloc[-1])
        expected_25 = round(c_last - 0.25 * (c_last - o_last), 3)

        quote = LiveSymbolQuote(
            symbol="USOILm", bid=c_last, ask=c_last + 0.014, spread_points=14.0,
            digits=3, point=0.001, tick_size=0.001, tick_value=1.0,
            min_lot=0.01, max_lot=10.0, lot_step=0.01,
        )
        order = strat.evaluate(MarketDataBundle("USOILm", str(df_m15.index[-1]), df_m15, df_h1, df_h4),
                               get_symbol_config("USOILm"), self.acc_small, quote)
        self.assertIsNotNone(order)
        self.assertAlmostEqual(order.price, expected_25, places=3)
        self.assertGreaterEqual(order.price - order.sl, 0.30 - 1e-6)
        self.assertIn("25%", " ".join(order.reasons))

        # Biên độ M15 siêu mỏng (SL ~ 0.22 < 0.30) -> V4.3 PHẢI CHẶN (không nhân 0.70 như bản cũ)
        df_thin = _patch_pullback_last_bar(_make_trend_df(100, start=72.0, step=0.03, spread_hl=0.12), "BUY", body_atr_mult=0.6)
        thin_c = float(df_thin["close"].iloc[-1])
        thin_q = LiveSymbolQuote(
            symbol="USOILm", bid=thin_c, ask=thin_c + 0.014, spread_points=14.0,
            digits=3, point=0.001, tick_size=0.001, tick_value=1.0,
            min_lot=0.01, max_lot=10.0, lot_step=0.01,
        )
        self.assertIsNone(
            strat.evaluate(MarketDataBundle("USOILm", str(df_thin.index[-1]), df_thin, df_h1, df_h4),
                           get_symbol_config("USOILm"), self.acc_small, thin_q)
        )


if __name__ == "__main__":
    unittest.main()
