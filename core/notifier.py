# -*- coding: utf-8 -*-
"""
mt5_bot_v4/core/notifier.py

Module gửi thông báo Telegram chuẩn hóa cho Bot V4 (Multi-Engine Adaptive Portfolio):
- Giao diện đồng nhất, sạch sẽ với phân cách '━━━━━━━━━━━━━━━━━━━━', icon trực quan, HTML escape an toàn.
- Định dạng tiền tệ chuẩn: chỉ gắn ký hiệu '$' cho USD (Balance, Equity, Risk, PnL dạng +$x.xx / -$x.xx),
  KHÔNG gắn '$' trước giá niêm yết tài sản (tương thích chuẩn cả XAU, USOIL, BTC, ETH lẫn chỉ số JP225).
- Hỗ trợ đầy đủ vòng đời lệnh Market, Retrace-LIMIT (kèm TTL 30p & ExitPolicy), phòng thủ 2s, Tin đỏ 30p và Báo cáo ngày.
- Exception-safe + retry tự động (lỗi mạng không bao giờ làm gián đoạn bot).
"""

import logging
import time
from datetime import datetime, timedelta, timezone
from typing import List, Optional

import requests

from config.connections import TelegramCredentials

logger = logging.getLogger(__name__)
VN_TZ = timezone(timedelta(hours=7))


def _esc(text: Optional[str]) -> str:
    """Escape ký tự đặc biệt HTML (&, <, >) tránh lỗi Telegram parse HTML."""
    if text is None:
        return ""
    s = str(text)
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _fmt_usd(amount: float, signed: bool = False) -> str:
    """Định dạng số tiền USD chuẩn (+$12.50 / -$8.00 / $69.54), tránh lỗi '$-8.00'."""
    if signed:
        if amount > 0:
            return f"+${amount:.2f}"
        if amount < 0:
            return f"-${abs(amount):.2f}"
        return "$0.00"
    return f"-${abs(amount):.2f}" if amount < 0 else f"${amount:.2f}"


def _now_vn_str() -> str:
    return datetime.now(VN_TZ).strftime("%H:%M:%S %d/%m/%Y")


class TelegramNotifier:
    """Quản lý gửi thông báo Telegram chuẩn hóa cho Bot V4."""

    def __init__(self, credentials: Optional[TelegramCredentials] = None):
        self.creds = credentials
        self.enabled = bool(
            self.creds and self.creds.enabled and self.creds.bot_token and self.creds.chat_id
        )

    def send_message(self, text: str, parse_mode: str = "HTML", max_retries: int = 2) -> bool:
        """Gửi tin nhắn HTML tới Telegram bot. Có retry tự động và exception-safe."""
        if not self.enabled:
            return False

        url = f"https://api.telegram.org/bot{self.creds.bot_token}/sendMessage"
        payload = {
            "chat_id": self.creds.chat_id,
            "text": text,
            "parse_mode": parse_mode,
            "disable_web_page_preview": True,
        }

        for attempt in range(max_retries + 1):
            try:
                resp = requests.post(url, json=payload, timeout=8.0)
                if resp.status_code == 200:
                    logger.info(f"📤 [Telegram] Gửi thành công tin nhắn (len={len(text)})")
                    return True
                logger.warning(
                    f"⚠️ Telegram trả lời lỗi (lần {attempt+1}/{max_retries+1}): HTTP {resp.status_code} - {resp.text}"
                )
            except Exception as e:
                logger.warning(f"⚠️ Ngoại lệ gửi Telegram (lần {attempt+1}/{max_retries+1}): {e}")

            if attempt < max_retries:
                time.sleep(1.0)

        return False

    def notify_startup(
        self,
        env_name: str,
        login: int,
        server: str,
        balance: float,
        equity: float,
        active_symbols: List[str],
        portfolio_cap_usd: float = 14.50,
        crypto_cap_usd: float = 8.50,
        news_before_min: int = 15,
        news_after_min: int = 10,
    ) -> bool:
        """Thông báo khởi động Bot V4 chuẩn format."""
        text = (
            f"🚀 <b>BOT V4 MULTI-ENGINE KHỞI ĐỘNG [{_esc(env_name.upper())}]</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"💼 Tài khoản:  <code>#{login}</code> ({_esc(server)})\n"
            f"💰 Balance:    <code>{_fmt_usd(balance)}</code> | Equity: <code>{_fmt_usd(equity)}</code>\n"
            f"🎯 5 Tài sản:  <code>{_esc(', '.join(active_symbols))}</code>\n"
            f"⚙️ Plugins:    <code>Pullback | RetraceLimit | DonchianBRK | News5m</code>\n"
            f"🛡️ Bảo vệ:     Cap <code>{_fmt_usd(portfolio_cap_usd)}</code> | Crypto <code>{_fmt_usd(crypto_cap_usd)}</code> | Tin <code>-{news_before_min}p/+{news_after_min}p</code>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"🕐 {_now_vn_str()}"
        )
        return self.send_message(text)

    def notify_limit_placed(
        self,
        symbol: str,
        direction: str,
        lot: float,
        price: float,
        sl: float,
        tp: float,
        risk_usd: float,
        rr: float,
        score: Optional[float] = None,
        archetype_name: str = "",
        ticket: int = 0,
        market_price: Optional[float] = None,
        balance: Optional[float] = None,
        reasons: Optional[List[str]] = None,
        digits: int = 2,
        strategy_type: str = "V4 LIMIT",
        timeframe: str = "M15",
        ttl_minutes: Optional[float] = 30.0,
        exit_policy_desc: str = "",
    ) -> bool:
        """Thông báo khi đặt thành công lệnh chờ Retrace-LIMIT."""
        is_buy = direction.upper() == "BUY"
        emoji = "⏳🟢" if is_buy else "⏳🔴"
        action = "BUY LIMIT" if is_buy else "SELL LIMIT"

        mkt_line = ""
        if market_price is not None and market_price > 0:
            dist_pts = abs(market_price - price)
            dist_pct = (dist_pts / market_price) * 100.0
            mkt_line = (
                f"💵 Giá hiện tại:  <code>{market_price:.{digits}f}</code> "
                f"(cách {dist_pts:.{digits}f} | {dist_pct:.2f}%)\n"
            )

        ttl_line = (
            f"⏱️ Hiệu lực TTL:  <code>{ttl_minutes:.0f} phút</code>\n"
            if (ttl_minutes is not None and ttl_minutes > 0)
            else ""
        )
        score_line = f"📊 Điểm tín hiệu: <code>{score:.1f}/100</code>\n" if score is not None else ""
        policy_line = f"🛡️ ExitPolicy:    <code>{_esc(exit_policy_desc)}</code>\n" if exit_policy_desc else ""

        if balance and balance > 0 and risk_usd > 0:
            risk_pct = (risk_usd / balance) * 100.0
            risk_line = f"⚖️ Rủi ro:        <code>{risk_pct:.2f}%</code> ({_fmt_usd(risk_usd)} / {_fmt_usd(balance)})\n"
        elif risk_usd > 0:
            risk_line = f"⚖️ Rủi ro dự tính: <code>~{_fmt_usd(risk_usd)}</code>\n"
        else:
            risk_line = ""

        reason_lines = []
        if archetype_name:
            reason_lines.append(f"  🏷️ Chiến thuật: <code>{_esc(archetype_name)}</code>")
        if reasons:
            reason_lines.extend(f"  • {_esc(r)}" for r in reasons[:6])
        reasons_block = "\n".join(reason_lines)

        text = (
            f"{emoji} <b>[{_esc(strategy_type)} {_esc(timeframe)}] {action}</b> {_esc(symbol)}\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"📍 Giá đón Limit: <code>{price:.{digits}f}</code>\n"
            f"{mkt_line}"
            f"📦 Khối lượng:    <code>{lot:.2f} lot</code>\n"
            f"🛑 Cắt lỗ (SL):   <code>{sl:.{digits}f}</code> (~{_fmt_usd(risk_usd)})\n"
            f"🎯 Chốt lời (TP): <code>{tp:.{digits}f}</code>\n"
            f"📐 Tỷ lệ R:R:     <code>1:{rr:.2f}</code>\n"
            f"{ttl_line}{score_line}{policy_line}"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"{risk_line}"
            f"<b>Lý do & Điều kiện vào lệnh:</b>\n"
            f"{reasons_block}\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"🎫 Ticket <code>#{ticket}</code> — ⏳ Đang chờ giá hồi khớp\n"
            f"ℹ️ Tự hủy nếu quá TTL, thủng SL hoặc giá chạy xa ≥ 1.25R.\n"
            f"🕐 {_now_vn_str()}"
        )
        return self.send_message(text)

    def notify_limit_filled(
        self,
        symbol: str,
        direction: str,
        lot: float,
        price: float,
        ticket: int,
        sl: Optional[float] = None,
        tp: Optional[float] = None,
        digits: int = 2,
        archetype_name: str = "",
        score: Optional[float] = None,
        reasons: Optional[List[str]] = None,
        risk_usd: Optional[float] = None,
        rr: Optional[float] = None,
        balance: Optional[float] = None,
        strategy_type: str = "V4",
        timeframe: str = "M15",
        exit_policy_desc: str = "ExitPolicy V4 (2s realtime)",
    ) -> bool:
        """Thông báo khi lệnh Market vào trực tiếp hoặc lệnh chờ LIMIT vừa khớp."""
        is_buy = direction.upper() in ("BUY", "ORDER_TYPE_BUY", "0")
        emoji = "⚡🟢" if is_buy else "⚡🔴"
        dir_str = "BUY" if is_buy else "SELL"

        sl_risk_str = f" (~{_fmt_usd(risk_usd)})" if (risk_usd and risk_usd > 0) else ""
        sl_str = f"🛑 Cắt lỗ (SL):   <code>{sl:.{digits}f}</code>{sl_risk_str}\n" if sl else ""
        tp_str = f"🎯 Chốt lời (TP): <code>{tp:.{digits}f}</code>\n" if tp else ""

        eff_rr = rr
        if eff_rr is None and sl and tp and abs(price - sl) > 0:
            eff_rr = abs(tp - price) / abs(price - sl)
        rr_str = f"📐 Tỷ lệ R:R:     <code>1:{eff_rr:.2f}</code>\n" if eff_rr else ""

        risk_pct_line = ""
        if balance and balance > 0 and risk_usd and risk_usd > 0:
            risk_pct = (risk_usd / balance) * 100.0
            risk_pct_line = f"⚖️ Rủi ro:        <code>{risk_pct:.2f}%</code> ({_fmt_usd(risk_usd)} / {_fmt_usd(balance)})\n"

        setup_block = ""
        if archetype_name or reasons:
            setup_block += "━━━━━━━━━━━━━━━━━━━━\n"
            setup_block += "<b>Chiến thuật & Điều kiện vào lệnh:</b>\n"
            if archetype_name:
                score_str = f" ({score:.1f}/100)" if score is not None else ""
                setup_block += f"  🏷️ Chiến thuật: <code>{_esc(archetype_name)}</code>{score_str}\n"
            if reasons:
                clean_reasons = [f"  • {_esc(r)}" for r in reasons[:6]]
                setup_block += "\n".join(clean_reasons) + "\n"

        text = (
            f"{emoji} <b>[{_esc(strategy_type)} {_esc(timeframe)}] VÀO LỆNH {dir_str}</b> {_esc(symbol)}\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"🎫 Ticket:        <code>#{ticket}</code>\n"
            f"💰 Giá khớp:      <code>{price:.{digits}f}</code>\n"
            f"📦 Khối lượng:    <code>{lot:.2f} lot</code>\n"
            f"{sl_str}{tp_str}{rr_str}{risk_pct_line}"
            f"{setup_block}"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"🤖 Phòng thủ:     Bot V4 giám sát realtime (2s)\n"
            f"🛡️ ExitPolicy:    <code>{_esc(exit_policy_desc)}</code>\n"
            f"🕐 {_now_vn_str()}"
        )
        return self.send_message(text)

    def notify_limit_cancelled(
        self,
        symbol: str,
        ticket: int,
        order_type: str,
        price: float,
        reason: str,
        digits: int = 2,
    ) -> bool:
        """Thông báo khi lệnh chờ LIMIT bị hủy (TTL / vỡ SL / runaway / trước tin đỏ)."""
        dir_str = "BUY" if "BUY" in order_type.upper() else "SELL"
        text = (
            f"🧹 <b>HỦY LỆNH LIMIT {dir_str}</b> {_esc(symbol)}\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"🎫 Ticket:        <code>#{ticket}</code>\n"
            f"📍 Giá đặt hủy:   <code>{price:.{digits}f}</code>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"<b>Lý do hủy:</b>\n"
            f"  💡 {_esc(reason)}\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"🕐 {_now_vn_str()}"
        )
        return self.send_message(text)

    def notify_breakeven_hit(
        self,
        ticket: int,
        symbol: str,
        direction: str,
        entry_price: float,
        new_sl: float,
        current_price: float,
        current_r: float,
        digits: int = 2,
    ) -> bool:
        """Thông báo dời SL về hòa vốn (Breakeven - Free Trade)."""
        text = (
            f"🛡️ <b>BREAKEVEN - BẢO TOÀN VỐN</b> {_esc(symbol)}\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"📋 Ticket:        <code>#{ticket}</code> ({_esc(direction)})\n"
            f"💰 Giá Entry:     <code>{entry_price:.{digits}f}</code>\n"
            f"🛑 SL mới:        <code>{new_sl:.{digits}f}</code> (Đã có đệm phí)\n"
            f"💵 Giá hiện tại:  <code>{current_price:.{digits}f}</code> (Lãi +{current_r:.2f}R)\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"🔒 Trạng thái: Đã dời SL hòa vốn thành công (Free Trade)!\n"
            f"🕐 {_now_vn_str()}"
        )
        return self.send_message(text)

    def notify_trailing_sl(
        self,
        ticket: int,
        symbol: str,
        direction: str,
        entry_price: float,
        new_sl: float,
        current_price: float,
        lock_desc: str,
        current_r: float,
        digits: int = 2,
    ) -> bool:
        """Thông báo Trailing SL khóa lợi nhuận (Chandelier H1 / Khóa trước tin đỏ)."""
        safe_desc = _esc(lock_desc)
        text = (
            f"🔒 <b>TRAILING SL - KHÓA LỜI</b> {_esc(symbol)}\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"📋 Ticket:        <code>#{ticket}</code> ({_esc(direction)})\n"
            f"💰 Giá Entry:     <code>{entry_price:.{digits}f}</code>\n"
            f"🛑 SL mới:        <code>{new_sl:.{digits}f}</code> ({safe_desc})\n"
            f"💵 Giá hiện tại:  <code>{current_price:.{digits}f}</code> (Lãi +{current_r:.2f}R)\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"💰 Trạng thái: {safe_desc} thành công, tiếp tục gồng về TP!\n"
            f"🕐 {_now_vn_str()}"
        )
        return self.send_message(text)

    def notify_partial_close(
        self,
        ticket: int,
        symbol: str,
        direction: str,
        close_volume: float,
        current_r: float,
    ) -> bool:
        """Thông báo chốt lời từng phần 50% volume (Pre-News Defense)."""
        text = (
            f"💰 <b>CHỐT LỜI TỪNG PHẦN</b> {_esc(symbol)}\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"📋 Ticket:         <code>#{ticket}</code> ({_esc(direction)})\n"
            f"💵 Khối lượng đóng: <code>{close_volume:.2f} lot</code> (50% Volume)\n"
            f"💰 Lợi nhuận:      <code>+{current_r:.2f}R</code>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"🔒 Trạng thái: Đã đút túi 50% lợi nhuận trước tin, phần còn lại bảo vệ SL!\n"
            f"🕐 {_now_vn_str()}"
        )
        return self.send_message(text)

    def notify_timeout_close(
        self,
        ticket: int,
        symbol: str,
        direction: str,
        hold_minutes: float,
        reason: str,
        stage_name: str = "",
    ) -> bool:
        """Thông báo đóng vị thế bảo vệ trước tin đỏ / khẩn cấp."""
        if "PRE_NEWS" in stage_name:
            title = f"🚨 <b>ĐÓNG BẢO VỆ TRƯỚC TIN ĐỎ</b> {_esc(symbol)}"
        elif "NEWS_TIMEOUT" in stage_name:
            title = f"⌛ <b>HẾT HẠN GIỮ LỆNH TIN (3H)</b> {_esc(symbol)}"
        elif "BARRIER_TP" in stage_name or "CHỐT LỜI" in reason.upper():
            title = f"🎯 <b>CHỐT LỜI SỚM</b> {_esc(symbol)}"
        else:
            title = f"⚠️ <b>ĐÓNG VỊ THẾ BẢO VỆ</b> {_esc(symbol)}"

        text = (
            f"{title}\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"📋 Ticket:         <code>#{ticket}</code> ({_esc(direction)})\n"
            f"⏱️ Thời gian giữ:  <code>{hold_minutes:.0f} phút</code>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"📝 Chi tiết: {_esc(reason)}\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"🕐 {_now_vn_str()}"
        )
        return self.send_message(text)

    def notify_trade_closed(
        self,
        symbol: str,
        direction: str,
        lot: float,
        entry_price: float,
        close_price: float,
        pnl_usd: float,
        r_multiple: float,
        reason: str,
        ticket: Optional[int] = None,
        digits: int = 2,
        archetype_name: str = "",
    ) -> bool:
        """Thông báo khi vị thế được đóng (TP, SL, BE hoặc Chandelier)."""
        if pnl_usd > 0.05:
            emoji, status = "💰", "THẮNG"
        elif pnl_usd < -0.05:
            emoji, status = "💸", "THUA"
        else:
            emoji, status = "➖", "HÒA VỐN"

        ticket_line = f"📋 Ticket:      <code>#{ticket}</code>\n" if ticket else ""
        setup_line = f"🏷️ Chiến thuật: <code>{_esc(archetype_name)}</code>\n" if archetype_name else ""

        text = (
            f"{emoji} <b>ĐÓNG LỆNH - {status}</b> {_esc(symbol)}\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"{ticket_line}"
            f"{setup_line}"
            f"📌 Loại:        <code>{_esc(direction)} {lot:.2f} lot</code>\n"
            f"💵 Entry:       <code>{entry_price:.{digits}f}</code>\n"
            f"💵 Exit:        <code>{close_price:.{digits}f}</code>\n"
            f"💰 PnL:         <b>{_fmt_usd(pnl_usd, signed=True)}</b> (<code>{r_multiple:+.2f}R</code>)\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"📝 Lý do:       <i>{_esc(reason)}</i>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"🕐 {_now_vn_str()}"
        )
        return self.send_message(text)

    def notify_circuit_breaker(self, message: str) -> bool:
        """Cảnh báo khẩn cấp khi kích hoạt ngắt mạch Drawdown Guardian."""
        text = (
            f"🚨🚨 <b>BẢO VỆ VỐN (CIRCUIT BREAKER)</b> 🚨🚨\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"⚠️ <b>Lý do kích hoạt ngắt mạch:</b>\n"
            f"  <i>{_esc(message)}</i>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"🛡️ <b>Hành động:</b> Bot V4 đã tự động đóng cổng nhận lệnh mới để bảo toàn vốn!\n"
            f"🕐 {_now_vn_str()}"
        )
        return self.send_message(text)

    def notify_daily_summary(
        self,
        report_date: str,
        total_trades: int,
        win_trades: int,
        loss_trades: int,
        total_pnl: float,
        win_rate: float,
        best_trade_pnl: Optional[float] = None,
        best_trade_sym: Optional[str] = None,
        worst_trade_pnl: Optional[float] = None,
        worst_trade_sym: Optional[str] = None,
        balance: Optional[float] = None,
        equity: Optional[float] = None,
    ) -> bool:
        """Thông báo báo cáo tổng kết hiệu suất ngày."""
        pnl_emoji = "🟢" if total_pnl >= 0 else "🔴"

        best_line = ""
        if best_trade_pnl is not None and best_trade_sym:
            best_line = (
                f"🏆 Lệnh thắng lớn nhất: <code>{_fmt_usd(best_trade_pnl, signed=True)} ({_esc(best_trade_sym)})</code>\n"
            )

        worst_line = ""
        if worst_trade_pnl is not None and worst_trade_sym:
            worst_line = (
                f"🛑 Lệnh thua lớn nhất:  <code>{_fmt_usd(worst_trade_pnl, signed=True)} ({_esc(worst_trade_sym)})</code>\n"
            )

        acc_line = ""
        if balance is not None and balance > 0:
            base_bal = balance - total_pnl
            growth_pct = (total_pnl / base_bal) * 100.0 if base_bal > 0 else 0.0
            eq_disp = _fmt_usd(equity) if equity is not None else _fmt_usd(balance)
            acc_line = (
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"💰 Balance: <code>{_fmt_usd(balance)}</code> | Equity: <code>{eq_disp}</code>\n"
                f"📈 Tăng trưởng ngày: <code>{growth_pct:+.2f}%</code>\n"
            )

        text = (
            f"📊 <b>BÁO CÁO TỔNG KẾT NGÀY</b> [{_esc(report_date)}]\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"📈 Tổng số lệnh: <code>{total_trades}</code>\n"
            f"🟢 Thắng: <code>{win_trades}</code> | 🔴 Thua: <code>{loss_trades}</code>\n"
            f"🎯 Tỷ lệ thắng (WR): <code>{win_rate:.1f}%</code>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"{pnl_emoji} <b>Tổng PnL ròng:</b> <b>{_fmt_usd(total_pnl, signed=True)}</b>\n"
            f"{best_line}{worst_line}"
            f"{acc_line}"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"🤖 Trạng thái: Bot V4 hoạt động an toàn & ổn định\n"
            f"🕐 {_now_vn_str()}"
        )
        return self.send_message(text)

    def notify_news_alert(
        self,
        event_title: str,
        country: str,
        minutes_left: float,
        affected_symbols: List[str],
        cancelled_orders_count: int = 0,
        actions_taken: Optional[List[str]] = None,
        event_time_str: Optional[str] = None,
        forecast_str: Optional[str] = None,
        previous_str: Optional[str] = None,
    ) -> bool:
        """Gửi cảnh báo trước tin đỏ (High Impact News) 30 phút qua Telegram."""
        symbols_str = ", ".join(f"<code>{_esc(s)}</code>" for s in affected_symbols)

        action_lines = []
        if cancelled_orders_count > 0:
            action_lines.append(f"• 🗑️ Đã tự động hủy <b>{cancelled_orders_count}</b> lệnh LIMIT V4 đang chờ")
        else:
            action_lines.append("• 🛡️ Không có lệnh LIMIT V4 nào đang treo")
        action_lines.append("• 🚫 Tạm ngừng quét đặt lệnh mới (Cửa sổ Blackout -15p/+10p)")
        action_lines.append("• 👁️ Giám sát bảo vệ vị thế đang chạy (Pre-News Defense ≤ 10p)")

        if actions_taken:
            for act in actions_taken:
                action_lines.append(f"• ⚡ {_esc(act)}")

        actions_block = "\n".join(action_lines)
        time_info = f"<b>{minutes_left:.0f} phút</b>"
        if event_time_str:
            time_info += f" (dự kiến lúc <code>{_esc(event_time_str)}</code>)"

        forecast_line = ""
        if forecast_str or previous_str:
            fc_disp = _esc(forecast_str) if forecast_str else "N/A"
            pr_disp = _esc(previous_str) if previous_str else "N/A"
            forecast_line = f"📊 <b>Dự báo:</b> <code>{fc_disp}</code> | <b>Kỳ trước:</b> <code>{pr_disp}</code>\n"

        text = (
            f"🚨 <b>CẢNH BÁO TIN ĐỎ SẮP RA (HIGH IMPACT NEWS)</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"📌 <b>Sự kiện:</b> <code>{_esc(event_title)}</code> ({_esc(country)})\n"
            f"⏰ <b>Thời gian:</b> Sắp diễn ra sau {time_info}\n"
            f"{forecast_line}"
            f"🎯 <b>Cặp ảnh hưởng:</b> {symbols_str}\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"🛡️ <b>Hành động hệ thống tự động:</b>\n"
            f"{actions_block}\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"⚠️ <i>Khuyến cáo: Thị trường có thể biến động giật 2 đầu và giãn spread mạnh.</i>\n"
            f"🕐 {_now_vn_str()}"
        )
        return self.send_message(text)
