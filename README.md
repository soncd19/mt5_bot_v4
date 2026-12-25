# MT5 Bot V4.3 — Multi-Engine Adaptive Portfolio (Entry Quality + Post-News)

Bot giao dịch tự động thế hệ mới (**Bot V4.3 — `v4.3-entry-quality`**) xây dựng độc lập, kế thừa hạ tầng lõi an toàn của Bot V2/V3 (2 luồng `RLock`, lọc tin đỏ `-15p/+10p`, sổ cái nguyên tử, quản trị rủi ro tài khoản nhỏ, Telegram HTML chuẩn) và tích hợp **4 Strategy Plugin trực giao** phủ trên **5 tài sản lệch phiên** — nổi bật với nâng cấp chất lượng nến & điểm vào **V4.3** (`XAU H1 FastFlip + IBS ≥ 70%`, `USOIL 25% LIMIT + sàn SL ≥ 0.30`) và **Plugin 4 `NewsBreakout5mStrategy` (`Magic 202614`)** kết hợp tầng đồng thuận vĩ mô **FXStreet `Actual vs Consensus`**.

---

## 1. Kiến trúc Tổng Quan & Luồng Phụ Trợ (`main_v4.py`)

```mermaid
flowchart TD
    S1["Exness MT5 Terminal (5 cặp + Báo giá Live)"] --> B1["News & Session Guard (-15p/+10p | Pre-News 30p)"]
    S2["ForexFactory API (Lịch tin đỏ USD, JPY, EIA Oil)"] --> B1
    S3["FXStreet Calendar API (Actual vs Consensus)"] --> P4
    S1 --> B2["Pending LIMIT Manager (Fill, TTL 30p, Runaway 1.25R)"]
    B1 --> B2
    B1 --> B3["PortfolioRouter (M15-First Short-Circuit)"]
    B1 --> P4["NewsBreakout5m (202614): XAUUSDm Hậu tin T+5p..T+38p"]

    B3 --> P1["PullbackMarket (202611): XAU FastH1+IBS70, BTC PB+E9"]
    B3 --> P2["RetraceLimit (202612): USOIL 25% SL>=0.30, ETH 40% 0.10L"]
    B3 --> P3["DonchianBreakout20 (202613): USOIL (H4), JP225 3L (No H4)"]

    P1 & P2 & P3 & P4 --> R["RiskManager V4 (Cap 15% / Sàn $14.50, Crypto <= $8.50, CB)"]
    R --> M["MT5Client (Shared RLock: Market, LIMIT, SL/TP)"]
    B2 --> M

    M --> C["DefenseThread 2s (BE 1R, Chandelier 0.25R/30s, News Timeout 3h, Pre-News <= 10p)"]
    M --> ST["Lưu trữ Atomic & Log (State JSON, Bar/News Ledger, CSV, Heartbeat 15p)"]
    C --> ST
    ST --> DR["DailyReporter (07:00 VN)"]

    B1 -.-> TG["Telegram Notifier (Lệnh, Trail, Tin 30p, News Timeout 3h, CB, Báo cáo ngày)"]
    R -.-> TG
    M -.-> TG
    C -.-> TG
    DR --> TG
```

---

## 2. Ma Trận Chiến Thuật V4.3 (`config/strategy_matrix.py` & `strategies/`)

Mỗi cặp chỉ kích hoạt các plugin đã vượt qua phí chuẩn, **Walk-Forward 2 nửa**, **Plateau Stability** lẫn **Heavy Stress Test** (loại bỏ `XAUUSDm Donchian` và `USOILm News EIA` do âm kỳ vọng OOS):

| Tài sản | Phiên chính | Min Lot (Exness) | Plugin kích hoạt (ưu tiên) | Magic | SL / TP | ExitPolicy (2s) |
| :--- | :--- | :---: | :--- | :---: | :--- | :--- |
| **`XAUUSDm`** | Âu / Mỹ | `0.01` | 1. `news_breakout_5m` (Cửa sổ hậu tin `[T+5p, T+38p]`, `CloseBreak` M5, FXStreet Macro Veto, Single-Shot)<br>2. `pullback_market` (**V4.3:** `H4 E21` + `H1 FastFlip [C>E21&50, E9>E21]` + M15 PB + **Lực đóng cửa nến `IBS ≥ 70%`**) | `202614`<br>`202611` | `3.5 – 14.0` / `2.0R`<br>`5.0 – 13.0` / `2.0R` | `BE_AT_R` (`+1.0R`, khóa `+0.05R`) + **Tự đóng sau 180p (3h)**<br>`HOLD_TO_TP` |
| **`USOILm`** | Âu / Mỹ | `0.01` | 1. `retrace_limit` (**V4.3:** hồi nông **25% LIMIT**, sàn cứng `SL ≥ 0.30`, `H1 ADX>=20`, `\|M15-E21\|<=2.2 ATR`, TTL 30p)<br>2. `donchian_breakout` (`H4 E21` + `H1 Strict` + `H1_ext<=2 ATR` + Donchian20 + Vol) | `202612`<br>`202613` | `0.30 – 1.25` / `2.5R`<br>`0.30 – 1.25` / `3.0R` | `BE_AT_R` (`+1.0R`)<br>`CHANDELIER_H1` (`2.0 ATR >= 1.3R`, step `0.25R`) |
| **`BTCUSDm`** | 24/7 | `0.01` | `pullback_market` (PB `ADX>=18` + 1-Way E9 `ADX>=25`) | `202611` | `200 – 650 (<$150)` / `3.5R` | `CHANDELIER_H1` (`2.2 ATR >= 1.2R`, step `0.25R`) |
| **`ETHUSDm`** | 24/7 | `0.10` | `retrace_limit` (40% LIMIT, `H1 ADX>=20`, `\|H1-E21\|<=2.0 ATR`, TTL 30p, rủi ro `~$1.5–$4.5`) | `202612` | `7.0 – 45.0` / `2.5R` | `HOLD_TO_TP` |
| **`JP225m`** | **Phiên Á** | `3.00` | `donchian_breakout` (`H1 Strict` + `H1_ext<=2 ATR` + Donchian20, **bỏ H4**) | `202613` | `55 – 650` / `3.0R` | `CHANDELIER_H1` (`2.0 ATR >= 1.3R`, step `0.25R`) |

---

## 3. Kết Quả Backtest Danh Mục & Plugin 4 Hậu Tin (Dữ Liệu Exness Thật)

### 3.1. Danh mục lõi 5 tài sản — Bot V4.3 Entry Quality (7.5 tháng OOS: `2026-05 -> 2026-12-24`)
Mô phỏng đồng bộ theo dòng thời gian thực ở **Min-Lot cố định**, áp trần rủi ro tài khoản nhỏ (**`$14.50` toàn danh mục**, **`$8.50` cụm Crypto**, 1 slot/cặp, SL luôn thắng TP trên nến trùng biên) — đã kiểm chứng **100.00% Parity (`1,079` evals / `310` tín hiệu / `0` sai lệch)**:

| Cấu hình | Tổng lệnh | Lệnh/Ngày | WR | Profit Factor | Net PnL | Max DD | Ret / DD | Tháng dương |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **Bot V4.1/V4.2 Lõi** (Phí chuẩn `0.5x`) | 940 | 4.11 | 45.8% | 1.43 | `+$1,107.05` | `$148.9` | `7.44x` | `8/8` |
| **Bot V4.3 Entry Quality** (Phí chuẩn `0.5x`) | **922** | **4.03** | **48.0%** | **1.53** | **`+$1,319.80 (+$212.8)`** | **`$142.72`** | **`9.25x`** | **`8/8`** |
| **Bot V4.3 Entry Quality** (Stress nặng `1.5x` + `0.5x SL`) | 924 | 4.04 | 47.7% | **1.46** | **`+$1,180.70 (+$176.3)`** | `$151.52` | **`7.79x`** | **`8/8`** |

Cả **6/6 nhánh `(symbol, plugin)`** đều dương mạnh mẽ cả phí chuẩn lẫn Heavy Stress Test:
- `XAUUSDm` (`V4_PB`): `N=144 | WR=42.4% | +$373.58` *(Stress: `+$284.42`)* — **nhánh dẫn đầu toàn danh mục!**
- `USOILm` (`V4_LIM`): `N=160 | WR=59.4% | +$244.38` *(Stress: `+$227.51`)*
- `BTCUSDm` (`V4_PB`): `N=285 | WR=50.2% | +$231.88` *(Stress: `+$206.52`)*
- `USOILm` (`V4_BRK`): `N=67  | WR=52.2% | +$230.79` *(Stress: `+$231.59`)*
- `JP225m` (`V4_BRK`): `N=97  | WR=48.5% | +$159.64` *(Stress: `+$156.49`)*
- `ETHUSDm` (`V4_LIM`): `N=169 | WR=36.7% | +$79.53` *(Stress: `+$74.18`)*

### 3.2. Plugin 4 `NewsBreakout5mStrategy` trên `XAUUSDm` (40,000 nến M5 Exness / 203 ngày)
Kiểm chứng **100% Parity (`11/11` tín hiệu, `0` sai lệch)** giữa mã nguồn production `NewsBreakout5mStrategy` và bộ mô phỏng `CloseBreak`:

| Kịch bản trượt giá hậu tin | Số lệnh (`N`) | Win Rate | Profit Factor | Net PnL (`0.01 lot`) | Walk-Forward H1 / H2 |
| :--- | :---: | :---: | :---: | :---: | :---: |
| **Phí hậu tin `2x` (`$0.40`/lệnh)** | 11 | **81.8%** | **7.07** | **`+$109.07` (`+8.4R`)** | `+$32.4` / `+$76.6` |
| **Stress `5x` (`$1.00`/lệnh)** | 11 | **72.7%** | **4.47** | **`+$97.29` (`+7.3R`)** | `+$32.4` / `+$64.9` |
| **Extreme Stress `10x` (`$2.00`/lệnh)** | 11 | **63.6%** | **3.28** | **`+$85.36` (`+6.1R`)** | `+$32.4` / `+$52.9` |

---

## 4. Điểm Khác Biệt Kỹ Thuật & Nâng Cấp V4.3

1. **Nâng cấp chất lượng nến & điểm vào V4.3 (`Gói 1`)**:
   - **`XAUUSDm PullbackMarket`**: chuyển sang **`H1 FastFlip`** (`H1 Close > E21 & E50` và `H1 EMA9 > E21`) để bắt sớm nhịp đảo chiều chữ V (không trễ `10–15h` chờ `E21` cắt `E50`), kết hợp **lọc lực đóng cửa nến `IBS ≥ 70%`** loại sạch nến rút râu ngược chiều yếu lực (`XAU` tăng `+80%` từ `+$207` lên `+$373.6`, WR `38.2% → 42.4%`).
   - **`USOILm & ETHUSDm RetraceLimit`**: đồng bộ hàng rào Anti-Chase **`|H1_Close - H1_EMA21| ≤ 2.0 ATR_H1`** và **`H1 ADX ≥ 20`** cho cả Dầu & ETH (chặn buy đỉnh/sell đáy khi H1 quá giãn và chặn sideway H1 yếu); riêng `USOILm` rút điểm đặt lệnh chờ **nông hơn từ `40%` → `25%` thân nến** và áp **sàn SL cứng `≥ 0.30`** (`ETHUSDm` giữ `40% LIMIT` và `SL ≥ 7.0`).
2. **Plugin 4 `NewsBreakout5mStrategy` (`Magic 202614`, V4.2)** — ngủ đông 0-cost ngoài cửa sổ `[T+5p, T+38p]`, `CloseBreak` M5, đối chiếu **FXStreet `Actual vs Consensus`** để VETO bẫy thanh khoản ngược vĩ mô, Single-Shot vào `v4_news_ledger.json`, BE `+1.0R` & tự đóng sau `180p` (`EXIT_NEWS_BE_3H`).
3. **4 bộ lọc Anti-Chase (V4.1)**, **Chandelier H1 mượt mà (`0.25R` step / `30s` cooldown)**, cách ly hoàn toàn Magic Numbers (`202611–202614`), bảo toàn `entry_deal.magic` trong `trade_history.csv`, không bị lệnh chờ tay khóa oan (`ignore_manual_pending_orders=True`).
4. **Giám sát vận hành & Kiểm thử toàn diện**: Heartbeat mỗi 15 phút, định dạng Telegram HTML escape đầy đủ, bộ kiểm thử tự động **`34/34` unit & integration tests** vượt qua 100%.

---

## 5. Hướng Dẫn Cài Đặt & Khởi Chạy

### Bước 1: Cài đặt thư viện & cấu hình `.env.demo` / `.env.real`
```powershell
pip install -r requirements.txt
copy .env.example .env.demo
```
Điền thông tin tài khoản Exness MT5 + Telegram vào file môi trường tương ứng.

> [!WARNING]
> **Nếu chạy Bot V4 Demo SONG SONG với tài khoản Real trên cùng máy Windows:**
> MetaTrader 5 chỉ cho phép 1 tài khoản đăng nhập trên mỗi bản cài đặt `terminal64.exe`. Hãy cài một bản MT5 thứ 2 (ví dụ `C:\Program Files\MetaTrader 5 Demo\terminal64.exe`) và khai báo đường dẫn đó vào `MT5_PATH` trong `.env.demo` để không làm đăng xuất tài khoản Real.

### Bước 2: Chạy kiểm thử đơn vị & backtest kiểm chứng
```powershell
python -m unittest discover -s tests -p "test_*.py" -v
python backtest/portfolio_backtest.py
```

### Bước 3: Khởi chạy Bot V4.3
- **Chạy Demo:** nhấp đúp `run_demo.bat` hoặc chạy `python main_v4.py --env demo`.
- **Quét thử 1 chu kỳ không vào lệnh:** `python main_v4.py --env real --once --dry-run`.
- **Chạy Real:** nhấp đúp `run_real.bat` (có bước nhập `YES` xác nhận).
