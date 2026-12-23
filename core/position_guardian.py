# -*- coding: utf-8 -*-
"""
mt5_bot_v4/core/position_guardian.py

Bộ Phòng Thủ Vị Thế V4 theo ExitPolicy tường minh:
1. HOLD_TO_TP    : Giữ nguyên SL/TP gốc đạt chuẩn kỳ vọng (XAU, ETH Retrace-LIMIT).
2. BE_AT_R       : Dời SL Hòa vốn 1 lần khi đạt >= 1.0R (USOIL Retrace-LIMIT).
3. CHANDELIER_H1 : Trailing Chandelier theo ATR H1 (BTC PB: 2.2 ATR từ +1.2R; Donchian BRK: 2.0 ATR từ +1.3R).
4. PRE_NEWS      : Phòng thủ phân tầng trước tin đỏ <= 10 phút.
"""

import math
from dataclasses import dataclass
from typing import Optional

from config.strategy_matrix import ExitPolicy


@dataclass(frozen=True)
class PositionDefenseAction:
    action_type: str        # 'HOLD', 'MOVE_SL', 'PARTIAL_CLOSE', 'CLOSE_MARKET'
    new_sl: float
    close_volume: float
    stage_name: str
    current_r: float
    reason: str
    new_tp: Optional[float] = None


class PositionGuardian:
    """Bộ đánh giá phòng thủ vị thế realtime (2s) cho Bot V4."""

    def evaluate_position_defense(
        self,
        entry_price: float,
        current_price: float,
        initial_sl: float,
        current_sl: float,
        direction: str,
        digits: int,
        policy: ExitPolicy,
        current_atr: float = 0.0,
        min_trail_step: float = 0.0,
        hold_minutes: float = 0.0,
    ) -> PositionDefenseAction:
        """Đánh giá dời SL hoặc đóng hết hạn theo đúng ExitPolicy của từng chiến thuật V4."""
        initial_risk_pts = abs(entry_price - initial_sl)
        if initial_risk_pts <= 0:
            return PositionDefenseAction("HOLD", current_sl, 0.0, "NONE", 0.0, "Initial risk <= 0")

        is_buy = direction.upper() == "BUY"
        profit_pts = (current_price - entry_price) if is_buy else (entry_price - current_price)
        current_r = profit_pts / initial_risk_pts

        # Hết hạn thời gian giữ lệnh (dùng cho NewsBreakout5m: 180 phút = 3 tiếng)
        if policy.max_hold_minutes > 0 and hold_minutes >= policy.max_hold_minutes:
            return PositionDefenseAction(
                action_type="CLOSE_MARKET",
                new_sl=current_sl,
                close_volume=0.0,
                stage_name="V4_NEWS_TIMEOUT",
                current_r=round(current_r, 2),
                reason=(
                    f"⌛ Lệnh tin đã giữ {hold_minutes:.0f}p >= {policy.max_hold_minutes:.0f}p "
                    f"(PnL {current_r:+.2f}R) -> Đóng bảo toàn kết quả"
                ),
            )

        if policy.mode == "CHANDELIER_H1" and current_r >= policy.trail_start_r and current_atr > 0:
            floor_sl = (
                entry_price + policy.trail_floor_r * initial_risk_pts
                if is_buy
                else entry_price - policy.trail_floor_r * initial_risk_pts
            )
            chandelier = (
                current_price - policy.trail_atr_mult * current_atr
                if is_buy
                else current_price + policy.trail_atr_mult * current_atr
            )
            trail_sl = round(max(floor_sl, chandelier) if is_buy else min(floor_sl, chandelier), digits)
            is_better = (trail_sl > current_sl) if is_buy else (current_sl <= 0 or trail_sl < current_sl)
            is_valid_side = (trail_sl < current_price) if is_buy else (trail_sl > current_price)
            already_protected = (current_sl >= entry_price) if is_buy else (0 < current_sl <= entry_price)
            # Lần khóa bảo vệ đầu tiên (+0.10R) kích hoạt ngay lập tức; các nấc dời tiếp theo yêu cầu tiến >= 0.25R để chống spam near-TP
            step = max(min_trail_step, 0.25 * initial_risk_pts) if already_protected else max(min_trail_step, 0.0)
            sl_diff = abs(trail_sl - current_sl) if current_sl > 0 else step
            if is_better and is_valid_side and sl_diff >= step:
                return PositionDefenseAction(
                    action_type="MOVE_SL",
                    new_sl=trail_sl,
                    close_volume=0.0,
                    stage_name="V4_CHANDELIER_TRAIL",
                    current_r=round(current_r, 2),
                    reason=f"🚀 V4 Runner +{current_r:.2f}R -> Dời Chandelier {policy.trail_atr_mult:.1f} ATR_H1 ({trail_sl})",
                )

        elif policy.mode == "BE_AT_R" and current_r >= policy.be_trigger_r:
            be_buf = max(policy.be_lock_r * initial_risk_pts, policy.be_atr_buffer_mult * current_atr) if current_atr > 0 else policy.be_lock_r * initial_risk_pts
            be_sl = round((entry_price + be_buf) if is_buy else (entry_price - be_buf), digits)
            already_safe = (current_sl >= entry_price) if is_buy else (0 < current_sl <= entry_price)
            is_better = (be_sl > current_sl) if is_buy else (current_sl <= 0 or be_sl < current_sl)
            is_valid_side = (be_sl < current_price) if is_buy else (be_sl > current_price)
            if not already_safe and is_better and is_valid_side:
                return PositionDefenseAction(
                    action_type="MOVE_SL",
                    new_sl=be_sl,
                    close_volume=0.0,
                    stage_name="V4_BREAKEVEN",
                    current_r=round(current_r, 2),
                    reason=f"🛡️ V4 đạt +{current_r:.2f}R >= {policy.be_trigger_r:.2f}R -> Dời SL Hòa vốn ({be_sl})",
                )

        return PositionDefenseAction(
            action_type="HOLD",
            new_sl=current_sl,
            close_volume=0.0,
            stage_name=f"V4_{policy.mode}",
            current_r=round(current_r, 2),
            reason="Giữ nguyên SL/TP gốc theo ExitPolicy V4",
        )

    def evaluate_pre_news_defense(
        self,
        entry_price: float,
        current_price: float,
        current_sl: float,
        direction: str,
        current_lot: float,
        initial_risk_pts: float,
        event_title: str,
        minutes_to_news: float,
        min_lot: float = 0.01,
        lot_step: float = 0.01,
        digits: int = 2,
    ) -> PositionDefenseAction:
        """Phòng thủ vị thế phân tầng trước giờ ra tin đỏ (<= 10 phút)."""
        if initial_risk_pts <= 0:
            return PositionDefenseAction("HOLD", current_sl, 0.0, "NONE", 0.0, "Initial risk <= 0")

        is_buy = direction.upper() == "BUY"
        profit_pts = (current_price - entry_price) if is_buy else (entry_price - current_price)
        current_r = profit_pts / initial_risk_pts

        if current_r >= 1.00:
            half_lot = math.floor((current_lot / 2.0) / lot_step) * lot_step
            half_lot = round(half_lot, 2)
            rem_lot = round(current_lot - half_lot, 2)
            if half_lot >= min_lot and rem_lot >= min_lot:
                new_sl = round((entry_price + 0.40 * initial_risk_pts) if is_buy else (entry_price - 0.40 * initial_risk_pts), digits)
                is_better = (new_sl > current_sl) if is_buy else (current_sl <= 0 or new_sl < current_sl)
                target_sl = new_sl if is_better else current_sl
                return PositionDefenseAction(
                    action_type="PARTIAL_CLOSE",
                    new_sl=target_sl,
                    close_volume=half_lot,
                    stage_name="PRE_NEWS_PARTIAL_LOCK",
                    current_r=round(current_r, 2),
                    reason=f"🚨 Trước tin '{event_title}' ({minutes_to_news:.0f}p): Lãi +{current_r:.2f}R -> Chốt 50% & dời SL {target_sl}",
                )
            new_sl = round((entry_price + 0.50 * initial_risk_pts) if is_buy else (entry_price - 0.50 * initial_risk_pts), digits)
            is_better = (new_sl > current_sl) if is_buy else (current_sl <= 0 or new_sl < current_sl)
            if is_better:
                return PositionDefenseAction(
                    action_type="MOVE_SL",
                    new_sl=new_sl,
                    close_volume=0.0,
                    stage_name="PRE_NEWS_SL_LOCK",
                    current_r=round(current_r, 2),
                    reason=f"🚨 Trước tin '{event_title}' ({minutes_to_news:.0f}p): Lãi +{current_r:.2f}R -> Khóa SL +0.50R ({new_sl})",
                )
            return PositionDefenseAction("HOLD", current_sl, 0.0, "PRE_NEWS_SAFE", round(current_r, 2), "SL đã an toàn trước tin")

        stage = "PRE_NEWS_EXIT_BREAKEVEN" if current_r >= 0.0 else "PRE_NEWS_EXIT_CUTLOSS"
        return PositionDefenseAction(
            action_type="CLOSE_MARKET",
            new_sl=current_sl,
            close_volume=current_lot,
            stage_name=stage,
            current_r=round(current_r, 2),
            reason=f"🚨 Trước tin '{event_title}' ({minutes_to_news:.0f}p): PnL {current_r:+.2f}R < +1.0R -> Đóng Market bảo toàn vốn",
        )
