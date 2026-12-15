# -*- coding: utf-8 -*-
"""
mt5_bot_v2/core/mt5_client.py

Module kết nối và tương tác với MetaTrader 5 (MT5).
Đặc tính:
- Thread-safe, có cơ chế tự động thử lại khi mất kết nối.
- Luôn chỉ trả về nến ĐÃ ĐÓNG (Closed Bar guarantee) để triệt tiêu repaint.
- Chuẩn hóa cấu trúc dữ liệu trả về (DataClasses & Pandas DataFrame).
"""

import time
import logging
import threading
from datetime import datetime, timedelta, timezone
from dataclasses import dataclass
from typing import Optional, List, Dict, Any, Tuple
import pandas as pd

try:
    import MetaTrader5 as mt5
    MT5_AVAILABLE = True
except ImportError:
    mt5 = None
    MT5_AVAILABLE = False

from config.connections import MT5Credentials

logger = logging.getLogger(__name__)


TIMEFRAME_MAP = {
    "M1": 1,
    "M5": 5,
    "M15": 15,
    "M30": 30,
    "H1": 16385,
    "H4": 16388,
    "D1": 16408,
    "W1": 32769,
    "MN1": 49153,
}


@dataclass(frozen=True)
class AccountState:
    login: int
    balance: float
    equity: float
    margin: float
    free_margin: float
    profit: float


@dataclass(frozen=True)
class LiveSymbolQuote:
    symbol: str
    bid: float
    ask: float
    spread_points: float
    tick_size: float
    tick_value: float
    min_lot: float
    max_lot: float
    lot_step: float
    digits: int
    point: float
    stops_level: int = 0

    @property
    def spread(self) -> float:
        """Alias cho spread_points."""
        return self.spread_points


@dataclass(frozen=True)
class OrderRecord:
    ticket: int
    symbol: str
    order_type: str  # 'BUY_LIMIT', 'SELL_LIMIT', 'BUY', 'SELL'
    volume: float
    price_open: float
    sl: float
    tp: float
    magic: int
    comment: str
    time_setup: int = 0

    @property
    def open_price(self) -> float:
        """Alias cho price_open để tương thích tối đa."""
        return self.price_open


class MT5Client:
    """Wrapper quản lý giao tiếp MT5 an toàn, tập trung."""

    def __init__(
        self,
        credentials: Optional[MT5Credentials] = None,
        lock: Optional[threading.RLock] = None,
    ):
        self.creds = credentials
        self._connected = False
        self._lock = lock if lock is not None else threading.RLock()

    @property
    def lock(self) -> threading.RLock:
        """RLock dùng chung để tuần tự hóa toàn bộ lời gọi MT5 C-API giữa các luồng."""
        if not hasattr(self, "_lock") or self._lock is None:
            self._lock = threading.RLock()
        return self._lock

    def connect(self, retries: int = 3, delay: float = 2.0) -> bool:
        """Khởi tạo kết nối MT5 Terminal."""
        if not MT5_AVAILABLE:
            logger.error("❌ Thư viện MetaTrader5 chưa được cài đặt!")
            return False

        if not self.creds or not self.creds.account:
            # Thử kết nối tới terminal đang mở sẵn
            with self.lock:
                if mt5.initialize():
                    self._connected = True
                    logger.info("✅ Kết nối MT5 Terminal mở sẵn thành công.")
                    return True
                err = mt5.last_error()
            logger.error(f"❌ Không thể kết nối MT5 mặc định: {err}")
            return False

        for attempt in range(1, retries + 1):
            try:
                with self.lock:
                    # 1. Thử init kèm thông tin đăng nhập
                    ok = mt5.initialize(
                        path=self.creds.path,
                        login=self.creds.account,
                        password=self.creds.password,
                        server=self.creds.server,
                        timeout=30000,
                    )
                    if ok:
                        self._connected = True
                        logger.info(
                            f"✅ Kết nối MT5 thành công: TK {self.creds.account} @ {self.creds.server}"
                        )
                        return True

                    # 2. Thử init trần rồi login sau
                    if mt5.initialize(path=self.creds.path, timeout=30000):
                        if mt5.login(
                            login=self.creds.account,
                            password=self.creds.password,
                            server=self.creds.server,
                            timeout=30000,
                        ):
                            self._connected = True
                            logger.info(
                                f"✅ Đăng nhập MT5 thành công: TK {self.creds.account} @ {self.creds.server}"
                            )
                            return True
            except Exception as e:
                logger.warning(f"⚠️ Ngoại lệ kết nối MT5 (lần {attempt}/{retries}): {e}")

            if attempt < retries:
                time.sleep(delay)

        with self.lock:
            err = mt5.last_error()
            self._connected = False
        logger.error(f"❌ Kết nối MT5 thất bại sau {retries} lần thử: {err}")
        return False

    def disconnect(self) -> None:
        """Đóng kết nối MT5."""
        with self.lock:
            if MT5_AVAILABLE and self._connected:
                mt5.shutdown()
                self._connected = False
                logger.info("🔌 Đã đóng kết nối MT5.")

    def is_connected(self) -> bool:
        """Kiểm tra trạng thái kết nối trực tiếp với MT5."""
        if not MT5_AVAILABLE:
            return False
        with self.lock:
            info = mt5.terminal_info()
            return bool(info and info.connected)

    def get_account_state(self) -> Optional[AccountState]:
        """Lấy thông tin tài khoản."""
        with self.lock:
            if not self.is_connected():
                return None
            acc = mt5.account_info()
            if not acc:
                return None
            return AccountState(
                login=int(acc.login),
                balance=float(acc.balance),
                equity=float(acc.equity),
                margin=float(acc.margin),
                free_margin=float(acc.margin_free),
                profit=float(acc.profit),
            )

    def get_symbol_quote(self, symbol: str) -> Optional[LiveSymbolQuote]:
        """Lấy báo giá trực tiếp và thông số giao dịch của symbol."""
        with self.lock:
            if not self.is_connected():
                return None

            # Đảm bảo symbol hiển thị trên MarketWatch
            if not mt5.symbol_select(symbol, True):
                logger.warning(f"⚠️ Không thể select symbol {symbol} trên MarketWatch")
                return None

            info = mt5.symbol_info(symbol)
            tick = mt5.symbol_info_tick(symbol)
            if not info or not tick:
                return None

            calc_point = 0.01 if ("XAU" in symbol.upper()) else info.point
            spread_pts = (tick.ask - tick.bid) / calc_point if calc_point > 0 else 0.0

            return LiveSymbolQuote(
                symbol=symbol,
                bid=float(tick.bid),
                ask=float(tick.ask),
                spread_points=round(spread_pts, 2),
                tick_size=float(info.trade_tick_size or info.point),
                tick_value=float(info.trade_tick_value or 1.0),
                min_lot=float(info.volume_min or 0.01),
                max_lot=float(info.volume_max or 100.0),
                lot_step=float(info.volume_step or 0.01),
                digits=int(info.digits),
                point=float(info.point),
                stops_level=int(getattr(info, "trade_stops_level", 0) or 0),
            )

    def get_closed_bars(
        self, symbol: str, timeframe_str: str, count: int = 150
    ) -> Optional[pd.DataFrame]:
        """
        Lấy chuỗi nến ĐÃ ĐÓNG (Closed Bars Only).
        Luôn yêu cầu count + 1 nến và bỏ nến cuối cùng [-1] đang hình thành
        để bảo đảm phân tích không bị repaint.
        """
        tf_code = TIMEFRAME_MAP.get(timeframe_str.upper())
        if tf_code is None:
            logger.error(f"❌ Timeframe không hợp lệ: {timeframe_str}")
            return None

        with self.lock:
            if not self.is_connected():
                return None
            # Lấy count + 1 nến để loại bỏ nến đang chạy
            rates = mt5.copy_rates_from_pos(symbol, tf_code, 0, count + 1)

        if rates is None or len(rates) < 2:
            return None

        df = pd.DataFrame(rates)
        # Bỏ nến cuối cùng (nến đang chạy)
        df = df.iloc[:-1].copy()

        df["time"] = pd.to_datetime(df["time"], unit="s")
        df.set_index("time", inplace=True)
        df.rename(columns={"tick_volume": "volume"}, inplace=True)
        return df[["open", "high", "low", "close", "volume", "spread"]]

    def get_open_positions(self, symbol: Optional[str] = None) -> List[OrderRecord]:
        """Lấy danh sách các lệnh đang mở (Open Positions)."""
        with self.lock:
            if not self.is_connected():
                return []

            pos_list = (
                mt5.positions_get(symbol=symbol)
                if symbol
                else mt5.positions_get()
            )
        if pos_list is None:
            return []

        result = []
        for p in pos_list:
            order_type_str = "BUY" if p.type == 0 else "SELL"
            result.append(
                OrderRecord(
                    ticket=int(p.ticket),
                    symbol=str(p.symbol),
                    order_type=order_type_str,
                    volume=float(p.volume),
                    price_open=float(p.price_open),
                    sl=float(p.sl),
                    tp=float(p.tp),
                    magic=int(p.magic),
                    comment=str(p.comment or ""),
                    time_setup=int(getattr(p, "time", 0)),
                )
            )
        return result

    def get_position_by_ticket(self, ticket: int) -> Optional[OrderRecord]:
        """Truy vấn trực tiếp 1 vị thế theo ticket từ MT5."""
        with self.lock:
            if not self.is_connected():
                return None
            try:
                pos_tuple = mt5.positions_get(ticket=ticket)
            except Exception as e:
                logger.warning(f"⚠️ Ngoại lệ khi truy vấn vị thế #{ticket}: {e}")
                return None
        if not pos_tuple or len(pos_tuple) == 0:
            return None
        p = pos_tuple[0]
        order_type_str = "BUY" if p.type == 0 else "SELL"
        return OrderRecord(
            ticket=int(p.ticket),
            symbol=str(p.symbol),
            order_type=order_type_str,
            volume=float(p.volume),
            price_open=float(p.price_open),
            sl=float(p.sl),
            tp=float(p.tp),
            magic=int(p.magic),
            comment=str(p.comment or ""),
            time_setup=int(getattr(p, "time", 0)),
        )

    def get_pending_orders(self, symbol: Optional[str] = None) -> List[OrderRecord]:
        """Lấy danh sách các lệnh chờ (Pending Orders)."""
        with self.lock:
            if not self.is_connected():
                return []

            ord_list = (
                mt5.orders_get(symbol=symbol)
                if symbol
                else mt5.orders_get()
            )
        if ord_list is None:
            return []

        result = []
        for o in ord_list:
            type_str = "BUY_LIMIT" if o.type == 2 else ("SELL_LIMIT" if o.type == 3 else f"ORDER_{o.type}")
            result.append(
                OrderRecord(
                    ticket=int(o.ticket),
                    symbol=str(o.symbol),
                    order_type=type_str,
                    volume=float(o.volume_current),
                    price_open=float(o.price_open),
                    sl=float(o.sl),
                    tp=float(o.tp),
                    magic=int(o.magic),
                    comment=str(o.comment or ""),
                    time_setup=int(getattr(o, "time_setup", getattr(o, "time", 0))),
                )
            )
        return result

    def place_limit_order(
        self,
        symbol: str,
        direction: str,  # 'BUY' hoặc 'SELL'
        volume: float,
        price: float,
        sl: float,
        tp: float,
        comment: str = "V2_Golden",
        magic: int = 202602,
        ttl_minutes: Optional[float] = 240.0,  # 4 giờ mặc định
    ) -> Tuple[bool, int, str]:
        """
        Đặt lệnh Chờ (LIMIT ORDER) tại mép cản kèm hỗ trợ TTL Broker-side.
        Trả về: (thành công, ticket, thông điệp)
        """
        with self.lock:
            if not self.is_connected():
                return False, 0, "MT5 chưa kết nối"

            is_buy = direction.upper() == "BUY"
            order_type = mt5.ORDER_TYPE_BUY_LIMIT if is_buy else mt5.ORDER_TYPE_SELL_LIMIT

            quote = self.get_symbol_quote(symbol)
            if not quote:
                return False, 0, f"Không lấy được báo giá {symbol}"

            # Làm tròn giá theo digits của symbol
            price = round(price, quote.digits)
            sl = round(sl, quote.digits) if sl > 0 else 0.0
            tp = round(tp, quote.digits) if tp > 0 else 0.0

            # Pre-flight validation trước khi gửi sang MT5 để tránh retcode 10015 (Invalid price)
            stops_dist = getattr(quote, "stops_level", 0) * quote.point
            if is_buy:
                if price >= quote.ask:
                    msg = f"Giá BUY LIMIT ({price}) >= Ask thị trường ({quote.ask}) - giá đã xuyên qua điểm đón"
                    logger.warning(f"⚠️ [MT5 Pre-flight] {symbol}: {msg}")
                    return False, 0, msg
                if price >= quote.bid:
                    msg = f"Giá BUY LIMIT ({price}) >= Bid thị trường ({quote.bid}) - giá đón cao hơn giá thị trường"
                    logger.warning(f"⚠️ [MT5 Pre-flight] {symbol}: {msg}")
                    return False, 0, msg
                if stops_dist > 0 and (quote.ask - price) < stops_dist:
                    msg = f"Khoảng cách BUY LIMIT tới Ask ({quote.ask - price:.{quote.digits}f}) < stops_level ({stops_dist:.{quote.digits}f})"
                    logger.warning(f"⚠️ [MT5 Pre-flight] {symbol}: {msg}")
                    return False, 0, msg
                if sl > 0 and sl >= price:
                    msg = f"SL BUY ({sl}) >= Giá vào ({price})"
                    logger.warning(f"⚠️ [MT5 Pre-flight] {symbol}: {msg}")
                    return False, 0, msg
                if tp > 0 and tp <= price:
                    msg = f"TP BUY ({tp}) <= Giá vào ({price})"
                    logger.warning(f"⚠️ [MT5 Pre-flight] {symbol}: {msg}")
                    return False, 0, msg
                if stops_dist > 0 and sl > 0 and (price - sl) < stops_dist:
                    msg = f"Khoảng cách SL tới Giá vào ({price - sl:.{quote.digits}f}) < stops_level ({stops_dist:.{quote.digits}f})"
                    logger.warning(f"⚠️ [MT5 Pre-flight] {symbol}: {msg}")
                    return False, 0, msg
                if stops_dist > 0 and tp > 0 and (tp - price) < stops_dist:
                    msg = f"Khoảng cách TP tới Giá vào ({tp - price:.{quote.digits}f}) < stops_level ({stops_dist:.{quote.digits}f})"
                    logger.warning(f"⚠️ [MT5 Pre-flight] {symbol}: {msg}")
                    return False, 0, msg
            else:
                if price <= quote.bid:
                    msg = f"Giá SELL LIMIT ({price}) <= Bid thị trường ({quote.bid}) - giá đã xuyên qua điểm đón"
                    logger.warning(f"⚠️ [MT5 Pre-flight] {symbol}: {msg}")
                    return False, 0, msg
                if price <= quote.ask:
                    msg = f"Giá SELL LIMIT ({price}) <= Ask thị trường ({quote.ask}) - giá đón thấp hơn giá thị trường"
                    logger.warning(f"⚠️ [MT5 Pre-flight] {symbol}: {msg}")
                    return False, 0, msg
                if stops_dist > 0 and (price - quote.bid) < stops_dist:
                    msg = f"Khoảng cách SELL LIMIT tới Bid ({price - quote.bid:.{quote.digits}f}) < stops_level ({stops_dist:.{quote.digits}f})"
                    logger.warning(f"⚠️ [MT5 Pre-flight] {symbol}: {msg}")
                    return False, 0, msg
                if sl > 0 and sl <= price:
                    msg = f"SL SELL ({sl}) <= Giá vào ({price})"
                    logger.warning(f"⚠️ [MT5 Pre-flight] {symbol}: {msg}")
                    return False, 0, msg
                if tp > 0 and tp >= price:
                    msg = f"TP SELL ({tp}) >= Giá vào ({price})"
                    logger.warning(f"⚠️ [MT5 Pre-flight] {symbol}: {msg}")
                    return False, 0, msg
                if stops_dist > 0 and sl > 0 and (sl - price) < stops_dist:
                    msg = f"Khoảng cách SL tới Giá vào ({sl - price:.{quote.digits}f}) < stops_level ({stops_dist:.{quote.digits}f})"
                    logger.warning(f"⚠️ [MT5 Pre-flight] {symbol}: {msg}")
                    return False, 0, msg
                if stops_dist > 0 and tp > 0 and (price - tp) < stops_dist:
                    msg = f"Khoảng cách TP tới Giá vào ({price - tp:.{quote.digits}f}) < stops_level ({stops_dist:.{quote.digits}f})"
                    logger.warning(f"⚠️ [MT5 Pre-flight] {symbol}: {msg}")
                    return False, 0, msg

            info = mt5.symbol_info(symbol)
            # Pending orders trên Exness thường dùng ORDER_FILLING_RETURN; thử lần lượt nếu gặp 10030
            filling_candidates = [
                mt5.ORDER_FILLING_RETURN,
                mt5.ORDER_FILLING_IOC,
                mt5.ORDER_FILLING_FOK,
            ]
            invalid_exp = getattr(mt5, "TRADE_RETCODE_INVALID_EXPIRATION", 10022)
            invalid_fill = getattr(mt5, "TRADE_RETCODE_INVALID_FILL", 10030)

            result = None
            for fill_mode in filling_candidates:
                request = {
                    "action": mt5.TRADE_ACTION_PENDING,
                    "symbol": symbol,
                    "volume": float(volume),
                    "type": order_type,
                    "price": price,
                    "sl": sl,
                    "tp": tp,
                    "deviation": 20,
                    "magic": int(magic),
                    "comment": comment,
                    "type_time": mt5.ORDER_TIME_GTC,
                    "type_filling": fill_mode,
                }
                if ttl_minutes and ttl_minutes > 0 and hasattr(mt5, "ORDER_TIME_SPECIFIED"):
                    request["type_time"] = mt5.ORDER_TIME_SPECIFIED
                    request["expiration"] = int(time.time() + float(ttl_minutes) * 60.0)

                result = mt5.order_send(request)
                if result and getattr(result, "retcode", None) == invalid_exp:
                    request["type_time"] = mt5.ORDER_TIME_GTC
                    request.pop("expiration", None)
                    result = mt5.order_send(request)

                if result is None or getattr(result, "retcode", None) != invalid_fill:
                    break

            if result is None:
                err = mt5.last_error()
                logger.error(f"❌ Gửi limit {symbol} lỗi: {err}")
                return False, 0, str(err)

            if result.retcode != mt5.TRADE_RETCODE_DONE:
                logger.warning(
                    f"⚠️ MT5 từ chối lệnh Limit {symbol}: retcode={result.retcode}, comment={result.comment}"
                )
                return False, 0, f"Retcode {result.retcode}: {result.comment}"

            logger.info(
                f"✅ [MT5] Đặt thành công {direction} LIMIT {symbol} {volume} lot @ {price} | SL={sl} | TP={tp} | Ticket={result.order}"
            )
            return True, int(result.order), "Thành công"

    def place_market_order(
        self,
        symbol: str,
        direction: str,
        volume: float,
        sl: float,
        tp: float,
        comment: str = "",
        magic: int = 0,
        deviation: int = 30,
    ) -> Tuple[bool, int, str]:
        """Đặt lệnh Thị Trường (MARKET ORDER) kèm kiểm tra Pre-flight StopsLevel và Filling Mode động."""
        with self.lock:
            if not self.is_connected():
                return False, 0, "MT5 chưa kết nối"

            quote = self.get_symbol_quote(symbol)
            if not quote:
                return False, 0, f"Không lấy được báo giá trực tiếp cho {symbol}"

            is_buy = direction.upper() == "BUY"
            order_type = mt5.ORDER_TYPE_BUY if is_buy else mt5.ORDER_TYPE_SELL
            price = round(quote.ask if is_buy else quote.bid, quote.digits)
            sl = round(sl, quote.digits) if sl > 0 else 0.0
            tp = round(tp, quote.digits) if tp > 0 else 0.0

            stops_dist = getattr(quote, "stops_level", 0) * quote.point
            if is_buy:
                if sl > 0 and sl >= price:
                    return False, 0, f"SL BUY ({sl}) >= giá Ask thị trường ({price})"
                if tp > 0 and tp <= price:
                    return False, 0, f"TP BUY ({tp}) <= giá Ask thị trường ({price})"
                if stops_dist > 0 and sl > 0 and (price - sl) < stops_dist:
                    return False, 0, f"Khoảng cách SL BUY ({price - sl:.{quote.digits}f}) < stops_level ({stops_dist:.{quote.digits}f})"
                if stops_dist > 0 and tp > 0 and (tp - price) < stops_dist:
                    return False, 0, f"Khoảng cách TP BUY ({tp - price:.{quote.digits}f}) < stops_level ({stops_dist:.{quote.digits}f})"
            else:
                if sl > 0 and sl <= price:
                    return False, 0, f"SL SELL ({sl}) <= giá Bid thị trường ({price})"
                if tp > 0 and tp >= price:
                    return False, 0, f"TP SELL ({tp}) >= giá Bid thị trường ({price})"
                if stops_dist > 0 and sl > 0 and (sl - price) < stops_dist:
                    return False, 0, f"Khoảng cách SL SELL ({sl - price:.{quote.digits}f}) < stops_level ({stops_dist:.{quote.digits}f})"
                if stops_dist > 0 and tp > 0 and (price - tp) < stops_dist:
                    return False, 0, f"Khoảng cách TP SELL ({price - tp:.{quote.digits}f}) < stops_level ({stops_dist:.{quote.digits}f})"

            info = mt5.symbol_info(symbol)
            fill_mask = int(getattr(info, "filling_mode", 0) or 0) if info else 0
            # MT5 SYMBOL_FILLING_FOK=1, SYMBOL_FILLING_IOC=2 -> ưu tiên IOC trước rồi FOK
            if fill_mask & 2:
                filling_candidates = [mt5.ORDER_FILLING_IOC, mt5.ORDER_FILLING_FOK, mt5.ORDER_FILLING_RETURN]
            elif fill_mask & 1:
                filling_candidates = [mt5.ORDER_FILLING_FOK, mt5.ORDER_FILLING_IOC, mt5.ORDER_FILLING_RETURN]
            else:
                filling_candidates = [mt5.ORDER_FILLING_IOC, mt5.ORDER_FILLING_FOK, mt5.ORDER_FILLING_RETURN]

            result = None
            invalid_fill = getattr(mt5, "TRADE_RETCODE_INVALID_FILL", 10030)
            for fill_mode in filling_candidates:
                request = {
                    "action": mt5.TRADE_ACTION_DEAL,
                    "symbol": symbol,
                    "volume": float(volume),
                    "type": order_type,
                    "price": price,
                    "sl": sl,
                    "tp": tp,
                    "deviation": int(deviation),
                    "magic": int(magic),
                    "comment": comment,
                    "type_time": mt5.ORDER_TIME_GTC,
                    "type_filling": fill_mode,
                }
                result = mt5.order_send(request)
                if result is None or getattr(result, "retcode", None) != invalid_fill:
                    break

            if result is None:
                err = mt5.last_error()
                logger.error(f"❌ Gửi market {symbol} lỗi: {err}")
                return False, 0, str(err)

            if result.retcode != mt5.TRADE_RETCODE_DONE:
                logger.warning(
                    f"⚠️ MT5 từ chối lệnh Market {symbol}: retcode={result.retcode}, comment={result.comment}"
                )
                return False, 0, f"Retcode {result.retcode}: {result.comment}"

            ticket = int(getattr(result, "order", 0) or getattr(result, "deal", 0))
            fill_price = float(getattr(result, "price", 0.0) or price)
            logger.info(
                f"✅ [MT5] Khớp MARKET {direction} {symbol} {volume} lot @ {fill_price} | SL={sl} | TP={tp} | Ticket={ticket}"
            )
            return True, ticket, "Thành công"

    def cancel_pending_order(self, ticket: int) -> Tuple[bool, str]:
        """Hủy một lệnh chờ."""
        with self.lock:
            if not self.is_connected():
                return False, "MT5 chưa kết nối"

            request = {
                "action": mt5.TRADE_ACTION_REMOVE,
                "order": ticket,
            }
            res = mt5.order_send(request)
            if res and res.retcode == mt5.TRADE_RETCODE_DONE:
                logger.info(f"🗑️ [MT5] Đã hủy lệnh chờ ticket #{ticket}")
                return True, "Đã hủy"
            err_msg = res.comment if res else str(mt5.last_error())
            logger.warning(f"⚠️ Hủy lệnh chờ #{ticket} thất bại: {err_msg}")
            return False, err_msg

    def modify_position_sl_tp(
        self, ticket: int, sl: float, tp: float
    ) -> Tuple[bool, str]:
        """Điều chỉnh SL / TP của một vị thế đang mở."""
        with self.lock:
            if not self.is_connected():
                return False, "MT5 chưa kết nối"

            request = {
                "action": mt5.TRADE_ACTION_SLTP,
                "position": ticket,
                "sl": float(sl),
                "tp": float(tp),
            }
            res = mt5.order_send(request)
            if res and res.retcode == mt5.TRADE_RETCODE_DONE:
                logger.info(f"🔄 [MT5] Đã dời SL/TP vị thế #{ticket} -> SL={sl}, TP={tp}")
                return True, "Thành công"
            err_msg = res.comment if res else str(mt5.last_error())
            return False, err_msg

    def close_position(self, ticket: int, volume: Optional[float] = None) -> Tuple[bool, str]:
        """Đóng toàn bộ hoặc đóng một phần (partial close) vị thế đang mở theo giá thị trường."""
        with self.lock:
            if not self.is_connected():
                return False, "MT5 chưa kết nối"

            positions = mt5.positions_get(ticket=ticket)
            if not positions or len(positions) == 0:
                return False, f"Không tìm thấy vị thế #{ticket}"

            pos = positions[0]
            quote = self.get_symbol_quote(pos.symbol)
            if not quote:
                return False, f"Không lấy được giá {pos.symbol}"

            close_type = mt5.ORDER_TYPE_SELL if pos.type == 0 else mt5.ORDER_TYPE_BUY
            close_price = quote.bid if pos.type == 0 else quote.ask

            # Nếu có chỉ định volume hợp lệ và < pos.volume thì đóng một phần
            vol_to_close = float(volume) if (volume is not None and 0 < volume < pos.volume) else float(pos.volume)
            vol_to_close = round(vol_to_close, 2)

            info = mt5.symbol_info(pos.symbol)
            fill_mask = int(getattr(info, "filling_mode", 0) or 0) if info else 0
            if fill_mask & 2:
                filling_candidates = [mt5.ORDER_FILLING_IOC, mt5.ORDER_FILLING_FOK, mt5.ORDER_FILLING_RETURN]
            elif fill_mask & 1:
                filling_candidates = [mt5.ORDER_FILLING_FOK, mt5.ORDER_FILLING_IOC, mt5.ORDER_FILLING_RETURN]
            else:
                filling_candidates = [mt5.ORDER_FILLING_IOC, mt5.ORDER_FILLING_FOK, mt5.ORDER_FILLING_RETURN]

            res = None
            invalid_fill = getattr(mt5, "TRADE_RETCODE_INVALID_FILL", 10030)
            for fill_mode in filling_candidates:
                request = {
                    "action": mt5.TRADE_ACTION_DEAL,
                    "position": ticket,
                    "symbol": pos.symbol,
                    "volume": vol_to_close,
                    "type": close_type,
                    "price": close_price,
                    "deviation": 30,
                    "magic": pos.magic,
                    "comment": "V4_Partial" if vol_to_close < pos.volume else "V4_Close",
                    "type_time": mt5.ORDER_TIME_GTC,
                    "type_filling": fill_mode,
                }
                res = mt5.order_send(request)
                if res is None or getattr(res, "retcode", None) != invalid_fill:
                    break

            if res and res.retcode == mt5.TRADE_RETCODE_DONE:
                logger.info(f"🏁 [MT5] Đã đóng {'một phần ' if vol_to_close < pos.volume else ''}#{ticket} ({pos.symbol}, {vol_to_close} lot)")
                return True, "Thành công"
            err_msg = res.comment if res else str(mt5.last_error())
            return False, err_msg

    def get_closed_position_deal(self, ticket: int, max_retries: int = 3, retry_delay: float = 0.3) -> Optional[Dict[str, Any]]:
        """
        Truy vấn deal lịch sử đóng vị thế từ MT5 để tính toán PnL thực tế (Mục 17 & 18).
        - Có cơ chế retry đợi deal history xuất hiện nếu broker trả chậm.
        - Đối soát đa deal/leg: Cộng dồn profit, commission, swap, fee từ toàn bộ các lần chốt (partial + full close).
        - Tính giá đóng bình quân gia quyền theo volume.
        """
        if not self.is_connected():
            return None

        deals = None
        for attempt in range(max_retries):
            with self.lock:
                # 1. Thử lấy deal trực tiếp theo position ticket
                deals = mt5.history_deals_get(position=ticket)
                if not deals:
                    now_ts = int(time.time())
                    deals_window = mt5.history_deals_get(now_ts - 86400 * 2, now_ts + 60)
                    if deals_window:
                        deals = [d for d in deals_window if getattr(d, "position_id", 0) == ticket]

            if deals and len(deals) >= 2:
                # Đã có ít nhất 1 deal IN và 1 deal OUT
                break
            time.sleep(retry_delay)

        if not deals or len(deals) == 0:
            return None

        entry_deal = deals[0]
        # Tách các deal OUT (thoát vị thế: ENTRY_OUT=1, ENTRY_INOUT=2, ENTRY_OUT_BY=3)
        exit_deals = [d for d in deals if getattr(d, "entry", 1) in (1, 2, 3)]
        if not exit_deals:
            exit_deals = deals[1:] if len(deals) > 1 else [deals[-1]]

        total_profit = sum(float(d.profit) for d in deals)
        total_commission = sum(float(d.commission) for d in deals)
        total_swap = sum(float(d.swap) for d in deals)
        total_fee = sum(float(getattr(d, "fee", 0.0)) for d in deals)
        net_profit = total_profit + total_commission + total_swap + total_fee

        total_exit_vol = sum(float(d.volume) for d in exit_deals)
        if total_exit_vol > 0:
            weighted_close = sum(float(d.price) * float(d.volume) for d in exit_deals) / total_exit_vol
        else:
            weighted_close = float(deals[-1].price)

        last_deal = deals[-1]
        dir_str = "BUY" if entry_deal.type == 0 else "SELL"

        sym_name = str(last_deal.symbol)
        sym_digits = getattr(entry_deal, "digits", None)
        if not sym_digits:
            with self.lock:
                s_info = mt5.symbol_info(sym_name) if self.is_connected() else None
            sym_digits = int(getattr(s_info, "digits", 3) or 3) if s_info else 3

        return {
            "ticket": ticket,
            "symbol": sym_name,
            "direction": dir_str,
            "volume": round(total_exit_vol if total_exit_vol > 0 else float(entry_deal.volume), 2),
            "entry_price": float(entry_deal.price),
            "close_price": round(weighted_close, sym_digits),
            "profit_usd": round(net_profit, 2),
            "comment": str(last_deal.comment or ""),
            "magic": int(getattr(entry_deal, "magic", 0) or getattr(last_deal, "magic", 0)),
            "time": int(last_deal.time),
        }

    def get_closed_deals_for_date(self, target_date: str) -> List[Dict[str, Any]]:
        """Lấy toàn bộ deal đã đóng theo ngày giờ VN (YYYY-MM-DD) trực tiếp từ MT5 (gồm cả lệnh Bot & lệnh tay)."""
        try:
            vn_tz = timezone(timedelta(hours=7))
            dt_start = datetime.strptime(target_date, "%Y-%m-%d").replace(tzinfo=vn_tz)
            with self.lock:
                if not self.is_connected():
                    return []
                deals = mt5.history_deals_get(dt_start - timedelta(days=1), dt_start + timedelta(days=2))
            if not deals:
                return []

            results: List[Dict[str, Any]] = []
            for d in deals:
                if getattr(d, "entry", -1) not in (1, 2, 3):
                    continue
                sym = str(getattr(d, "symbol", "") or "")
                if not sym:
                    continue
                deal_dt_vn = datetime.fromtimestamp(int(d.time), tz=vn_tz)
                if deal_dt_vn.strftime("%Y-%m-%d") != target_date:
                    continue
                net_pnl = (
                    float(d.profit)
                    + float(d.commission)
                    + float(d.swap)
                    + float(getattr(d, "fee", 0.0))
                )
                results.append({
                    "symbol": sym,
                    "pnl_usd": round(net_pnl, 2),
                    "magic": int(getattr(d, "magic", 0)),
                    "ticket": int(getattr(d, "position_id", 0) or getattr(d, "order", 0) or d.ticket),
                })
            return results
        except Exception as e:
            logger.warning(f"⚠️ [MT5] Lỗi truy xuất deal đóng ngày {target_date}: {e}")
            return []
