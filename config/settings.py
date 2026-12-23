# -*- coding: utf-8 -*-
"""
mt5_bot_v4/config/settings.py

Cấu hình toàn cục cho Bot V4 — Multi-Engine Adaptive Portfolio.
"""

import os
from typing import Any, Dict

# Magic numbers độc lập cho từng plugin chiến thuật V4 (tách biệt hoàn toàn khỏi V2/V3 & lệnh tay=0)
BOT_MAGIC_V4_PB = 202611    # PullbackMarketStrategy (XAU, BTC)
BOT_MAGIC_V4_LIM = 202612   # RetraceLimitStrategy (USOIL, ETH)
BOT_MAGIC_V4_BRK = 202613   # DonchianBreakoutStrategy (USOIL, JP225)
BOT_MAGIC_V4_NEWS = 202614  # NewsBreakout5mStrategy (XAUUSDm Post-News M5 Breakout)
BOT_MAGIC_V4_ALL = {BOT_MAGIC_V4_PB, BOT_MAGIC_V4_LIM, BOT_MAGIC_V4_BRK, BOT_MAGIC_V4_NEWS}


DEFAULT_SETTINGS: Dict[str, Any] = {
    # ── Môi trường & Danh mục 5 tài sản lệch phiên ────────────────────────────
    "environment": "demo",
    "active_symbols": ["XAUUSDm", "USOILm", "BTCUSDm", "ETHUSDm", "JP225m"],
    "poll_interval_seconds": 15,

    # ── Bộ lọc Tin Đỏ V4 (-15p / +10p) & Plugin Đánh Tin XAU (V4.2) ───────────
    "news_pause_before_minutes": 15,
    "news_pause_after_minutes": 10,
    "news_breakout_enabled": True,
    "news_breakout_symbols": ["XAUUSDm"],
    "news_breakout_max_sl_points": 14.0,
    "news_breakout_max_hold_minutes": 180.0,

    # ── Quản trị Vốn & Rủi ro Danh mục ────────────────────────────────────────
    "risk_percent_per_trade": 0.04,          # 4.0% mục tiêu (dưới $150 khóa cứng min_lot)
    "max_portfolio_risk_percent": 0.15,      # 15% Equity cho toàn danh mục (sàn $14.50 khi < $250)
    "max_symbol_risk_percent": 0.15,         # 15% Equity mỗi cặp
    "small_account_portfolio_floor_usd": 14.50,
    "crypto_cluster_max_risk_usd": 8.50,     # Khóa cụm Crypto (BTC + ETH <= $8.50 khi < $250)
    "min_account_balance_floor": 25.0,
    "max_daily_drawdown_percent": 0.25,      # Ngắt mạch ngày (Demo 25%, Real khuyến nghị 15-35%)
    "ignore_manual_pending_orders": True,    # Chỉ tính vị thế mở + lệnh bot vào trần rủi ro (không để lệnh chờ tay chưa khớp khóa oan bot)

    # ── Vòng đời lệnh chờ Retrace-LIMIT ───────────────────────────────────────
    "limit_ttl_minutes": 30.0,               # 2 nến M15
    "limit_runaway_r": 1.25,                 # Tự hủy lệnh LIMIT nếu giá phi xa >= 1.25R chưa hồi khớp

    # ── Telegram ──────────────────────────────────────────────────────────────
    "telegram_enabled": True,
}


def get_settings(env_name: str = "demo") -> Dict[str, Any]:
    """Lấy cấu hình theo môi trường, hỗ trợ override từ ENV."""
    settings = dict(DEFAULT_SETTINGS)
    settings["environment"] = env_name

    if "MAX_DAILY_DRAWDOWN_PERCENT" in os.environ:
        try:
            settings["max_daily_drawdown_percent"] = float(os.environ["MAX_DAILY_DRAWDOWN_PERCENT"])
        except ValueError:
            pass
    elif env_name == "real":
        settings["max_daily_drawdown_percent"] = 0.25

    return settings
