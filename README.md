# MT5 Bot V4.2 — Multi-Engine Adaptive Portfolio + Post-News Breakout

Bot giao dịch tự động thế hệ mới (**Bot V4.2 — `v4.2-news-breakout`**) xây dựng độc lập, kế thừa hạ tầng lõi an toàn của Bot V2/V3 (2 luồng `RLock`, lọc tin đỏ `-15p/+10p`, sổ cái nguyên tử, quản trị rủi ro tài khoản nhỏ, Telegram HTML chuẩn) và tích hợp **4 Strategy Plugin trực giao** phủ trên **5 tài sản lệch phiên** — bao gồm **Plugin 4 `NewsBreakout5mStrategy` (`Magic 202614`)** săn sóng tiếp diễn hậu tin đỏ USD trên `XAUUSDm` kết hợp tầng đồng thuận vĩ mô **FXStreet `Actual vs Consensus`**.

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

    B3 --> P1["PullbackMarket (202611): XAU, BTC PB+E9"]
    B3 --> P2["RetraceLimit 40% (202612): USOIL Anti-Chase, ETH 0.10L"]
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

## 2. Ma Trận Chiến Thuật V4.2 (`config/strategy_matrix.py` & `strategies/news_breakout_5m.py`)

Mỗi cặp chỉ kích hoạt các plugin đã vượt qua phí chuẩn, **Walk-Forward 2 nửa** lẫn **Heavy Stress Test** (loại bỏ `XAUUSDm Donchian` và `USOILm News EIA` do âm kỳ vọng OOS):

| Tài sản | Phiên chính | Min Lot (Exness) | Plugin kích hoạt (ưu tiên) | Magic | SL / TP | ExitPolicy (2s) |
| :--- | :--- | :---: | :--- | :---: | :--- | :--- |
| **`XAUUSDm`** | Âu / Mỹ | `0.01` | 1. `news_breakout_5m` (Cửa sổ hậu tin `[T+5p, T+38p]`, `CloseBreak` M5, FXStreet Macro Veto, Single-Shot)<br>2. `pullback_market` (`H4 E21` + `H1 Strict` + M15 PB) | `202614`<br>`202611` | `3.5 – 14.0` / `2.0R`<br>`5.0 – 13.0` / `2.0R` | `BE_AT_R` (`+1.0R`, khóa `+0.05R`) + **Tự đóng sau 180p (3h)**<br>`HOLD_TO_TP` |
| **`USOILm`** | Âu / Mỹ | `0.01` | 1. `retrace_limit` (40% LIMIT, `H1 ADX>=20`, `\|M15-E21\|<=2.2 ATR`, TTL 30p)<br>2. `donchian_breakout` (`H4 E21` + `H1 Strict` + `H1_ext<=2 ATR` + Donchian20 + Vol) | `202612`<br>`202613` | `0.21 – 1.25` / `2.5R`<br>`0.30 – 1.25` / `3.0R` | `BE_AT_R` (`+1.0R`)<br>`CHANDELIER_H1` (`2.0 ATR >= 1.3R`, step `0.25R`) |
| **`BTCUSDm`** | 24/7 | `0.01` | `pullback_market` (PB `ADX>=18` + 1-Way E9 `ADX>=25`) | `202611` | `200 – 650 (<$150)` / `3.5R` | `CHANDELIER_H1` (`2.2 ATR >= 1.2R`, step `0.25R`) |
| **`ETHUSDm`** | 24/7 | `0.10` | `retrace_limit` (40% LIMIT, TTL 30p, rủi ro `~$1.5–$4.5`) | `202612` | `7.0 – 45.0` / `2.5R` | `HOLD_TO_TP` |
| **`JP225m`** | **Phiên Á** | `3.00` | `donchian_breakout` (`H1 Strict` + `H1_ext<=2 ATR` + Donchian20, **bỏ H4**) | `202613` | `55 – 650` / `3.0R` | `CHANDELIER_H1` (`2.0 ATR >= 1.3R`, step `0.25R`) |

---

## 3. Kết Quả Backtest Danh Mục & Plugin 4 Hậu Tin (Dữ Liệu Exness Thật)

### 3.1. Danh mục lõi 5 tài sản — V4.1/V4.2 Anti-Chase (OOS 7 Tháng: `2026-05-16 -> 2026-12-10`)
Mô phỏng đồng bộ theo dòng thời gian thực, áp trần rủi ro tài khoản nhỏ (**`$14.50` toàn danh mục**, **`$8.50` cụm Crypto**, 1 slot/cặp, SL luôn thắng TP trên nến trùng biên):

| Cấu hình | Tổng lệnh | Lệnh/Ngày | WR | Profit Factor | Net PnL | Max DD | Ret / DD | Phủ ngày giao dịch |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **Baseline V3 Trio** (Phí chuẩn `0.5x`) | 599 | 2.88 | 46.7% | 1.21 | `+$437.02` | `$144.17` | `3.03x` | 96.6% |
| **Bot V4.1/V4.2 Lõi** (Phí chuẩn `0.5x`) | **864** | **4.16 (+44%)** | 45.4% | **1.39** | **`+$930.32 (+113%)`** | `$148.95` | **`6.25x (+106%)`** | **99.3%** |
| **Bot V4.1/V4.2 Lõi** (Stress nặng `1.5x` + `0.5x SL`) | 864 | 4.16 | 45.1% | **1.34** | **`+$830.55`** | `$155.13` | **`5.35x`** | 99.3% |

### 3.2. Plugin 4 `NewsBreakout5mStrategy` trên `XAUUSDm` (40,000 nến M5 Exness / 203 ngày)
Kiểm chứng **100% Parity (`11/11` tín hiệu, `0` sai lệch)** giữa mã nguồn production `NewsBreakout5mStrategy` và bộ mô phỏng `CloseBreak`:

| Kịch bản trượt giá hậu tin | Số lệnh (`N`) | Win Rate | Profit Factor | Net PnL (`0.01 lot`) | Walk-Forward H1 / H2 |
| :--- | :---: | :---: | :---: | :---: | :---: |
| **Phí hậu tin `2x` (`$0.40`/lệnh)** | 11 | **81.8%** | **7.07** | **`+$109.07` (`+8.4R`)** | `+$32.4` / `+$76.6` |
| **Stress `5x` (`$1.00`/lệnh)** | 11 | **72.7%** | **4.47** | **`+$97.29` (`+7.3R`)** | `+$32.4` / `+$64.9` |
| **Extreme Stress `10x` (`$2.00`/lệnh)** | 11 | **63.6%** | **3.28** | **`+$85.36` (`+6.1R`)** | `+$32.4` / `+$52.9` |

*(Ghi chú: Đã kiểm chứng loại trừ `USOILm` hậu tin EIA 10:30 ET vì biên độ sốc yếu `1.22 ATR` và âm kỳ vọng `-$6.17`, cũng như loại trừ phương án đặt LIMIT hồi hay bắt đỉnh/đáy ngược tin vì chịu adverse selection mạnh.)*

---

## 4. Điểm Khác Biệt Kỹ Thuật & Nâng Cấp V4.2

1. **Plugin 4 `NewsBreakout5mStrategy` (`Magic 202614`) — Ngủ đông 98%, Săn tin 2 tầng**:
   - **Ngủ đông 0-cost**: Ngoài cửa sổ `[T+5p, T+38p]` sau tin đỏ Mỹ (CPI, NFP, Core PCE, PPI, FOMC, Retail Sales, GDP, ISM), plugin ngắt ngay lập tức (0 RPC M5, 0 HTTP FXStreet).
   - **Né 5 phút đầu quét râu & lọc nến sạch**: Chỉ đánh khi cây M5 tin có `Range >= 1.8 ATR`, `RVOL >= 1.8x` (so MA30), `Body >= 55% Range`, không phải cú sốc quái vật (`0.70*Range <= 22.4`) và có nến M5 tiếp theo **đóng cửa vượt hẳn High/Low cây tin (`CloseBreak`)**.
   - **Tầng đồng thuận Vĩ mô (`FXStreet Actual vs Consensus`)**: Tự động gom toàn bộ các chỉ số USD ra cùng phút (`HIGH` trọng số `2.0`, `MEDIUM` trọng số `1.0`). Nếu số liệu Thực tế mâu thuẫn rõ rệt với hướng nến M5 (`|score| >= 1.5`) -> **VETO** chống bẫy thanh khoản; nếu đồng thuận hoặc số Actual chưa cập nhật -> vận hành theo hành động giá thuần.
   - **Single-Shot nguyên tử & Tự đóng sau 3 giờ**: Khóa 1 lệnh duy nhất mỗi khung giờ tin vào `v4_news_ledger.json`; dời BE `+0.05R` khi đạt `+1.0R` và tự động đóng vị thế sau **180 phút** (`EXIT_NEWS_BE_3H`) để không ôm lệnh qua nhịp đảo chiều cuối phiên.
2. **4 bộ lọc Anti-Chase (V4.1)**: `USOILm RetraceLimit` (`H1 ADX >= 20`, `|M15-E21| <= 2.2 ATR`), `DonchianBreakout` (`|H1-E21| <= 2.0 ATR` + đồng pha `H4` cho Dầu).
3. **Chandelier H1 mượt mà (`0.25R` step / `30s` cooldown)**, cách ly hoàn toàn Magic Numbers (`202611–202614`), bảo toàn `entry_deal.magic` trong `trade_history.csv`, không bị lệnh chờ tay khóa oan (`ignore_manual_pending_orders=True`).
4. **Giám sát vận hành & Kiểm thử toàn diện**: Heartbeat mỗi 15 phút, định dạng Telegram HTML escape đầy đủ, bộ kiểm thử tự động **`32/32` unit & integration tests** vượt qua 100%.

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

### Bước 3: Khởi chạy Bot V4.2
- **Chạy Demo:** nhấp đúp `run_demo.bat` hoặc chạy `python main_v4.py --env demo`.
- **Quét thử 1 chu kỳ không vào lệnh:** `python main_v4.py --env real --once --dry-run`.
- **Chạy Real:** nhấp đúp `run_real.bat` (có bước nhập `YES` xác nhận).
