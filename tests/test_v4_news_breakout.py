# -*- coding: utf-8 -*-
"""
Kiểm thử toàn diện cho Bot V4.2 — Plugin 4 (NewsBreakout5mStrategy, Magic 202614):
1. Đồng thuận Vĩ mô 2 tầng (FXStreet Actual vs Consensus):
   - USD mạnh (Core PCE/NFP cao hơn dự báo) -> 'SELL' XAUUSDm
   - USD yếu (CPI thấp hơn dự báo, hoặc Thất nghiệp/Jobless Claims cao hơn dự báo) -> 'BUY' XAUUSDm
   - Số liệu hỗn hợp/mâu thuẫn hoặc chưa có Actual -> None (chạy theo Price Action thuần)
   - Fallback sang self.events nếu nạp actual thủ công
2. Logic lõi NewsBreakout5mStrategy.evaluate_news_event:
   - Khung thời gian [T+5p, T+35p] (T+4p bị chặn, T+10p..T+35p hợp lệ, T+36p bị chặn)
   - Nến tin M5 sạch (Disp >= 1.8 ATR, RVOL >= 1.8x, Body >= 55%) + nến tiếp theo đóng vượt High/Low (CloseBreak)
   - Phê duyệt BUY & SELL với magic=202614, timeframe='M5', SL trong [3.5, 14.0], TP=2.0R, EXIT_NEWS_BE_3H
   - Chặn quét râu 2 đầu (Body < 55%), nến yếu (< 1.8 ATR / RVOL < 1.8x), cú sốc quái vật (0.7*Rng > 22.4)
   - Chặn khi nến M5 chỉ chọc râu (chưa CloseBreak), spread giãn > 1.5x, trượt giá live quá xa
   - VETO Vĩ mô khi FXStreet Actual mâu thuẫn chiều phá vỡ M5; duyệt khi đồng thuận hoặc trung lập
   - Sổ cái Single-Shot nguyên tử (v4_news_ledger.json) chặn bắn phát 2 ngay cả sau khi reload
   - Ngủ đông 0-cost: scan_symbol() không gọi MT5 get_closed_bars('M5') khi không có tin đỏ vừa ra
3. PositionGuardian & StrategyMatrix:
   - resolve_exit_policy('XAUUSDm', 'V4_XAU_NEWS', 202614) -> EXIT_NEWS_BE_3H (BE +1.0R lock +0.05R & Timeout 180p)
   - hold_minutes=179 -> HOLD/BE; hold_minutes=180 -> CLOSE_MARKET (stage V4_NEWS_TIMEOUT)
4. Tích hợp BotV4Orchestrator (main_v4.py):
   - run_cycle() kích hoạt NewsBreakout5m tại T+7p ngay cả khi is_news_blackout('XAUUSDm') (-15p/+10p) đang bật
   - Ghi nhận vào v4_news_ledger.json (không ghi vào v4_bar_ledger.json của M15)
   - _defense_tick() tự đóng lệnh V4_XAU_NEWS khi giữ >= 180p và gửi Telegram HTML sạch
"""

import os
import re
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import numpy as np
import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from config.settings import BOT_MAGIC_V4_ALL, BOT_MAGIC_V4_NEWS, get_settings
from config.strategy_matrix import EXIT_NEWS_BE_3H, resolve_exit_policy
from config.symbols import get_symbol_config
from core.mt5_client import AccountState, LiveSymbolQuote, MT5Client, OrderRecord
from core.news_filter import NewsFilter
from core.notifier import TelegramNotifier
from core.position_guardian import PositionGuardian
from core.risk_manager import RiskManager
from main_v4 import BotV4Orchestrator, format_exit_policy_desc
from strategies.news_breakout_5m import NewsBreakout5mStrategy


def _make_xau_quote(bid: float = 3810.0, ask: float = 3810.2, spread_pts: float = 20.0) -> LiveSymbolQuote:
    return LiveSymbolQuote(
        symbol="XAUUSDm",
        bid=bid,
        ask=ask,
        spread_points=spread_pts,
        tick_size=0.001,
        tick_value=0.1,
        min_lot=0.01,
        max_lot=10.0,
        lot_step=0.01,
        digits=3,
        point=0.001,
    )


def _make_m5_news_df(
    event_time_utc: datetime,
    direction: str = "BUY",
    news_range: float = 12.0,
    news_body_ratio: float = 0.75,
    news_vol_mult: float = 3.2,
    breakout_close: bool = True,
    pre_bars: int = 42,
    post_bars: int = 1,
    base_price: float = 3800.0,
    base_range: float = 2.0,
) -> pd.DataFrame:
    """Tạo chuỗi nến M5 chuẩn (pre_bars trước tin + 1 nến tin + post_bars nến sau tin)."""
    rows = []
    start_dt = event_time_utc - timedelta(minutes=5 * pre_bars)
    for i in range(pre_bars):
        dt = start_dt + timedelta(minutes=5 * i)
        o = base_price + (0.1 if i % 2 == 0 else -0.1)
        h = o + base_range * 0.5
        l = o - base_range * 0.5
        c = o + (0.2 if i % 2 == 0 else -0.2)
        rows.append({"time": dt, "open": o, "high": h, "low": l, "close": c, "volume": 1000.0})

    # Cây nến tin tức tại đúng event_time_utc
    body = news_range * news_body_ratio
    wick_each = (news_range - body) / 2.0
    if direction == "BUY":
        imp_o = base_price
        imp_l = imp_o - wick_each
        imp_c = imp_o + body
        imp_h = imp_c + wick_each
    else:
        imp_o = base_price
        imp_h = imp_o + wick_each
        imp_c = imp_o - body
        imp_l = imp_c - wick_each

    rows.append({
        "time": event_time_utc,
        "open": imp_o,
        "high": imp_h,
        "low": imp_l,
        "close": imp_c,
        "volume": 1000.0 * news_vol_mult,
    })

    # Các cây nến M5 sau tin
    for k in range(1, post_bars + 1):
        dt = event_time_utc + timedelta(minutes=5 * k)
        is_last = (k == post_bars)
        if direction == "BUY":
            o = imp_c
            if is_last and breakout_close:
                c = imp_h + 1.5
                h = c + 0.5
                l = o - 0.5
            else:
                # Chỉ chọc râu vượt imp_h nhưng đóng cửa nằm bên trong
                h = imp_h + 1.0
                c = imp_h - 0.4
                l = o - 0.5
        else:
            o = imp_c
            if is_last and breakout_close:
                c = imp_l - 1.5
                l = c - 0.5
                h = o + 0.5
            else:
                l = imp_l - 1.0
                c = imp_l + 0.4
                h = o + 0.5
        rows.append({"time": dt, "open": o, "high": h, "low": l, "close": c, "volume": 1800.0})

    return pd.DataFrame(rows)


class TestNewsMacroConsensus(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        with patch("core.news_filter.NewsFilter._load_or_refresh", return_value=None):
            self.nf = NewsFilter(cache_dir=self.tmp.name)
        self.ev_dt = datetime(2026, 12, 23, 13, 30, tzinfo=timezone.utc)

    def tearDown(self):
        self.tmp.cleanup()

    def test_strong_usd_hot_pce_returns_sell_for_gold(self):
        fx_events = [
            {
                "currencyCode": "USD",
                "volatility": "HIGH",
                "dateUtc": "2026-12-23T13:30:00Z",
                "name": "Core PCE Price Index (MoM)",
                "actual": 0.4,
                "consensus": 0.2,
                "isBetterThanExpected": True,
            },
            {
                "currencyCode": "USD",
                "volatility": "MEDIUM",
                "dateUtc": "2026-12-23T13:30:00Z",
                "name": "Durable Goods Orders",
                "actual": 1.2,
                "consensus": 0.5,
                "isBetterThanExpected": True,
            },
        ]
        bias, summary, cnt = self.nf.get_macro_consensus(self.ev_dt, "XAUUSDm", fx_events=fx_events)
        self.assertEqual(bias, "SELL")
        self.assertEqual(cnt, 2)
        self.assertIn("USD mạnh", summary)

    def test_weak_usd_high_jobless_claims_returns_buy_for_gold(self):
        fx_events = [
            {
                "currencyCode": "USD",
                "volatility": "HIGH",
                "dateUtc": "2026-12-23T13:30:00Z",
                "name": "Initial Jobless Claims",
                "actual": 265.0,
                "consensus": 225.0,
                # Không truyền isBetterThanExpected -> kiểm tra logic nghịch biến tự động
                "isBetterThanExpected": None,
            }
        ]
        bias, summary, cnt = self.nf.get_macro_consensus(self.ev_dt, "XAUUSDm", fx_events=fx_events)
        self.assertEqual(bias, "BUY")
        self.assertEqual(cnt, 1)
        self.assertIn("USD yếu", summary)

    def test_mixed_conflicting_events_return_neutral_none(self):
        fx_events = [
            {
                "currencyCode": "USD",
                "volatility": "HIGH",
                "dateUtc": "2026-12-23T13:30:00Z",
                "name": "Core PCE (MoM)",
                "actual": 0.4,
                "consensus": 0.2,
                "isBetterThanExpected": True,  # -2.0 cho Vàng
            },
            {
                "currencyCode": "USD",
                "volatility": "HIGH",
                "dateUtc": "2026-12-23T13:30:00Z",
                "name": "GDP Annualized",
                "actual": 1.5,
                "consensus": 2.8,
                "isBetterThanExpected": False,  # +2.0 cho Vàng -> tổng = 0.0
            },
        ]
        bias, summary, cnt = self.nf.get_macro_consensus(self.ev_dt, "XAUUSDm", fx_events=fx_events)
        self.assertIsNone(bias)
        self.assertEqual(cnt, 2)
        self.assertIn("hỗn hợp", summary)

    def test_unreleased_actual_returns_none_gracefully(self):
        fx_events = [
            {
                "currencyCode": "USD",
                "volatility": "HIGH",
                "dateUtc": "2026-12-23T13:30:00Z",
                "name": "Core PCE (MoM)",
                "actual": None,
                "consensus": 0.2,
                "isBetterThanExpected": None,
            }
        ]
        bias, summary, cnt = self.nf.get_macro_consensus(self.ev_dt, "XAUUSDm", fx_events=fx_events)
        self.assertIsNone(bias)
        self.assertEqual(cnt, 0)
        self.assertIn("Price Action", summary)

    def test_non_xau_symbol_returns_none(self):
        bias, _, cnt = self.nf.get_macro_consensus(self.ev_dt, "USOILm", fx_events=[])
        self.assertIsNone(bias)
        self.assertEqual(cnt, 0)


class TestNewsBreakout5mStrategy(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.settings = get_settings("demo")
        self.rm = RiskManager(
            settings=self.settings,
            state_file=os.path.join(self.tmp.name, "dd.json"),
            bot_magic_numbers=BOT_MAGIC_V4_ALL,
        )
        self.ledger_file = os.path.join(self.tmp.name, "v4_news_ledger.json")
        self.strat = NewsBreakout5mStrategy(risk_manager=self.rm, ledger_path=self.ledger_file)
        with patch("core.news_filter.NewsFilter._load_or_refresh", return_value=None):
            self.nf = NewsFilter(cache_dir=self.tmp.name)
        self.xau_cfg = get_symbol_config("XAUUSDm")
        self.acc = AccountState(login=123456, balance=150.0, equity=150.0, margin=0.0, free_margin=140.0, profit=0.0)
        self.ev_dt = datetime(2026, 12, 23, 13, 30, tzinfo=timezone.utc)
        self.ev_dict = {
            "title": "Core PCE Price Index m/m",
            "country": "USD",
            "minutes_ago": 10.5,
            "event_time_utc": self.ev_dt,
        }

    def tearDown(self):
        self.tmp.cleanup()

    def test_valid_buy_closebreak_approved_with_exact_specs(self):
        df = _make_m5_news_df(self.ev_dt, direction="BUY", news_range=12.0, news_body_ratio=0.75, news_vol_mult=3.0)
        last_close = float(df["close"].iloc[-1])
        quote = _make_xau_quote(bid=last_close, ask=last_close + 0.20, spread_pts=20.0)
        now_utc = self.ev_dt + timedelta(minutes=10, seconds=30)

        # Macro USD yếu -> đồng thuận BUY Vàng
        fx = [{
            "currencyCode": "USD", "volatility": "HIGH", "dateUtc": "2026-12-23T13:30:00Z",
            "name": "Core PCE (MoM)", "actual": 0.1, "consensus": 0.3, "isBetterThanExpected": False,
        }]
        order = self.strat.evaluate_news_event(
            self.ev_dict, df, self.nf, self.xau_cfg, self.acc, quote, now_utc=now_utc, fx_events=fx
        )
        self.assertIsNotNone(order)
        self.assertEqual(order.direction, "BUY")
        self.assertEqual(order.order_type, "BUY")
        self.assertEqual(order.magic, BOT_MAGIC_V4_NEWS)
        self.assertEqual(order.timeframe, "M5")
        self.assertEqual(order.comment, "V4_XAU_NEWS")
        self.assertEqual(order.exit_policy, EXIT_NEWS_BE_3H)
        self.assertEqual(order.rr_ratio, 2.0)
        # SL = 0.70 * 12.0 = 8.4 (nằm gọn trong [3.5, 14.0])
        self.assertAlmostEqual(order.price - order.sl, 8.4, places=2)
        self.assertAlmostEqual(order.tp - order.price, 16.8, places=2)

    def test_valid_sell_closebreak_with_neutral_macro_fallback(self):
        df = _make_m5_news_df(self.ev_dt, direction="SELL", news_range=16.0, news_body_ratio=0.70, news_vol_mult=2.5)
        last_close = float(df["close"].iloc[-1])
        quote = _make_xau_quote(bid=last_close, ask=last_close + 0.20, spread_pts=20.0)
        now_utc = self.ev_dt + timedelta(minutes=10, seconds=30)

        order = self.strat.evaluate_news_event(
            self.ev_dict, df, self.nf, self.xau_cfg, self.acc, quote, now_utc=now_utc, fx_events=[]
        )
        self.assertIsNotNone(order)
        self.assertEqual(order.direction, "SELL")
        # SL = 0.70 * 16.0 = 11.2
        self.assertAlmostEqual(order.sl - order.price, 11.2, places=2)
        self.assertAlmostEqual(order.price - order.tp, 22.4, places=2)

    def test_macro_veto_blocks_contradicting_direction(self):
        # M5 phá lên BUY nhưng FXStreet công bố USD rất mạnh (SELL Vàng) -> PHẢI VETO!
        df = _make_m5_news_df(self.ev_dt, direction="BUY", news_range=12.0, news_body_ratio=0.75, news_vol_mult=3.0)
        last_close = float(df["close"].iloc[-1])
        quote = _make_xau_quote(bid=last_close, ask=last_close + 0.20, spread_pts=20.0)
        now_utc = self.ev_dt + timedelta(minutes=10, seconds=30)

        fx_hot_usd = [{
            "currencyCode": "USD", "volatility": "HIGH", "dateUtc": "2026-12-23T13:30:00Z",
            "name": "Core PCE (MoM)", "actual": 0.5, "consensus": 0.2, "isBetterThanExpected": True,
        }]
        order = self.strat.evaluate_news_event(
            self.ev_dict, df, self.nf, self.xau_cfg, self.acc, quote, now_utc=now_utc, fx_events=fx_hot_usd
        )
        self.assertIsNone(order)

    def test_rejects_window_boundaries_whipsaw_wick_only_monster_and_wide_spread(self):
        now_ok = self.ev_dt + timedelta(minutes=10, seconds=30)
        df_ok = _make_m5_news_df(self.ev_dt, direction="BUY", news_range=12.0)
        q_ok = _make_xau_quote(bid=float(df_ok["close"].iloc[-1]), ask=float(df_ok["close"].iloc[-1]) + 0.20)

        # 1. Quá sớm (T+4p) và quá muộn (T+39p)
        self.assertIsNone(self.strat.evaluate_news_event(
            self.ev_dict, df_ok, self.nf, self.xau_cfg, self.acc, q_ok,
            now_utc=self.ev_dt + timedelta(minutes=4), fx_events=[]
        ))
        self.assertIsNone(self.strat.evaluate_news_event(
            self.ev_dict, df_ok, self.nf, self.xau_cfg, self.acc, q_ok,
            now_utc=self.ev_dt + timedelta(minutes=39), fx_events=[]
        ))

        # 2. Quét râu 2 đầu (Body chỉ 40% < 55%)
        df_whip = _make_m5_news_df(self.ev_dt, direction="BUY", news_range=12.0, news_body_ratio=0.40)
        q_whip = _make_xau_quote(bid=float(df_whip["close"].iloc[-1]), ask=float(df_whip["close"].iloc[-1]) + 0.20)
        self.assertIsNone(self.strat.evaluate_news_event(
            self.ev_dict, df_whip, self.nf, self.xau_cfg, self.acc, q_whip, now_utc=now_ok, fx_events=[]
        ))

        # 3. Chỉ chọc râu vượt đỉnh nhưng KHÔNG CloseBreak
        df_wick = _make_m5_news_df(self.ev_dt, direction="BUY", news_range=12.0, breakout_close=False)
        q_wick = _make_xau_quote(bid=float(df_wick["close"].iloc[-1]), ask=float(df_wick["close"].iloc[-1]) + 0.20)
        self.assertIsNone(self.strat.evaluate_news_event(
            self.ev_dict, df_wick, self.nf, self.xau_cfg, self.acc, q_wick, now_utc=now_ok, fx_events=[]
        ))

        # 4. Cú sốc quái vật (Range=35 -> 0.7*35 = 24.5 > 22.4)
        df_mon = _make_m5_news_df(self.ev_dt, direction="BUY", news_range=35.0)
        q_mon = _make_xau_quote(bid=float(df_mon["close"].iloc[-1]), ask=float(df_mon["close"].iloc[-1]) + 0.20)
        self.assertIsNone(self.strat.evaluate_news_event(
            self.ev_dict, df_mon, self.nf, self.xau_cfg, self.acc, q_mon, now_utc=now_ok, fx_events=[]
        ))

        # 5. Spread giãn quá 1.5x max_spread_pts (XAU max=45 -> trần=67.5)
        q_wide = _make_xau_quote(bid=float(df_ok["close"].iloc[-1]), ask=float(df_ok["close"].iloc[-1]) + 0.90, spread_pts=90.0)
        self.assertIsNone(self.strat.evaluate_news_event(
            self.ev_dict, df_ok, self.nf, self.xau_cfg, self.acc, q_wide, now_utc=now_ok, fx_events=[]
        ))

        # 6. Giá live trượt quá xa so với giá đóng nến M5 (slip_away > max(2.0, 0.6*ATR))
        q_slip = _make_xau_quote(bid=float(df_ok["close"].iloc[-1]) + 3.5, ask=float(df_ok["close"].iloc[-1]) + 3.7, spread_pts=20.0)
        self.assertIsNone(self.strat.evaluate_news_event(
            self.ev_dict, df_ok, self.nf, self.xau_cfg, self.acc, q_slip, now_utc=now_ok, fx_events=[]
        ))

    def test_single_shot_ledger_persists_across_reload(self):
        df = _make_m5_news_df(self.ev_dt, direction="BUY", news_range=12.0)
        q = _make_xau_quote(bid=float(df["close"].iloc[-1]), ask=float(df["close"].iloc[-1]) + 0.20)
        now_ok = self.ev_dt + timedelta(minutes=10, seconds=30)

        order = self.strat.evaluate_news_event(self.ev_dict, df, self.nf, self.xau_cfg, self.acc, q, now_utc=now_ok, fx_events=[])
        self.assertIsNotNone(order)
        self.strat.record_executed_event("XAUUSDm", order.signal_bar_ts)
        self.assertTrue(os.path.exists(self.ledger_file))

        # Reload instance mới từ đĩa -> PHẢI bị chặn bắn phát thứ 2 cùng khung giờ tin
        reloaded = NewsBreakout5mStrategy(risk_manager=self.rm, ledger_path=self.ledger_file)
        self.assertTrue(reloaded.is_event_executed("XAUUSDm", self.ev_dt))
        self.assertIsNone(reloaded.evaluate_news_event(
            self.ev_dict, df, self.nf, self.xau_cfg, self.acc, q, now_utc=now_ok, fx_events=[]
        ))

    def test_scan_symbol_zero_cost_hibernation_when_no_recent_news(self):
        mt5_mock = MagicMock(spec=MT5Client)
        self.nf.events = []
        res = self.strat.scan_symbol(
            mt5_mock, self.nf, self.xau_cfg, self.acc, _make_xau_quote(),
            now_utc=self.ev_dt + timedelta(hours=3),
        )
        self.assertIsNone(res)
        mt5_mock.get_closed_bars.assert_not_called()


class TestNewsExitPolicyAndOrchestratorIntegration(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        with patch("core.news_filter.NewsFilter._load_or_refresh", return_value=None):
            self.bot = BotV4Orchestrator(env_name="demo", dry_run=False, data_dir=self.tmp_dir.name)
        self.bot.notifier = MagicMock(spec=TelegramNotifier)
        self.bot.mt5_client = MagicMock(spec=MT5Client)
        self.bot.mt5_client.lock = self.bot._mt5_lock
        self.bot.mt5_client.is_connected.return_value = True
        self.bot.news_filter._ensure_fresh_cache = lambda: None
        self.acc = AccountState(login=123456, balance=150.0, equity=150.0, margin=0.0, free_margin=140.0, profit=0.0)

    def tearDown(self):
        self.tmp_dir.cleanup()

    def test_exit_policy_resolution_and_guardian_3h_timeout(self):
        pol = resolve_exit_policy("XAUUSDm", "V4_XAU_NEWS", BOT_MAGIC_V4_NEWS)
        self.assertEqual(pol, EXIT_NEWS_BE_3H)
        self.assertEqual(pol.max_hold_minutes, 180.0)
        self.assertIn("180p", format_exit_policy_desc(pol))

        guardian = PositionGuardian()
        # 179 phút, đang +0.5R -> HOLD
        act_hold = guardian.evaluate_position_defense(
            3800.0, 3805.0, 3790.0, 3790.0, "BUY", 3, pol, current_atr=6.0, hold_minutes=179.0
        )
        self.assertEqual(act_hold.action_type, "HOLD")

        # 45 phút, đạt +1.05R -> Dời BE khóa đúng +0.05R (3800.50)
        act_be = guardian.evaluate_position_defense(
            3800.0, 3810.5, 3790.0, 3790.0, "BUY", 3, pol, current_atr=6.0, hold_minutes=45.0
        )
        self.assertEqual(act_be.action_type, "MOVE_SL")
        self.assertEqual(act_be.stage_name, "V4_BREAKEVEN")
        self.assertAlmostEqual(act_be.new_sl, 3800.5, places=2)

        # Đúng 180 phút -> CLOSE_MARKET (V4_NEWS_TIMEOUT)
        act_to = guardian.evaluate_position_defense(
            3800.0, 3806.0, 3790.0, 3800.5, "BUY", 3, pol, current_atr=6.0, hold_minutes=180.0
        )
        self.assertEqual(act_to.action_type, "CLOSE_MARKET")
        self.assertEqual(act_to.stage_name, "V4_NEWS_TIMEOUT")

    def test_orchestrator_wakes_news_plugin_during_blackout_and_records_news_ledger(self):
        # Tin vừa ra 10.5 phút trước (đặt pause_after_minutes=15 để chắc chắn blackout thường đang bật tại T+10.5p)
        ev_time = datetime(2026, 12, 23, 13, 30, tzinfo=timezone.utc)
        fixed_now = ev_time + timedelta(minutes=10, seconds=30)
        self.bot.news_filter.pause_after_minutes = 15
        self.bot.news_filter.events = [{
            "title": "Core PCE Price Index m/m",
            "country": "USD",
            "is_critical": True,
            "time_utc": ev_time,
        }]
        # Xác nhận bộ lọc tin thường ĐANG chặn XAUUSDm tại thời điểm này
        in_blk, _ = self.bot.news_filter.is_news_blackout("XAUUSDm", dt_utc=fixed_now)
        self.assertTrue(in_blk)

        df_m5 = _make_m5_news_df(ev_time, direction="BUY", news_range=12.0, news_body_ratio=0.75, news_vol_mult=3.0)
        last_close = float(df_m5["close"].iloc[-1])
        xau_q = _make_xau_quote(bid=last_close, ask=last_close + 0.20, spread_pts=20.0)

        self.bot.active_symbols = ["XAUUSDm"]
        self.bot.mt5_client.get_account_state.return_value = self.acc
        self.bot.mt5_client.get_open_positions.return_value = []
        self.bot.mt5_client.get_pending_orders.return_value = []
        self.bot.mt5_client.get_symbol_quote.return_value = xau_q
        self.bot.mt5_client.get_closed_bars.return_value = df_m5
        self.bot.mt5_client.place_market_order.return_value = (True, 9901, "OK")
        self.bot.session_guardian.is_market_open = lambda cfg: (True, "OPEN")
        self.bot.session_guardian.is_rollover_window = lambda: (False, "")
        self.bot.session_guardian.is_monday_open_cooldown = lambda cfg: (False, "")

        orig_scan = self.bot.news_breakout_strategy.scan_symbol
        self.bot.news_breakout_strategy.scan_symbol = lambda **kw: orig_scan(**{**kw, "now_utc": fixed_now})

        # Đảm bảo không gọi mạng FXStreet trong unit test
        with patch.object(self.bot.news_filter, "fetch_fxstreet_window_events", return_value=[]):
            placed = self.bot.run_cycle()

        self.assertEqual(placed, 1)
        self.bot.mt5_client.place_market_order.assert_called_once()
        call_kw = self.bot.mt5_client.place_market_order.call_args.kwargs
        self.assertEqual(call_kw["magic"], BOT_MAGIC_V4_NEWS)
        self.assertEqual(call_kw["comment"], "V4_XAU_NEWS")
        self.assertTrue(self.bot.news_breakout_strategy.is_event_executed("XAUUSDm", ev_time))
        # Không ghi lẫn vào sổ cái M15 của router
        slot_k = NewsBreakout5mStrategy.build_event_slot_key("XAUUSDm", ev_time)
        self.assertFalse(self.bot.router.is_bar_executed("XAUUSDm", slot_k))

    def test_defense_tick_closes_news_position_after_180m_and_notifies_clean_html(self):
        pos = OrderRecord(
            ticket=9902, symbol="XAUUSDm", order_type="BUY", volume=0.01,
            price_open=3800.0, sl=3800.5, tp=3818.0, magic=BOT_MAGIC_V4_NEWS, comment="V4_XAU_NEWS",
        )
        self.bot.position_meta["9902"] = {
            "symbol": "XAUUSDm", "direction": "BUY", "entry_price": 3800.0, "initial_sl": 3791.0,
            "comment": "V4_XAU_NEWS", "magic": BOT_MAGIC_V4_NEWS, "opened_at": time.time() - 185 * 60,
        }
        self.bot.known_position_tickets.add(9902)
        self.bot.mt5_client.get_open_positions.return_value = [pos]
        self.bot.mt5_client.get_symbol_quote.return_value = _make_xau_quote(bid=3808.0, ask=3808.2)
        self.bot.mt5_client.close_position.return_value = (True, "OK")
        self.bot._atr_cache[("XAUUSDm", "M15")] = (time.time(), 5.0)
        self.bot.news_filter.events = []

        self.bot._defense_tick()

        self.bot.mt5_client.close_position.assert_called_once_with(9902)
        self.bot.notifier.notify_timeout_close.assert_called_once()

        # Kiểm tra format HTML thực tế của thông báo NEWS_TIMEOUT
        real_notif = TelegramNotifier(credentials=None)
        sent = []
        real_notif.send_message = lambda txt, **kw: (sent.append(txt), True)[1]
        real_notif.notify_timeout_close(
            9902, "XAUUSDm", "BUY", 185.0,
            "Lệnh tin đã giữ 185p >= 180p (PnL +0.89R) -> Đóng bảo toàn kết quả",
            "V4_NEWS_TIMEOUT",
        )
        self.assertEqual(len(sent), 1)
        self.assertIn("HẾT HẠN GIỮ LỆNH TIN (3H)", sent[0])
        stripped = re.sub(r"</?(?:b|i|code)>", "", sent[0])
        self.assertNotIn("<", stripped)


if __name__ == "__main__":
    unittest.main()
