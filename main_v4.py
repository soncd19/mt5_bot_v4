# -*- coding: utf-8 -*-
"""
mt5_bot_v4/main_v4.py

Bot V4 — Multi-Engine Adaptive Portfolio Orchestrator:
Kiến trúc 2 luồng song song đồng bộ khóa (RLock):
1. Luồng Phòng Thủ Realtime (DefenseThread - 2s):
   - Giám sát toàn bộ vị thế V4 (magic 202611-202614) theo đúng ExitPolicy từng chiến thuật
     (HOLD_TO_TP, BE_AT_R 1.0R, CHANDELIER_H1 2.0/2.2 ATR, EXIT_NEWS_BE_3H tự đóng sau 180p).
   - Phòng thủ phân tầng trước tin đỏ (<= 10 phút).
   - Phát hiện vị thế đóng -> ghi trade_history.csv, kích hoạt Post-Loss Cooldown và báo Telegram.
2. Luồng Săn Tín Hiệu Đa Tài Sản (Main Hunting Loop - 15s):
   - Kiểm soát Drawdown Circuit Breaker, cảnh báo & hủy lệnh chờ trước tin đỏ 30 phút.
   - Quản lý vòng đời lệnh chờ Retrace-LIMIT (TTL 30p, hủy khi vỡ SL hoặc giá chạy xa >= 1.25R).
   - Điều phối 5 tài sản lệch phiên (XAUUSDm, USOILm, BTCUSDm, ETHUSDm, JP225m) qua PortfolioRouter
     (M15-first short-circuit, bỏ qua H4 cho JP225m) và kiểm soát rủi ro cụm Crypto (<= $8.50) + toàn danh mục ($14.50).
"""

import argparse
import json
import logging
import os
import signal
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from logging.handlers import RotatingFileHandler
from typing import Any, Dict, List, Optional, Set, Tuple

# Đảm bảo root thư mục mt5_bot_v4 luôn ở đầu sys.path
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from config.connections import load_credentials
from config.settings import BOT_MAGIC_V4_ALL, BOT_MAGIC_V4_NEWS, get_settings
from config.strategy_matrix import ExitPolicy, STRATEGY_MATRIX, resolve_exit_policy
from config.symbols import get_symbol_config
from core.daily_reporter import DailyReporter
from core.mt5_client import AccountState, LiveSymbolQuote, MT5Client, OrderRecord
from core.news_filter import NewsFilter
from core.notifier import TelegramNotifier, _fmt_usd
from core.portfolio_router import PortfolioRouter
from core.position_guardian import PositionGuardian
from core.risk_manager import RiskManager
from core.session_guardian import SessionGuardian
from market.indicators import calculate_atr
from strategies.base import StrategyOrder
from strategies.news_breakout_5m import NewsBreakout5mStrategy

VN_TZ = timezone(timedelta(hours=7))
BUILD_ID = "v4.2-news-breakout"


def setup_logging(env_name: str, data_dir: str = "logs") -> logging.Logger:
    """Thiết lập hệ thống log xoay vòng (RotatingFileHandler + Console UTF-8)."""
    log_dir = os.path.join(BASE_DIR, data_dir)
    os.makedirs(log_dir, exist_ok=True)
    log_file = os.path.join(log_dir, f"bot_v4_{env_name}.log")

    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    root = logging.getLogger()
    root.setLevel(logging.INFO)
    if not root.handlers:
        fmt = logging.Formatter("%(asctime)s | %(levelname)-7s | %(name)-24s | %(message)s")
        fh = RotatingFileHandler(log_file, maxBytes=10 * 1024 * 1024, backupCount=5, encoding="utf-8")
        fh.setFormatter(fmt)
        ch = logging.StreamHandler(sys.stdout)
        ch.setFormatter(fmt)
        root.addHandler(fh)
        root.addHandler(ch)

    return logging.getLogger("BotV4")


def format_exit_policy_desc(policy: ExitPolicy) -> str:
    """Mô tả ngắn gọn ExitPolicy để hiển thị trên Telegram và log."""
    timeout_suffix = f" | Tự đóng sau {policy.max_hold_minutes:.0f}p" if policy.max_hold_minutes > 0 else ""
    if policy.mode == "CHANDELIER_H1":
        return f"Chandelier H1 {policy.trail_atr_mult:.1f} ATR (từ +{policy.trail_start_r:.1f}R){timeout_suffix}"
    if policy.mode == "BE_AT_R":
        return f"Dời BE khi >= +{policy.be_trigger_r:.1f}R -> TP gốc{timeout_suffix}"
    return f"Hold-to-TP (giữ nguyên SL/TP gốc){timeout_suffix}"


class BotV4Orchestrator:
    """Nhạc trưởng điều hành Bot V4 Multi-Engine Adaptive Portfolio."""

    def __init__(
        self,
        env_name: str = "demo",
        dry_run: bool = False,
        data_dir: Optional[str] = None,
    ):
        self.env_name = env_name.lower()
        self.dry_run = dry_run
        self.run_id = datetime.now(VN_TZ).strftime("v4_%Y%m%d_%H%M%S")
        self.data_dir = data_dir or os.path.join(BASE_DIR, "data", self.env_name)
        os.makedirs(self.data_dir, exist_ok=True)

        self.logger = logging.getLogger("BotV4")
        self.settings = get_settings(self.env_name)
        self.active_symbols: List[str] = list(self.settings["active_symbols"])

        # Khởi tạo kết nối & dịch vụ lõi
        self.mt5_creds, tg_creds = load_credentials(self.env_name)
        effective_tg = tg_creds if self.settings.get("telegram_enabled", True) else None

        self.mt5_client = MT5Client(credentials=self.mt5_creds)
        self._mt5_lock = self.mt5_client.lock
        self._state_lock = threading.RLock()

        self.notifier = TelegramNotifier(credentials=effective_tg)
        self.session_guardian = SessionGuardian()
        self.news_filter = NewsFilter(
            cache_dir=self.data_dir,
            pause_before_minutes=int(self.settings.get("news_pause_before_minutes", 15)),
            pause_after_minutes=int(self.settings.get("news_pause_after_minutes", 10)),
        )
        self.risk_manager = RiskManager(
            settings=self.settings,
            state_file=os.path.join(self.data_dir, "drawdown_state.json"),
            bot_magic_numbers=BOT_MAGIC_V4_ALL,
        )
        self.position_guardian = PositionGuardian()
        self.router = PortfolioRouter(
            risk_manager=self.risk_manager,
            strategy_matrix=STRATEGY_MATRIX,
            ledger_path=os.path.join(self.data_dir, "v4_bar_ledger.json"),
            limit_ttl_minutes=float(self.settings.get("limit_ttl_minutes", 30.0)),
        )
        self.news_breakout_strategy = NewsBreakout5mStrategy(
            risk_manager=self.risk_manager,
            ledger_path=os.path.join(self.data_dir, "v4_news_ledger.json"),
            max_sl_points=float(self.settings.get("news_breakout_max_sl_points", 14.0)),
        )
        self.news_breakout_symbols: Set[str] = (
            set(self.settings.get("news_breakout_symbols", ["XAUUSDm"]))
            if self.settings.get("news_breakout_enabled", True)
            else set()
        )
        self.daily_reporter = DailyReporter(
            trade_history_file=os.path.join(self.data_dir, "trade_history.csv"),
            daily_report_state_file=os.path.join(self.data_dir, "daily_report_state.json"),
            notifier=self.notifier,
            mt5_client=self.mt5_client,
            build_id=BUILD_ID,
            run_id=self.run_id,
        )

        # Trạng thái vận hành bền vững
        self.positions_state_file = os.path.join(self.data_dir, "positions_state.json")
        self.position_meta: Dict[str, Dict[str, Any]] = {}
        self.pending_meta: Dict[str, Dict[str, Any]] = {}
        self.known_position_tickets: Set[int] = set()
        self.alerted_news_events: Set[str] = set()
        self._cb_alerted_date: Optional[str] = None
        self._last_heartbeat_slot: Optional[str] = None
        self._last_trail_ts: Dict[int, float] = {}
        self._atr_cache: Dict[Tuple[str, str], Tuple[float, float]] = {}

        self._stop_event = threading.Event()
        self._defense_thread: Optional[threading.Thread] = None
        self._load_positions_state()

    # ── Lưu / khôi phục trạng thái vị thế & lệnh chờ nguyên tử ────────────────

    def _load_positions_state(self) -> None:
        if not os.path.exists(self.positions_state_file):
            return
        try:
            with open(self.positions_state_file, "r", encoding="utf-8") as f:
                raw = json.load(f)
            if isinstance(raw, dict):
                self.position_meta = dict(raw.get("position_meta", {}))
                self.pending_meta = dict(raw.get("pending_meta", {}))
                self.known_position_tickets = {int(k) for k in self.position_meta.keys() if str(k).isdigit()}
        except Exception as e:
            self.logger.warning(f"⚠️ Không thể đọc {self.positions_state_file}: {e}")

    def _save_positions_state(self) -> None:
        try:
            with self._state_lock:
                payload = {
                    "position_meta": self.position_meta,
                    "pending_meta": self.pending_meta,
                    "updated_at": datetime.now(VN_TZ).isoformat(),
                }
            tmp = f"{self.positions_state_file}.tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(payload, f, indent=2, ensure_ascii=False)
            os.replace(tmp, self.positions_state_file)
        except Exception as e:
            self.logger.warning(f"⚠️ Lỗi lưu positions_state atomic: {e}")

    # ── Bộ nhớ đệm ATR 30 giây cho Luồng Phòng Thủ 2s ─────────────────────────

    def _get_cached_atr(self, symbol: str, timeframe: str, ttl_seconds: float = 30.0) -> float:
        key = (symbol, timeframe)
        now = time.time()
        cached = self._atr_cache.get(key)
        if cached and (now - cached[0]) < ttl_seconds:
            return cached[1]

        df = self.mt5_client.get_closed_bars(symbol, timeframe, count=40)
        if df is None or len(df) < 20:
            return cached[1] if cached else 0.0
        atr_val = float(calculate_atr(df, 14).iloc[-1])
        if atr_val > 0:
            self._atr_cache[key] = (now, atr_val)
            return atr_val
        return cached[1] if cached else 0.0

    # ── Quản lý vòng đời lệnh chờ Retrace-LIMIT ───────────────────────────────

    def _manage_pending_limits(
        self,
        pending_orders: List[OrderRecord],
        open_positions: List[OrderRecord],
        quotes_map: Dict[str, LiveSymbolQuote],
    ) -> None:
        """
        Theo dõi toàn bộ lệnh chờ V4 Retrace-LIMIT:
        1. Phát hiện lệnh LIMIT vừa khớp thành vị thế mở -> chuyển metadata + báo Telegram.
        2. Hủy lệnh chờ hết hạn TTL (30 phút = 2 nến M15).
        3. Hủy lệnh chờ nếu giá phá SL gốc hoặc đã phi xa >= 1.25R chưa hồi khớp.
        """
        v4_pendings = {o.ticket: o for o in pending_orders if o.magic in BOT_MAGIC_V4_ALL}
        v4_open_by_ticket = {p.ticket: p for p in open_positions if p.magic in BOT_MAGIC_V4_ALL}
        v4_open_by_sym = {p.symbol: p for p in open_positions if p.magic in BOT_MAGIC_V4_ALL}
        runaway_r = float(self.settings.get("limit_runaway_r", 1.25))
        default_ttl = float(self.settings.get("limit_ttl_minutes", 30.0))
        state_dirty = False

        # 1. Đối soát các lệnh chờ đã lưu metadata nhưng không còn nằm trong pending_orders
        with self._state_lock:
            tracked_keys = list(self.pending_meta.keys())

        for t_str in tracked_keys:
            t_id = int(t_str) if t_str.isdigit() else 0
            if t_id in v4_pendings:
                continue

            with self._state_lock:
                meta = self.pending_meta.pop(t_str, None)
            state_dirty = True
            if not meta:
                continue

            sym = meta.get("symbol", "")
            matched_pos = v4_open_by_ticket.get(t_id)
            if matched_pos is None:
                cand = v4_open_by_sym.get(sym)
                if cand and str(cand.ticket) not in self.position_meta:
                    matched_pos = cand

            if matched_pos is not None:
                pos_key = str(matched_pos.ticket)
                with self._state_lock:
                    self.position_meta[pos_key] = {
                        "symbol": matched_pos.symbol,
                        "direction": matched_pos.order_type,
                        "entry_price": matched_pos.price_open,
                        "initial_sl": matched_pos.sl if matched_pos.sl > 0 else meta.get("sl", 0.0),
                        "initial_tp": matched_pos.tp if matched_pos.tp > 0 else meta.get("tp", 0.0),
                        "strategy_name": meta.get("strategy_name", "retrace_limit"),
                        "comment": matched_pos.comment or meta.get("comment", ""),
                        "magic": matched_pos.magic,
                        "opened_at": time.time(),
                    }
                    self.known_position_tickets.add(matched_pos.ticket)

                sym_cfg = get_symbol_config(matched_pos.symbol)
                policy = resolve_exit_policy(matched_pos.symbol, matched_pos.comment, matched_pos.magic)
                self.logger.info(
                    f"⚡ [LIMIT FILLED] #{matched_pos.ticket} {matched_pos.symbol} {matched_pos.order_type} "
                    f"@ {matched_pos.price_open} ({meta.get('comment', '')})"
                )
                self.notifier.notify_limit_filled(
                    symbol=matched_pos.symbol,
                    direction=matched_pos.order_type,
                    lot=matched_pos.volume,
                    price=matched_pos.price_open,
                    ticket=matched_pos.ticket,
                    sl=matched_pos.sl,
                    tp=matched_pos.tp,
                    digits=sym_cfg.digits,
                    archetype_name=meta.get("comment", "V4_LIM"),
                    reasons=meta.get("reasons"),
                    risk_usd=meta.get("risk_usd"),
                    strategy_type="V4 LIMIT",
                    timeframe="M15",
                    exit_policy_desc=format_exit_policy_desc(policy),
                )

        # 2. Kiểm tra TTL / Vỡ SL / Runaway trên các lệnh chờ V4 đang còn hiệu lực
        now_ts = time.time()
        for ticket, order in v4_pendings.items():
            meta = self.pending_meta.get(str(ticket), {})
            placed_at = float(meta.get("placed_at") or order.time_setup or now_ts)
            ttl_min = float(meta.get("ttl_minutes") or default_ttl)
            age_min = (now_ts - placed_at) / 60.0

            cancel_reason: Optional[str] = None
            if age_min >= ttl_min:
                cancel_reason = f"Hết hạn TTL ({age_min:.1f}p >= {ttl_min:.0f}p)"
            else:
                q = quotes_map.get(order.symbol) or self.mt5_client.get_symbol_quote(order.symbol)
                if q and order.sl > 0 and order.price_open > 0:
                    risk_dist = abs(order.price_open - order.sl)
                    is_buy = "BUY" in order.order_type.upper()
                    if is_buy:
                        if q.bid <= order.sl:
                            cancel_reason = f"Giá Bid ({q.bid}) đã xuyên thủng SL ({order.sl})"
                        elif risk_dist > 0 and (q.bid - order.price_open) >= runaway_r * risk_dist:
                            cancel_reason = (
                                f"Giá đã chạy xa +{(q.bid - order.price_open)/risk_dist:.2f}R "
                                f"(>= {runaway_r:.2f}R) không hồi khớp"
                            )
                    else:
                        if q.ask >= order.sl:
                            cancel_reason = f"Giá Ask ({q.ask}) đã xuyên thủng SL ({order.sl})"
                        elif risk_dist > 0 and (order.price_open - q.ask) >= runaway_r * risk_dist:
                            cancel_reason = (
                                f"Giá đã chạy xa +{(order.price_open - q.ask)/risk_dist:.2f}R "
                                f"(>= {runaway_r:.2f}R) không hồi khớp"
                            )

            if cancel_reason:
                ok, msg = self.mt5_client.cancel_pending_order(ticket)
                if ok:
                    with self._state_lock:
                        self.pending_meta.pop(str(ticket), None)
                    state_dirty = True
                    sym_cfg = get_symbol_config(order.symbol)
                    self.logger.info(f"🧹 [Hủy LIMIT #{ticket}] {order.symbol}: {cancel_reason}")
                    self.notifier.notify_limit_cancelled(
                        symbol=order.symbol,
                        ticket=ticket,
                        order_type=order.order_type,
                        price=order.price_open,
                        reason=cancel_reason,
                        digits=sym_cfg.digits,
                    )
                else:
                    self.logger.warning(f"⚠️ Hủy LIMIT #{ticket} thất bại: {msg}")

        if state_dirty:
            self._save_positions_state()

    # ── Cảnh báo tin đỏ 30 phút & Hủy lệnh chờ bảo vệ ────────────────────────

    def _check_upcoming_news_alerts(self, pending_orders: List[OrderRecord]) -> None:
        upcoming = self.news_filter.get_upcoming_critical_events(within_minutes=30.0)
        active_upper = {s.upper() for s in self.active_symbols}

        for ev in upcoming:
            ev_key = ev["event_key"]
            if ev_key in self.alerted_news_events:
                continue

            relevant_syms = [s for s in ev.get("affected_symbols", []) if s.upper() in active_upper]
            if not relevant_syms:
                self.alerted_news_events.add(ev_key)
                continue

            cancelled_count = 0
            actions_taken: List[str] = []
            for o in pending_orders:
                if o.magic in BOT_MAGIC_V4_ALL and o.symbol in relevant_syms:
                    ok, _ = self.mt5_client.cancel_pending_order(o.ticket)
                    if ok:
                        cancelled_count += 1
                        with self._state_lock:
                            self.pending_meta.pop(str(o.ticket), None)
                        actions_taken.append(f"Hủy {o.order_type} {o.symbol} #{o.ticket}")

            if cancelled_count > 0:
                self._save_positions_state()

            ev_vn = ev["event_time_utc"].astimezone(VN_TZ).strftime("%H:%M VN %d/%m")
            self.notifier.notify_news_alert(
                event_title=ev["title"],
                country=ev["country"],
                minutes_left=ev["minutes_left"],
                affected_symbols=relevant_syms,
                cancelled_orders_count=cancelled_count,
                actions_taken=actions_taken,
                event_time_str=ev_vn,
                forecast_str=ev.get("forecast", ""),
                previous_str=ev.get("previous", ""),
            )
            self.alerted_news_events.add(ev_key)
            self.logger.info(
                f"🚨 [Pre-News 30p] {ev['title']} ({ev['country']}) ảnh hưởng {relevant_syms} | "
                f"Đã hủy {cancelled_count} lệnh chờ V4."
            )

    # ── Luồng Phòng Thủ Realtime (2 giây) ─────────────────────────────────────

    def _handle_closed_positions(self, active_v4_tickets: Set[int]) -> None:
        with self._state_lock:
            closed_tickets = sorted(self.known_position_tickets - active_v4_tickets)

        if not closed_tickets:
            return

        state_dirty = False
        for ticket in closed_tickets:
            deal = self.mt5_client.get_closed_position_deal(ticket)
            with self._state_lock:
                meta = self.position_meta.pop(str(ticket), {})
                self.known_position_tickets.discard(ticket)
                self._last_trail_ts.pop(ticket, None)
            state_dirty = True

            if not deal:
                self.logger.info(f"ℹ️ Vị thế V4 #{ticket} đã đóng nhưng chưa đọc được deal history.")
                continue

            sym = deal["symbol"]
            pnl_usd = float(deal["profit_usd"])
            entry_p = float(meta.get("entry_price") or deal["entry_price"])
            init_sl = float(meta.get("initial_sl") or 0.0)
            close_p = float(deal["close_price"])
            direction = deal["direction"]

            r_mult = 0.0
            if init_sl > 0 and abs(entry_p - init_sl) > 0:
                risk_pts = abs(entry_p - init_sl)
                move_pts = (close_p - entry_p) if direction == "BUY" else (entry_p - close_p)
                r_mult = move_pts / risk_pts

            reason = "Chốt lời / Đóng vị thế"
            if pnl_usd > 0.05:
                reason = "Hit TP / Chốt lãi V4"
            elif pnl_usd < -0.05:
                reason = "Hit SL / Cắt lỗ bảo vệ"
            else:
                reason = "Hòa vốn (Breakeven)"

            self.risk_manager.record_closed_trade(pnl_usd=pnl_usd, symbol=sym, r_multiple=r_mult)
            self.daily_reporter.record_trade_csv(deal, init_sl if init_sl > 0 else None, r_mult, reason)

            sym_cfg = get_symbol_config(sym)
            self.logger.info(
                f"🏁 [CLOSED #{ticket}] {sym} {direction} | PnL=${pnl_usd:+.2f} ({r_mult:+.2f}R) | {reason}"
            )
            self.notifier.notify_trade_closed(
                symbol=sym,
                direction=direction,
                lot=deal["volume"],
                entry_price=entry_p,
                close_price=close_p,
                pnl_usd=pnl_usd,
                r_multiple=r_mult,
                reason=reason,
                ticket=ticket,
                digits=sym_cfg.digits,
                archetype_name=meta.get("comment", deal.get("comment", "")),
            )

        if state_dirty:
            self._save_positions_state()

    def _defense_tick(self) -> None:
        """1 chu kỳ phòng thủ 2 giây cho các vị thế V4 đang mở."""
        with self._mt5_lock:
            if not self.mt5_client.is_connected():
                return
            all_positions = self.mt5_client.get_open_positions()

        v4_positions = [p for p in all_positions if p.magic in BOT_MAGIC_V4_ALL]
        active_tickets = {p.ticket for p in v4_positions}

        # 1. Phát hiện vị thế V4 vừa đóng
        self._handle_closed_positions(active_tickets)

        if not v4_positions:
            return

        state_dirty = False
        for pos in v4_positions:
            pos_key = str(pos.ticket)
            with self._state_lock:
                self.known_position_tickets.add(pos.ticket)
                meta = self.position_meta.get(pos_key)
                if meta is None:
                    meta = {
                        "symbol": pos.symbol,
                        "direction": pos.order_type,
                        "entry_price": pos.price_open,
                        "initial_sl": pos.sl,
                        "initial_tp": pos.tp,
                        "strategy_name": "v4_restored",
                        "comment": pos.comment,
                        "magic": pos.magic,
                        "opened_at": float(pos.time_setup or time.time()),
                    }
                    self.position_meta[pos_key] = meta
                    state_dirty = True

            quote = self.mt5_client.get_symbol_quote(pos.symbol)
            if not quote:
                continue

            is_buy = pos.order_type.upper() == "BUY"
            cur_price = quote.bid if is_buy else quote.ask
            init_sl = float(meta.get("initial_sl") or pos.sl or 0.0)
            init_risk = abs(pos.price_open - init_sl)
            sym_cfg = get_symbol_config(pos.symbol)
            digits = quote.digits or sym_cfg.digits

            # 2. Phòng thủ phân tầng trước tin đỏ <= 10 phút
            countdown = self.news_filter.get_event_countdown(pos.symbol, within_minutes=10.0)
            if countdown is not None and init_risk > 0:
                ev_title, mins_left = countdown
                pn_act = self.position_guardian.evaluate_pre_news_defense(
                    entry_price=pos.price_open,
                    current_price=cur_price,
                    current_sl=pos.sl,
                    direction=pos.order_type,
                    current_lot=pos.volume,
                    initial_risk_pts=init_risk,
                    event_title=ev_title,
                    minutes_to_news=mins_left,
                    min_lot=max(quote.min_lot, sym_cfg.min_lot),
                    lot_step=quote.lot_step or sym_cfg.lot_step,
                    digits=digits,
                )
                if pn_act.action_type == "CLOSE_MARKET":
                    ok, _ = self.mt5_client.close_position(pos.ticket)
                    if ok:
                        hold_min = (time.time() - float(meta.get("opened_at", time.time()))) / 60.0
                        self.notifier.notify_timeout_close(
                            pos.ticket, pos.symbol, pos.order_type, hold_min, pn_act.reason, pn_act.stage_name
                        )
                    continue
                if pn_act.action_type == "PARTIAL_CLOSE":
                    ok, _ = self.mt5_client.close_position(pos.ticket, volume=pn_act.close_volume)
                    if ok:
                        self.notifier.notify_partial_close(
                            pos.ticket, pos.symbol, pos.order_type, pn_act.close_volume, pn_act.current_r
                        )
                    if pn_act.new_sl and pn_act.new_sl != pos.sl:
                        self.mt5_client.modify_position_sl_tp(pos.ticket, pn_act.new_sl, pos.tp)
                    continue
                if pn_act.action_type == "MOVE_SL":
                    ok, _ = self.mt5_client.modify_position_sl_tp(pos.ticket, pn_act.new_sl, pos.tp)
                    if ok:
                        self.notifier.notify_trailing_sl(
                            pos.ticket, pos.symbol, pos.order_type, pos.price_open,
                            pn_act.new_sl, cur_price, "Khóa trước tin đỏ", pn_act.current_r, digits
                        )
                    continue

            # 3. Đánh giá ExitPolicy của chiến thuật V4 (kèm Timeout 180p cho NewsBreakout5m)
            policy = resolve_exit_policy(pos.symbol, pos.comment or meta.get("comment", ""), pos.magic)
            if policy.mode == "HOLD_TO_TP" and policy.max_hold_minutes <= 0:
                continue

            hold_minutes = max(0.0, (time.time() - float(meta.get("opened_at") or pos.time_setup or time.time())) / 60.0)
            cur_atr = (
                self._get_cached_atr(pos.symbol, "H1")
                if policy.mode == "CHANDELIER_H1"
                else self._get_cached_atr(pos.symbol, "M15")
            )
            action = self.position_guardian.evaluate_position_defense(
                entry_price=pos.price_open,
                current_price=cur_price,
                initial_sl=init_sl,
                current_sl=pos.sl,
                direction=pos.order_type,
                digits=digits,
                policy=policy,
                current_atr=cur_atr,
                hold_minutes=hold_minutes,
            )
            if action.action_type == "CLOSE_MARKET":
                ok, msg = self.mt5_client.close_position(pos.ticket)
                if ok:
                    self.logger.info(f"⌛ [Defense #{pos.ticket}] {pos.symbol}: {action.reason}")
                    self.notifier.notify_timeout_close(
                        pos.ticket, pos.symbol, pos.order_type, hold_minutes, action.reason, action.stage_name
                    )
                else:
                    self.logger.warning(f"⚠️ Đóng timeout #{pos.ticket} thất bại: {msg}")
                continue
            if action.action_type == "MOVE_SL":
                # Cooldown 30s cho các nấc Chandelier tiếp theo (lần khóa bảo vệ đầu tiên luôn chạy ngay)
                if action.stage_name == "V4_CHANDELIER_TRAIL" and self.risk_manager.is_position_risk_free(pos):
                    last_ts = self._last_trail_ts.get(pos.ticket, 0.0)
                    if (time.time() - last_ts) < 30.0:
                        continue

                ok, msg = self.mt5_client.modify_position_sl_tp(pos.ticket, action.new_sl, pos.tp)
                if ok:
                    if action.stage_name == "V4_CHANDELIER_TRAIL":
                        self._last_trail_ts[pos.ticket] = time.time()
                    self.logger.info(f"🛡️ [Defense #{pos.ticket}] {pos.symbol}: {action.reason}")
                    if action.stage_name == "V4_BREAKEVEN":
                        self.notifier.notify_breakeven_hit(
                            pos.ticket, pos.symbol, pos.order_type, pos.price_open,
                            action.new_sl, cur_price, action.current_r, digits
                        )
                    else:
                        self.notifier.notify_trailing_sl(
                            pos.ticket, pos.symbol, pos.order_type, pos.price_open,
                            action.new_sl, cur_price, "Chandelier H1", action.current_r, digits
                        )
                else:
                    self.logger.warning(f"⚠️ Dời SL #{pos.ticket} thất bại: {msg}")

        if state_dirty:
            self._save_positions_state()

    def _defense_loop(self) -> None:
        self.logger.info("🛡️ [DefenseThread-2s] Luồng phòng thủ V4 đã khởi động.")
        while not self._stop_event.is_set():
            try:
                self._defense_tick()
            except Exception as e:
                self.logger.error(f"❌ [DefenseThread] Ngoại lệ: {e}", exc_info=True)
            self._stop_event.wait(2.0)

    # ── Đặt lệnh từ StrategyOrder đã duyệt ────────────────────────────────────

    def _execute_strategy_order(
        self,
        order: StrategyOrder,
        account: AccountState,
        open_positions: List[OrderRecord],
        pending_orders: List[OrderRecord],
        quotes_map: Dict[str, LiveSymbolQuote],
    ) -> bool:
        """Kiểm tra rủi ro danh mục lần cuối và thực thi lệnh Market hoặc Retrace-LIMIT."""
        ok_port, port_reason = self.risk_manager.check_portfolio_risk(
            account=account,
            open_positions=open_positions,
            pending_orders=pending_orders,
            new_risk_usd=order.risk_usd,
            symbol=order.symbol,
            quotes_map=quotes_map,
        )
        if not ok_port:
            self.logger.info(f"🚫 [{order.symbol}] [{order.strategy_name}] Bị chặn danh mục: {port_reason}")
            return False

        sym_cfg = get_symbol_config(order.symbol)
        is_limit = "LIMIT" in order.order_type.upper()

        if self.dry_run:
            self.logger.info(
                f"🧪 [DRY-RUN] Sẽ đặt {order.order_type} {order.symbol} {order.lot}L @ {order.price} "
                f"| SL={order.sl} | TP={order.tp} | Risk=${order.risk_usd:.2f} | {order.comment}"
            )
            return True

        if is_limit:
            ok, ticket, msg = self.mt5_client.place_limit_order(
                symbol=order.symbol,
                direction=order.direction,
                volume=order.lot,
                price=order.price,
                sl=order.sl,
                tp=order.tp,
                comment=order.comment,
                magic=order.magic,
                ttl_minutes=order.ttl_minutes or float(self.settings.get("limit_ttl_minutes", 30.0)),
            )
            if not ok:
                self.logger.warning(f"⚠️ [{order.symbol}] Đặt LIMIT thất bại: {msg}")
                return False

            if order.magic == BOT_MAGIC_V4_NEWS:
                self.news_breakout_strategy.record_executed_event(order.symbol, order.signal_bar_ts)
            else:
                self.router.record_executed_bar(order.symbol, order.signal_bar_ts)
            with self._state_lock:
                self.pending_meta[str(ticket)] = {
                    "symbol": order.symbol,
                    "direction": order.direction,
                    "price": order.price,
                    "sl": order.sl,
                    "tp": order.tp,
                    "risk_dist": abs(order.price - order.sl),
                    "risk_usd": order.risk_usd,
                    "strategy_name": order.strategy_name,
                    "comment": order.comment,
                    "magic": order.magic,
                    "placed_at": time.time(),
                    "ttl_minutes": order.ttl_minutes or float(self.settings.get("limit_ttl_minutes", 30.0)),
                    "reasons": list(order.reasons),
                }
            self._save_positions_state()

            q = quotes_map.get(order.symbol)
            mkt_p = (q.ask if order.direction == "BUY" else q.bid) if q else None
            self.notifier.notify_limit_placed(
                symbol=order.symbol,
                direction=order.direction,
                lot=order.lot,
                price=order.price,
                sl=order.sl,
                tp=order.tp,
                risk_usd=order.risk_usd,
                rr=order.rr_ratio,
                score=None,
                archetype_name=order.comment,
                ticket=ticket,
                market_price=mkt_p,
                balance=account.balance,
                reasons=list(order.reasons),
                digits=sym_cfg.digits,
                strategy_type="V4 LIMIT",
                timeframe=order.timeframe,
                ttl_minutes=order.ttl_minutes or float(self.settings.get("limit_ttl_minutes", 30.0)),
                exit_policy_desc=format_exit_policy_desc(order.exit_policy),
            )
            return True

        # Lệnh Market (PullbackMarketStrategy hoặc DonchianBreakoutStrategy)
        ok, ticket, msg = self.mt5_client.place_market_order(
            symbol=order.symbol,
            direction=order.direction,
            volume=order.lot,
            sl=order.sl,
            tp=order.tp,
            comment=order.comment,
            magic=order.magic,
        )
        if not ok:
            self.logger.warning(f"⚠️ [{order.symbol}] Khớp MARKET thất bại: {msg}")
            return False

        if order.magic == BOT_MAGIC_V4_NEWS:
            self.news_breakout_strategy.record_executed_event(order.symbol, order.signal_bar_ts)
        else:
            self.router.record_executed_bar(order.symbol, order.signal_bar_ts)
        with self._state_lock:
            self.position_meta[str(ticket)] = {
                "symbol": order.symbol,
                "direction": order.direction,
                "entry_price": order.price,
                "initial_sl": order.sl,
                "initial_tp": order.tp,
                "strategy_name": order.strategy_name,
                "comment": order.comment,
                "magic": order.magic,
                "opened_at": time.time(),
            }
            self.known_position_tickets.add(ticket)
        self._save_positions_state()

        self.notifier.notify_limit_filled(
            symbol=order.symbol,
            direction=order.direction,
            lot=order.lot,
            price=order.price,
            ticket=ticket,
            sl=order.sl,
            tp=order.tp,
            digits=sym_cfg.digits,
            archetype_name=order.comment,
            reasons=list(order.reasons),
            risk_usd=order.risk_usd,
            rr=order.rr_ratio,
            balance=account.balance,
            strategy_type=f"V4 {order.strategy_name.split('_')[0].upper()}",
            timeframe=order.timeframe,
            exit_policy_desc=format_exit_policy_desc(order.exit_policy),
        )
        return True

    # ── Báo cáo tổng kết ngày lúc 07:00 VN ────────────────────────────────────

    def _maybe_send_daily_report(self) -> None:
        now_vn = datetime.now(VN_TZ)
        if now_vn.hour == 7 and now_vn.minute < 15:
            yesterday = (now_vn - timedelta(days=1)).strftime("%Y-%m-%d")
            if self.daily_reporter.last_daily_report_date != yesterday:
                self.daily_reporter.send_daily_summary_report(target_date=yesterday)

    # ── Nhịp tim (Heartbeat) mỗi 15 phút theo khung đóng nến M15 ──────────────

    def _maybe_log_heartbeat(
        self,
        account: AccountState,
        open_positions: List[OrderRecord],
        pending_orders: List[OrderRecord],
        quotes_map: Dict[str, LiveSymbolQuote],
        symbol_status: Dict[str, str],
        now_vn: Optional[datetime] = None,
    ) -> bool:
        """Ghi 1 dòng nhịp tim tóm tắt trạng thái tài khoản & 5 tài sản mỗi slot 15 phút (M15)."""
        cur_vn = now_vn or datetime.now(VN_TZ)
        slot_min = (cur_vn.minute // 15) * 15
        slot_key = cur_vn.strftime(f"%Y-%m-%d %H:{slot_min:02d}")
        if self._last_heartbeat_slot == slot_key:
            return False
        self._last_heartbeat_slot = slot_key

        v4_open = [p for p in open_positions if p.magic in BOT_MAGIC_V4_ALL]
        v4_pend = [o for o in pending_orders if o.magic in BOT_MAGIC_V4_ALL]

        # Tính nhanh tổng rủi ro đang gánh (giống RiskManager)
        total_risk = 0.0
        for rec in open_positions:
            if not self.risk_manager.is_position_risk_free(rec) and rec.sl > 0:
                q = quotes_map.get(rec.symbol)
                if q and q.tick_size > 0 and q.tick_value > 0:
                    total_risk += (abs(rec.price_open - rec.sl) / q.tick_size) * q.tick_value * rec.volume
        for rec in v4_pend:
            if rec.sl > 0 and rec.price_open > 0:
                q = quotes_map.get(rec.symbol)
                if q and q.tick_size > 0 and q.tick_value > 0:
                    total_risk += (abs(rec.price_open - rec.sl) / q.tick_size) * q.tick_value * rec.volume

        port_cap = max(
            account.equity * float(self.settings.get("max_portfolio_risk_percent", 0.15)),
            float(self.settings.get("small_account_portfolio_floor_usd", 14.50))
            if account.balance < 250.0
            else 0.0,
        )
        short_names = {
            "XAUUSDm": "XAU",
            "USOILm": "OIL",
            "BTCUSDm": "BTC",
            "ETHUSDm": "ETH",
            "JP225m": "JP225",
        }
        status_str = " | ".join(
            f"{short_names.get(s, s)}:{symbol_status.get(s, 'N/A')}" for s in self.active_symbols
        )
        self.logger.info(
            f"💓 [HEARTBEAT {cur_vn.strftime('%H:%M')} VN] "
            f"Bal=${account.balance:.2f} | Eq=${account.equity:.2f} (DayPnL={_fmt_usd(self.risk_manager.daily_pnl, signed=True)}) | "
            f"Open={len(v4_open)} Pend={len(v4_pend)} | Risk=${total_risk:.2f}/${port_cap:.2f} | {status_str}"
        )
        return True

    # ── Chu kỳ quét thị trường chính (15 giây) ────────────────────────────────

    def run_cycle(self) -> int:
        """Chạy 1 vòng quét đầy đủ trên 5 tài sản V4. Trả về số lệnh đã đặt thành công."""
        if not self.mt5_client.is_connected():
            if not self.mt5_client.connect():
                self.logger.warning("⚠️ Mất kết nối MT5, sẽ thử lại chu kỳ sau.")
                return 0

        self._maybe_send_daily_report()

        account = self.mt5_client.get_account_state()
        if not account:
            return 0

        open_positions = self.mt5_client.get_open_positions()
        pending_orders = self.mt5_client.get_pending_orders()
        quotes_map: Dict[str, LiveSymbolQuote] = {}
        for sym in self.active_symbols:
            q = self.mt5_client.get_symbol_quote(sym)
            if q:
                quotes_map[sym] = q
        for rec in open_positions + pending_orders:
            if rec.symbol not in quotes_map:
                q = self.mt5_client.get_symbol_quote(rec.symbol)
                if q:
                    quotes_map[rec.symbol] = q

        # 1. Cảnh báo tin đỏ 30p & hủy lệnh chờ bảo vệ
        self._check_upcoming_news_alerts(pending_orders)

        # 2. Quản lý vòng đời lệnh chờ Retrace-LIMIT (filled / TTL / runaway)
        self._manage_pending_limits(pending_orders, open_positions, quotes_map)

        # 3. Kiểm tra Circuit Breaker toàn tài khoản
        dd_ok, dd_msg = self.risk_manager.check_daily_drawdown(account)
        if not dd_ok:
            today = datetime.now(VN_TZ).strftime("%Y-%m-%d")
            if self._cb_alerted_date != today:
                self._cb_alerted_date = today
                self.notifier.notify_circuit_breaker(dd_msg)
            self.logger.warning(f"🚨 [Drawdown Gate] {dd_msg}")
            self._maybe_log_heartbeat(
                account, open_positions, pending_orders, quotes_map,
                {s: "CB_LOCK" for s in self.active_symbols},
            )
            return 0

        v4_open_syms = {p.symbol for p in open_positions if p.magic in BOT_MAGIC_V4_ALL}
        v4_pend_syms = {o.symbol for o in pending_orders if o.magic in BOT_MAGIC_V4_ALL}
        v4_busy_syms = v4_open_syms | v4_pend_syms

        is_rollover, rollover_msg = self.session_guardian.is_rollover_window()
        orders_placed = 0
        symbol_status: Dict[str, str] = {}

        for sym in self.active_symbols:
            sym_cfg = get_symbol_config(sym)
            if not sym_cfg.enabled:
                symbol_status[sym] = "OFF"
                continue
            if sym in v4_open_syms:
                symbol_status[sym] = "OPEN"
                continue
            if sym in v4_pend_syms:
                symbol_status[sym] = "PEND"
                continue

            is_open, _ = self.session_guardian.is_market_open(sym_cfg)
            if not is_open:
                symbol_status[sym] = "CLOSED"
                continue
            if is_rollover and sym_cfg.asset_class != "crypto":
                self.logger.debug(f"🌙 [{sym}] Bỏ qua cửa sổ Rollover: {rollover_msg}")
                symbol_status[sym] = "ROLL"
                continue

            in_mon_cd, _ = self.session_guardian.is_monday_open_cooldown(sym_cfg)
            if in_mon_cd:
                symbol_status[sym] = "MON_CD"
                continue

            in_loss_cd, _, cd_reason = self.risk_manager.is_in_loss_cooldown(sym)
            if in_loss_cd:
                self.logger.debug(f"[{sym}] {cd_reason}")
                symbol_status[sym] = "COOLDOWN"
                continue

            quote = quotes_map.get(sym)
            if not quote:
                symbol_status[sym] = "NO_QUOTE"
                continue

            # Plugin 4 (V4.2): Post-News 5m Range Breakout trên XAUUSDm (thức dậy duy nhất trong [T+5p, T+35p] sau tin đỏ USD)
            if sym in self.news_breakout_symbols:
                news_order = self.news_breakout_strategy.scan_symbol(
                    mt5_client=self.mt5_client,
                    news_filter=self.news_filter,
                    symbol_cfg=sym_cfg,
                    account=account,
                    quote=quote,
                )
                if news_order is not None:
                    if self._execute_strategy_order(news_order, account, open_positions, pending_orders, quotes_map):
                        orders_placed += 1
                        v4_busy_syms.add(sym)
                        symbol_status[sym] = "NEWS_PLACED"
                        open_positions = self.mt5_client.get_open_positions()
                        pending_orders = self.mt5_client.get_pending_orders()
                    else:
                        symbol_status[sym] = "NEWS_BLK"
                    continue

            in_news, news_reason = self.news_filter.is_news_blackout(sym)
            if in_news:
                self.logger.debug(f"[{sym}] {news_reason}")
                symbol_status[sym] = "NEWS"
                continue

            if quote.spread_points > sym_cfg.max_spread_pts:
                self.logger.info(
                    f"⚠️ [{sym}] Spread {quote.spread_points:.1f} > trần {sym_cfg.max_spread_pts:.1f} pts"
                )
                symbol_status[sym] = f"WIDE({quote.spread_points:.0f}p)"
                continue

            symbol_status[sym] = f"OK({quote.spread_points:.0f}p)"

            order = self.router.scan_symbol(
                mt5_client=self.mt5_client,
                symbol_cfg=sym_cfg,
                account=account,
                quote=quote,
            )
            if order is None:
                continue

            if self._execute_strategy_order(order, account, open_positions, pending_orders, quotes_map):
                orders_placed += 1
                v4_busy_syms.add(sym)
                symbol_status[sym] = "PLACED"
                # Refresh open/pending để các cặp tiếp theo trong cùng chu kỳ thấy rủi ro vừa cộng thêm
                open_positions = self.mt5_client.get_open_positions()
                pending_orders = self.mt5_client.get_pending_orders()

        self._maybe_log_heartbeat(account, open_positions, pending_orders, quotes_map, symbol_status)
        return orders_placed

    # ── Khởi động & Dừng an toàn ──────────────────────────────────────────────

    def start(self, run_once: bool = False) -> None:
        self.logger.info(
            f"🚀 Khởi động BOT V4 ({BUILD_ID} | env={self.env_name.upper()} | dry_run={self.dry_run})"
        )
        if not self.mt5_client.connect():
            self.logger.error("❌ Không thể kết nối MT5. Kiểm tra terminal & file .env.")
            return

        acc = self.mt5_client.get_account_state()
        if acc:
            self.risk_manager.reset_daily_baseline(acc.equity, acc.balance, force=False)
            server_name = self.mt5_creds.server or "MT5"
            self.logger.info(
                f"💼 Tài khoản #{acc.login} ({server_name}) | Bal=${acc.balance:.2f} | Eq=${acc.equity:.2f}"
            )
            if not run_once and not self.dry_run:
                self.notifier.notify_startup(
                    env_name=self.env_name,
                    login=acc.login,
                    server=server_name,
                    balance=acc.balance,
                    equity=acc.equity,
                    active_symbols=self.active_symbols,
                    portfolio_cap_usd=float(self.settings.get("small_account_portfolio_floor_usd", 14.50)),
                    crypto_cap_usd=float(self.settings.get("crypto_cluster_max_risk_usd", 8.50)),
                    news_before_min=int(self.settings.get("news_pause_before_minutes", 15)),
                    news_after_min=int(self.settings.get("news_pause_after_minutes", 10)),
                )

        if run_once:
            placed = self.run_cycle()
            self.logger.info(f"✅ Chạy xong 1 chu kỳ (--once). Số lệnh kích hoạt: {placed}")
            self.stop()
            return

        self._defense_thread = threading.Thread(
            target=self._defense_loop, name="V4-Defense-2s", daemon=True
        )
        self._defense_thread.start()

        poll_sec = float(self.settings.get("poll_interval_seconds", 15))
        try:
            while not self._stop_event.is_set():
                try:
                    self.run_cycle()
                except Exception as e:
                    self.logger.error(f"❌ Lỗi trong vòng quét chính V4: {e}", exc_info=True)
                self._stop_event.wait(poll_sec)
        finally:
            self.stop()

    def stop(self) -> None:
        if self._stop_event.is_set():
            return
        self.logger.info("🛑 Đang dừng Bot V4 an toàn...")
        self._stop_event.set()
        if self._defense_thread and self._defense_thread.is_alive():
            self._defense_thread.join(timeout=5.0)
        self._save_positions_state()
        self.mt5_client.disconnect()
        self.logger.info("👋 Bot V4 đã dừng an toàn.")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Bot V4 — Multi-Engine Adaptive Portfolio Trader")
    parser.add_argument("--env", choices=["demo", "real"], default="demo", help="Môi trường giao dịch (mặc định: demo)")
    parser.add_argument("--once", action="store_true", help="Chỉ chạy 1 chu kỳ quét rồi thoát")
    parser.add_argument("--dry-run", action="store_true", help="Kết nối & quét tín hiệu thật nhưng không gửi lệnh lên MT5")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    setup_logging(args.env)
    bot = BotV4Orchestrator(env_name=args.env, dry_run=args.dry_run)

    def _sig_handler(signum, _frame):
        logging.getLogger("BotV4").info(f"⚡ Nhận tín hiệu dừng hệ thống ({signum})...")
        bot.stop()

    signal.signal(signal.SIGINT, _sig_handler)
    signal.signal(signal.SIGTERM, _sig_handler)
    bot.start(run_once=args.once)


if __name__ == "__main__":
    main()
