# -*- coding: utf-8 -*-
"""
mt5_bot_v4/strategies/news_breakout_5m.py

Plugin 4 — NewsBreakout5mStrategy (Magic 202614, V4.2):
Chiến thuật đánh sóng tiếp diễn sau tin đỏ Mỹ trên XAUUSDm (Post-News 5m Range Close-Breakout):
- Ngủ đông 98% thời gian; chỉ thức dậy trong cửa sổ [T+5p, T+35p] sau tin đỏ USD (CPI, NFP, PCE, FOMC, Retail, ISM...).
- Tuyệt đối đứng ngoài 5 phút đầu tiên (T+0 -> T+5p) để né quét râu 2 đầu và giãn spread.
- Yêu cầu cây nến M5 tin tức đầu tiên có xung lực thể chế sạch:
    Range >= 1.8 ATR_M5(trước tin) | RVOL >= 1.8x (so MA30) | Body >= 55% Range.
- Tầng đồng thuận Vĩ mô (FXStreet Actual vs Consensus):
    Nếu số liệu Thực tế đã công bố và tổng điểm USD rõ ràng NGƯỢC CHIỀU cây nến tin -> VETO chống bẫy thanh khoản.
    Nếu đồng thuận hoặc chưa có số Actual -> đi tiếp theo hành động giá.
- Xác nhận phá vỡ bằng GIÁ ĐÓNG CỬA NẾN M5 (CloseBreak): chỉ vào lệnh Market khi nến M5 tiếp theo đóng vượt High/Low cây nến tin.
- Rủi ro an toàn tài khoản nhỏ: SL = clamp(0.70 * Range_tin, [3.5, 14.0]), loại cú sốc quái vật (> 22.4),
  TP = 2.0R, dời BE tại +1.0R và tự đóng sau 3 giờ (EXIT_NEWS_BE_3H). Single-shot mỗi khung giờ tin.
"""

import json
import logging
import os
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

import pandas as pd

from config.settings import BOT_MAGIC_V4_NEWS
from config.strategy_matrix import EXIT_NEWS_BE_3H
from config.symbols import SymbolConfig
from core.mt5_client import AccountState, LiveSymbolQuote, MT5Client
from core.news_filter import NewsFilter
from core.risk_manager import RiskManager
from market.indicators import calculate_atr
from strategies.base import BaseStrategy, MarketDataBundle, StrategyOrder

logger = logging.getLogger(__name__)


class NewsBreakout5mStrategy(BaseStrategy):
    """Plugin đánh phá vỡ đóng nến M5 hậu tin đỏ Mỹ trên XAUUSDm (Single-Shot, 2-Tier Macro Consensus)."""

    name = "news_breakout_5m"
    magic = BOT_MAGIC_V4_NEWS
    requires_h4 = False

    def __init__(
        self,
        risk_manager: RiskManager,
        ledger_path: Optional[str] = "data/v4_news_ledger.json",
        min_minutes_after: float = 5.0,
        max_minutes_after: float = 38.0,
        min_disp_atr: float = 1.80,
        min_rvol: float = 1.80,
        min_body_ratio: float = 0.55,
        sl_range_frac: float = 0.70,
        min_sl_points: float = 3.5,
        max_sl_points: float = 14.0,
        rr_ratio: float = 2.0,
        max_spread_mult: float = 1.50,
    ):
        super().__init__(risk_manager)
        self.ledger_path = ledger_path
        self.min_minutes_after = min_minutes_after
        self.max_minutes_after = max_minutes_after
        self.min_disp_atr = min_disp_atr
        self.min_rvol = min_rvol
        self.min_body_ratio = min_body_ratio
        self.sl_range_frac = sl_range_frac
        self.min_sl_points = min_sl_points
        self.max_sl_points = max_sl_points
        self.rr_ratio = rr_ratio
        self.max_spread_mult = max_spread_mult
        self._executed_slots: Dict[str, str] = {}
        self.load_ledger()

    # ── Sổ cái Single-Shot nguyên tử theo mốc thời gian tin ───────────────────

    def load_ledger(self) -> None:
        if not self.ledger_path or not os.path.exists(self.ledger_path):
            return
        try:
            with open(self.ledger_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                self._executed_slots = {str(k): str(v) for k, v in data.items()}
        except Exception as e:
            logger.warning(f"⚠️ [NewsBreakout5m] Không thể đọc {self.ledger_path}: {e}")

    def save_ledger(self) -> None:
        if not self.ledger_path:
            return
        try:
            parent = os.path.dirname(self.ledger_path)
            if parent:
                os.makedirs(parent, exist_ok=True)
            # Chỉ giữ tối đa 200 mốc gần nhất để file gọn nhẹ
            if len(self._executed_slots) > 200:
                keys = list(self._executed_slots.keys())[-200:]
                self._executed_slots = {k: self._executed_slots[k] for k in keys}
            tmp = f"{self.ledger_path}.tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self._executed_slots, f, indent=2, ensure_ascii=False)
            os.replace(tmp, self.ledger_path)
        except Exception as e:
            logger.warning(f"⚠️ [NewsBreakout5m] Lỗi lưu ledger atomic: {e}")

    @staticmethod
    def build_event_slot_key(symbol: str, event_time_utc: datetime) -> str:
        ev_utc = (
            event_time_utc.replace(tzinfo=timezone.utc)
            if event_time_utc.tzinfo is None
            else event_time_utc.astimezone(timezone.utc)
        )
        floored_min = (ev_utc.minute // 5) * 5
        slot = ev_utc.replace(minute=floored_min, second=0, microsecond=0)
        return f"{symbol.upper()}_{slot.isoformat()}"

    def is_event_executed(self, symbol: str, event_time_utc: datetime) -> bool:
        return self.build_event_slot_key(symbol, event_time_utc) in self._executed_slots

    def record_executed_event(self, symbol: str, slot_key: str) -> None:
        if not slot_key:
            return
        self._executed_slots[slot_key] = datetime.now(timezone.utc).isoformat()
        self.save_ledger()

    # ── Giao diện BaseStrategy (không dùng trực tiếp từ M15 PortfolioRouter) ──

    def evaluate(
        self,
        bundle: MarketDataBundle,
        symbol_cfg: SymbolConfig,
        account: AccountState,
        quote: LiveSymbolQuote,
    ) -> Optional[StrategyOrder]:
        return None

    # ── Logic lõi đánh giá M5 hậu tin đỏ (thuần hàm, dễ test & parity) ────────

    @staticmethod
    def _find_news_bar_index(df_m5: pd.DataFrame, event_time_utc: datetime) -> Optional[int]:
        """Tìm chỉ số cây nến M5 khớp đúng mốc công bố tin (làm tròn xuống bội số 5 phút UTC)."""
        ev_utc = (
            event_time_utc.replace(tzinfo=timezone.utc)
            if event_time_utc.tzinfo is None
            else event_time_utc.astimezone(timezone.utc)
        )
        target_open = ev_utc.replace(minute=(ev_utc.minute // 5) * 5, second=0, microsecond=0)

        times = BaseStrategy.get_bar_times(df_m5)
        for i in range(len(times) - 1, -1, -1):
            bar_dt = BaseStrategy.parse_utc_timestamp(times[i])
            if bar_dt is not None and abs((bar_dt - target_open).total_seconds()) < 60:
                return i
        return None

    def evaluate_news_event(
        self,
        event: Dict[str, Any],
        df_m5: pd.DataFrame,
        news_filter: NewsFilter,
        symbol_cfg: SymbolConfig,
        account: AccountState,
        quote: LiveSymbolQuote,
        now_utc: Optional[datetime] = None,
        fx_events: Optional[list] = None,
    ) -> Optional[StrategyOrder]:
        """Đánh giá chi tiết 1 sự kiện tin đỏ USD trên chuỗi nến M5 đã đóng."""
        sym = symbol_cfg.symbol
        if "XAU" not in sym.upper():
            return None
        if df_m5 is None or len(df_m5) < 40:
            return None

        ev_time = event.get("event_time_utc")
        if ev_time is None:
            return None
        if ev_time.tzinfo is None:
            ev_time = ev_time.replace(tzinfo=timezone.utc)
        else:
            ev_time = ev_time.astimezone(timezone.utc)

        cur_utc = now_utc or datetime.now(timezone.utc)
        if cur_utc.tzinfo is None:
            cur_utc = cur_utc.replace(tzinfo=timezone.utc)

        minutes_ago = (cur_utc - ev_time).total_seconds() / 60.0
        if not (self.min_minutes_after <= minutes_ago <= self.max_minutes_after):
            return None

        slot_key = self.build_event_slot_key(sym, ev_time)
        if slot_key in self._executed_slots:
            return None

        # Kiểm tra spread đã hạ nhiệt sau cú giật tin
        max_sp = symbol_cfg.max_spread_pts * self.max_spread_mult
        if quote.spread_points > max_sp:
            logger.info(
                f"⚠️ [{sym}] [news_breakout_5m] Spread hậu tin {quote.spread_points:.1f} > trần {max_sp:.1f} pts"
            )
            return None

        imp_idx = self._find_news_bar_index(df_m5, ev_time)
        if imp_idx is None or imp_idx < 31:
            return None

        # Cần ít nhất 1 cây M5 ĐÃ ĐÓNG sau cây nến tin tức (CloseBreak) và còn tươi (<= 2.5 phút)
        last_idx = len(df_m5) - 1
        if last_idx <= imp_idx or (last_idx - imp_idx) > 6:
            return None

        times = self.get_bar_times(df_m5)
        is_fresh, _ = self.is_bar_fresh(times[-1], tf_minutes=5, now_utc=cur_utc, max_delay_minutes=2.5)
        if not is_fresh:
            return None

        atr_s = calculate_atr(df_m5, 14)
        ref_atr = float(atr_s.iloc[imp_idx - 1])
        vol_avg = float(df_m5["volume"].iloc[imp_idx - 30 : imp_idx].mean())
        if pd.isna(ref_atr) or ref_atr <= 0 or pd.isna(vol_avg) or vol_avg <= 0:
            return None

        imp_o = float(df_m5["open"].iloc[imp_idx])
        imp_h = float(df_m5["high"].iloc[imp_idx])
        imp_l = float(df_m5["low"].iloc[imp_idx])
        imp_c = float(df_m5["close"].iloc[imp_idx])
        imp_v = float(df_m5["volume"].iloc[imp_idx])

        imp_rng = imp_h - imp_l
        imp_body = abs(imp_c - imp_o)
        if imp_rng <= 0:
            return None

        imp_disp = imp_rng / ref_atr
        imp_rvol = imp_v / vol_avg
        imp_br = imp_body / imp_rng
        if imp_disp < self.min_disp_atr or imp_rvol < self.min_rvol or imp_br < self.min_body_ratio:
            return None

        direction = "BUY" if imp_c > imp_o else "SELL"

        # Kiểm tra xác nhận phá vỡ bằng GIÁ ĐÓNG CỬA nến M5 mới nhất
        sp_buf = min(0.40, max(0.20, abs(quote.ask - quote.bid)))
        last_c = float(df_m5["close"].iloc[-1])
        if direction == "BUY":
            if last_c <= imp_h + sp_buf:
                return None
        else:
            if last_c >= imp_l - sp_buf:
                return None

        # Tầng 2: Đối chiếu đồng thuận Vĩ mô (FXStreet Actual vs Consensus) — VETO nếu mâu thuẫn rõ rệt
        macro_bias, macro_summary, rel_cnt = news_filter.get_macro_consensus(
            ev_time, symbol=sym, fx_events=fx_events
        )
        if macro_bias is not None and macro_bias != direction:
            logger.info(
                f"🚫 [{sym}] [news_breakout_5m] VETO Mâu thuẫn Vĩ mô: Macro={macro_bias} != M5={direction} ({macro_summary})"
            )
            return None

        # Lọc cú sốc quái vật quá rộng & tính SL chuẩn [3.5, 14.0]
        raw_sl = self.sl_range_frac * imp_rng
        if raw_sl > self.max_sl_points * 1.60:
            logger.info(
                f"🚫 [{sym}] [news_breakout_5m] Biên độ tin quá cực đoan (0.7*Rng={raw_sl:.2f} > {self.max_sl_points * 1.60:.1f})"
            )
            return None
        sl_dist = min(self.max_sl_points, max(self.min_sl_points, raw_sl))

        entry_price = quote.ask if direction == "BUY" else quote.bid
        slip_away = (entry_price - last_c) if direction == "BUY" else (last_c - entry_price)
        max_slip = max(2.0, 0.60 * ref_atr)
        if slip_away > max_slip:
            logger.info(
                f"🚫 [{sym}] [news_breakout_5m] Trượt giá hậu tin {slip_away:.2f} > ngưỡng {max_slip:.2f}"
            )
            return None

        ev_title = str(event.get("title", "USD High Impact"))
        macro_tag = f"Đồng thuận {macro_bias}" if macro_bias == direction else f"PA Thuần ({macro_summary})"
        reasons = (
            f"Plugin: NewsBreakout5m (V4_XAU_NEWS) — Tin '{ev_title}' (T+{minutes_ago:.0f}p)",
            f"Nến tin M5 sạch: Disp={imp_disp:.1f}x ATR | RVOL={imp_rvol:.1f}x | Body={imp_br*100:.0f}%",
            f"Xác nhận CloseBreak vượt {'High' if direction == 'BUY' else 'Low'} cây tin ({imp_h if direction == 'BUY' else imp_l:.2f})",
            f"Vĩ mô ({rel_cnt} chỉ số): {macro_tag}",
            f"SL={sl_dist:.2f} | RR=1:{self.rr_ratio:.1f} | BE +1.0R & Tự đóng sau 3h",
        )
        order = self.build_order(
            symbol_cfg=symbol_cfg,
            account=account,
            quote=quote,
            direction=direction,
            order_type=direction,
            entry_price=entry_price,
            sl_dist=sl_dist,
            rr_ratio=self.rr_ratio,
            comment="V4_XAU_NEWS",
            bar_ts=slot_key,
            exit_policy=EXIT_NEWS_BE_3H,
            reasons=reasons,
            ttl_minutes=0.0,
        )
        if order is None:
            return None

        # Ghi chuẩn timeframe='M5' trên StrategyOrder
        return StrategyOrder(
            symbol=order.symbol,
            direction=order.direction,
            order_type=order.order_type,
            lot=order.lot,
            price=order.price,
            sl=order.sl,
            tp=order.tp,
            risk_usd=order.risk_usd,
            rr_ratio=order.rr_ratio,
            comment=order.comment,
            strategy_name=self.name,
            magic=self.magic,
            timeframe="M5",
            signal_bar_ts=slot_key,
            exit_policy=EXIT_NEWS_BE_3H,
            ttl_minutes=0.0,
            reasons=order.reasons,
            is_approved=True,
            rejection_reason="",
        )

    def scan_symbol(
        self,
        mt5_client: MT5Client,
        news_filter: NewsFilter,
        symbol_cfg: SymbolConfig,
        account: AccountState,
        quote: LiveSymbolQuote,
        now_utc: Optional[datetime] = None,
    ) -> Optional[StrategyOrder]:
        """
        Kiểm tra xem symbol có đang trong cửa sổ vàng [T+5p, T+35p] sau tin đỏ USD không.
        Nếu KHÔNG có tin vừa ra -> ngắt ngay tức thì (0 gọi MT5 M5 RPC, 0 gọi FXStreet HTTP!).
        """
        sym = symbol_cfg.symbol
        if "XAU" not in sym.upper():
            return None

        cur_utc = now_utc or datetime.now(timezone.utc)
        if cur_utc.tzinfo is None:
            cur_utc = cur_utc.replace(tzinfo=timezone.utc)

        recent_ev = news_filter.get_recent_critical_event(
            sym, within_past_minutes=self.max_minutes_after, dt_utc=now_utc
        )
        if not recent_ev or recent_ev.get("minutes_ago", 0.0) < self.min_minutes_after:
            return None

        ev_time = recent_ev["event_time_utc"]
        if self.is_event_executed(sym, ev_time):
            return None

        df_m5 = mt5_client.get_closed_bars(sym, "M5", count=60)
        if df_m5 is None or len(df_m5) < 40:
            return None

        return self.evaluate_news_event(
            event=recent_ev,
            df_m5=df_m5,
            news_filter=news_filter,
            symbol_cfg=symbol_cfg,
            account=account,
            quote=quote,
            now_utc=cur_utc,
        )
