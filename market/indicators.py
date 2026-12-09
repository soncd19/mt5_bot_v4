# -*- coding: utf-8 -*-
"""
mt5_bot_v2/market/indicators.py

Các chỉ báo kỹ thuật cốt lõi cho Bot V2 (Vectorized, không repaint).
Bao gồm:
- EMA (Exponential Moving Average)
- ATR (Average True Range)
- ADX (Average Directional Index: trend strength)
- Kaufman Efficiency Ratio (ER: tỷ lệ hiệu quả thị trường, đo độ nhiễu)
- Bollinger Bands & BB Squeeze (đo độ nén biên độ)
"""

import numpy as np
import pandas as pd
from typing import Tuple, Dict, Any


def calculate_ema(series: pd.Series, period: int) -> pd.Series:
    """Tính Exponential Moving Average."""
    return series.ewm(span=period, adjust=False).mean()


def calculate_atr(df: pd.DataFrame, period: int = 14) -> pd.Series:
    """Tính Average True Range (ATR)."""
    high = df["high"]
    low = df["low"]
    close = df["close"]
    prev_close = close.shift(1)

    tr1 = high - low
    tr2 = (high - prev_close).abs()
    tr3 = (low - prev_close).abs()

    tr = pd.concat([tr1, tr2, tr3], axis=1).max(axis=1)
    atr = tr.rolling(window=period, min_periods=period).mean()
    # Fallback ewm nếu rolling có NaN ban đầu
    atr_ewm = tr.ewm(span=period, adjust=False).mean()
    return atr.fillna(atr_ewm)


def calculate_adx(df: pd.DataFrame, period: int = 14) -> Tuple[pd.Series, pd.Series, pd.Series]:
    """
    Tính ADX (Average Directional Index).
    Trả về: (ADX, +DI, -DI)
    """
    high = df["high"]
    low = df["low"]
    close = df["close"]

    prev_high = high.shift(1)
    prev_low = low.shift(1)
    prev_close = close.shift(1)

    up_move = high - prev_high
    down_move = prev_low - low

    plus_dm = np.where((up_move > down_move) & (up_move > 0), up_move, 0.0)
    minus_dm = np.where((down_move > up_move) & (down_move > 0), down_move, 0.0)

    tr1 = high - low
    tr2 = (high - prev_close).abs()
    tr3 = (low - prev_close).abs()
    tr = pd.concat([tr1, tr2, tr3], axis=1).max(axis=1)

    atr = tr.ewm(span=period, adjust=False).mean()
    plus_di = 100.0 * pd.Series(plus_dm, index=df.index).ewm(span=period, adjust=False).mean() / atr
    minus_di = 100.0 * pd.Series(minus_dm, index=df.index).ewm(span=period, adjust=False).mean() / atr

    dx = 100.0 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0, np.nan)
    adx = dx.fillna(0.0).ewm(span=period, adjust=False).mean()

    return adx, plus_di, minus_di


def calculate_efficiency_ratio(series: pd.Series, period: int = 10) -> pd.Series:
    """
    Kaufman Efficiency Ratio (ER):
    ER = |Change| / Sum(|Individual Changes|)
    ER -> 1.0: Xu hướng cực mạnh, giá đi thẳng hàng (Trend)
    ER -> 0.0: Thị trường đi ngang, nhiễu loạn cao (Chop / Ranging)
    """
    change = (series - series.shift(period)).abs()
    individual_diffs = (series - series.shift(1)).abs()
    volatility = individual_diffs.rolling(window=period).sum()
    er = change / volatility.replace(0, np.nan)
    return er.fillna(0.0)


def calculate_bollinger_bands(
    series: pd.Series, period: int = 20, num_std: float = 2.0
) -> Tuple[pd.Series, pd.Series, pd.Series, pd.Series]:
    """
    Tính Bollinger Bands và Bandwidth.
    Trả về: (Middle, Upper, Lower, Bandwidth)
    Bandwidth = (Upper - Lower) / Middle
    """
    middle = series.rolling(window=period).mean()
    std = series.rolling(window=period).std()
    upper = middle + (std * num_std)
    lower = middle - (std * num_std)
    bandwidth = (upper - lower) / middle.replace(0, np.nan)
    return middle, upper, lower, bandwidth.fillna(0.0)


def calculate_rsi(series: pd.Series, period: int = 14) -> pd.Series:
    """
    Tính Relative Strength Index (RSI).
    - Đo lường động lượng quá mua (Overbought >= 70) và quá bán (Oversold <= 30).
    - Vectorized, không repaint, fallback an toàn 50.0.
    """
    delta = series.diff()
    gain = delta.clip(lower=0.0)
    loss = -delta.clip(upper=0.0)
    avg_gain = gain.ewm(com=period - 1, min_periods=period).mean()
    avg_loss = loss.ewm(com=period - 1, min_periods=period).mean()
    rs = avg_gain / avg_loss.replace(0, 1e-9)
    rsi = 100.0 - (100.0 / (1.0 + rs))
    return rsi.fillna(50.0)


