# -*- coding: utf-8 -*-
"""
mt5_bot_v4/config/symbols.py

Thông số chuẩn hóa khớp trực tiếp Exness MT5 cho 5 tài sản Bot V4:
- XAUUSDm (Kim loại - Âu/Mỹ)
- USOILm  (Năng lượng - Âu/Mỹ)
- BTCUSDm (Crypto 24/7)
- ETHUSDm (Crypto 24/7 - rủi ro min-lot siêu gọn ~$1.45)
- JP225m  (Chỉ số Nikkei 225 - Phiên Á, tương quan thấp)
"""

from dataclasses import dataclass
from typing import Dict


@dataclass(frozen=True)
class SymbolConfig:
    symbol: str
    display_name: str
    asset_class: str          # 'metal', 'energy', 'crypto', 'index', 'forex'
    digits: int
    point: float
    min_lot: float
    max_lot: float
    lot_step: float
    max_spread_pts: float     # Trần spread theo đơn vị MT5Client (XAU chuẩn hóa theo 0.01)
    min_sl_points: float      # Sàn SL (đơn vị giá tuyệt đối)
    max_sl_points: float      # Trần SL (đơn vị giá tuyệt đối)
    small_account_max_risk_usd: float  # Trần rủi ro USD cứng khi Balance < $250
    enabled: bool = True


SYMBOLS: Dict[str, SymbolConfig] = {
    "XAUUSDm": SymbolConfig(
        symbol="XAUUSDm",
        display_name="Gold (Vàng)",
        asset_class="metal",
        digits=3,
        point=0.001,
        min_lot=0.01,
        max_lot=0.10,
        lot_step=0.01,
        max_spread_pts=45.0,       # $0.45 (Exness bình thường ~20 pts = $0.20)
        min_sl_points=5.0,
        max_sl_points=13.0,
        small_account_max_risk_usd=14.00,
        enabled=True,
    ),
    "USOILm": SymbolConfig(
        symbol="USOILm",
        display_name="Crude Oil (WTI)",
        asset_class="energy",
        digits=3,
        point=0.001,
        min_lot=0.01,
        max_lot=0.10,
        lot_step=0.01,
        max_spread_pts=60.0,       # $0.06 (Exness bình thường ~14 pts)
        min_sl_points=0.30,
        max_sl_points=1.25,
        small_account_max_risk_usd=12.50,
        enabled=True,
    ),
    "BTCUSDm": SymbolConfig(
        symbol="BTCUSDm",
        display_name="Bitcoin",
        asset_class="crypto",
        digits=2,
        point=0.01,
        min_lot=0.01,
        max_lot=0.05,
        lot_step=0.01,
        max_spread_pts=2500.0,     # $25.0 (Exness bình thường ~640 pts = $6.4)
        min_sl_points=200.0,
        max_sl_points=800.0,       # Tự kẹp 650 pts khi Balance < $150
        small_account_max_risk_usd=6.50,
        enabled=True,
    ),
    "ETHUSDm": SymbolConfig(
        symbol="ETHUSDm",
        display_name="Ethereum",
        asset_class="crypto",
        digits=2,
        point=0.01,
        min_lot=0.10,              # Exness min_lot ETHUSDm = 0.10 ($0.10 / $1.00 giá)
        max_lot=1.00,
        lot_step=0.01,
        max_spread_pts=250.0,      # $2.50 (Exness bình thường ~100 pts = $1.0)
        min_sl_points=10.0,        # $1.00 trên 0.10 lot
        max_sl_points=45.0,        # $4.50 trên 0.10 lot (rủi ro cực nhẹ cho vốn nhỏ)
        small_account_max_risk_usd=5.00,
        enabled=True,
    ),
    "JP225m": SymbolConfig(
        symbol="JP225m",
        display_name="Nikkei 225 (Phiên Á)",
        asset_class="index",
        digits=1,
        point=0.1,
        min_lot=3.00,              # Exness min_lot JP225m = 3.00 (~$0.0186 / điểm)
        max_lot=30.00,
        lot_step=0.01,
        max_spread_pts=200.0,      # 20.0 điểm chỉ số (Exness bình thường ~62 pts = 6.2 điểm)
        min_sl_points=55.0,        # ~$1.00 trên 3.00 lot
        max_sl_points=650.0,       # ~$12.00 trên 3.00 lot
        small_account_max_risk_usd=12.50,
        enabled=True,
    ),
}


def get_symbol_config(symbol: str) -> SymbolConfig:
    """Lấy cấu hình theo symbol; trả về fallback an toàn (enabled=False) nếu chưa khai báo."""
    if symbol in SYMBOLS:
        return SYMBOLS[symbol]
    return SymbolConfig(
        symbol=symbol,
        display_name=symbol,
        asset_class="forex",
        digits=5,
        point=0.00001,
        min_lot=0.01,
        max_lot=1.00,
        lot_step=0.01,
        max_spread_pts=30.0,
        min_sl_points=0.0,
        max_sl_points=0.0,
        small_account_max_risk_usd=5.00,
        enabled=False,
    )
