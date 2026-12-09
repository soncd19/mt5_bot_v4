# -*- coding: utf-8 -*-
"""
mt5_bot_v4/core/risk_manager.py

Bộ Quản Trị Rủi Ro Danh Mục V4 (Kế thừa tinh hoa từ V2/V3 & tối ưu cho đa tài sản 5 cặp):
- Tính lot động chuẩn hóa theo tick_size/tick_value/min_lot (hỗ trợ ETH 0.10L, JP225 3.00L, XAU/OIL/BTC 0.01L).
- Khóa cứng min_lot khi Balance < $150 và trần rủi ro theo SymbolConfig.small_account_max_risk_usd.
- Kiểm soát rủi ro toàn danh mục ($14.50 sàn tài khoản nhỏ), khóa cụm Crypto (BTC + ETH <= $8.50).
- Tùy chọn ignore_manual_pending_orders=True để lệnh chờ LIMIT đặt tay chưa khớp không khóa oan bot.
- Drawdown Circuit Breaker + Post-Loss Cooldown chống Revenge Trading (lưu trạng thái nguyên tử).
"""

import json
import logging
import math
import os
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional, Set, Tuple

from config.settings import BOT_MAGIC_V4_ALL
from config.symbols import SymbolConfig
from core.mt5_client import AccountState, LiveSymbolQuote

logger = logging.getLogger(__name__)
VN_TZ = timezone(timedelta(hours=7))


@dataclass(frozen=True)
class LotCalculationResult:
    lot: float
    risk_usd: float
    risk_percent: float
    allowed: bool
    reason: str


class RiskManager:
    """Bộ quản trị vốn, rủi ro danh mục, Circuit Breaker và Cooldown cho Bot V4."""

    def __init__(
        self,
        settings: Optional[Dict[str, Any]] = None,
        state_file: Optional[str] = "data/drawdown_state.json",
        bot_magic_numbers: Optional[Set[int]] = None,
    ):
        self.settings = settings or {}
        self.state_file = state_file
        self.bot_magic_numbers: Set[int] = set(bot_magic_numbers) if bot_magic_numbers else set(BOT_MAGIC_V4_ALL)
        self.start_of_day_equity: Optional[float] = None
        self.daily_start_balance: Optional[float] = None
        self.daily_pnl: float = 0.0
        self.consecutive_losses: int = 0
        self.consecutive_wins: int = 0
        self.circuit_breaker_active: bool = False
        self.last_reset_date: Optional[str] = None
        self.symbol_loss_cooldown: Dict[str, float] = {}

        if self.state_file:
            self._load_state()

    # ── Trạng thái bền vững ───────────────────────────────────────────────────

    def _today_vn(self) -> str:
        return datetime.now(VN_TZ).strftime("%Y-%m-%d")

    def _load_state(self) -> None:
        if not self.state_file or not os.path.exists(self.state_file):
            return
        try:
            with open(self.state_file, "r", encoding="utf-8") as f:
                data = json.load(f)
            today_str = self._today_vn()
            saved_date = data.get("last_reset_date")
            if saved_date == today_str:
                self.start_of_day_equity = data.get("start_of_day_equity")
                self.daily_start_balance = data.get("daily_start_balance")
                self.daily_pnl = float(data.get("daily_pnl", 0.0))
                self.consecutive_losses = int(data.get("consecutive_losses", 0))
                self.consecutive_wins = int(data.get("consecutive_wins", 0))
                self.circuit_breaker_active = bool(data.get("circuit_breaker_active", False))
                self.last_reset_date = saved_date
                raw_cd = data.get("symbol_loss_cooldown", {})
                now_ts = time.time()
                self.symbol_loss_cooldown = {
                    str(k): float(v) for k, v in raw_cd.items() if float(v) > now_ts
                }
                logger.info(
                    f"💾 [RiskManager] Khôi phục trạng thái {today_str}: PnL=${self.daily_pnl:.2f}, "
                    f"CircuitBreaker={self.circuit_breaker_active}, Cooldowns={len(self.symbol_loss_cooldown)}"
                )
            else:
                logger.info(f"🌅 [RiskManager] Sang ngày mới ({today_str} != {saved_date}), làm mới baseline.")
        except Exception as e:
            logger.warning(f"⚠️ [RiskManager] Không thể đọc {self.state_file}: {e}")

    def _save_state(self) -> None:
        if not self.state_file:
            return
        try:
            parent = os.path.dirname(self.state_file)
            if parent:
                os.makedirs(parent, exist_ok=True)
            now_ts = time.time()
            active_cd = {k: v for k, v in self.symbol_loss_cooldown.items() if v > now_ts}
            payload = {
                "start_of_day_equity": self.start_of_day_equity,
                "daily_start_balance": self.daily_start_balance,
                "daily_pnl": round(self.daily_pnl, 2),
                "consecutive_losses": self.consecutive_losses,
                "consecutive_wins": self.consecutive_wins,
                "circuit_breaker_active": self.circuit_breaker_active,
                "last_reset_date": self.last_reset_date or self._today_vn(),
                "symbol_loss_cooldown": active_cd,
            }
            tmp_file = f"{self.state_file}.tmp"
            with open(tmp_file, "w", encoding="utf-8") as f:
                json.dump(payload, f, indent=2)
            os.replace(tmp_file, self.state_file)
        except Exception as e:
            logger.warning(f"⚠️ [RiskManager] Lỗi lưu state: {e}")

    # ── Daily Drawdown & Cooldown ─────────────────────────────────────────────

    def reset_daily_baseline(
        self, current_equity: float, current_balance: Optional[float] = None, force: bool = False
    ) -> None:
        today_str = self._today_vn()
        if not force and self.last_reset_date == today_str and self.start_of_day_equity is not None:
            return
        self.start_of_day_equity = float(current_equity)
        self.daily_start_balance = float(current_balance if current_balance is not None else current_equity)
        self.daily_pnl = 0.0
        self.consecutive_losses = 0
        self.consecutive_wins = 0
        self.circuit_breaker_active = False
        self.last_reset_date = today_str
        self._save_state()
        logger.info(f"🌅 [RiskManager] Reset mốc Equity đầu ngày ({today_str}): ${self.start_of_day_equity:.2f}")

    def check_day_rollover(self, current_equity: float, current_balance: Optional[float] = None) -> bool:
        today_str = self._today_vn()
        if self.last_reset_date and self.last_reset_date != today_str:
            logger.info(f"🌅 [RiskManager] Chuyển ngày ({self.last_reset_date} ➔ {today_str}) - làm mới baseline.")
            self.reset_daily_baseline(current_equity, current_balance, force=True)
            return True
        return False

    def check_daily_drawdown(self, account: AccountState) -> Tuple[bool, str]:
        self.check_day_rollover(account.equity, account.balance)
        if self.start_of_day_equity is None or self.start_of_day_equity <= 0:
            self.reset_daily_baseline(account.equity, account.balance, force=True)

        min_floor = float(self.settings.get("min_account_balance_floor", 25.0))
        if account.balance < min_floor:
            return False, f"Số dư ${account.balance:.2f} dưới sàn tối thiểu ${min_floor:.2f}"

        max_dd_pct = float(self.settings.get("max_daily_drawdown_percent", 0.25))
        dd_usd = self.start_of_day_equity - account.equity
        dd_pct = (dd_usd / self.start_of_day_equity) if self.start_of_day_equity > 0 else 0.0

        if dd_pct >= max_dd_pct:
            if not self.circuit_breaker_active:
                self.circuit_breaker_active = True
                self._save_state()
                logger.warning(
                    f"🚨 [CIRCUIT BREAKER] Sụt giảm ngày {dd_pct*100:.1f}% (-${dd_usd:.2f}) >= trần {max_dd_pct*100:.0f}%!"
                )
            return False, f"CIRCUIT BREAKER: Sụt giảm ngày {dd_pct*100:.1f}% >= {max_dd_pct*100:.0f}%"

        if self.circuit_breaker_active and dd_pct < max_dd_pct * 0.85:
            self.circuit_breaker_active = False
            self._save_state()
            logger.info(f"✅ [RiskManager] Equity phục hồi (DD={dd_pct*100:.1f}%), giải phóng Circuit Breaker.")

        if self.circuit_breaker_active:
            return False, f"CIRCUIT BREAKER đang khóa (DD={dd_pct*100:.1f}%)"

        return True, "Hạn mức rủi ro ngày trong ngưỡng an toàn"

    def record_closed_trade(
        self, pnl_usd: float, symbol: Optional[str] = None, r_multiple: Optional[float] = None
    ) -> None:
        self.daily_pnl += float(pnl_usd)
        if pnl_usd < 0:
            self.consecutive_losses += 1
            self.consecutive_wins = 0
            if symbol:
                cd_mins = 60.0 if self.consecutive_losses >= 2 else 30.0
                self.symbol_loss_cooldown[symbol] = time.time() + cd_mins * 60.0
                logger.info(f"⏳ [Cooldown] {symbol} tạm nghỉ {cd_mins:.0f} phút sau lệnh thua (${pnl_usd:.2f}).")
        elif pnl_usd > 0:
            self.consecutive_wins += 1
            self.consecutive_losses = 0
            if symbol and symbol in self.symbol_loss_cooldown:
                self.symbol_loss_cooldown.pop(symbol, None)
        self._save_state()

    def is_in_loss_cooldown(self, symbol: str) -> Tuple[bool, float, str]:
        until_ts = self.symbol_loss_cooldown.get(symbol, 0.0)
        rem_sec = until_ts - time.time()
        if rem_sec > 0:
            rem_min = rem_sec / 60.0
            return True, rem_min, f"Hạ nhiệt sau lệnh thua ({rem_min:.0f}p còn lại)"
        if symbol in self.symbol_loss_cooldown:
            self.symbol_loss_cooldown.pop(symbol, None)
        return False, 0.0, ""

    @staticmethod
    def is_position_risk_free(pos: Any) -> bool:
        sl = float(getattr(pos, "sl", 0.0) or 0.0)
        open_p = float(getattr(pos, "price_open", 0.0) or 0.0)
        if sl <= 0 or open_p <= 0:
            return False
        is_buy = str(getattr(pos, "order_type", "")).upper() == "BUY"
        return (sl >= open_p) if is_buy else (sl <= open_p)

    # ── Lot Sizing & Portfolio Risk Allocator ─────────────────────────────────

    def calculate_lot_size(
        self,
        account: AccountState,
        quote: LiveSymbolQuote,
        symbol_cfg: SymbolConfig,
        entry_price: float,
        sl_price: float,
    ) -> LotCalculationResult:
        """Tính lot động chuẩn hóa theo tick_size/tick_value, bảo vệ tài khoản nhỏ (< $150 khóa min_lot)."""
        sl_distance = abs(entry_price - sl_price)
        if sl_distance <= 0:
            return LotCalculationResult(0.0, 0.0, 0.0, False, "SL distance <= 0")
        if quote.tick_size <= 0 or quote.tick_value <= 0:
            return LotCalculationResult(0.0, 0.0, 0.0, False, f"Thông số tick của {symbol_cfg.symbol} không hợp lệ")

        dollar_risk_per_lot = (sl_distance / quote.tick_size) * quote.tick_value
        if dollar_risk_per_lot <= 0:
            return LotCalculationResult(0.0, 0.0, 0.0, False, "Dollar risk per lot <= 0")

        base_risk_pct = float(self.settings.get("risk_percent_per_trade", 0.04))
        target_risk_usd = account.balance * base_risk_pct

        step = quote.lot_step if quote.lot_step > 0 else 0.01
        min_lot = max(quote.min_lot, symbol_cfg.min_lot)
        max_lot = max(min_lot, min(quote.max_lot, symbol_cfg.max_lot))

        if account.balance < 150.0:
            # Tài khoản nhỏ < $150: luôn giữ cố định min_lot (0.01 XAU/OIL/BTC, 0.10 ETH, 3.00 JP225)
            effective_lot = min_lot
        else:
            raw_lot = target_risk_usd / dollar_risk_per_lot
            norm_lot = round(math.floor((raw_lot + 1e-9) / step) * step, 2)
            effective_lot = max(min_lot, min(norm_lot, max_lot))

        actual_risk_usd = effective_lot * dollar_risk_per_lot
        hard_max_risk = (
            symbol_cfg.small_account_max_risk_usd
            if account.balance < 250.0
            else max(target_risk_usd * 1.35, symbol_cfg.small_account_max_risk_usd)
        )

        # Hạ bậc lot nếu vượt hard cap nhưng vẫn >= min_lot
        if actual_risk_usd > hard_max_risk and effective_lot > min_lot:
            capped_raw = hard_max_risk / dollar_risk_per_lot
            capped_lot = round(math.floor((capped_raw + 1e-9) / step) * step, 2)
            effective_lot = max(min_lot, min(capped_lot, max_lot))
            actual_risk_usd = effective_lot * dollar_risk_per_lot

        actual_risk_pct = (actual_risk_usd / account.balance) if account.balance > 0 else 1.0
        if actual_risk_usd > (hard_max_risk + 0.01):
            return LotCalculationResult(
                lot=0.0,
                risk_usd=round(actual_risk_usd, 2),
                risk_percent=round(actual_risk_pct * 100.0, 2),
                allowed=False,
                reason=f"Rủi ro ${actual_risk_usd:.2f} vượt trần an toàn ${hard_max_risk:.2f}",
            )

        return LotCalculationResult(
            lot=round(effective_lot, 2),
            risk_usd=round(actual_risk_usd, 2),
            risk_percent=round(actual_risk_pct * 100.0, 2),
            allowed=True,
            reason="Tính lot thành công",
        )

    def check_portfolio_risk(
        self,
        account: AccountState,
        open_positions: list,
        pending_orders: list,
        new_risk_usd: float,
        symbol: Optional[str] = None,
        quotes_map: Optional[Dict[str, Any]] = None,
    ) -> Tuple[bool, str]:
        """Kiểm soát tổng rủi ro toàn danh mục, cụm Crypto (<= $8.50) và quỹ lỗ ngày còn lại."""
        equity = account.equity if account.equity > 0 else account.balance
        if equity <= 0:
            return False, "Equity <= 0"

        max_port_pct = float(self.settings.get("max_portfolio_risk_percent", 0.15))
        max_sym_pct = float(self.settings.get("max_symbol_risk_percent", 0.15))
        small_floor = float(self.settings.get("small_account_portfolio_floor_usd", 14.50))
        crypto_cap = float(self.settings.get("crypto_cluster_max_risk_usd", 8.50))
        ignore_manual_pending = bool(self.settings.get("ignore_manual_pending_orders", True))

        max_port_usd = equity * max_port_pct
        max_sym_usd = equity * max_sym_pct
        if account.balance < 250.0:
            max_port_usd = max(max_port_usd, small_floor)
            max_sym_usd = max(max_sym_usd, small_floor)

        crypto_tokens = ("BTC", "ETH", "SOL", "BNB", "XRP")
        is_new_crypto = bool(symbol and any(t in symbol.upper() for t in crypto_tokens))

        def _calc_risk(rec) -> float:
            q = quotes_map.get(rec.symbol) if quotes_map else None
            if q and getattr(q, "tick_size", 0) > 0 and getattr(q, "tick_value", 0) > 0:
                return (abs(rec.price_open - rec.sl) / q.tick_size) * q.tick_value * rec.volume
            return abs(rec.price_open - rec.sl) * rec.volume

        total_port_risk = 0.0
        total_open_risk = 0.0
        total_sym_risk = 0.0
        total_crypto_risk = 0.0

        for p in open_positions:
            if not self.is_position_risk_free(p) and getattr(p, "sl", 0.0) > 0:
                pr = _calc_risk(p)
                total_port_risk += pr
                total_open_risk += pr
                if symbol and p.symbol == symbol:
                    total_sym_risk += pr
                if any(t in p.symbol.upper() for t in crypto_tokens):
                    total_crypto_risk += pr

        for o in pending_orders:
            # Tùy chọn bỏ qua lệnh chờ LIMIT đặt tay (magic=0) chưa khớp để không khóa oan bot
            if ignore_manual_pending and getattr(o, "magic", 0) not in self.bot_magic_numbers:
                continue
            if getattr(o, "sl", 0.0) > 0 and getattr(o, "price_open", 0.0) > 0:
                orr = _calc_risk(o)
                total_port_risk += orr
                if symbol and o.symbol == symbol:
                    total_sym_risk += orr
                if any(t in o.symbol.upper() for t in crypto_tokens):
                    total_crypto_risk += orr

        # Khóa cụm Crypto (< $250): tổng rủi ro BTC + ETH <= $8.50 (cho phép BTC $6.5 + ETH $1.5 đi cùng nhau an toàn)
        if account.balance < 250.0 and is_new_crypto and (total_crypto_risk + new_risk_usd) > (crypto_cap + 0.01):
            return False, (
                f"Vượt trần cụm Crypto (${total_crypto_risk + new_risk_usd:.2f} > ${crypto_cap:.2f})"
            )

        if (total_port_risk + new_risk_usd) > (max_port_usd + 0.01):
            return False, (
                f"Vượt trần rủi ro danh mục (${total_port_risk + new_risk_usd:.2f} > ${max_port_usd:.2f})"
            )

        if symbol and (total_sym_risk + new_risk_usd) > (max_sym_usd + 0.01):
            return False, (
                f"Vượt trần rủi ro cặp {symbol} (${total_sym_risk + new_risk_usd:.2f} > ${max_sym_usd:.2f})"
            )

        if self.start_of_day_equity is not None and self.start_of_day_equity > 0:
            max_dd_pct = float(self.settings.get("max_daily_drawdown_percent", 0.25))
            max_dd_usd = self.start_of_day_equity * max_dd_pct
            realized_or_float_loss = max(0.0, self.start_of_day_equity - min(account.balance, equity))
            projected = realized_or_float_loss + total_open_risk + new_risk_usd
            if (realized_or_float_loss > 0.01 or total_open_risk > 0.01) and projected > (max_dd_usd + 0.01):
                return False, (
                    f"Vượt quỹ lỗ ngày còn lại (${projected:.2f} > trần ${max_dd_usd:.2f})"
                )

        return True, "Rủi ro danh mục trong ngưỡng cho phép"
