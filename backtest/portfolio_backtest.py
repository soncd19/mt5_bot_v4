# -*- coding: utf-8 -*-
"""
mt5_bot_v4/backtest/portfolio_backtest.py

Trình Backtest Danh Mục Đa Tài Sản Theo Dòng Thời Gian Thực (Chronological Portfolio Backtest)
dùng trực tiếp cấu hình STRATEGY_MATRIX & thông số Exness của Bot V4 để:
- Đối chiếu công bằng Bot V4 (5 tài sản, 3 plugin) với Baseline V3 Trio (3 tài sản).
- Kiểm định sức chịu đựng dưới chi phí chuẩn (0.5x spread slip) và Stress Test nặng (1.5x entry + 0.5x SL exit).
- Xuất đầy đủ chỉ số: PF, Net PnL, MaxDD, Ret/DD, MaxDrySpell, Weekday Coverage, Monthly PnL, và đối chiếu Parity.

Chạy từ thư mục mt5_bot_v4:
    python backtest/portfolio_backtest.py
"""

import os
import sys
import time
from typing import Any, Dict, List, Tuple

import numpy as np
import pandas as pd

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

import MetaTrader5 as mt5

from config.settings import DEFAULT_SETTINGS
from config.strategy_matrix import STRATEGY_MATRIX
from config.symbols import get_symbol_config
from market.indicators import calculate_adx, calculate_atr, calculate_ema

PLUGIN_SHORT = {
    "pullback_market": "PB",
    "retrace_limit": "LIM",
    "donchian_breakout": "BRK",
}


def fetch_market_data(symbols: List[str], m15_bars: int = 20000) -> Tuple[Dict[str, Dict[str, pd.DataFrame]], Dict[str, Dict[str, Any]]]:
    """Tải đồng bộ dữ liệu lịch sử M15/H1/H4 và thông số hợp đồng thực từ MT5."""
    if not mt5.initialize():
        raise RuntimeError(f"MT5 initialize failed: {mt5.last_error()}")
    try:
        for s in symbols:
            mt5.symbol_select(s, True)
        time.sleep(0.5)

        frames: Dict[str, Dict[str, pd.DataFrame]] = {}
        meta: Dict[str, Dict[str, Any]] = {}
        for s in symbols:
            info = mt5.symbol_info(s)
            tick = mt5.symbol_info_tick(s)
            if not info or not tick or tick.bid <= 0:
                raise RuntimeError(f"Không lấy được info/tick cho {s}")

            sym_cfg = get_symbol_config(s)
            eff_min_lot = max(float(info.volume_min), sym_cfg.min_lot)
            usd_per_unit = (1.0 / info.trade_tick_size) * info.trade_tick_value * eff_min_lot
            sp = max(info.point, tick.ask - tick.bid)
            meta[s] = {
                "digits": int(info.digits),
                "point": float(info.point),
                "tick_size": float(info.trade_tick_size),
                "tick_value": float(info.trade_tick_value),
                "min_lot": eff_min_lot,
                "usd_per_unit": float(usd_per_unit),
                "spread": float(sp),
                "is_crypto": sym_cfg.asset_class == "crypto",
            }

            def _load(tf: int, n: int) -> pd.DataFrame:
                r = mt5.copy_rates_from_pos(s, tf, 1, n)
                df = pd.DataFrame(r)
                df["time"] = pd.to_datetime(df["time"], unit="s")
                df.set_index("time", inplace=True)
                return df[["open", "high", "low", "close", "tick_volume"]].rename(columns={"tick_volume": "volume"})

            frames[s] = {
                "M15": _load(mt5.TIMEFRAME_M15, m15_bars),
                "H1": _load(mt5.TIMEFRAME_H1, max(2000, m15_bars // 3)),
                "H4": _load(mt5.TIMEFRAME_H4, max(800, m15_bars // 10)),
            }
        return frames, meta
    finally:
        mt5.shutdown()


def align_htf(base_df: pd.DataFrame, htf_df: pd.DataFrame, htf_mins: int, cols: Dict[str, np.ndarray]) -> Dict[str, np.ndarray]:
    """Căn chỉnh chỉ báo khung lớn (H1/H4) đã đóng chuẩn xác theo thời điểm đóng nến M15 (zero lookahead)."""
    base_close = (base_df.index + pd.Timedelta(minutes=15)).asi8
    htf_close = (htf_df.index + pd.Timedelta(minutes=htf_mins)).asi8
    idx = np.searchsorted(htf_close, base_close, side="right") - 1
    valid = idx >= 0
    idx_safe = np.maximum(idx, 0)
    out = {}
    for k, arr in cols.items():
        res = np.full(len(base_df), np.nan, dtype=float)
        res[valid] = arr[idx_safe[valid]]
        out[k] = res
    return out


def precompute_signals(
    frames: Dict[str, Dict[str, pd.DataFrame]],
    meta: Dict[str, Dict[str, Any]],
    common_start: pd.Timestamp,
) -> Dict[str, Dict[str, Any]]:
    """Tiền tính tín hiệu chuẩn hóa khớp 100% logic của 3 Strategy Plugins V4."""
    data = {}
    for sym, sym_frames in frames.items():
        sym_cfg = get_symbol_config(sym)
        df15, dfh1, dfh4 = sym_frames["M15"], sym_frames["H1"], sym_frames["H4"]

        h4_c = dfh4["close"].to_numpy()
        h4_e21 = calculate_ema(dfh4["close"], 21).to_numpy()
        h4_e50 = calculate_ema(dfh4["close"], 50).to_numpy()
        h1_c = dfh1["close"].to_numpy()
        h1_e9 = calculate_ema(dfh1["close"], 9).to_numpy()
        h1_e21 = calculate_ema(dfh1["close"], 21).to_numpy()
        h1_e50 = calculate_ema(dfh1["close"], 50).to_numpy()
        h1_atr = calculate_atr(dfh1, 14).to_numpy()
        h1_adx = calculate_adx(dfh1, 14)[0].to_numpy()

        o, h, l, c = df15["open"].to_numpy(), df15["high"].to_numpy(), df15["low"].to_numpy(), df15["close"].to_numpy()
        e9 = calculate_ema(df15["close"], 9).to_numpy()
        e21 = calculate_ema(df15["close"], 21).to_numpy()
        e50 = calculate_ema(df15["close"], 50).to_numpy()
        atr = calculate_atr(df15, 14).to_numpy()
        adx_s, pdi_s, mdi_s = calculate_adx(df15, 14)
        adx, pdi, mdi = adx_s.to_numpy(), pdi_s.to_numpy(), mdi_s.to_numpy()
        hp, lp = np.roll(h, 1), np.roll(l, 1)
        don_hi = df15["high"].shift(1).rolling(20).max().to_numpy()
        don_lo = df15["low"].shift(1).rolling(20).min().to_numpy()
        vol = df15["volume"].to_numpy()
        vol_avg = df15["volume"].rolling(20).mean().to_numpy()

        ah4 = align_htf(df15, dfh4, 240, {"c": h4_c, "e21": h4_e21, "e50": h4_e50})
        ah1 = align_htf(df15, dfh1, 60, {"c": h1_c, "e9": h1_e9, "e21": h1_e21, "e50": h1_e50, "atr": h1_atr, "adx": h1_adx})

        is_btc = "BTC" in sym.upper()
        is_oil = "OIL" in sym.upper()
        is_xau = "XAU" in sym.upper()
        h4_strict = sym_cfg.asset_class == "crypto"

        h4_b = (ah4["c"] > ah4["e21"]) & ((ah4["e21"] > ah4["e50"]) if h4_strict else True)
        h4_s = (ah4["c"] < ah4["e21"]) & ((ah4["e21"] < ah4["e50"]) if h4_strict else True)
        h1_b = (ah1["c"] > ah1["e21"]) & (ah1["e21"] > ah1["e50"])
        h1_s = (ah1["c"] < ah1["e21"]) & (ah1["e21"] < ah1["e50"])
        # V4.3: Riêng XAUUSDm PB dùng H1 FastFlip + lực đóng cửa nến IBS >= 0.70
        xau_h1_b = (ah1["c"] > ah1["e21"]) & (ah1["c"] > ah1["e50"]) & (ah1["e9"] > ah1["e21"])
        xau_h1_s = (ah1["c"] < ah1["e21"]) & (ah1["c"] < ah1["e50"]) & (ah1["e9"] < ah1["e21"])
        bar_rng = np.maximum(1e-9, h - l)
        pb_h1_b = xau_h1_b if is_xau else h1_b
        pb_h1_s = xau_h1_s if is_xau else h1_s
        pb_ibs_b = (((c - l) / bar_rng) >= 0.70) if is_xau else np.ones(len(df15), dtype=bool)
        pb_ibs_s = (((h - c) / bar_rng) >= 0.70) if is_xau else np.ones(len(df15), dtype=bool)

        min_sl = sym_cfg.min_sl_points
        max_sl = 650.0 if is_btc else sym_cfg.max_sl_points  # Kẹp tài khoản nhỏ < $150 cho BTC

        sl_m = 1.80 if is_oil else 1.40
        min_adx = 20.0 if is_oil else 18.0
        di_b = (pdi > mdi) if not is_xau else np.ones(len(df15), dtype=bool)
        di_s = (mdi > pdi) if not is_xau else np.ones(len(df15), dtype=bool)
        oil_ext = (np.abs(ah1["c"] - ah1["e21"]) <= 2.0 * ah1["atr"]) if is_oil else np.ones(len(df15), dtype=bool)

        pb_b = h4_b & pb_h1_b & oil_ext & (adx >= min_adx) & di_b & pb_ibs_b & (e21 > e50) & (np.minimum(l, lp) <= e21 + 0.25 * atr) & (c > e21) & (c > o) & (c > hp) & ((c - o) >= 0.35 * atr)
        pb_s = h4_s & pb_h1_s & oil_ext & (adx >= min_adx) & di_s & pb_ibs_s & (e21 < e50) & (np.maximum(h, hp) >= e21 - 0.25 * atr) & (c < e21) & (c < o) & (c < lp) & ((o - c) >= 0.35 * atr)

        # Plugin 1: PullbackMarketStrategy
        if is_btc:
            e9_b = h4_b & h1_b & (adx >= 25.0) & (pdi > mdi) & (e9 > e21) & (e21 > e50) & (l <= e9 + 0.15 * atr) & (c > e9) & (c > o) & ((c - o) >= 0.35 * atr)
            e9_s = h4_s & h1_s & (adx >= 25.0) & (mdi > pdi) & (e9 < e21) & (e21 < e50) & (h >= e9 - 0.15 * atr) & (c < e9) & (c < o) & ((o - c) >= 0.35 * atr)
            pb_dir = np.where(pb_b, 1, np.where(pb_s, -1, np.where(e9_b, 1, np.where(e9_s, -1, 0))))
            pb_sld = np.where(pb_b, np.maximum(1.4 * atr, (c - np.minimum(l, lp)) + 0.25 * atr),
                     np.where(pb_s, np.maximum(1.4 * atr, (np.maximum(h, hp) - c) + 0.25 * atr),
                     np.where(e9_b, np.maximum(1.4 * atr, c - e21), np.maximum(1.4 * atr, e21 - c))))
            pb_bad = (pb_sld < min_sl) | (pb_sld > max_sl + 550.0)
            pb_sld = np.minimum(pb_sld, max_sl)
            pb_dir[pb_bad] = 0
        else:
            pb_dir = np.where(pb_b, 1, np.where(pb_s, -1, 0))
            pb_sld = np.where(pb_dir == 1, np.maximum(sl_m * atr, (c - np.minimum(l, lp)) + 0.25 * atr),
                              np.maximum(sl_m * atr, (np.maximum(h, hp) - c) + 0.25 * atr))
            pb_dir[(pb_sld < min_sl) | (pb_sld > max_sl)] = 0

        # Plugin 2: RetraceLimitStrategy (V4.3: H1_ext <= 2.0 ATR & H1 ADX >= 20 cả USOILm & ETHUSDm; USOILm hồi 25% + SL >= 0.30; ETH 40% + SL >= 7.0)
        lim_h1_ok = (np.abs(ah1["c"] - ah1["e21"]) <= 2.0 * ah1["atr"]) & (ah1["adx"] >= 20.0)
        oil_lim_ok = (
            (np.abs(c - e21) <= 2.2 * atr)
            if is_oil
            else np.ones(len(df15), dtype=bool)
        )
        eff_retrace = 0.25 if is_oil else 0.40
        min_sl_lim = min_sl if is_oil else (min_sl * 0.70)
        lim_dir = np.where(pb_b & lim_h1_ok & oil_lim_ok, 1, np.where(pb_s & lim_h1_ok & oil_lim_ok, -1, 0))
        lim_ep = np.where(lim_dir == 1, c - eff_retrace * (c - o), c + eff_retrace * (o - c))
        lim_sl_raw = np.where(lim_dir == 1, np.minimum(l, lp) - 0.25 * atr, np.maximum(h, hp) + 0.25 * atr)
        lim_sld = np.maximum(1.25 * atr, np.abs(lim_ep - lim_sl_raw))
        lim_dir[(lim_sld < min_sl_lim) | (lim_sld > max_sl)] = 0

        # Plugin 3: DonchianBreakoutStrategy (V4.1: H1 strict + H1 ADX>=20 + H1_ext<=2.0 ATR + OIL H4 align)
        brk_h1_ext = np.abs(ah1["c"] - ah1["e21"]) <= 2.0 * ah1["atr"]
        brk_h4_b = h4_b if is_oil else np.ones(len(df15), dtype=bool)
        brk_h4_s = h4_s if is_oil else np.ones(len(df15), dtype=bool)
        brk_b = h1_b & brk_h4_b & brk_h1_ext & (ah1["adx"] >= 20.0) & (adx >= 20.0) & (pdi > mdi) & (c > don_hi) & ((c - o) >= 0.40 * atr) & (vol >= 1.10 * vol_avg)
        brk_s = h1_s & brk_h4_s & brk_h1_ext & (ah1["adx"] >= 20.0) & (adx >= 20.0) & (mdi > pdi) & (c < don_lo) & ((o - c) >= 0.40 * atr) & (vol >= 1.10 * vol_avg)
        brk_dir = np.where(brk_b, 1, np.where(brk_s, -1, 0))
        brk_sld = np.maximum(1.50 * atr, np.where(brk_dir == 1, c - e21, e21 - c))
        brk_dir[(brk_sld < min_sl) | (brk_sld > max_sl)] = 0

        mask = df15.index >= common_start
        idx_map = {ts: k for k, ts in enumerate(df15.index[mask])}
        data[sym] = {
            "ts": df15.index[mask],
            "idx_map": idx_map,
            "o": o[mask], "h": h[mask], "l": l[mask], "c": c[mask],
            "atr": atr[mask], "h1_atr": ah1["atr"][mask],
            "PB":  {"dir": pb_dir[mask],  "sld": pb_sld[mask]},
            "LIM": {"dir": lim_dir[mask], "ep": lim_ep[mask], "sld": lim_sld[mask]},
            "BRK": {"dir": brk_dir[mask], "sld": brk_sld[mask]},
        }
    return data


def simulate_portfolio(
    data: Dict[str, Dict[str, Any]],
    meta: Dict[str, Dict[str, Any]],
    plan_map: Dict[str, List[str]],
    slip_mult: float = 0.5,
    sl_exit_slip_mult: float = 0.0,
    portfolio_cap_usd: float = 14.50,
    crypto_cluster_cap_usd: float = 8.50,
    label: str = "",
) -> Dict[str, Any]:
    """Mô phỏng đồng bộ danh mục đa tài sản theo từng nến M15 kèm trần rủi ro thực tế."""
    all_ts = sorted({ts for sym in plan_map for ts in data[sym]["ts"]})
    positions: Dict[str, Dict[str, Any]] = {}
    pendings: Dict[str, Dict[str, Any]] = {}
    closed_trades: List[Dict[str, Any]] = []

    def _current_risk() -> Tuple[float, float]:
        tot = cryp = 0.0
        for s, p in positions.items():
            r_rem = 0.0 if p["risk_free"] else p["risk_usd"]
            tot += r_rem
            if meta[s]["is_crypto"]:
                cryp += r_rem
        for s, o in pendings.items():
            tot += o["risk_usd"]
            if meta[s]["is_crypto"]:
                cryp += o["risk_usd"]
        return tot, cryp

    for ts in all_ts:
        for sym in list(plan_map.keys()):
            k = data[sym]["idx_map"].get(ts)
            if k is None:
                continue
            h_i = float(data[sym]["h"][k])
            l_i = float(data[sym]["l"][k])
            c_i = float(data[sym]["c"][k])
            h1a_i = float(data[sym]["h1_atr"][k])
            sp = meta[sym]["spread"]
            half_sp = sp / 2.0
            sl_slip = sp * sl_exit_slip_mult
            u = meta[sym]["usd_per_unit"]

            if sym not in positions and sym in pendings:
                pend = pendings[sym]
                pend["age"] += 1
                if pend["age"] > pend["ttl"]:
                    del pendings[sym]
                else:
                    d = pend["dir"]
                    ep = pend["entry"]
                    filled = (l_i <= ep - half_sp) if d == 1 else (h_i >= ep + half_sp)
                    if filled:
                        del pendings[sym]
                        sl_hit = (l_i <= pend["sl"]) if d == 1 else (h_i >= pend["sl"])
                        if sl_hit:
                            pnl_p = -(pend["risk"] + sl_slip)
                            closed_trades.append({
                                "open_ts": ts, "close_ts": ts, "sym": sym, "strat": pend["strat"],
                                "dir": "BUY" if d == 1 else "SELL",
                                "pnl_usd": pnl_p * u, "r": pnl_p / pend["risk"], "risk_usd": pend["risk_usd"],
                            })
                        else:
                            positions[sym] = {
                                "dir": d, "entry": ep, "sl": pend["sl"], "tp": pend["tp"],
                                "risk": pend["risk"], "risk_usd": pend["risk_usd"],
                                "strat": pend["strat"], "be_at": pend["be_at"],
                                "trail_mult": pend["trail_mult"], "trail_start": pend["trail_start"],
                                "risk_free": False, "open_ts": ts,
                            }
            elif sym in positions:
                p = positions[sym]
                d = p["dir"]
                closed = False
                exit_p = None
                if d == 1:
                    if l_i <= p["sl"]:
                        exit_p, closed = p["sl"] - sl_slip, True
                    elif h_i >= p["tp"]:
                        exit_p, closed = p["tp"], True
                    else:
                        cur_r = (h_i - p["entry"]) / p["risk"]
                        if p["be_at"] is not None and not p["risk_free"] and cur_r >= p["be_at"]:
                            p["sl"] = max(p["sl"], p["entry"] + 0.05 * p["risk"])
                            p["risk_free"] = True
                        if p["trail_mult"] is not None and cur_r >= p["trail_start"] and not np.isnan(h1a_i) and h1a_i > 0:
                            tr_sl = max(p["entry"] + 0.10 * p["risk"], h_i - p["trail_mult"] * h1a_i)
                            if tr_sl < c_i and tr_sl > p["sl"]:
                                p["sl"] = tr_sl
                                p["risk_free"] = True
                else:
                    if h_i >= p["sl"]:
                        exit_p, closed = p["sl"] + sl_slip, True
                    elif l_i <= p["tp"]:
                        exit_p, closed = p["tp"], True
                    else:
                        cur_r = (p["entry"] - l_i) / p["risk"]
                        if p["be_at"] is not None and not p["risk_free"] and cur_r >= p["be_at"]:
                            p["sl"] = min(p["sl"], p["entry"] - 0.05 * p["risk"])
                            p["risk_free"] = True
                        if p["trail_mult"] is not None and cur_r >= p["trail_start"] and not np.isnan(h1a_i) and h1a_i > 0:
                            tr_sl = min(p["entry"] - 0.10 * p["risk"], l_i + p["trail_mult"] * h1a_i)
                            if tr_sl > c_i and tr_sl < p["sl"]:
                                p["sl"] = tr_sl
                                p["risk_free"] = True

                if closed:
                    pnl_p = (exit_p - p["entry"]) if d == 1 else (p["entry"] - exit_p)
                    closed_trades.append({
                        "open_ts": p["open_ts"], "close_ts": ts, "sym": sym, "strat": p["strat"],
                        "dir": "BUY" if d == 1 else "SELL",
                        "pnl_usd": pnl_p * u, "r": pnl_p / p["risk"], "risk_usd": p["risk_usd"],
                    })
                    del positions[sym]

        for sym, plugins in plan_map.items():
            if sym in positions or sym in pendings:
                continue
            k = data[sym]["idx_map"].get(ts)
            if k is None:
                continue
            c_i = float(data[sym]["c"][k])
            sp = meta[sym]["spread"]
            half_sp = sp / 2.0
            mkt_slip = sp * slip_mult
            u = meta[sym]["usd_per_unit"]

            for plug in plugins:
                d = int(data[sym][plug]["dir"][k])
                if d == 0:
                    continue
                sld = float(data[sym][plug]["sld"][k])
                if np.isnan(sld) or sld <= 0:
                    continue
                risk_usd = sld * u
                tot_r, cryp_r = _current_risk()
                if (tot_r + risk_usd) > portfolio_cap_usd + 0.01:
                    continue
                if meta[sym]["is_crypto"] and (cryp_r + risk_usd) > crypto_cluster_cap_usd + 0.01:
                    continue

                if plug == "LIM":
                    ep = float(data[sym]["LIM"]["ep"][k])
                    pendings[sym] = {
                        "dir": d, "entry": ep,
                        "sl": (ep - sld) if d == 1 else (ep + sld),
                        "tp": (ep + sld * 2.5) if d == 1 else (ep - sld * 2.5),
                        "risk": sld, "risk_usd": risk_usd, "strat": "V4_LIM",
                        "ttl": 2, "age": 0,
                        "be_at": 1.0 if "OIL" in sym else None,
                        "trail_mult": None, "trail_start": 99.0,
                    }
                elif plug == "BRK":
                    ep = (c_i + half_sp + mkt_slip) if d == 1 else (c_i - half_sp - mkt_slip)
                    positions[sym] = {
                        "dir": d, "entry": ep,
                        "sl": (ep - sld) if d == 1 else (ep + sld),
                        "tp": (ep + sld * 3.0) if d == 1 else (ep - sld * 3.0),
                        "risk": sld, "risk_usd": risk_usd, "strat": "V4_BRK",
                        "be_at": None, "trail_mult": 2.0, "trail_start": 1.3,
                        "risk_free": False, "open_ts": ts,
                    }
                else:
                    rr = 3.5 if "BTC" in sym else 2.0
                    ep = (c_i + half_sp + mkt_slip) if d == 1 else (c_i - half_sp - mkt_slip)
                    positions[sym] = {
                        "dir": d, "entry": ep,
                        "sl": (ep - sld) if d == 1 else (ep + sld),
                        "tp": (ep + sld * rr) if d == 1 else (ep - sld * rr),
                        "risk": sld, "risk_usd": risk_usd, "strat": "V4_PB",
                        "be_at": 1.0 if "OIL" in sym else None,
                        "trail_mult": 2.2 if "BTC" in sym else None, "trail_start": 1.2,
                        "risk_free": False, "open_ts": ts,
                    }
                break

    df_t = pd.DataFrame(closed_trades)
    if df_t.empty:
        return {}
    df_t.sort_values("close_ts", inplace=True)
    pnl = df_t["pnl_usd"].to_numpy()
    eq = np.cumsum(pnl)
    peak = np.maximum.accumulate(np.insert(eq, 0, 0.0))[1:]
    dd = float(np.max(peak - eq))
    pf = pnl[pnl > 0].sum() / max(1e-9, -pnl[pnl < 0].sum())

    open_ts = sorted(df_t["open_ts"].tolist())
    gaps_d = [(open_ts[i] - open_ts[i - 1]).total_seconds() / 86400.0 for i in range(1, len(open_ts))]
    max_gap_d = max(gaps_d) if gaps_d else 0.0
    span_d = max(1.0, (all_ts[-1] - all_ts[0]).total_seconds() / 86400.0)
    all_weekdays = sorted({ts.date() for ts in all_ts if ts.weekday() < 5})
    traded_dates = {ts.date() for ts in open_ts}
    wkday_cov = 100.0 * sum(1 for d in all_weekdays if d in traded_dates) / max(1, len(all_weekdays))

    df_t["month"] = df_t["close_ts"].dt.strftime("%Y-%m")
    monthly = df_t.groupby("month")["pnl_usd"].agg(["count", "sum"])
    pos_months = int((monthly["sum"] > 0).sum())

    print(f"\n{'=' * 104}")
    print(f"{label}  (slip={slip_mult}x sp, sl_slip={sl_exit_slip_mult}x sp, cap=${portfolio_cap_usd:.2f})")
    print(f"{'=' * 104}")
    print(
        f"N={len(df_t)} ({len(df_t)/(span_d/7):.1f}/wk, {len(df_t)/span_d:.2f}/day) | WR={100*(pnl>0).mean():.1f}% | "
        f"PF={pf:.2f} | Net=${pnl.sum():+.2f} | MaxDD=${dd:.2f} | Ret/DD={pnl.sum()/max(1.0, dd):.2f}x | "
        f"MaxDrySpell={max_gap_d:.2f}d | WeekdayCov={wkday_cov:.1f}% | PosMonths={pos_months}/{len(monthly)}"
    )
    print("Monthly: " + " | ".join(f"{m}:{int(r['count'])}/${r['sum']:+.1f}" for m, r in monthly.iterrows()))
    by_sym = df_t.groupby(["sym", "strat"])["pnl_usd"].agg(["count", lambda x: 100 * (x > 0).mean(), "sum"])
    by_sym.columns = ["N", "WR%", "Net$"]
    for (s, st), row in by_sym.iterrows():
        print(f"  {s:8s} {st:7s} -> N={int(row['N']):3d} | WR={row['WR%']:4.1f}% | Net=${row['Net$']:+7.2f}")

    return {"n": len(df_t), "pf": float(pf), "net": float(pnl.sum()), "dd": dd, "max_gap_d": max_gap_d, "wkday_cov": wkday_cov}


def main() -> None:
    symbols = list(DEFAULT_SETTINGS["active_symbols"])
    frames, meta = fetch_market_data(symbols)
    common_start = max(frames[s]["M15"].index[60] for s in symbols)
    print(f"Common OOS Timeline: {common_start} -> {frames['BTCUSDm']['M15'].index[-1]}")

    data = precompute_signals(frames, meta, common_start)
    v4_plan = {sym: [PLUGIN_SHORT[p] for p in plugs] for sym, plugs in STRATEGY_MATRIX.items()}
    v3_plan = {"XAUUSDm": ["PB"], "USOILm": ["PB"], "BTCUSDm": ["PB"]}

    simulate_portfolio(data, meta, v3_plan, slip_mult=0.5, sl_exit_slip_mult=0.0, label="BASELINE V3 TRIO (Normal Costs)")
    simulate_portfolio(data, meta, v4_plan, slip_mult=0.5, sl_exit_slip_mult=0.0, label="BOT V4 PRUNED PORTFOLIO (Normal Costs)")
    simulate_portfolio(data, meta, v4_plan, slip_mult=1.5, sl_exit_slip_mult=0.5, label="BOT V4 PRUNED PORTFOLIO (Heavy Stress Test)")


if __name__ == "__main__":
    main()
