# -*- coding: utf-8 -*-
"""
mt5_bot_v2/core/session_guardian.py

Bộ Điều Phối Phiên & Hàng Rào Chống Giãn Spread Đêm (Session Guardian & Rollover Protection).
Trích xuất và tinh gọn từ Lần 248 & session_liquidity_sweep.py của Bot V1:
1. Phát hiện Cửa sổ Rollover Đêm (23:55 - 00:15 server broker / ~20:55 - 21:15 UTC / 03:55 - 04:15 VN):
   - Ngăn đặt lệnh LIMIT mới.
   - Chặn khớp lệnh ở mức spread giả tạo của sàn.
2. Phân loại Khung Giờ Săn Thanh Khoản (Session Killzones):
   - ASIAN_BUILDING: 00:00 - 06:00 UTC (07:00 - 13:00 VN) - Tạo Asian High/Low
   - LONDON_KILLZONE: 06:30 - 10:00 UTC (13:30 - 17:00 VN) - Săn quét đỉnh/đáy Á
   - NY_KILLZONE: 12:30 - 15:30 UTC (19:30 - 22:30 VN) - Mở rộng xu hướng Mỹ
   - OFF_HOURS: Các khung giờ biến động thấp còn lại
"""

from datetime import datetime, timezone, timedelta
from typing import Optional, Tuple, Dict, Any

# Giờ chuẩn Việt Nam (UTC+7)
VN_TZ = timezone(timedelta(hours=7))


class SessionGuardian:
    """Hàng rào bảo vệ phiên & phát hiện cửa sổ săn thanh khoản."""

    def __init__(
        self,
        rollover_start_utc: float = 20.90,   # ~20:55 UTC (03:55 VN)
        rollover_end_utc: float = 21.30,     # ~21:18 UTC (04:18 VN)
        max_spread_multiplier: float = 2.50, # Ngắt nếu spread giãn gấp 2.5 lần bình thường
    ):
        self.rollover_start_utc = rollover_start_utc
        self.rollover_end_utc = rollover_end_utc
        self.max_spread_multiplier = max_spread_multiplier

    def get_current_session(self, dt_utc: Optional[datetime] = None) -> str:
        """
        Xác định phân đoạn phiên giao dịch theo UTC:
        - 'ROLLOVER': Giãn spread đêm, cấm giao dịch
        - 'ASIAN_BUILDING': Phiên Á tạo lập biên độ
        - 'LONDON_KILLZONE': Phiên London săn thanh khoản
        - 'NY_KILLZONE': Phiên New York bùng nổ xung lực
        - 'OFF_HOURS': Giờ nghỉ hoặc chuyển giao
        """
        if dt_utc is None:
            dt_utc = datetime.now(timezone.utc)
        elif dt_utc.tzinfo is None:
            dt_utc = dt_utc.replace(tzinfo=timezone.utc)

        hour_float = dt_utc.hour + dt_utc.minute / 60.0 + dt_utc.second / 3600.0

        # 1. Kiểm tra Rollover trước tiên
        if self.rollover_start_utc <= hour_float <= self.rollover_end_utc:
            return "ROLLOVER"

        # 2. Kiểm tra Cuối tuần (Thứ Bảy, Chủ Nhật)
        if self.is_weekend(dt_utc=dt_utc):
            return "WEEKEND_SESSION"

        # 2. Các Killzones trọng điểm
        if 0.0 <= hour_float < 6.0:
            return "ASIAN_BUILDING"
        elif 6.5 <= hour_float < 10.0:
            return "LONDON_KILLZONE"
        elif 12.5 <= hour_float < 15.5:
            return "NY_KILLZONE"
        else:
            return "OFF_HOURS"

    def is_rollover_window(self, dt_utc: Optional[datetime] = None) -> Tuple[bool, str]:
        """
        Kiểm tra xem thị trường có đang trong cửa sổ giãn spread đêm Rollover hay không.
        Trả về: (đang rollover, lý do)
        """
        session = self.get_current_session(dt_utc)
        if session == "ROLLOVER":
            return True, "🌙 Cửa sổ Midnight Rollover (23:55-00:15 Server) - Sàn giãn spread mạnh, tạm ngưng lệnh mới"
        return False, "Phiên giao dịch bình thường"

    def is_session_transition_window(
        self,
        dt_utc: Optional[datetime] = None,
        dt: Optional[datetime] = None,
    ) -> Tuple[bool, str]:
        """
        Kiểm tra Cửa sổ Chuyển giao Đêm Muộn (Late US / Pre-Asia Transition):
        - Theo giờ VN (UTC+7): 03:30 - 07:00 sáng VN (tương ứng 20:30 - 24:00 UTC).
        - Đặc điểm:
          + Sàn New York đã kết thúc phiên chính.
          + Thanh khoản toàn cầu rơi vào vùng trũng (Dead Zone).
          + Biên độ sóng đẩy phiên Mỹ có xác suất cao thoái lui (Mean Reversion) trước khi phiên Á mở.
          + Kích hoạt quy tắc Khóa lãi Chuyển giao Phiên (Session Transition Profit Lock) và cấm nới TP.
        """
        target_dt = dt if dt is not None else dt_utc
        if target_dt is None:
            dt_vn = datetime.now(VN_TZ)
        elif target_dt.tzinfo is None:
            dt_vn = target_dt.replace(tzinfo=VN_TZ)
        else:
            dt_vn = target_dt.astimezone(VN_TZ)

        hour_float = dt_vn.hour + dt_vn.minute / 60.0

        if 3.5 <= hour_float < 7.0:
            return True, "🌙 Cửa sổ Chuyển giao Đêm Muộn Mỹ ➔ Á (03:30 - 07:00 VN): Thanh khoản cạn kiệt, ưu tiên siết khóa lãi và cấm nới TP"

        return False, "Ngoài cửa sổ chuyển giao đêm muộn"

    def is_asian_commodity_fence(
        self,
        symbol: str,
        dt_utc: Optional[datetime] = None,
        dt: Optional[datetime] = None,
        adx_val: Optional[float] = None,
        rvol: Optional[float] = None,
        atr_val: Optional[float] = None,
    ) -> Tuple[bool, str]:
        """
        Hàng rào phiên Á (Asian Session Fence) cho Vàng và Dầu:
        - Áp dụng cho: XAUUSDm, USOILm (kim loại và năng lượng).
        - Khung giờ: 00:00 - 05:30 UTC (tương đương 07:00 - 12:30 giờ VN).
        - Ngoại lệ động lượng thể chế (Institutional Volatility Exception):
          Nếu phiên Á có dòng tiền thể chế bùng nổ (ADX >= 22.0 hoặc RVOL >= 1.0 hoặc ATR >= 6.0 giá trên Vàng / 0.8 trên Dầu):
          -> KHÔNG CHẶN, cho phép Scalp Archetype A đón FVG hồi quy theo sóng lớn!
        - Nếu thanh khoản mỏng / chop (ADX < 22 và RVOL < 1.0):
          -> CHẶN Archetype A để chống bẫy quét SL hai đầu.
        """
        sym_upper = symbol.upper()
        if not any(c in sym_upper for c in ("XAU", "GOLD", "USOIL", "OIL")):
            return False, "Không áp dụng cho Crypto / Forex"

        target_dt = dt if dt is not None else dt_utc
        if target_dt is None:
            dt_vn = datetime.now(VN_TZ)
        elif target_dt.tzinfo is None:
            dt_vn = target_dt.replace(tzinfo=VN_TZ)
        else:
            dt_vn = target_dt.astimezone(VN_TZ)

        hour_float = dt_vn.hour + dt_vn.minute / 60.0
        # 07:00 - 12:30 giờ VN (tương ứng 00:00 - 05:30 UTC)
        if 7.0 <= hour_float < 12.5:
            min_inst_atr = 6.0 if any(c in sym_upper for c in ("XAU", "GOLD")) else 0.8
            has_momentum = (
                (adx_val is not None and adx_val >= 22.0)
                or (rvol is not None and rvol >= 1.0)
                or (atr_val is not None and atr_val >= min_inst_atr)
            )
            if has_momentum:
                return False, f"⚡ [Institutional Momentum] Phiên Á {symbol} có động lượng thể chế bùng nổ (ADX={adx_val}, RVOL={rvol}, ATR={atr_val}) -> Mở cửa Archetype A đón FVG"

            return True, f"🛡️ [Asian Session Fence] Hàng rào phiên Á (07:00 - 12:30 VN): Cấm Scalp Pullback trên {symbol} do thanh khoản mỏng, chỉ nhận Golden Sweep >= 90đ"

        return False, "Ngoài khung giờ hàng rào phiên Á"


    def is_spread_acceptable(
        self,
        current_spread_pts: float,
        normal_spread_pts: float,
    ) -> Tuple[bool, str]:
        """
        Kiểm tra độ giãn nở của Spread thời gian thực.
        """
        if normal_spread_pts <= 0:
            return True, "Spread bình thường"

        ratio = current_spread_pts / normal_spread_pts
        if ratio > self.max_spread_multiplier:
            return False, f"⚠️ Spread hiện tại ({current_spread_pts:.1f} pts) giãn {ratio:.1f}x so với mức chuẩn ({normal_spread_pts:.1f} pts)"

        return True, "Spread đạt chuẩn"

    def is_market_open(
        self,
        symbol_cfg: Any,
        dt_utc: Optional[datetime] = None,
        dt: Optional[datetime] = None,
    ) -> Tuple[bool, str]:
        """
        Kiểm tra xem thị trường của symbol có đang mở cửa hay không (theo Giờ Việt Nam UTC+7):
        - Crypto (BTC, ETH): Mở cửa 24/7/365.
        - Kim loại (Vàng), Năng lượng (Dầu), Forex: Đóng cửa cuối tuần từ
          04:00 sáng Thứ Bảy VN (21:00 UTC Thứ Sáu) đến 05:00 sáng Thứ Hai VN (22:00 UTC Chủ Nhật).
        """
        asset_class = getattr(symbol_cfg, "asset_class", "forex").lower()
        if asset_class == "crypto":
            return True, "Thị trường Crypto hoạt động 24/7"

        target_dt = dt if dt is not None else dt_utc
        if target_dt is None:
            dt_vn = datetime.now(VN_TZ)
        elif target_dt.tzinfo is None:
            dt_vn = target_dt.replace(tzinfo=VN_TZ)
        else:
            dt_vn = target_dt.astimezone(VN_TZ)

        weekday = dt_vn.weekday()  # 0: Monday, ..., 4: Friday, 5: Saturday, 6: Sunday
        hour_float = dt_vn.hour + dt_vn.minute / 60.0

        # Thứ Bảy sau 04:00 sáng VN (tương ứng 21:00 UTC Thứ Sáu khi sàn New York đóng)
        if weekday == 5 and hour_float >= 4.0:
            return False, f"Thị trường {symbol_cfg.symbol} đóng cửa cuối tuần (Thứ Bảy)"

        # Toàn bộ Chủ Nhật VN
        if weekday == 6:
            return False, f"Thị trường {symbol_cfg.symbol} đóng cửa cuối tuần (Chủ Nhật)"

        # Thứ Hai trước 05:00 sáng VN (tương ứng trước 22:00 UTC Chủ Nhật)
        if weekday == 0 and hour_float < 5.0:
            return False, f"Thị trường {symbol_cfg.symbol} đóng cửa cuối tuần (Rạng sáng Thứ Hai)"

        return True, "Thị trường mở cửa bình thường"

    def is_weekend(
        self,
        dt: Optional[datetime] = None,
        dt_utc: Optional[datetime] = None,
    ) -> bool:
        """
        Kiểm tra xem thời điểm hiện tại có thuộc khung giờ cuối tuần theo GIỜ VIỆT NAM (UTC+7) hay không:
        Chế độ Phòng thủ Cuối tuần (Weekend Defense Regime):
        - Bắt đầu: 00:00 sáng Thứ Bảy theo giờ VN (khi bước sang ngày Thứ Bảy).
        - Toàn bộ Thứ Bảy (00:00 - 24:00 VN) và Chủ Nhật (00:00 - 24:00 VN).
        - Kéo dài đến: 05:00 sáng Thứ Hai theo giờ VN (khi các sàn mở cửa phiên tuần mới).
        """
        target_dt = dt if dt is not None else dt_utc
        if target_dt is None:
            dt_vn = datetime.now(VN_TZ)
        elif target_dt.tzinfo is None:
            dt_vn = target_dt.replace(tzinfo=VN_TZ)
        else:
            dt_vn = target_dt.astimezone(VN_TZ)

        weekday = dt_vn.weekday()  # 0: Thứ 2, ..., 4: Thứ 6, 5: Thứ 7, 6: Chủ Nhật
        hour_float = dt_vn.hour + dt_vn.minute / 60.0

        # Toàn bộ Thứ Bảy VN (00:00 - 24:00 VN)
        if weekday == 5:
            return True

        # Toàn bộ Chủ Nhật VN (00:00 - 24:00 VN)
        if weekday == 6:
            return True

        # Rạng sáng Thứ Hai trước 05:00 VN (trước khi phiên tuần mới chính thức mở cửa)
        if weekday == 0 and hour_float < 5.0:
            return True

        return False

    def is_monday_open_cooldown(
        self,
        symbol_cfg: Any,
        dt_utc: Optional[datetime] = None,
        dt: Optional[datetime] = None,
        cooldown_minutes: int = 45,
    ) -> Tuple[bool, str]:
        """
        Kiểm tra Cửa sổ Đệm Mở Cửa Sáng Thứ Hai (Monday Open Cooldown) theo GIỜ VIỆT NAM (UTC+7):
        - Thị trường Vàng, Dầu, Forex mở cửa lúc 05:00 sáng Thứ Hai VN (22:00 UTC Chủ Nhật).
        - Trong 45 phút đầu tiên (05:00 - 05:45 sáng Thứ Hai VN):
          + Thanh khoản mỏng, chênh lệch spread lớn, dư chấn Gap cuối tuần.
          + Tạm ngưng mở lệnh mới cho các tài sản có giờ nghỉ cuối tuần (metal, energy, forex).
          + Tài sản Crypto (BTC, ETH) giao dịch 24/7 không bị ảnh hưởng.
        """
        asset_class = getattr(symbol_cfg, "asset_class", "forex").lower()
        if asset_class == "crypto":
            return False, "Crypto giao dịch 24/7 liên tục"

        target_dt = dt if dt is not None else dt_utc
        if target_dt is None:
            dt_vn = datetime.now(VN_TZ)
        elif target_dt.tzinfo is None:
            dt_vn = target_dt.replace(tzinfo=VN_TZ)
        else:
            dt_vn = target_dt.astimezone(VN_TZ)

        weekday = dt_vn.weekday()  # 0: Thứ 2, ..., 6: Chủ Nhật
        hour = dt_vn.hour
        minute = dt_vn.minute

        # Thứ Hai từ 05:00 đến 05:45 VN (tương ứng Chủ Nhật 22:00 - 22:45 UTC)
        if weekday == 0 and hour == 5 and minute < cooldown_minutes:
            rem = cooldown_minutes - minute
            sym_name = getattr(symbol_cfg, "symbol", "Symbol")
            return True, f"🌅 [Monday Open Cooldown] {sym_name} đang trong {cooldown_minutes} phút mở phiên đầu tuần (còn {rem}p) - Tạm dừng lệnh mới để lấp Gap và ổn định thanh khoản"

        return False, "Ngoài khung giờ đệm mở phiên"

