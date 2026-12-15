# -*- coding: utf-8 -*-
"""
Kiểm thử tích hợp BotV4Orchestrator (main_v4.py):
- Đồng bộ RLock giữa MT5Client và BotV4Orchestrator
- Thực thi Market & Retrace-LIMIT cập nhật ledger + state nguyên tử + Telegram
- Quản lý vòng đời lệnh chờ LIMIT: phát hiện khớp lệnh, hủy quá TTL 30p, hủy khi giá phi xa >= 1.25R
- Phòng thủ 2s chỉ chạm magic V4 (tuyệt đối KHÔNG đụng lệnh tay=0 hay lệnh live V3=202604)
- Đóng vị thế V4 tự động ghi CSV, cập nhật Cooldown và gửi Telegram
- Cảnh báo tin đỏ 30p chỉ hủy lệnh chờ V4 của cặp bị ảnh hưởng
"""

import os
import re
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from config.settings import BOT_MAGIC_V4_LIM, BOT_MAGIC_V4_PB
from config.strategy_matrix import EXIT_HOLD_TO_TP, EXIT_OIL_BE_1R
from core.mt5_client import AccountState, LiveSymbolQuote, MT5Client, OrderRecord
from core.notifier import TelegramNotifier
from main_v4 import BotV4Orchestrator
from strategies.base import StrategyOrder


class TestV4Orchestrator(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        with patch("core.news_filter.NewsFilter._load_or_refresh", return_value=None):
            self.bot = BotV4Orchestrator(env_name="demo", dry_run=False, data_dir=self.tmp_dir.name)
        self.bot.notifier = MagicMock(spec=TelegramNotifier)
        self.bot.mt5_client = MagicMock(spec=MT5Client)
        self.bot.mt5_client.lock = self.bot._mt5_lock
        self.bot.mt5_client.is_connected.return_value = True
        self.acc = AccountState(login=123456, balance=70.0, equity=70.0, margin=0.0, free_margin=65.0, profit=0.0)

    def tearDown(self):
        self.tmp_dir.cleanup()

    def test_shared_rlock_identity(self):
        with patch("core.news_filter.NewsFilter._load_or_refresh", return_value=None):
            fresh = BotV4Orchestrator(env_name="demo", data_dir=self.tmp_dir.name)
        self.assertIs(fresh._mt5_lock, fresh.mt5_client.lock)

    def test_execute_market_and_limit_orders(self):
        quotes = {
            "XAUUSDm": LiveSymbolQuote(
                symbol="XAUUSDm", bid=2700.0, ask=2700.2, spread_points=20.0,
                tick_size=0.001, tick_value=0.1, min_lot=0.01, max_lot=10.0, lot_step=0.01, digits=3, point=0.001,
            ),
            "USOILm": LiveSymbolQuote(
                symbol="USOILm", bid=70.2, ask=70.214, spread_points=14.0,
                tick_size=0.001, tick_value=1.0, min_lot=0.01, max_lot=10.0, lot_step=0.01, digits=3, point=0.001,
            ),
        }
        mkt_order = StrategyOrder(
            "XAUUSDm", "BUY", "BUY", 0.01, 2700.2, 2692.2, 2716.2, 8.0, 2.0,
            "V4_XAU_PB", "pullback_market", BOT_MAGIC_V4_PB, "M15", "2026-12-09 10:00:00", EXIT_HOLD_TO_TP, 0.0,
        )
        self.bot.mt5_client.place_market_order.return_value = (True, 5001, "OK")
        ok = self.bot._execute_strategy_order(mkt_order, self.acc, [], [], quotes)
        self.assertTrue(ok)
        self.assertTrue(self.bot.router.is_bar_executed("XAUUSDm", "2026-12-09 10:00:00"))
        self.assertIn("5001", self.bot.position_meta)
        self.bot.notifier.notify_limit_filled.assert_called_once()

        lim_order = StrategyOrder(
            "USOILm", "BUY", "BUY_LIMIT", 0.01, 70.0, 69.5, 71.25, 5.0, 2.5,
            "V4_OIL_LIM", "retrace_limit", BOT_MAGIC_V4_LIM, "M15", "2026-12-09 10:15:00", EXIT_OIL_BE_1R, 30.0,
        )
        self.bot.mt5_client.place_limit_order.return_value = (True, 5002, "OK")
        ok2 = self.bot._execute_strategy_order(lim_order, self.acc, [], [], quotes)
        self.assertTrue(ok2)
        self.assertTrue(self.bot.router.is_bar_executed("USOILm", "2026-12-09 10:15:00"))
        self.assertIn("5002", self.bot.pending_meta)
        self.bot.notifier.notify_limit_placed.assert_called_once()

    def test_manage_pending_limits_fill_ttl_and_runaway(self):
        now = time.time()
        self.bot.pending_meta = {
            "6001": {
                "symbol": "USOILm", "direction": "BUY", "price": 70.0, "sl": 69.5, "tp": 71.25,
                "risk_usd": 5.0, "strategy_name": "retrace_limit", "comment": "V4_OIL_LIM",
                "magic": BOT_MAGIC_V4_LIM, "placed_at": now - 60, "ttl_minutes": 30.0,
            },
            "6002": {
                "symbol": "ETHUSDm", "direction": "BUY", "price": 2500.0, "sl": 2480.0, "tp": 2550.0,
                "risk_usd": 2.0, "strategy_name": "retrace_limit", "comment": "V4_ETH_LIM",
                "magic": BOT_MAGIC_V4_LIM, "placed_at": now - 35 * 60, "ttl_minutes": 30.0,
            },
            "6003": {
                "symbol": "USOILm", "direction": "BUY", "price": 70.0, "sl": 69.5, "tp": 71.25,
                "risk_usd": 5.0, "strategy_name": "retrace_limit", "comment": "V4_OIL_LIM",
                "magic": BOT_MAGIC_V4_LIM, "placed_at": now - 120, "ttl_minutes": 30.0,
            },
        }
        # #6001 đã khớp thành open position; #6002 quá hạn 35p TTL; #6003 chạy xa +1.4R (70.70 >= 70.0 + 1.25*0.5)
        open_pos = [OrderRecord(6001, "USOILm", "BUY", 0.01, 70.0, 69.5, 71.25, BOT_MAGIC_V4_LIM, "V4_OIL_LIM")]
        pendings = [
            OrderRecord(6002, "ETHUSDm", "BUY_LIMIT", 0.10, 2500.0, 2480.0, 2550.0, BOT_MAGIC_V4_LIM, "V4_ETH_LIM"),
            OrderRecord(6003, "USOILm", "BUY_LIMIT", 0.01, 70.0, 69.5, 71.25, BOT_MAGIC_V4_LIM, "V4_OIL_LIM"),
        ]
        quotes = {
            "ETHUSDm": LiveSymbolQuote(
                symbol="ETHUSDm", bid=2505.0, ask=2506.0, spread_points=100.0,
                tick_size=0.01, tick_value=0.01, min_lot=0.10, max_lot=100.0, lot_step=0.01, digits=2, point=0.01,
            ),
            "USOILm": LiveSymbolQuote(
                symbol="USOILm", bid=70.70, ask=70.714, spread_points=14.0,
                tick_size=0.001, tick_value=1.0, min_lot=0.01, max_lot=10.0, lot_step=0.01, digits=3, point=0.001,
            ),
        }
        self.bot.mt5_client.cancel_pending_order.return_value = (True, "OK")

        self.bot._manage_pending_limits(pendings, open_pos, quotes)

        # #6001 chuyển sang position_meta & báo đã khớp
        self.assertIn("6001", self.bot.position_meta)
        self.assertNotIn("6001", self.bot.pending_meta)
        self.bot.notifier.notify_limit_filled.assert_called_once()

        # #6002 và #6003 đều bị hủy
        cancelled_tickets = {c.args[0] for c in self.bot.mt5_client.cancel_pending_order.call_args_list}
        self.assertEqual(cancelled_tickets, {6002, 6003})
        self.assertEqual(self.bot.notifier.notify_limit_cancelled.call_count, 2)

    def test_defense_tick_ignores_manual_and_v3_positions_and_handles_v4_close(self):
        # Vị thế tay (magic=0) và vị thế V3 live (magic=202604) không bao giờ bị V4 can thiệp
        manual_pos = OrderRecord(101, "USOILm", "BUY", 0.01, 70.0, 69.0, 72.0, 0, "manual")
        v3_pos = OrderRecord(102, "USOILm", "BUY", 0.01, 70.0, 69.0, 72.0, 202604, "V3_OIL_PB")
        self.bot.mt5_client.get_open_positions.return_value = [manual_pos, v3_pos]

        # Đồng thời giả lập vị thế V4 #9001 trước đó vừa đóng ở mức thua
        self.bot.known_position_tickets = {9001}
        self.bot.position_meta["9001"] = {
            "symbol": "XAUUSDm", "direction": "BUY", "entry_price": 2700.0, "initial_sl": 2692.0, "comment": "V4_XAU_PB"
        }
        self.bot.mt5_client.get_closed_position_deal.return_value = {
            "ticket": 9001, "symbol": "XAUUSDm", "direction": "BUY", "volume": 0.01,
            "entry_price": 2700.0, "close_price": 2692.0, "profit_usd": -8.0, "magic": BOT_MAGIC_V4_PB, "comment": "sl",
        }

        self.bot._defense_tick()

        # Không đụng tới manual_pos hay v3_pos
        self.bot.mt5_client.modify_position_sl_tp.assert_not_called()
        self.bot.mt5_client.close_position.assert_not_called()

        # Xử lý gọn vị thế V4 #9001 vừa đóng: ghi CSV, bật cooldown XAUUSDm, báo Telegram
        self.assertNotIn(9001, self.bot.known_position_tickets)
        self.assertTrue(self.bot.risk_manager.is_in_loss_cooldown("XAUUSDm")[0])
        self.bot.notifier.notify_trade_closed.assert_called_once()
        self.assertTrue(os.path.exists(self.bot.daily_reporter.trade_history_file))

    def test_defense_tick_throttles_rapid_btc_chandelier_updates(self):
        # Vị thế BTC đã khóa dương ở 46400 (risk_free=True); giả lập vừa dời SL 5 giây trước -> bị throttle trong 30s
        btc_pos = OrderRecord(8001, "BTCUSDm", "SELL", 0.01, 46524.0, 46400.0, 45017.0, BOT_MAGIC_V4_PB, "V4_BTC_PB")
        self.bot.position_meta["8001"] = {
            "symbol": "BTCUSDm", "direction": "SELL", "entry_price": 46524.0, "initial_sl": 46944.0, "comment": "V4_BTC_PB"
        }
        self.bot.known_position_tickets.add(8001)
        self.bot._last_trail_ts[8001] = time.time() - 5.0
        self.bot._atr_cache[("BTCUSDm", "H1")] = (time.time(), 400.0)
        self.bot.mt5_client.get_open_positions.return_value = [btc_pos]
        self.bot.mt5_client.get_symbol_quote.return_value = LiveSymbolQuote(
            symbol="BTCUSDm", bid=45100.0, ask=45106.0, spread_points=600.0,
            tick_size=0.01, tick_value=0.01, min_lot=0.01, max_lot=10.0, lot_step=0.01, digits=2, point=0.01,
        )
        self.bot.mt5_client.modify_position_sl_tp.return_value = (True, "OK")
        self.bot.news_filter.events = []
        self.bot.news_filter._ensure_fresh_cache = lambda: None

        self.bot._defense_tick()
        self.bot.mt5_client.modify_position_sl_tp.assert_not_called()

        # Quá 30s -> cho phép dời SL mượt mà
        self.bot._last_trail_ts[8001] = time.time() - 35.0
        self.bot._defense_tick()
        self.bot.mt5_client.modify_position_sl_tp.assert_called_once()

    def test_pre_news_30m_cancels_only_affected_v4_limits(self):
        ev_time = datetime.now(timezone.utc) + timedelta(minutes=20)
        self.bot.news_filter.events = [
            {"title": "BOJ Policy Rate", "country": "JPY", "is_critical": True, "time_utc": ev_time}
        ]
        self.bot.news_filter._ensure_fresh_cache = lambda: None
        self.bot.mt5_client.cancel_pending_order.return_value = (True, "OK")

        pendings = [
            OrderRecord(7001, "JP225m", "BUY_LIMIT", 3.0, 40000.0, 39800.0, 40500.0, BOT_MAGIC_V4_LIM, "V4_JP"),
            OrderRecord(7002, "USOILm", "BUY_LIMIT", 0.01, 70.0, 69.5, 71.25, BOT_MAGIC_V4_LIM, "V4_OIL_LIM"),
            OrderRecord(7003, "JP225m", "BUY_LIMIT", 3.0, 39900.0, 39700.0, 40400.0, 0, "manual"),
        ]
        self.bot._check_upcoming_news_alerts(pendings)

        cancelled = [c.args[0] for c in self.bot.mt5_client.cancel_pending_order.call_args_list]
        self.assertEqual(cancelled, [7001])
        self.bot.notifier.notify_news_alert.assert_called_once()

    def test_heartbeat_logs_once_per_15m_slot(self):
        vn_tz = timezone(timedelta(hours=7))
        t1 = datetime(2026, 12, 9, 23, 30, 5, tzinfo=vn_tz)
        t2 = datetime(2026, 12, 9, 23, 35, 0, tzinfo=vn_tz)
        t3 = datetime(2026, 12, 9, 23, 45, 2, tzinfo=vn_tz)
        st = {"XAUUSDm": "OK(20p)", "USOILm": "OK(14p)", "BTCUSDm": "OK(640p)", "ETHUSDm": "OK(100p)", "JP225m": "OK(62p)"}

        self.assertTrue(self.bot._maybe_log_heartbeat(self.acc, [], [], {}, st, now_vn=t1))
        self.assertFalse(self.bot._maybe_log_heartbeat(self.acc, [], [], {}, st, now_vn=t2))
        self.assertTrue(self.bot._maybe_log_heartbeat(self.acc, [], [], {}, st, now_vn=t3))

    def test_telegram_formatters_clean_html_and_currency(self):
        sent_messages = []
        notifier = TelegramNotifier(credentials=None)
        notifier.send_message = lambda text, **kwargs: (sent_messages.append(text), True)[1]

        notifier.notify_startup("real", 267899463, "Exness-MT5Real39", 69.54, 69.54, ["XAUUSDm", "JP225m"])
        notifier.notify_limit_placed(
            symbol="USOILm", direction="BUY", lot=0.01, price=81.500, sl=80.900, tp=83.000,
            risk_usd=6.0, rr=2.5, score=None, archetype_name="V4_OIL_LIM", ticket=101,
            market_price=None, balance=69.54, reasons=["Plugin: RetraceLimit", "H1 < 2 ATR"],
            digits=3, ttl_minutes=30.0, exit_policy_desc="Dời BE khi >= +1.0R -> TP gốc",
        )
        notifier.notify_limit_filled(
            symbol="JP225m", direction="BUY", lot=3.00, price=60161.9, ticket=102,
            sl=59961.9, tp=60761.9, digits=1, archetype_name="V4_JP225_BRK",
            reasons=["Phá vỡ Donchian(20)"], risk_usd=3.72, rr=3.0, balance=69.54,
            strategy_type="V4 DONCHIAN", timeframe="M15",
            exit_policy_desc="Chandelier H1 2.0 ATR (từ +1.3R)",
        )
        notifier.notify_trailing_sl(
            102, "JP225m", "BUY", 60161.9, 60300.0, 60500.0, "Chandelier <H1>", 1.69, digits=1
        )
        notifier.notify_trade_closed(
            "XAUUSDm", "BUY", 0.01, 3785.0, 3777.0, -8.0, -1.0, "Hit SL", ticket=103, digits=3, archetype_name="V4_XAU_PB"
        )
        notifier.notify_daily_summary(
            "2026-12-09", 3, 2, 1, -2.50, 66.7, 10.0, "JP225m", -8.0, "XAUUSDm", 67.04, 67.04
        )
        notifier.notify_news_alert(
            "Core CPI m/m", "USD", 29.9, ["XAUUSDm", "USOILm", "JP225m"],
            cancelled_orders_count=1, actions_taken=["Hủy BUY_LIMIT USOILm #99"],
            event_time_str="20:30 VN 10/12", forecast_str="0.3%", previous_str="0.2%",
        )
        notifier.notify_limit_cancelled("USOILm", 104, "SELL_LIMIT", 81.265, "Giá chạy xa >= 1.25R", digits=3)
        notifier.notify_breakeven_hit(105, "USOILm", "SELL", 80.989, 80.950, 80.400, 1.07, digits=3)
        notifier.notify_partial_close(105, "USOILm", "SELL", 0.01, 1.20)
        notifier.notify_timeout_close(105, "USOILm", "SELL", 45.0, "Trước tin CPI (< 10p)", "PRE_NEWS_EXIT_CUTLOSS")
        notifier.notify_circuit_breaker("Drawdown >= 25% (< $50)")

        self.assertEqual(len(sent_messages), 12)
        valid_tag_re = re.compile(r"</?(?:b|i|code)>")
        for msg in sent_messages:
            self.assertNotIn("4 Trục", msg)
            self.assertNotIn("Bot V2", msg)
            self.assertNotIn("$-", msg)
            self.assertEqual(msg.count("<b>"), msg.count("</b>"))
            self.assertEqual(msg.count("<code>"), msg.count("</code>"))
            self.assertEqual(msg.count("<i>"), msg.count("</i>"))
            # Tuyệt đối không còn ký tự '<' chưa escape ngoài các thẻ HTML Telegram hợp lệ
            stripped = valid_tag_re.sub("", msg)
            self.assertNotIn("<", stripped, f"Phát hiện '<' chưa escape trong Telegram HTML:\n{msg}")

        # JP225m không bị gắn '$' trước điểm chỉ số
        self.assertIn("60161.9", sent_messages[2])
        self.assertNotIn("$60161.9", sent_messages[2])
        self.assertIn("1:3.00", sent_messages[2])
        self.assertIn("Chandelier &lt;H1&gt;", sent_messages[3])
        self.assertIn("-$8.00", sent_messages[4])
        self.assertIn("-$2.50", sent_messages[5])


if __name__ == "__main__":
    unittest.main()
