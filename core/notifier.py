# -*- coding: utf-8 -*-
"""
mt5_bot_v4/core/notifier.py

Module gửi thông báo qua Telegram cho Bot V4 (Multi-Engine Adaptive Portfolio).
- Đồng bộ giao diện cao cấp, chuyên nghiệp và trực quan như Bot V1.
- Sử dụng phân cách chuẩn '━━━━━━━━━━━━━━━━━━━━', icon emoji sinh động, mã code HTML.
- Tự động escape ký tự HTML an toàn, Exception-safe (lỗi mạng không bao giờ làm gián đoạn bot).
"""

import time
import logging
import requests
from typing import Optional, List
from datetime import datetime

from config.connections import TelegramCredentials

logger = logging.getLogger(__name__)


def _esc(text: Optional[str]) -> str:
    """Escape ký tự đặc biệt HTML (&, <, >) trong nội dung động tránh lỗi Telegram parse HTML."""
    if text is None:
        return ""
    s = str(text)
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


class TelegramNotifier:
    """Quản lý gửi thông báo Telegram cho Bot V2 theo phong cách thẩm mỹ V1."""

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
        score: float,
        archetype_name: str,
        ticket: int,
        market_price: Optional[float] = None,
        balance: Optional[float] = None,
        reasons: Optional[List[str]] = None,
        digits: int = 2,
        strategy_type: str = "SWING",
        timeframe: str = "H1",
    ) -> bool:
        """Thông báo khi đặt thành công một lệnh LIMIT đón cản — Format V1 đẹp mắt."""
        is_buy = direction.upper() == "BUY"
        emoji = "⏳🟢" if is_buy else "⏳🔴"
        action = "BUY LIMIT" if is_buy else "SELL LIMIT"

        # Tính khoảng cách giá thị trường đến giá limit
        dist_info = ""
        if market_price and market_price > 0:
            dist_pts = abs(market_price - price)
            dist_pct = (dist_pts / market_price) * 100
            dist_info = f" (cách {dist_pts:.{digits}f} pts | {dist_pct:.2f}%)"

        # Dòng quản lý rủi ro
        risk_line = ""
        if balance and balance > 0 and risk_usd > 0:
            risk_pct = (risk_usd / balance) * 100
            risk_line = f"⚖️ Risk: <code>{risk_pct:.2f}%</code> tài khoản (${risk_usd:.2f} / ${balance:.2f})\n"
        elif risk_usd > 0:
            risk_line = f"⚖️ Rủi ro dự tính: ~${risk_usd:.2f}\n"

        # Danh sách lý do & 4 Trục Phổ Quát
        reasons_text = f"  🏷️ Mã kế hoạch: <code>{_esc(archetype_name)}</code>\n"
        if reasons:
            clean_reasons = [f"  {_esc(r)}" for r in reasons[:8]]
            reasons_text += "\n".join(clean_reasons)

        time_str = datetime.now().strftime("%H:%M:%S %d/%m/%Y")

        text = (
            f"{emoji} <b>[{strategy_type} {timeframe}] PENDING {action}</b> {symbol}\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"📍 Giá đón Limit: <code>${price:.{digits}f}</code>\n"
            f"💵 Giá hiện tại:  <code>${market_price:.{digits}f}</code>{dist_info}\n"
            f"📦 Khối lượng:    <code>{lot:.2f} lot</code>\n"
            f"🛑 Cắt lỗ (SL):   <code>${sl:.{digits}f}</code> (~${risk_usd:.2f})\n"
            f"🎯 Chốt lời (TP): <code>${tp:.{digits}f}</code>\n"
            f"📐 Tỷ lệ R:R:     <code>1:{rr:.2f}</code>\n"
            f"📊 Điểm 4 Trục:   <code>{score:.1f}/100</code>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"<b>Quản lý rủi ro:</b>\n"
            f"{risk_line}"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"<b>Lý do & Điều kiện vào lệnh:</b>\n"
            f"{reasons_text}\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"🎫 Ticket #{ticket} — ⏳ CHƯA khớp (Đang chờ giá hồi)\n"
            f"ℹ️ Lệnh chờ sẽ tự động hủy nếu cấu trúc bị vi phạm.\n"
            f"🕐 {time_str}"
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
        strategy_type: str = "V4",
        timeframe: str = "M15",
        exit_policy_desc: str = "ExitPolicy V4 (2s realtime)",
    ) -> bool:
        """Thông báo khi lệnh Chờ được khớp thành công — Đầy đủ bối cảnh setup và 4 Trục."""
        is_buy = direction.upper() in ("BUY", "ORDER_TYPE_BUY", "0")
        emoji = "⚡🟢" if is_buy else "⚡🔴"
        dir_str = "BUY" if is_buy else "SELL"
        time_str = datetime.now().strftime("%H:%M:%S %d/%m/%Y")

        sl_risk_str = f" (~${risk_usd:.2f})" if (risk_usd and risk_usd > 0) else ""
        sl_str = f"🛑 SL:         <code>${sl:.{digits}f}</code>{sl_risk_str}\n" if sl else ""
        tp_str = f"🎯 TP:         <code>${tp:.{digits}f}</code>\n" if tp else ""

        setup_block = ""
        if archetype_name:
            setup_block += f"━━━━━━━━━━━━━━━━━━━━\n"
            setup_block += f"<b>Mô hình & Lý do vào lệnh:</b>\n"
            score_str = f" ({score:.1f}/100)" if score is not None else ""
            setup_block += f"  🏷️ Kế hoạch: <code>{_esc(archetype_name)}</code>{score_str}\n"
            if reasons:
                clean_reasons = [f"  {_esc(r)}" for r in reasons[:8]]
                setup_block += "\n".join(clean_reasons) + "\n"

        text = (
            f"{emoji} <b>[{strategy_type} {timeframe}] LỆNH ĐÃ KHỚP — {dir_str}</b> {symbol}\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"🎫 Ticket:     <code>#{ticket}</code>\n"
            f"💰 Giá khớp:   <code>${price:.{digits}f}</code>\n"
            f"📦 Khối lượng: <code>{lot:.2f} lot</code>\n"
            f"{sl_str}{tp_str}"
            f"{setup_block}"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"⏱️ Khớp lúc:  {datetime.now().strftime('%H:%M:%S')}\n"
            f"🤖 Trạng thái: Bot V4 đang giám sát phòng thủ realtime (2s)\n"
            f"🛡️ ExitPolicy: {_esc(exit_policy_desc)}\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"🕐 {time_str}"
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
        """Thông báo khi lệnh Chờ bị hủy bỏ do vi phạm cấu trúc — Format V1."""
        dir_str = "BUY" if "BUY" in order_type.upper() else "SELL"
        time_str = datetime.now().strftime("%H:%M:%S %d/%m/%Y")

        text = (
            f"🧹 <b>HỦY LỆNH LIMIT {dir_str}</b> {symbol}\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"🎫 Ticket:        <code>#{ticket}</code>\n"
            f"📍 Giá đặt hủy:   <code>${price:.{digits}f}</code>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"<b>Lý do hủy:</b>\n"
            f"  💡 {_esc(reason)}\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"🕐 {time_str}"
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
        """Thông báo dời SL về hòa vốn (Breakeven - Free Trade) — Format V1."""
        time_str = datetime.now().strftime("%H:%M:%S %d/%m/%Y")
        text = (
            f"🛡️ <b>BREAKEVEN - BẢO TOÀN VỐN</b> {symbol}\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"📋 Ticket:      <code>#{ticket}</code> ({direction})\n"
            f"💰 Giá Entry:   <code>${entry_price:.{digits}f}</code>\n"
            f"🛑 SL mới:      <code>${new_sl:.{digits}f}</code> (Đã có đệm phí)\n"
            f"💵 Giá hiện tại: <code>${current_price:.{digits}f}</code> (Lãi +{current_r:.2f}R)\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"🔒 Trạng thái: Đã dời SL về hòa vốn thành công (Free Trade)!\n"
            f"🕐 {time_str}"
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
        """Thông báo Trailing SL khóa lợi nhuận theo từng nấc — Format V1."""
        time_str = datetime.now().strftime("%H:%M:%S %d/%m/%Y")
        text = (
            f"🔒 <b>TRAILING SL - KHÓA LỜI</b> {symbol}\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"📋 Ticket:      <code>#{ticket}</code> ({direction})\n"
            f"💰 Giá Entry:   <code>${entry_price:.{digits}f}</code>\n"
            f"🛑 SL mới:      <code>${new_sl:.{digits}f}</code> ({lock_desc})\n"
            f"💵 Giá hiện tại: <code>${current_price:.{digits}f}</code> (Lãi +{current_r:.2f}R)\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"💰 Trạng thái: {lock_desc} thành công, tiếp tục gồng về TP!\n"
            f"🕐 {time_str}"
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
        """Thông báo chốt lời từng phần 50% volume — Format V1."""
        time_str = datetime.now().strftime("%H:%M:%S %d/%m/%Y")
        text = (
            f"💰 <b>CHỐT LỜI TỪNG PHẦN</b> {symbol}\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"📋 Ticket:         <code>#{ticket}</code> ({direction})\n"
            f"💵 Khối lượng đóng: <code>{close_volume:.2f} lot</code> (50% Volume)\n"
            f"💰 Lợi nhuận:      <code>+{current_r:.2f}R</code>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"🔒 Trạng thái: Đã đút túi 50% lợi nhuận, 50% còn lại gồng lãi vô tư!\n"
            f"🕐 {time_str}"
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
        """Thông báo thoát lệnh kẹt vốn (Stagnation Timeout) hoặc Chốt lời sớm / Cắt bảo vệ — Format V1."""
        time_str = datetime.now().strftime("%H:%M:%S %d/%m/%Y")

        if "BARRIER_TP" in stage_name or "CHỐT LỜI" in reason.upper():
            title = f"🎯 <b>CHỐT LỜI SỚM (CẢN ĐỐI DIỆN)</b> {symbol}"
        elif "THESIS" in stage_name or "VI PHẠM" in reason.upper():
            title = f"⚠️ <b>CẮT LỆNH BẢO VỆ (VI PHẠM CẤU TRÚC)</b> {symbol}"
        else:
            title = f"⌛ <b>THOÁT LỆNH KẸT VỐN (TIMEOUT)</b> {symbol}"

        text = (
            f"{title}\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"📋 Ticket:         <code>#{ticket}</code> ({direction})\n"
            f"⏱️ Thời gian giữ:  <code>{hold_minutes:.0f} phút</code>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"📝 Chi tiết: {_esc(reason)}\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"🕐 {time_str}"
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
        """Thông báo khi vị thế được đóng (TP, SL, hoặc Trailing) — Format V1 chuẩn mực kèm mô hình setup."""
        is_win = pnl_usd > 0.05
        is_loss = pnl_usd < -0.05

        if is_win:
            emoji = "💰"
            status = "THẮNG"
        elif is_loss:
            emoji = "💸"
            status = "THUA"
        else:
            emoji = "➖"
            status = "HÒA VỐN"

        ticket_line = f"📋 Ticket:    <code>#{ticket}</code>\n" if ticket else ""
        setup_line = f"🏷️ Kế hoạch:  <code>{_esc(archetype_name)}</code>\n" if archetype_name else ""
        time_str = datetime.now().strftime("%H:%M:%S %d/%m/%Y")

        text = (
            f"{emoji} <b>ĐÓNG LỆNH - {status}</b> {symbol}\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"{ticket_line}"
            f"{setup_line}"
            f"📌 Loại:      <code>{direction} {lot:.2f} lot</code>\n"
            f"💵 Entry:     <code>${entry_price:.{digits}f}</code>\n"
            f"💵 Exit:      <code>${close_price:.{digits}f}</code>\n"
            f"💰 PnL:       <b>{'+' if pnl_usd > 0 else ''}${pnl_usd:.2f}</b> (<code>{r_multiple:+.2f}R</code>)\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"📝 Lý do:     <i>{_esc(reason)}</i>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"🕐 {time_str}"
        )
        return self.send_message(text)

    def notify_circuit_breaker(self, message: str) -> bool:
        """Cảnh báo khẩn cấp khi kích hoạt ngắt mạch Drawdown Guardian — Format V1."""
        time_str = datetime.now().strftime("%H:%M:%S %d/%m/%Y")
        text = (
            f"🚨🚨 <b>BẢO VỆ VỐN (CIRCUIT BREAKER)</b> 🚨🚨\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"⚠️ <b>Lý do kích hoạt ngắt mạch:</b>\n"
            f"  <i>{_esc(message)}</i>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"🛡️ <b>Hành động:</b> Bot đã tự động đóng cổng nhận lệnh mới để bảo toàn vốn!\n"
            f"🕐 {time_str}"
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
        """Thông báo báo cáo tổng kết hiệu suất ngày — Format V1 đẹp mắt."""
        pnl_emoji = "🟢" if total_pnl >= 0 else "🔴"
        pnl_sign = "+" if total_pnl > 0 else ""
        time_str = datetime.now().strftime("%H:%M:%S %d/%m/%Y")

        best_line = ""
        if best_trade_pnl is not None and best_trade_sym:
            best_line = f"🏆 Lệnh thắng lớn nhất: <code>+${best_trade_pnl:.2f} ({best_trade_sym})</code>\n"

        worst_line = ""
        if worst_trade_pnl is not None and worst_trade_sym:
            worst_line = f"🛑 Lệnh thua lớn nhất:  <code>${worst_trade_pnl:.2f} ({worst_trade_sym})</code>\n"

        acc_line = ""
        if balance is not None and balance > 0:
            growth_pct = (total_pnl / (balance - total_pnl)) * 100 if (balance - total_pnl) > 0 else 0.0
            acc_line = (
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"💰 Balance: <code>${balance:.2f}</code> | Equity: <code>${equity:.2f}</code>\n"
                f"📈 Tăng trưởng ngày: <code>{pnl_sign}{growth_pct:.2f}%</code>\n"
            )

        text = (
            f"📊 <b>BÁO CÁO TỔNG KẾT NGÀY</b> [{report_date}]\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"📈 Tổng số lệnh: <code>{total_trades}</code>\n"
            f"🟢 Thắng: <code>{win_trades}</code> | 🔴 Thua: <code>{loss_trades}</code>\n"
            f"🎯 Tỷ lệ thắng (WR): <code>{win_rate:.1f}%</code>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"{pnl_emoji} <b>Tổng PnL ròng:</b> <b>{pnl_sign}${total_pnl:.2f}</b>\n"
            f"{best_line}{worst_line}"
            f"{acc_line}"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"🤖 Trạng thái: Bot V4 hoạt động an toàn & ổn định\n"
            f"🕐 {time_str}"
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
        """
        Gửi cảnh báo trước tin đỏ (High Impact News) 30 phút qua Telegram.
        Kèm số lượng lệnh pending limit đã tự động hủy, số liệu dự báo/kỳ trước và các biện pháp bảo vệ.
        """
        now_str = datetime.now().strftime("%H:%M:%S %d/%m/%Y")
        symbols_str = ", ".join(f"<code>{_esc(s)}</code>" for s in affected_symbols)

        action_lines = []
        if cancelled_orders_count > 0:
            action_lines.append(f"• 🗑️ Đã tự động hủy <b>{cancelled_orders_count}</b> lệnh LIMIT đang chờ")
        else:
            action_lines.append("• 🛡️ Không có lệnh LIMIT nào đang treo")
        action_lines.append("• 🚫 Tạm ngừng quét đặt lệnh mới (Cửa sổ Blackout)")
        action_lines.append("• 👁️ Giám sát bảo vệ vị thế đang chạy (Pre-News Defense)")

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
            f"🕐 {now_str}"
        )
        return self.send_message(text)

