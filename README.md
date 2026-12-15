# MT5 Bot V4.1 — Multi-Engine Adaptive Portfolio (Anti-Chase)

Bot giao dịch tự động thế hệ mới (**Bot V4.1 — `v4.1-anti-chase`**) xây dựng độc lập, kế thừa toàn bộ hạ tầng lõi an toàn của Bot V2/V3 (kiến trúc 2 luồng `RLock`, lọc tin đỏ `-15p/+10p`, sổ cái nguyên tử, quản trị rủi ro tài khoản nhỏ, cảnh báo Telegram) và nâng cấp toàn diện bằng **3 Strategy Plugin trực giao** + **4 hàng rào Anti-Chase** phủ trên **5 tài sản lệch phiên**.

---

## 1. Kiến trúc Tổng Quan & Luồng Phụ Trợ (`main_v4.py`)

```mermaid
flowchart TD
    S1["Exness MT5 Terminal (5 cặp + Báo giá Live)"] --> B1["News & Session Guard (-15p/+10p | Pre-News 30p)"]
    S2["ForexFactory API (Cache 4h: USD, JPY, EIA Oil)"] --> B1
    S1 --> B2["Pending LIMIT Manager (Fill, TTL 30p, Runaway 1.25R)"]
    B1 --> B2
    B1 --> B3["PortfolioRouter (M15-First Short-Circuit)"]

    B3 --> P1["PullbackMarket (202611): XAU, BTC PB+E9"]
    B3 --> P2["RetraceLimit 40% (202612): USOIL Anti-Chase, ETH 0.10L"]
    B3 --> P3["DonchianBreakout20 (202613): USOIL (H4), JP225 3L (No H4)"]

    P1 & P2 & P3 --> R["RiskManager V4 (Cap $14.50, Crypto <= $8.50, CB)"]
    R --> M["MT5Client (Shared RLock: Market, LIMIT, SL/TP)"]
    B2 --> M

    M --> C["DefenseThread 2s (BE 1R, Chandelier 0.25R/30s, Pre-News <= 10p)"]
    M --> ST["Lưu trữ Atomic & Log (State JSON, Ledger, CSV, Heartbeat 15p)"]
    C --> ST
    ST --> DR["DailyReporter (07:00 VN)"]

    B1 -.-> TG["Telegram Notifier (Lệnh, Trail, Tin 30p, CB, Báo cáo ngày)"]
    R -.-> TG
    M -.-> TG
    C -.-> TG
    DR --> TG
```

---

## 2. Ma Trận Chiến Thuật V4.1 Anti-Chase (`config/strategy_matrix.py`)

Mỗi cặp chỉ kích hoạt các plugin đã vượt qua cả phí chuẩn, **Walk-Forward 2 nửa** lẫn **Heavy Stress Test** (đã loại bỏ `XAUUSDm Donchian` vì âm OOS 7 tháng và toàn bộ nhóm FX/M5 âm kỳ vọng):

| Tài sản | Phiên chính | Min Lot (Exness) | Plugin kích hoạt (ưu tiên) | Magic | SL / TP | ExitPolicy (2s) |
| :--- | :--- | :---: | :--- | :---: | :--- | :--- |
| **`XAUUSDm`** | Âu / Mỹ | `0.01` | `pullback_market` (`H4 E21` + `H1 Strict` + M15 PB) | `202611` | `5.0 – 13.0` / `2.0R` | `HOLD_TO_TP` |
| **`USOILm`** | Âu / Mỹ | `0.01` | 1. `retrace_limit` (40% LIMIT, `H1 ADX>=20`, `\|M15-E21\|<=2.2 ATR`, TTL 30p)<br>2. `donchian_breakout` (`H4 E21` + `H1 Strict` + `H1_ext<=2 ATR` + Donchian20 + Vol) | `202612`<br>`202613` | `0.21 – 1.25` / `2.5R`<br>`0.30 – 1.25` / `3.0R` | `BE_AT_R` (`+1.0R`)<br>`CHANDELIER_H1` (`2.0 ATR >= 1.3R`, step `0.25R`) |
| **`BTCUSDm`** | 24/7 | `0.01` | `pullback_market` (PB `ADX>=18` + 1-Way E9 `ADX>=25`) | `202611` | `200 – 650 (<$150)` / `3.5R` | `CHANDELIER_H1` (`2.2 ATR >= 1.2R`, step `0.25R`) |
| **`ETHUSDm`** | 24/7 | `0.10` | `retrace_limit` (40% LIMIT, TTL 30p, rủi ro `~$1.5–$4.5`) | `202612` | `7.0 – 45.0` / `2.5R` | `HOLD_TO_TP` |
| **`JP225m`** | **Phiên Á** | `3.00` | `donchian_breakout` (`H1 Strict` + `H1_ext<=2 ATR` + Donchian20, **bỏ H4**) | `202613` | `55 – 650` / `3.0R` | `CHANDELIER_H1` (`2.0 ATR >= 1.3R`, step `0.25R`) |

---

## 3. Kết Quả Backtest Danh Mục Đa Tài Sản — V4.1 Anti-Chase (OOS 7 Tháng: `2026-05-16 -> 2026-12-10`)

Mô phỏng đồng bộ theo đúng dòng thời gian thực trên dữ liệu Exness thật, áp trần rủi ro tài khoản nhỏ (**`$14.50` toàn danh mục**, **`$8.50` cụm Crypto**, 1 slot/cặp, SL luôn thắng TP trên nến trùng biên):

| Cấu hình | Tổng lệnh | Lệnh/Ngày | WR | Profit Factor | Net PnL | Max DD | Ret / DD | Chuỗi khô dài nhất | Phủ ngày giao dịch |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **Baseline V3 Trio** (Phí chuẩn `0.5x`) | 599 | 2.88 | 46.7% | 1.21 | `+$437.02` | `$144.17` | `3.03x` | 3.09 ngày | 96.6% |
| **Bot V4.1 Anti-Chase** (Phí chuẩn `0.5x`) | **864** | **4.16 (+44%)** | 45.4% | **1.39** | **`+$930.32 (+113%)`** | `$148.95` | **`6.25x (+106%)`** | **2.79 ngày** | **99.3%** |
| **Bot V4.1 Anti-Chase** (Stress nặng `1.5x` + `0.5x SL`) | 864 | 4.16 | 45.1% | **1.34** | **`+$830.55`** | `$155.13` | **`5.35x`** | 2.79 ngày | 99.3% |

Cả 6 nhánh `(symbol, plugin)` của Bot V4.1 đều **dương lợi nhuận ròng mạnh mẽ** (`7/8` tháng dương) ngay cả dưới bài Heavy Stress Test:
- `BTCUSDm` (`pullback_market`): `N=259 | WR=49.8% | +$203.95` (Stress: `+$179.23`)
- `USOILm` (`donchian_breakout`): `N=61 | WR=49.2% | +$187.64` (Stress: `+$189.00`)
- `USOILm` (`retrace_limit`): `N=143 | WR=57.3% | +$186.49` (Stress: `+$170.35`)
- `JP225m` (`donchian_breakout`): `N=89 | WR=46.1% | +$183.44` (Stress: `+$180.79`)
- `XAUUSDm` (`pullback_market`): `N=130 | WR=36.2% | +$97.26` (Stress: `+$45.59`)
- `ETHUSDm` (`retrace_limit`): `N=182 | WR=34.6% | +$71.54` (Stress: `+$65.59`)

*(Kiểm chứng thực chiến giai đoạn đầu `11/12 – 15/12/2026` trên TK Real Exness: `18` lệnh đóng, `11W/7L`, WR `61.1%`, PF `3.77`, ròng `+$43.69`, cả `6/6` nhánh đều dương lợi nhuận.)*

---

## 4. Điểm Khác Biệt Kỹ Thuật & Nâng Cấp V4.1

1. **4 bộ lọc Anti-Chase chống sell đáy / đuổi đỉnh**:
   - `USOILm RetraceLimit`: yêu cầu `H1 ADX >= 20` và `|M15_Close - M15_EMA21| <= 2.2 ATR`.
   - `DonchianBreakout`: chặn breakout muộn khi `|H1_Close - H1_EMA21| > 2.0 ATR_H1` (cả `USOILm` & `JP225m`) và đồng pha `H4 Close vs H4 EMA21` riêng cho `USOILm`.
2. **Chandelier H1 mượt mà, chống spam near-TP**: lần khóa bảo vệ đầu tiên (`+0.10R`) kích hoạt tức thì khi vượt mốc R; các nấc kéo tiếp theo yêu cầu SL tiến tối thiểu **`0.25R`** kết hợp **cooldown `30s`** để tránh xả tin nhắn dồn dập khi BTC biến động mạnh.
3. **Cách ly hoàn toàn Magic Numbers (`202611`, `202612`, `202613`) & chuẩn hóa CSV**: không can thiệp lệnh tay (`magic=0`) hay lệnh Bot V3 (`202602–202605`); luôn giữ đúng `entry_deal.magic` trong `trade_history.csv` kể cả khi vị thế được đóng thủ công.
4. **Không bị lệnh chờ tay khóa oan (`ignore_manual_pending_orders=True`)**: lệnh chờ LIMIT đặt tay chưa khớp không chiếm trần rủi ro bot; các vị thế ĐANG MỞ (kể cả đặt tay) vẫn được tính vào trần danh mục `$14.50` và cụm Crypto `<= $8.50`.
5. **Quản lý trọn vòng đời Retrace-LIMIT & tối ưu RPC**: tự nhận diện khớp lệnh, hủy quá TTL `30p`, thủng SL hoặc giá phi xa `>= 1.25R`; `M15-first short-circuit` bỏ qua tải `H1/H4` trên nến cũ và bỏ hẳn RPC `H4` cho `JP225m`.
6. **Giám sát vận hành chuẩn hóa**: ghi **Heartbeat mỗi 15 phút** (Balance, Equity, DayPnL, Risk, trạng thái từng cặp) và định dạng Telegram HTML chuẩn (không gắn `$` vào điểm chỉ số `JP225m`, escape HTML đầy đủ, kèm kiểm thử tự động `18/18` tests).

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

### Bước 3: Khởi chạy Bot V4.1
- **Chạy Demo:** nhấp đúp `run_demo.bat` hoặc chạy `python main_v4.py --env demo`.
- **Quét thử 1 chu kỳ không vào lệnh:** `python main_v4.py --env demo --once --dry-run`.
- **Chạy Real:** nhấp đúp `run_real.bat` (có bước nhập `YES` xác nhận).
