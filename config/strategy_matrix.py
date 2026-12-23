# -*- coding: utf-8 -*-
"""
mt5_bot_v4/config/strategy_matrix.py

Bảng ánh xạ khai báo (Declarative Strategy Matrix) đã kiểm chứng OOS 7 tháng (Pruned Portfolio):
Mỗi cặp chỉ kích hoạt đúng các plugin có PF dương bền vững cả ở phí chuẩn lẫn Stress Test nặng.
"""

from dataclasses import dataclass
from typing import Dict, Tuple


@dataclass(frozen=True)
class ExitPolicy:
    """Chính sách phòng thủ vị thế gắn theo từng chiến thuật / cặp."""
    mode: str                          # 'HOLD_TO_TP', 'BE_AT_R', 'CHANDELIER_H1'
    be_trigger_r: float = 0.0          # Dời BE khi đạt >= be_trigger_r (USOIL: 1.0R)
    be_lock_r: float = 0.05            # Đệm khóa dương tối thiểu khi dời BE
    be_atr_buffer_mult: float = 0.30   # Đệm ATR M15 khi dời BE Dầu
    trail_start_r: float = 0.0         # Mốc R kích hoạt Chandelier H1
    trail_atr_mult: float = 0.0        # Bội số ATR H1 (BTC PB: 2.2, Donchian BRK: 2.0)
    trail_floor_r: float = 0.10        # Sàn bảo vệ lợi nhuận khi bắt đầu trail
    max_hold_minutes: float = 0.0      # Tự đóng lệnh sau N phút nếu > 0 (dùng cho News Breakout 180p)


# Chính sách thoát lệnh chuẩn V4
EXIT_HOLD_TO_TP = ExitPolicy(mode="HOLD_TO_TP")
EXIT_OIL_BE_1R = ExitPolicy(mode="BE_AT_R", be_trigger_r=1.00, be_lock_r=0.05, be_atr_buffer_mult=0.30)
EXIT_BTC_CHANDELIER = ExitPolicy(mode="CHANDELIER_H1", trail_start_r=1.20, trail_atr_mult=2.20, trail_floor_r=0.10)
EXIT_BRK_CHANDELIER = ExitPolicy(mode="CHANDELIER_H1", trail_start_r=1.30, trail_atr_mult=2.00, trail_floor_r=0.10)
EXIT_NEWS_BE_3H = ExitPolicy(
    mode="BE_AT_R",
    be_trigger_r=1.00,
    be_lock_r=0.05,
    be_atr_buffer_mult=0.0,
    max_hold_minutes=180.0,
)


# Thứ tự ưu tiên plugin trên từng cặp (đã loại XAU Donchian vì âm 7M OOS)
STRATEGY_MATRIX: Dict[str, Tuple[str, ...]] = {
    "XAUUSDm": ("pullback_market",),
    "USOILm":  ("retrace_limit", "donchian_breakout"),
    "BTCUSDm": ("pullback_market",),
    "ETHUSDm": ("retrace_limit",),
    "JP225m":  ("donchian_breakout",),
}


def resolve_exit_policy(symbol: str, comment: str = "", magic: int = 0) -> ExitPolicy:
    """Ánh xạ ngược từ vị thế MT5 đang mở sang đúng ExitPolicy V4."""
    from config.settings import BOT_MAGIC_V4_BRK, BOT_MAGIC_V4_LIM, BOT_MAGIC_V4_NEWS, BOT_MAGIC_V4_PB

    sym_u = (symbol or "").upper()
    c_u = (comment or "").upper()

    if magic == BOT_MAGIC_V4_NEWS or "V4_XAU_NEWS" in c_u or "V4_NEWS" in c_u:
        return EXIT_NEWS_BE_3H
    if magic == BOT_MAGIC_V4_BRK or "V4_BRK" in c_u:
        return EXIT_BRK_CHANDELIER
    if "BTC" in sym_u and (magic == BOT_MAGIC_V4_PB or "V4_BTC" in c_u):
        return EXIT_BTC_CHANDELIER
    if "OIL" in sym_u and (magic in (BOT_MAGIC_V4_LIM, BOT_MAGIC_V4_PB) or "V4_OIL" in c_u):
        return EXIT_OIL_BE_1R
    return EXIT_HOLD_TO_TP
