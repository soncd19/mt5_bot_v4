# -*- coding: utf-8 -*-
"""
mt5_bot_v4/core/daily_reporter.py

Module Báo Cáo & Nhật Ký Giao Dịch Hàng Ngày (Daily Reporter).
Chịu trách nhiệm:
1. Ghi nhận chi tiết từng deal đóng vào file CSV có cấu trúc (trade_history.csv).
2. Tổng hợp hiệu suất thống kê ngày (PnL, Win Rate, Best/Worst Trade).
3. Gửi báo cáo tổng kết ngày tự động qua Telegram (notify_daily_summary).
4. Lưu và khôi phục trạng thái ngày gửi báo cáo nguyên tử (daily_report_state.json).
"""

import os
import csv
import json
import logging
from datetime import datetime, timezone, timedelta
from typing import Optional, Dict, Any

logger = logging.getLogger(__name__)

VN_TZ = timezone(timedelta(hours=7))


class DailyReporter:
    """Bộ tổng hợp thống kê và phát báo cáo giao dịch định kỳ."""

    def __init__(
        self,
        trade_history_file: str = "data/trade_history.csv",
        daily_report_state_file: str = "data/daily_report_state.json",
        notifier: Any = None,
        mt5_client: Any = None,
        build_id: str = "v4.0-multi-engine",
        run_id: str = "run_unknown",
    ):
        self.trade_history_file = trade_history_file
        self.daily_report_state_file = daily_report_state_file
        self.notifier = notifier
        self.mt5_client = mt5_client
        self.build_id = build_id
        self.run_id = run_id
        self.last_daily_report_date: Optional[str] = None

        self._ensure_data_dir()
        self.load_daily_report_state()

    def _ensure_data_dir(self) -> None:
        """Đảm bảo thư mục lưu trữ dữ liệu tồn tại."""
        for path in (self.trade_history_file, self.daily_report_state_file):
            if path:
                d = os.path.dirname(path)
                if d:
                    os.makedirs(d, exist_ok=True)

    def load_daily_report_state(self) -> None:
        """Nạp trạng thái ngày đã gửi báo cáo gần nhất để tránh spam khi khởi động lại."""
        if os.path.exists(self.daily_report_state_file):
            try:
                with open(self.daily_report_state_file, "r", encoding="utf-8") as f:
                    data = json.load(f)
                self.last_daily_report_date = data.get("last_daily_report_date")
            except Exception as e:
                logger.warning(f"⚠️ [DailyReporter] Không thể đọc {self.daily_report_state_file}: {e}")

    def save_daily_report_state(self) -> None:
        """Lưu trạng thái ngày đã gửi báo cáo nguyên tử."""
        try:
            payload = {"last_daily_report_date": self.last_daily_report_date}
            tmp_file = f"{self.daily_report_state_file}.tmp"
            with open(tmp_file, "w", encoding="utf-8") as f:
                json.dump(payload, f, indent=2)
            os.replace(tmp_file, self.daily_report_state_file)
        except Exception as e:
            logger.warning(f"⚠️ [DailyReporter] Lỗi lưu daily_report_state atomic: {e}")

    def record_trade_csv(
        self, deal_info: Dict[str, Any], initial_sl: Optional[float], r_mult: float, reason: str
    ) -> None:
        """Ghi nhận lịch sử giao dịch vào file CSV có cấu trúc phục vụ phân tích định lượng."""
        file_exists = os.path.exists(self.trade_history_file)
        try:
            os.makedirs(os.path.dirname(self.trade_history_file), exist_ok=True)
            with open(self.trade_history_file, "a", newline="", encoding="utf-8") as f:
                writer = csv.writer(f)
                if not file_exists:
                    writer.writerow([
                        "close_time", "ticket", "symbol", "direction", "volume",
                        "entry_price", "close_price", "initial_sl", "pnl_usd",
                        "r_multiple", "reason", "magic", "build_id", "run_id"
                    ])
                now_str = datetime.now(VN_TZ).strftime("%Y-%m-%d %H:%M:%S")
                writer.writerow([
                    now_str,
                    deal_info["ticket"],
                    deal_info["symbol"],
                    deal_info["direction"],
                    deal_info["volume"],
                    deal_info["entry_price"],
                    deal_info["close_price"],
                    round(initial_sl, 5) if initial_sl is not None else "",
                    deal_info["profit_usd"],
                    round(r_mult, 2),
                    reason,
                    deal_info.get("magic", 0),
                    self.build_id,
                    self.run_id,
                ])
        except Exception as e:
            logger.warning(f"⚠️ [DailyReporter] Lỗi ghi nhận trade_history.csv: {e}")

    @staticmethod
    def _summarize_rows(target_date: str, trades: list) -> Dict[str, Any]:
        """Tổng hợp chỉ số thắng/thua/PnL từ danh sách deal/giao dịch chuẩn hóa."""
        total_trades = len(trades)
        win_trades = 0
        loss_trades = 0
        total_pnl = 0.0
        best_trade = None
        worst_trade = None

        for t in trades:
            try:
                pnl = float(t.get("pnl_usd", 0.0))
            except (ValueError, TypeError):
                pnl = 0.0
            total_pnl += pnl
            if pnl > 0.01:
                win_trades += 1
            elif pnl < -0.01:
                loss_trades += 1

            sym = t.get("symbol", "")
            if best_trade is None or pnl > best_trade["pnl"]:
                best_trade = {"symbol": sym, "pnl": pnl}
            if worst_trade is None or pnl < worst_trade["pnl"]:
                worst_trade = {"symbol": sym, "pnl": pnl}

        win_rate = (win_trades / total_trades * 100.0) if total_trades > 0 else 0.0
        return {
            "date": target_date,
            "total_trades": total_trades,
            "win_trades": win_trades,
            "loss_trades": loss_trades,
            "total_pnl": round(total_pnl, 2),
            "win_rate": round(win_rate, 1),
            "best_trade": best_trade,
            "worst_trade": worst_trade,
        }

    def generate_daily_summary(self, target_date: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """Tổng hợp thống kê giao dịch theo ngày (Giờ Việt Nam) từ trade_history.csv (fallback MT5 khi ngày không có lệnh bot)."""
        if target_date is None:
            target_date = datetime.now(VN_TZ).strftime("%Y-%m-%d")

        trades_today = []
        if os.path.exists(self.trade_history_file):
            try:
                with open(self.trade_history_file, "r", encoding="utf-8") as f:
                    reader = csv.DictReader(f)
                    for row in reader:
                        close_time = row.get("close_time", "")
                        if close_time.startswith(target_date):
                            trades_today.append(row)
            except Exception as e:
                logger.error(f"[DailyReporter] Lỗi đọc trade_history.csv: {e}")
                return None

        if not trades_today and self.mt5_client and hasattr(self.mt5_client, "get_closed_deals_for_date"):
            mt5_deals = self.mt5_client.get_closed_deals_for_date(target_date)
            if isinstance(mt5_deals, list) and mt5_deals:
                trades_today = mt5_deals

        if not trades_today:
            return None

        return self._summarize_rows(target_date, trades_today)

    def send_daily_summary_report(self, target_date: Optional[str] = None) -> bool:
        """Tổng hợp và gửi Báo cáo Tổng kết Ngày tự động qua Telegram."""
        if target_date is None:
            target_date = datetime.now(VN_TZ).strftime("%Y-%m-%d")

        balance = None
        equity = None
        if self.mt5_client:
            acc = self.mt5_client.get_account_state()
            if acc:
                raw_bal = getattr(acc, "balance", None)
                raw_eq = getattr(acc, "equity", None)
                if isinstance(raw_bal, (int, float)) and not isinstance(raw_bal, bool):
                    balance = float(raw_bal)
                if isinstance(raw_eq, (int, float)) and not isinstance(raw_eq, bool):
                    equity = float(raw_eq)

        summary = self.generate_daily_summary(target_date)
        if not summary or summary["total_trades"] == 0:
            # Nếu không có giao dịch nào (cả Bot lẫn MT5), vẫn gửi bản tin nhịp tim khi tài khoản đang kết nối thực tế
            if balance is None:
                return False
            summary = self._summarize_rows(target_date, [])

        best_pnl = summary["best_trade"]["pnl"] if summary.get("best_trade") else None
        best_sym = summary["best_trade"]["symbol"] if summary.get("best_trade") else None
        worst_pnl = summary["worst_trade"]["pnl"] if summary.get("worst_trade") else None
        worst_sym = summary["worst_trade"]["symbol"] if summary.get("worst_trade") else None

        logger.info(
            f"📊 [BÁO CÁO NGÀY {summary['date']}] {summary['total_trades']} lệnh | "
            f"WR: {summary['win_rate']}% | PnL: ${summary['total_pnl']:+.2f}"
        )

        if not self.notifier:
            logger.warning("[DailyReporter] Không có notifier để gửi báo cáo")
            return False

        sent = self.notifier.notify_daily_summary(
            report_date=summary["date"],
            total_trades=summary["total_trades"],
            win_trades=summary["win_trades"],
            loss_trades=summary["loss_trades"],
            total_pnl=summary["total_pnl"],
            win_rate=summary["win_rate"],
            best_trade_pnl=best_pnl,
            best_trade_sym=best_sym,
            worst_trade_pnl=worst_pnl,
            worst_trade_sym=worst_sym,
            balance=balance,
            equity=equity,
        )
        if sent:
            self.last_daily_report_date = summary["date"]
            self.save_daily_report_state()
        return sent
