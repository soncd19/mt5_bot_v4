# -*- coding: utf-8 -*-
"""
mt5_bot_v2/core/news_filter.py

Bộ Lọc Tin Tức Kinh Tế Tác Động Mạnh (Economic News Blackout Filter).
Kế thừa & tinh gọn từ news_filter.py của Bot V1:
- Tự động đồng bộ lịch kinh tế từ ForexFactory JSON API.
- Cache cục bộ (4 giờ) để tránh spam request.
- Quy đổi chuẩn xác múi giờ hệ thống (xử lý triệt để bug lệch 11 tiếng của ForexFactory).
- Chặn đặt lệnh mới trước 15 phút và sau 10 phút quanh tin High Impact (Đỏ) phù hợp V3 Market M15.
- Tự động làm mới cache định kỳ mỗi 4 giờ khi bot vận hành dài ngày.
"""

import os
import json
import logging
import requests
from datetime import datetime, timezone, timedelta
from typing import Dict, Any, List, Optional, Tuple

logger = logging.getLogger(__name__)

# Danh sách sự kiện kinh tế tác động cực mạnh (High Impact / Critical)
CRITICAL_NEWS_KEYWORDS = [
    "Federal Funds Rate",
    "FOMC Statement",
    "FOMC Press Conference",
    "Fed Chair Powell",
    "Non-Farm Employment",
    "Nonfarm Payrolls",
    "CPI",
    "Core CPI",
    "PCE Price Index",
    "Core PCE",
    "GDP",
    "Unemployment Rate",
    "Initial Jobless Claims",
    "Retail Sales",
    "ISM Manufacturing",
    "PPI",
    "ECB Interest Rate",
    "ECB Press Conference",
    "BOE Interest Rate",
    "Crude Oil Inventories",
    "EIA Crude Oil",
    "OPEC",
]


def parse_numerical_value(val: Optional[str]) -> Optional[float]:
    """
    Chuyển đổi các định dạng chuỗi số liệu kinh tế sang float:
    - '0.2%' -> 0.2
    - '-1.5%' -> -1.5
    - '150K' -> 150.0
    - '2.4M' -> 2400.0
    - '3.5B' -> 3500.0
    - '325' -> 325.0
    """
    if val is None:
        return None
    s = str(val).strip().replace(",", "")
    if not s or s.lower() in ("-", "n/a", "none"):
        return None
    mult = 1.0
    if s.endswith("%"):
        s = s[:-1].strip()
    elif s.endswith("K") or s.endswith("k"):
        s = s[:-1].strip()
        mult = 1.0  # Đơn vị nghìn (K)
    elif s.endswith("M") or s.endswith("m"):
        s = s[:-1].strip()
        mult = 1000.0  # Chuyển triệu (M) sang nghìn (K)
    elif s.endswith("B") or s.endswith("b"):
        s = s[:-1].strip()
        mult = 1000000.0
    try:
        return float(s) * mult
    except ValueError:
        return None


class NewsFilter:
    """Bộ lọc tin tức kinh tế đa tài sản cho Bot V2."""

    def __init__(
        self,
        cache_dir: str = "data",
        cache_duration_hours: float = 4.0,
        pause_before_minutes: int = 15,
        pause_after_minutes: int = 10,
        api_url: str = "https://nfs.faireconomy.media/ff_calendar_thisweek.json",
    ):
        self.cache_dir = cache_dir
        self.cache_file = os.path.join(cache_dir, "news_cache.json")
        self.cache_duration = timedelta(hours=cache_duration_hours)
        self.pause_before_minutes = pause_before_minutes
        self.pause_after_minutes = pause_after_minutes
        self.api_url = api_url
        self.events: List[Dict[str, Any]] = []
        self._last_refresh_attempt_utc: datetime = datetime.now(timezone.utc)
        self._fxstreet_cache: Dict[str, Tuple[datetime, List[Dict[str, Any]]]] = {}

        os.makedirs(self.cache_dir, exist_ok=True)
        self._load_or_refresh()
        self._last_refresh_attempt_utc = datetime.now(timezone.utc)

    def _ensure_fresh_cache(self) -> None:
        """Tự động làm mới lịch tin định kỳ theo cache_duration khi bot chạy dài ngày (chỉ gọi ở chế độ live)."""
        now_utc = datetime.now(timezone.utc)
        if (now_utc - self._last_refresh_attempt_utc) < self.cache_duration:
            return
        ok = self.refresh()
        if ok:
            self._last_refresh_attempt_utc = now_utc
        else:
            # Lùi lịch thử lại sau 15 phút nếu mất mạng để tránh spam HTTP liên tục
            self._last_refresh_attempt_utc = now_utc - self.cache_duration + timedelta(minutes=15)

    def _load_or_refresh(self) -> None:
        """Đọc cache nếu còn hạn, ngược lại fetch từ API."""
        if os.path.exists(self.cache_file):
            try:
                mtime = datetime.fromtimestamp(os.path.getmtime(self.cache_file), tz=timezone.utc)
                if datetime.now(timezone.utc) - mtime < self.cache_duration:
                    with open(self.cache_file, "r", encoding="utf-8") as f:
                        data = json.load(f)
                    self.events = self._parse_events(data)
                    logger.info(f"📰 [NewsFilter] Đã tải {len(self.events)} sự kiện từ cache.")
                    return
            except Exception as e:
                logger.warning(f"⚠️ [NewsFilter] Lỗi đọc news_cache: {e}")

        # Thử tải từ API
        ok = self.refresh()
        if not ok and os.path.exists(self.cache_file) and not self.events:
            try:
                with open(self.cache_file, "r", encoding="utf-8") as f:
                    data = json.load(f)
                self.events = self._parse_events(data)
                logger.info(f"📰 [NewsFilter] Sử dụng lại {len(self.events)} sự kiện từ cache sẵn có.")
            except Exception as e:
                logger.warning(f"⚠️ [NewsFilter] Lỗi đọc fallback cache: {e}")

    def refresh(self) -> bool:
        """Tải dữ liệu mới nhất từ ForexFactory API."""
        try:
            resp = requests.get(self.api_url, timeout=6.0)
            if resp.status_code == 200:
                raw_data = resp.json()
                with open(self.cache_file, "w", encoding="utf-8") as f:
                    json.dump(raw_data, f, ensure_ascii=False, indent=2)
                self.events = self._parse_events(raw_data)
                logger.info(f"📰 [NewsFilter] Tải mới thành công {len(self.events)} sự kiện từ ForexFactory.")
                return True
            else:
                logger.warning(f"⚠️ [NewsFilter] API trả mã lỗi HTTP {resp.status_code}")
        except Exception as e:
            logger.warning(f"⚠️ [NewsFilter] Không thể tải lịch tin: {e}")

        return False

    def _parse_events(self, raw_data: Any) -> List[Dict[str, Any]]:
        """Phân tích và chuẩn hóa thời gian sự kiện về UTC."""
        raw_events = raw_data.get("events", []) if isinstance(raw_data, dict) else (raw_data if isinstance(raw_data, list) else [])
        parsed = []
        for ev in raw_events:
            date_str = ev.get("date")
            impact = ev.get("impact", "")
            title = ev.get("title", "")
            country = ev.get("country", "")

            if not date_str:
                continue

            try:
                # Xử lý ISO format có offset (e.g. 2026-10-09T08:30:00-04:00)
                dt = datetime.fromisoformat(date_str)
                # Chuyển về UTC timezone-aware
                dt_utc = dt.astimezone(timezone.utc)
            except Exception:
                continue

            # Nhận diện mức độ quan trọng (Critical):
            # 1. Loại trừ hoàn toàn các sự kiện Low impact hoặc Non-economic holiday
            # 2. Phải là High impact HOẶC (Medium impact kết hợp keyword vĩ mô thuộc các nước liên quan)
            impact_clean = impact.lower().strip()
            country_clean = country.upper().strip()
            is_low = impact_clean in ("low", "")
            has_keyword = any(kw.lower() in title.lower() for kw in CRITICAL_NEWS_KEYWORDS)
            is_relevant_country = country_clean in ("USD", "CAD", "EUR", "GBP", "JPY") or any(
                k in title.lower() for k in ("oil", "crude", "opec", "energy", "petroleum", "eia")
            )

            is_high_impact = (not is_low) and (
                (impact_clean in ("high", "holiday") and is_relevant_country)
                or (has_keyword and is_relevant_country and impact_clean in ("medium", "high"))
            )

            forecast_str = str(ev.get("forecast", "") or "").strip()
            previous_str = str(ev.get("previous", "") or "").strip()
            actual_str = str(ev.get("actual", "") or "").strip()

            parsed.append({
                "title": title,
                "country": country.upper(),
                "impact": impact,
                "is_critical": is_high_impact,
                "time_utc": dt_utc,
                "forecast": forecast_str,
                "previous": previous_str,
                "actual": actual_str,
                "forecast_val": parse_numerical_value(forecast_str),
                "previous_val": parse_numerical_value(previous_str),
                "actual_val": parse_numerical_value(actual_str),
            })

        return parsed

    def is_news_blackout(
        self,
        symbol: str,
        dt_utc: Optional[datetime] = None,
    ) -> Tuple[bool, str]:
        """
        Kiểm tra xem thời điểm hiện tại có nằm trong vùng cấm giao dịch vì tin hay không.
        Lọc chính xác theo get_affected_symbols() để tin dầu EIA không chặn oan Vàng/BTC
        và tin lãi suất CAD không chặn oan Dầu WTI.
        Trả về: (bị chặn, lý do chi tiết)
        """
        if dt_utc is None:
            self._ensure_fresh_cache()
            dt_utc = datetime.now(timezone.utc)
        elif dt_utc.tzinfo is None:
            dt_utc = dt_utc.replace(tzinfo=timezone.utc)

        sym_upper = symbol.upper()

        for ev in self.events:
            if not ev.get("is_critical"):
                continue

            affected = self.get_affected_symbols(ev.get("country", ""), ev.get("title", ""))
            if sym_upper not in [s.upper() for s in affected]:
                continue

            ev_time = ev["time_utc"]
            diff_seconds = (ev_time - dt_utc).total_seconds()
            diff_minutes = diff_seconds / 60.0

            # Cửa sổ cấm: [-pause_after, +pause_before]
            # diff_minutes > 0: tin sắp ra (ví dụ 15 phút nữa)
            # diff_minutes < 0: tin đã ra (ví dụ -5 phút trước)
            if -self.pause_after_minutes <= diff_minutes <= self.pause_before_minutes:
                if diff_minutes >= 0:
                    reason = (
                        f"🛑 BLACKOUT: Tin đỏ '{ev['title']}' ({ev['country']}) "
                        f"sắp ra sau {diff_minutes:.0f} phút"
                    )
                else:
                    reason = (
                        f"🛑 BLACKOUT: Tin đỏ '{ev['title']}' ({ev['country']}) "
                        f"vừa ra cách đây {abs(diff_minutes):.0f} phút"
                    )
                return True, reason

        return False, f"An toàn (Không có tin đỏ trong cửa sổ -{self.pause_after_minutes}p/+{self.pause_before_minutes}p)"

    @staticmethod
    def get_affected_symbols(country: str, title: str = "") -> List[str]:
        """
        Xác định danh sách các cặp giao dịch chính của bot bị ảnh hưởng bởi tin tức:
        - Tin Năng lượng/Dầu mỏ (EIA, OPEC, Crude, Petroleum...): Chỉ ảnh hưởng USOILm
        - Tin USD vĩ mô (CPI, NFP, FOMC, Lãi suất, Thất nghiệp...): Ảnh hưởng XAUUSDm, BTCUSDm, ETHUSDm, USOILm
        - Tin CAD phi-năng-lượng (BOC Rate Statement...): Chỉ ảnh hưởng USDCADm (không chặn oan Dầu WTI)
        - Tin EUR/GBP/JPY: Ảnh hưởng EURUSDm / GBPUSDm / USDJPYm
        """
        c = country.upper()
        t = title.lower()

        # 1. Nhóm tin năng lượng chuyên biệt (EIA, OPEC, Dầu thô...) -> Chỉ áp dụng cho USOILm
        if any(k in t for k in ("oil", "crude", "opec", "energy", "petroleum", "eia", "gasoline")):
            return ["USOILm"]

        # 2. Nhóm tin vĩ mô theo đồng tiền
        if c == "USD":
            return ["XAUUSDm", "BTCUSDm", "ETHUSDm", "USOILm", "JP225m"]
        if c == "CAD":
            return ["USDCADm"]
        if c == "EUR":
            return ["EURUSDm"]
        if c == "GBP":
            return ["GBPUSDm"]
        if c == "JPY":
            return ["USDJPYm", "JP225m"]

        # Các quốc gia không thuộc rổ giao dịch (CHF, AUD, NZD, CNY...) không ảnh hưởng trực tiếp
        return []

    def get_upcoming_critical_events(
        self,
        within_minutes: float = 30.0,
        dt_utc: Optional[datetime] = None,
    ) -> List[Dict[str, Any]]:
        """
        Lấy danh sách các sự kiện tin đỏ sắp diễn ra trong khoảng [0, within_minutes].
        Trả về danh sách dict chứa: title, country, minutes_left, event_time_utc, affected_symbols, event_key.
        """
        if dt_utc is None:
            self._ensure_fresh_cache()
            dt_utc = datetime.now(timezone.utc)
        elif dt_utc.tzinfo is None:
            dt_utc = dt_utc.replace(tzinfo=timezone.utc)

        upcoming = []
        for ev in self.events:
            if not ev.get("is_critical"):
                continue

            ev_time = ev["time_utc"]
            diff_minutes = (ev_time - dt_utc).total_seconds() / 60.0

            # Tin sắp ra trong vòng [0, within_minutes]
            if 0.0 <= diff_minutes <= within_minutes:
                country = ev.get("country", "USD")
                title = ev.get("title", "")
                affected = self.get_affected_symbols(country, title)
                upcoming.append({
                    "title": title,
                    "country": country,
                    "minutes_left": round(diff_minutes, 1),
                    "event_time_utc": ev_time,
                    "affected_symbols": affected,
                    "event_key": f"{title}_{country}_{ev_time.isoformat()}",
                    "forecast": ev.get("forecast", ""),
                    "previous": ev.get("previous", ""),
                    "actual": ev.get("actual", ""),
                    "forecast_val": ev.get("forecast_val"),
                    "previous_val": ev.get("previous_val"),
                    "actual_val": ev.get("actual_val"),
                })

        upcoming.sort(key=lambda x: x["minutes_left"])
        return upcoming

    def get_recent_critical_event(
        self,
        symbol: str,
        within_past_minutes: float = 45.0,
        dt_utc: Optional[datetime] = None,
    ) -> Optional[Dict[str, Any]]:
        """
        Lấy sự kiện tin đỏ gần nhất đã diễn ra trong khoảng [0, within_past_minutes] phút trước.
        Phục vụ PostNewsDriftEngine đánh giá sau giờ tin ra.
        """
        if dt_utc is None:
            self._ensure_fresh_cache()
            dt_utc = datetime.now(timezone.utc)
        elif dt_utc.tzinfo is None:
            dt_utc = dt_utc.replace(tzinfo=timezone.utc)

        sym_upper = symbol.upper()
        relevant_currencies = ["USD"]
        if "EUR" in sym_upper:
            relevant_currencies.append("EUR")
        if "GBP" in sym_upper:
            relevant_currencies.append("GBP")
        if "JPY" in sym_upper:
            relevant_currencies.append("JPY")
        if "OIL" in sym_upper:
            relevant_currencies.extend(["USD", "CAD"])

        candidates = []
        for ev in self.events:
            if not ev.get("is_critical"):
                continue
            if ev.get("country") not in relevant_currencies:
                continue

            ev_time = ev["time_utc"]
            minutes_ago = (dt_utc - ev_time).total_seconds() / 60.0

            if 0.0 <= minutes_ago <= within_past_minutes:
                country = ev.get("country", "USD")
                title = ev.get("title", "")
                affected = self.get_affected_symbols(country, title)
                if symbol not in affected:
                    continue

                candidates.append({
                    "title": title,
                    "country": country,
                    "minutes_ago": round(minutes_ago, 1),
                    "event_time_utc": ev_time,
                    "forecast": ev.get("forecast", ""),
                    "previous": ev.get("previous", ""),
                    "actual": ev.get("actual", ""),
                    "forecast_val": ev.get("forecast_val"),
                    "previous_val": ev.get("previous_val"),
                    "actual_val": ev.get("actual_val"),
                    "affected_symbols": affected,
                    "event_key": f"{title}_{country}_{ev_time.isoformat()}",
                })

        if candidates:
            candidates.sort(key=lambda x: x["minutes_ago"])
            return candidates[0]

        return None

    def record_event_actual(
        self,
        event_title: str,
        actual_str: str,
        event_time_utc: Optional[datetime] = None,
    ) -> bool:
        """Cập nhật số liệu actual thực tế cho một sự kiện (nếu cào được từ web/API)."""
        actual_val = parse_numerical_value(actual_str)
        updated = False
        for ev in self.events:
            if event_title.lower() in ev.get("title", "").lower():
                if event_time_utc is None or abs((ev["time_utc"] - event_time_utc).total_seconds()) < 3600:
                    ev["actual"] = actual_str
                    ev["actual_val"] = actual_val
                    updated = True
        return updated

    def get_event_countdown(
        self,
        symbol: str,
        within_minutes: float = 30.0,
        dt_utc: Optional[datetime] = None,
    ) -> Optional[Tuple[str, float]]:
        """
        Kiểm tra xem symbol cụ thể có tin đỏ sắp ra trong vòng within_minutes hay không.
        Trả về: (tên sự kiện, số phút còn lại) hoặc None nếu an toàn.
        """
        events = self.get_upcoming_critical_events(within_minutes=within_minutes, dt_utc=dt_utc)
        for ev in events:
            if symbol.upper() in [s.upper() for s in ev["affected_symbols"]]:
                return ev["title"], ev["minutes_left"]
        return None

    # ── Tầng đồng thuận số liệu Thực tế (Actual vs Consensus) từ FXStreet ────

    def fetch_fxstreet_window_events(
        self,
        event_time_utc: datetime,
        window_minutes: int = 10,
        cache_ttl_seconds: float = 60.0,
    ) -> List[Dict[str, Any]]:
        """
        Truy vấn API công khai của FXStreet để lấy số liệu Actual vs Consensus quanh thời điểm công bố tin.
        Chỉ gọi trong cửa sổ hậu tin [T+5p, T+35p], cache 60s để không spam và hoàn toàn exception-safe.
        """
        if event_time_utc.tzinfo is None:
            event_time_utc = event_time_utc.replace(tzinfo=timezone.utc)
        else:
            event_time_utc = event_time_utc.astimezone(timezone.utc)

        slot_key = event_time_utc.strftime("%Y-%m-%dT%H:%M")
        now_utc = datetime.now(timezone.utc)
        if not hasattr(self, "_fxstreet_cache"):
            self._fxstreet_cache = {}
        cached = self._fxstreet_cache.get(slot_key)
        if cached and (now_utc - cached[0]).total_seconds() < cache_ttl_seconds:
            return cached[1]

        t_start = (event_time_utc - timedelta(minutes=window_minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")
        t_end = (event_time_utc + timedelta(minutes=window_minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")
        url = f"https://calendar-api.fxstreet.com/en/api/v1/eventDates/{t_start}/{t_end}"
        headers = {
            "User-Agent": "Mozilla/5.0",
            "Origin": "https://www.fxstreet.com",
            "Referer": "https://www.fxstreet.com/",
        }
        try:
            resp = requests.get(url, headers=headers, timeout=5.0)
            if resp.status_code == 200:
                raw = resp.json()
                if isinstance(raw, list):
                    self._fxstreet_cache[slot_key] = (now_utc, raw)
                    return raw
        except Exception as e:
            logger.debug(f"⚠️ [NewsFilter] Không thể tải FXStreet actuals ({slot_key}): {e}")
        return cached[1] if cached else []

    @staticmethod
    def _usd_macro_score_for_gold(
        title: str,
        actual: Optional[float],
        consensus: Optional[float],
        is_better_for_usd: Optional[bool] = None,
        weight: float = 1.0,
    ) -> float:
        """
        Quy đổi 1 số liệu vĩ mô Mỹ sang điểm tác động lên XAUUSDm:
        - Dương (+) = USD suy yếu -> thuận BUY Vàng
        - Âm (-)    = USD mạnh lên -> thuận SELL Vàng
        - 0.0       = Trung lập / chưa công bố
        """
        if actual is None:
            return 0.0
        if is_better_for_usd is not None:
            # Trên FXStreet: isBetterThanExpected=True nghĩa là tốt cho đồng USD -> bất lợi cho Vàng (SELL)
            return -weight if is_better_for_usd else +weight
        if consensus is None or abs(actual - consensus) < 1e-9:
            return 0.0

        t_low = (title or "").lower()
        # Nhóm nghịch biến với USD: Thất nghiệp / Đơn xin trợ cấp cao hơn dự báo -> USD yếu -> BUY Vàng
        inverse_usd_kw = ("unemployment", "jobless", "initial claims", "continuing claims")
        usd_bullish = (actual < consensus) if any(k in t_low for k in inverse_usd_kw) else (actual > consensus)
        return -weight if usd_bullish else +weight

    def get_macro_consensus(
        self,
        event_time_utc: datetime,
        symbol: str = "XAUUSDm",
        fx_events: Optional[List[Dict[str, Any]]] = None,
    ) -> Tuple[Optional[str], str, int]:
        """
        Tổng hợp đồng thuận số liệu Actual vs Forecast của toàn bộ tin USD ra cùng phút `event_time_utc`.
        Trả về: (bias: 'BUY' | 'SELL' | None, summary_str, released_count).
        - Chỉ trả về 'BUY'/'SELL' khi tổng điểm có trọng số rõ rệt (|score| >= 1.5).
        - Nếu chưa có số liệu hoặc các chỉ số mâu thuẫn nhau -> trả về None (để hành động giá quyết định).
        """
        if "XAU" not in (symbol or "").upper():
            return None, "Không áp dụng Macro Consensus", 0

        if event_time_utc.tzinfo is None:
            event_time_utc = event_time_utc.replace(tzinfo=timezone.utc)
        else:
            event_time_utc = event_time_utc.astimezone(timezone.utc)

        raw_fx = fx_events if fx_events is not None else self.fetch_fxstreet_window_events(event_time_utc)

        total_score = 0.0
        released_parts: List[str] = []
        released_count = 0

        for ev in raw_fx:
            if str(ev.get("currencyCode", "")).upper() != "USD":
                continue
            vol = str(ev.get("volatility", "")).upper()
            if vol not in ("HIGH", "MEDIUM"):
                continue
            ev_dt_raw = ev.get("dateUtc")
            if ev_dt_raw:
                try:
                    ev_dt = datetime.fromisoformat(str(ev_dt_raw).replace("Z", "+00:00")).astimezone(timezone.utc)
                    if abs((ev_dt - event_time_utc).total_seconds()) > 180:
                        continue
                except Exception:
                    pass

            act = ev.get("actual")
            cons = ev.get("consensus")
            if act is None:
                continue
            try:
                act_f = float(act)
                cons_f = float(cons) if cons is not None else None
            except (TypeError, ValueError):
                continue

            weight = 2.0 if vol == "HIGH" else 1.0
            better = ev.get("isBetterThanExpected")
            if not isinstance(better, bool):
                better = None
            sc = self._usd_macro_score_for_gold(str(ev.get("name", "")), act_f, cons_f, better, weight)
            if sc != 0.0:
                total_score += sc
                released_count += 1
                short_name = str(ev.get("name", ""))[:26]
                cons_s = f"{cons_f:g}" if cons_f is not None else "?"
                released_parts.append(f"{short_name} ({act_f:g} vs {cons_s})")

        # Fallback: kiểm tra nếu bản thân self.events đã được nạp actual thủ công (test hoặc record_event_actual)
        if released_count == 0:
            for ev in getattr(self, "events", []):
                if not ev.get("is_critical") or ev.get("country") != "USD":
                    continue
                if abs((ev["time_utc"] - event_time_utc).total_seconds()) > 180:
                    continue
                act_v = ev.get("actual_val")
                fc_v = ev.get("forecast_val")
                if act_v is not None and fc_v is not None:
                    sc = self._usd_macro_score_for_gold(ev.get("title", ""), act_v, fc_v, None, 2.0)
                    if sc != 0.0:
                        total_score += sc
                        released_count += 1
                        released_parts.append(f"{ev.get('title', '')[:26]} ({ev.get('actual')} vs {ev.get('forecast')})")

        if released_count == 0:
            return None, "Chưa có số Actual (chạy theo Price Action thuần)", 0

        summary = "; ".join(released_parts[:3])
        if total_score >= 1.5:
            return "BUY", f"USD yếu hơn dự báo ({summary})", released_count
        if total_score <= -1.5:
            return "SELL", f"USD mạnh hơn dự báo ({summary})", released_count
        return None, f"Số liệu hỗn hợp/trung lập ({summary})", released_count
