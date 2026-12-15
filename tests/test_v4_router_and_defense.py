# -*- coding: utf-8 -*-
"""
Kiểm thử PortfolioRouter, RiskManager V4, PositionGuardian V4 và NewsFilter V4:
- M15-first short-circuit (0 gọi H1/H4 khi nến cũ hoặc đã xử lý)
- JP225m không bao giờ gọi RPC khung H4
- Thứ tự ưu tiên plugin trên USOILm (retrace_limit trước donchian_breakout)
- RiskManager: min_lot < $150, cụm Crypto <= $8.50, bỏ qua lệnh chờ tay magic=0, vẫn tính vị thế mở tay
- PositionGuardian: đủ 3 ExitPolicy + Pre-News phân tầng
- NewsFilter: cửa sổ -15p/+10p & ánh xạ JP225m / USOILm chính xác
"""

import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from config.settings import BOT_MAGIC_V4_BRK, BOT_MAGIC_V4_LIM, DEFAULT_SETTINGS
from config.strategy_matrix import (
    EXIT_BRK_CHANDELIER,
    EXIT_BTC_CHANDELIER,
    EXIT_HOLD_TO_TP,
    EXIT_OIL_BE_1R,
    resolve_exit_policy,
)
from config.symbols import get_symbol_config
from core.mt5_client import AccountState, LiveSymbolQuote, MT5Client, OrderRecord
from core.news_filter import NewsFilter
from core.portfolio_router import PortfolioRouter
from core.position_guardian import PositionGuardian
from core.risk_manager import RiskManager
from strategies.base import MarketDataBundle, StrategyOrder


class TestV4RouterRiskDefense(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.rm = RiskManager(
            settings=dict(DEFAULT_SETTINGS),
            state_file=os.path.join(self.tmp_dir.name, "dd.json"),
        )
        self.acc = AccountState(
            login=123456, balance=70.0, equity=70.0, margin=0.0, free_margin=65.0, profit=0.0,
        )

    def tearDown(self):
        self.tmp_dir.cleanup()

    def _fresh_m15_df(self, now_utc: datetime, delay_minutes: float = 1.0) -> pd.DataFrame:
        last_open = now_utc - timedelta(minutes=15.0 + delay_minutes)
        idx = pd.date_range(end=last_open, periods=80, freq="15min")
        return pd.DataFrame(
            {"open": 100.0, "high": 101.0, "low": 99.0, "close": 100.5, "volume": 500.0},
            index=idx,
        )

    def test_router_m15_first_short_circuit_and_jp225_skips_h4(self):
        router = PortfolioRouter(
            self.rm, ledger_path=os.path.join(self.tmp_dir.name, "ledger.json")
        )
        now_utc = datetime(2026, 12, 9, 12, 16, 0, tzinfo=timezone.utc)
        q_xau = LiveSymbolQuote(
            symbol="XAUUSDm", bid=2700.0, ask=2700.2, spread_points=20.0,
            tick_size=0.001, tick_value=0.1, min_lot=0.01, max_lot=10.0, lot_step=0.01, digits=3, point=0.001,
        )

        # 1) Nến cũ (đóng 5 phút trước > 3p) -> chỉ gọi M15, KHÔNG gọi H1/H4
        mt5_mock = MagicMock(spec=MT5Client)
        stale_df = self._fresh_m15_df(now_utc, delay_minutes=5.0)
        mt5_mock.get_closed_bars.return_value = stale_df
        router.scan_symbol(mt5_mock, get_symbol_config("XAUUSDm"), self.acc, q_xau, now_utc=now_utc)
        called_tfs = [call.args[1] for call in mt5_mock.get_closed_bars.call_args_list]
        self.assertEqual(called_tfs, ["M15"])

        # 2) Nến đã có trong sổ cái -> cũng chỉ gọi M15
        mt5_mock.reset_mock()
        fresh_df = self._fresh_m15_df(now_utc, delay_minutes=1.0)
        router.record_executed_bar("XAUUSDm", str(fresh_df.index[-1]))
        mt5_mock.get_closed_bars.return_value = fresh_df
        router.scan_symbol(mt5_mock, get_symbol_config("XAUUSDm"), self.acc, q_xau, now_utc=now_utc)
        called_tfs = [call.args[1] for call in mt5_mock.get_closed_bars.call_args_list]
        self.assertEqual(called_tfs, ["M15"])

        # 3) JP225m tươi mới -> chỉ gọi M15 + H1, KHÔNG BAO GIỜ gọi H4
        mt5_mock.reset_mock()
        q_jp = LiveSymbolQuote(
            symbol="JP225m", bid=40000.0, ask=40006.2, spread_points=62.0,
            tick_size=0.1, tick_value=0.00062, min_lot=3.0, max_lot=100.0, lot_step=0.01, digits=1, point=0.1,
        )
        mt5_mock.get_closed_bars.return_value = fresh_df
        router.scan_symbol(mt5_mock, get_symbol_config("JP225m"), self.acc, q_jp, now_utc=now_utc)
        called_tfs = [call.args[1] for call in mt5_mock.get_closed_bars.call_args_list]
        self.assertEqual(called_tfs, ["M15", "H1"])

    def test_router_priority_usoil_limit_before_breakout(self):
        router = PortfolioRouter(self.rm, ledger_path=None)
        dummy_lim = StrategyOrder(
            "USOILm", "BUY", "BUY_LIMIT", 0.01, 70.0, 69.5, 71.25, 5.0, 2.5,
            "V4_OIL_LIM", "retrace_limit", BOT_MAGIC_V4_LIM, "M15", "ts1", EXIT_OIL_BE_1R, 30.0,
        )
        dummy_brk = StrategyOrder(
            "USOILm", "BUY", "BUY", 0.01, 70.2, 69.7, 71.7, 5.0, 3.0,
            "V4_OIL_BRK", "donchian_breakout", BOT_MAGIC_V4_BRK, "M15", "ts1", EXIT_BRK_CHANDELIER, 0.0,
        )
        router.plugins["retrace_limit"].evaluate = MagicMock(return_value=dummy_lim)
        router.plugins["donchian_breakout"].evaluate = MagicMock(return_value=dummy_brk)

        q = LiveSymbolQuote(
            symbol="USOILm", bid=70.2, ask=70.214, spread_points=14.0,
            tick_size=0.001, tick_value=1.0, min_lot=0.01, max_lot=10.0, lot_step=0.01, digits=3, point=0.001,
        )
        bundle = MarketDataBundle("USOILm", "ts1", pd.DataFrame(), pd.DataFrame(), pd.DataFrame())
        picked = router.evaluate_bundle(bundle, get_symbol_config("USOILm"), self.acc, q)
        self.assertEqual(picked.strategy_name, "retrace_limit")

        # Khi retrace_limit không có kèo -> fallback sang donchian_breakout
        router.plugins["retrace_limit"].evaluate = MagicMock(return_value=None)
        picked2 = router.evaluate_bundle(bundle, get_symbol_config("USOILm"), self.acc, q)
        self.assertEqual(picked2.strategy_name, "donchian_breakout")

    def test_risk_manager_crypto_cluster_and_manual_orders(self):
        quotes = {
            "BTCUSDm": LiveSymbolQuote(
                symbol="BTCUSDm", bid=90000.0, ask=90006.4, spread_points=640.0,
                tick_size=0.01, tick_value=0.01, min_lot=0.01, max_lot=10.0, lot_step=0.01, digits=2, point=0.01,
            ),
            "ETHUSDm": LiveSymbolQuote(
                symbol="ETHUSDm", bid=2500.0, ask=2501.0, spread_points=100.0,
                tick_size=0.01, tick_value=0.01, min_lot=0.10, max_lot=100.0, lot_step=0.01, digits=2, point=0.01,
            ),
            "XAUUSDm": LiveSymbolQuote(
                symbol="XAUUSDm", bid=2700.0, ask=2700.2, spread_points=20.0,
                tick_size=0.001, tick_value=0.1, min_lot=0.01, max_lot=10.0, lot_step=0.01, digits=3, point=0.001,
            ),
        }
        btc_open = OrderRecord(1, "BTCUSDm", "BUY", 0.01, 90000.0, 89350.0, 92275.0, 202611, "V4_BTC_PB")  # Risk $6.50
        manual_pending = OrderRecord(2, "XAUUSDm", "BUY_LIMIT", 0.01, 2690.0, 2678.0, 2714.0, 0, "manual")   # Risk $12.00

        # BTC $6.50 + ETH $1.80 = $8.30 <= $8.50 (và bỏ qua manual_pending $12.00) -> ĐƯỢC PHÉP!
        ok1, _ = self.rm.check_portfolio_risk(self.acc, [btc_open], [manual_pending], 1.80, "ETHUSDm", quotes)
        self.assertTrue(ok1)

        # BTC $6.50 + ETH $2.50 = $9.00 > $8.50 -> BỊ CHẶN CỤM CRYPTO!
        ok2, reason2 = self.rm.check_portfolio_risk(self.acc, [btc_open], [], 2.50, "ETHUSDm", quotes)
        self.assertFalse(ok2)
        self.assertIn("Crypto", reason2)

        # Vị thế MỞ đặt tay (magic=0, risk $10) VẪN được tính vào trần danh mục $14.50
        manual_open = OrderRecord(3, "XAUUSDm", "BUY", 0.01, 2700.0, 2690.0, 2720.0, 0, "manual_open")  # Risk $10.00
        ok3, reason3 = self.rm.check_portfolio_risk(self.acc, [manual_open], [], 6.00, "BTCUSDm", quotes)
        self.assertFalse(ok3)
        self.assertIn("danh mục", reason3)

    def test_position_guardian_policies_and_pre_news(self):
        pg = PositionGuardian()

        # 1. HOLD_TO_TP giữ nguyên ở +1.8R
        act_hold = pg.evaluate_position_defense(100.0, 118.0, 90.0, 90.0, "BUY", 2, EXIT_HOLD_TO_TP)
        self.assertEqual(act_hold.action_type, "HOLD")

        # 2. BE_AT_R (USOIL): +0.8R giữ nguyên, +1.05R dời BE
        act_oil_pre = pg.evaluate_position_defense(70.0, 70.8, 69.0, 69.0, "BUY", 3, EXIT_OIL_BE_1R, current_atr=0.2)
        self.assertEqual(act_oil_pre.action_type, "HOLD")
        act_oil_be = pg.evaluate_position_defense(70.0, 71.05, 69.0, 69.0, "BUY", 3, EXIT_OIL_BE_1R, current_atr=0.2)
        self.assertEqual(act_oil_be.action_type, "MOVE_SL")
        self.assertEqual(act_oil_be.stage_name, "V4_BREAKEVEN")
        self.assertGreater(act_oil_be.new_sl, 70.0)

        # 3. CHANDELIER_H1 (BTC / BRK): lần khóa đầu kích hoạt ngay, các nấc sau yêu cầu tiến >= 0.25R để chống spam
        act_btc = pg.evaluate_position_defense(
            90000.0, 91500.0, 89500.0, 89500.0, "BUY", 2, EXIT_BTC_CHANDELIER, current_atr=300.0
        )
        self.assertEqual(act_btc.action_type, "MOVE_SL")
        self.assertEqual(act_btc.stage_name, "V4_CHANDELIER_TRAIL")
        self.assertAlmostEqual(act_btc.new_sl, 91500.0 - 2.2 * 300.0, places=2)

        # Đã có SL bảo vệ ở 90840 (+1.68R); giá nhích thêm 50 pts (< 0.25R = 125 pts) -> HOLD chống spam near-TP
        act_btc_tiny = pg.evaluate_position_defense(
            90000.0, 91550.0, 89500.0, 90840.0, "BUY", 2, EXIT_BTC_CHANDELIER, current_atr=300.0
        )
        self.assertEqual(act_btc_tiny.action_type, "HOLD")

        # Giá tiến thêm 150 pts (>= 0.25R = 125 pts) -> MOVE_SL mượt
        act_btc_step = pg.evaluate_position_defense(
            90000.0, 91650.0, 89500.0, 90840.0, "BUY", 2, EXIT_BTC_CHANDELIER, current_atr=300.0
        )
        self.assertEqual(act_btc_step.action_type, "MOVE_SL")
        self.assertAlmostEqual(act_btc_step.new_sl, 91650.0 - 2.2 * 300.0, places=2)

        # 4. Pre-News defense
        pn_close = pg.evaluate_pre_news_defense(100.0, 102.0, 90.0, "BUY", 0.01, 10.0, "CPI", 5.0)
        self.assertEqual(pn_close.action_type, "CLOSE_MARKET")
        pn_part = pg.evaluate_pre_news_defense(100.0, 112.0, 90.0, "BUY", 0.02, 10.0, "CPI", 5.0, min_lot=0.01)
        self.assertEqual(pn_part.action_type, "PARTIAL_CLOSE")
        self.assertEqual(pn_part.close_volume, 0.01)
        pn_lock = pg.evaluate_pre_news_defense(100.0, 112.0, 90.0, "BUY", 0.01, 10.0, "CPI", 5.0, min_lot=0.01)
        self.assertEqual(pn_lock.action_type, "MOVE_SL")

        # 5. resolve_exit_policy
        self.assertEqual(resolve_exit_policy("JP225m", "V4_JP225_BRK", BOT_MAGIC_V4_BRK), EXIT_BRK_CHANDELIER)
        self.assertEqual(resolve_exit_policy("USOILm", "V4_OIL_LIM", BOT_MAGIC_V4_LIM), EXIT_OIL_BE_1R)
        self.assertEqual(resolve_exit_policy("ETHUSDm", "V4_ETH_LIM", BOT_MAGIC_V4_LIM), EXIT_HOLD_TO_TP)

    def test_news_filter_v4_window_and_symbol_mapping(self):
        nf = NewsFilter.__new__(NewsFilter)
        nf.pause_before_minutes = 15
        nf.pause_after_minutes = 10
        nf._ensure_fresh_cache = lambda: None
        ev_time = datetime(2026, 12, 10, 13, 30, 0, tzinfo=timezone.utc)
        nf.events = [
            {"title": "BOJ Policy Rate", "country": "JPY", "is_critical": True, "time_utc": ev_time},
            {"title": "Crude Oil Inventories", "country": "USD", "is_critical": True, "time_utc": ev_time},
            {"title": "BOC Rate Statement", "country": "CAD", "is_critical": True, "time_utc": ev_time},
        ]

        # 14 phút trước tin: JP225m bị chặn bởi JPY, USOILm bị chặn bởi EIA Oil, XAU/BTC/ETH KHÔNG bị chặn!
        dt_before_14 = ev_time - timedelta(minutes=14)
        self.assertTrue(nf.is_news_blackout("JP225m", dt_before_14)[0])
        self.assertTrue(nf.is_news_blackout("USOILm", dt_before_14)[0])
        self.assertFalse(nf.is_news_blackout("XAUUSDm", dt_before_14)[0])
        self.assertFalse(nf.is_news_blackout("BTCUSDm", dt_before_14)[0])

        # 16 phút trước tin và 11 phút sau tin đều đã mở cửa
        self.assertFalse(nf.is_news_blackout("JP225m", ev_time - timedelta(minutes=16))[0])
        self.assertFalse(nf.is_news_blackout("USOILm", ev_time + timedelta(minutes=11))[0])


if __name__ == "__main__":
    unittest.main()
