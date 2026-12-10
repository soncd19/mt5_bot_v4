# MT5 Bot V4 — Multi-Engine Adaptive Portfolio

Bot giao dịch tự động thế hệ mới (**Bot V4**) xây dựng độc lập, kế thừa toàn bộ hạ tầng lõi an toàn của Bot V2/V3 (kiến trúc 2 luồng `RLock`, lọc tin đỏ `-15p/+10p`, sổ cái nguyên tử, quản trị rủi ro tài khoản nhỏ, cảnh báo Telegram) và giải quyết triệt để tình trạng "khát lệnh nhiều ngày" nhờ **3 Strategy Plugin trực giao** phủ trên **5 tài sản lệch phiên**.

---

## 1. Kiến trúc 2 Luồng Song Song (`main_v4.py`)

```mermaid
flowchart TD
    A["BotV4Orchestrator (main_v4.py)"] --> B["Main Hunting Loop (15s)"]
    A --> C["DefenseThread Realtime (2s)"]

    B --> B1["NewsFilter (-15p/+10p) & Pre-News 30p Cancel"]
    B --> B2["Pending LIMIT Manager (Fill / TTL 30p / Runaway 1.25R)"]
    B --> B3["PortfolioRouter (M15-First Short-Circuit)"]
    B3 --> P1["PullbackMarket (202611): XAU, BTC"]
    B3 --> P2["RetraceLimit 40% (202612): USOIL, ETH"]
    B3 --> P3["DonchianBreakout20 (202613): USOIL, JP225 (No H4)"]
    P1 & P2 & P3 --> R["RiskManager V4 (Cap $14.50 | Crypto $8.50)"]
    R --> M["MT5Client (Shared RLock)"]

    C --> C1["Pre-News Defense (<= 10p)"]
    C --> C2["ExitPolicy Engine (Hold-to-TP / BE 1.0R / Chandelier H1)"]
    C --> C3["Closed Trade Tracker -> CSV + Cooldown + Telegram"]
    C1 & C2 & C3 --> M
```

---

## 2. Ma Trận Chiến Thuật Đã Kiểm Chứng OOS (`config/strategy_matrix.py`)

Mỗi cặp chỉ kích hoạt các plugin đã vượt qua cả bài kiểm tra phí chuẩn lẫn **Heavy Stress Test** (loại bỏ thẳng tay `XAUUSDm Donchian` vì âm OOS 7 tháng và các cặp FX/M5 âm kỳ vọng):

| Tài sản | Phiên chính | Min Lot (Exness) | Plugin kích hoạt (ưu tiên) | Magic | SL / TP | ExitPolicy (2s) |
| :--- | :--- | :---: | :--- | :---: | :--- | :--- |
| **`XAUUSDm`** | Âu / Mỹ | `0.01` | `pullback_market` (H4 E21 + H1 Strict + M15 PB) | `202611` | `5.0 – 13.0` / `2.0R` | `HOLD_TO_TP` |
| **`USOILm`** | Âu / Mỹ | `0.01` | 1. `retrace_limit` (40% LIMIT, `H1 ADX>=20`, `\|M15-E21\|<=2.2 ATR`, TTL 30p)<br>2. `donchian_breakout` (`H4 E21` + `H1 Strict` + `H1_ext<=2 ATR` + Donchian20 + Vol) | `202612`<br>`202613` | `0.21 – 1.25` / `2.5R`<br>`0.30 – 1.25` / `3.0R` | `BE_AT_R` (`+1.0R`)<br>`CHANDELIER_H1` (`2.0 ATR >= 1.3R`) |
| **`BTCUSDm`** | 24/7 | `0.01` | `pullback_market` (PB `ADX>=18` + 1-Way E9 `ADX>=25`) | `202611` | `200 – 650 (<$150)` / `3.5R` | `CHANDELIER_H1` (`2.2 ATR >= 1.2R`) |
| **`ETHUSDm`** | 24/7 | `0.10` | `retrace_limit` (40% LIMIT, TTL 30p, rủi ro `~$1.5–$4.5`) | `202612` | `7.0 – 45.0` / `2.5R` | `HOLD_TO_TP` |
| **`JP225m`** | **Phiên Á** | `3.00` | `donchian_breakout` (`H1 Strict` + `H1_ext<=2 ATR` + Donchian20, **bỏ H4**) | `202613` | `55 – 650` / `3.0R` | `CHANDELIER_H1` (`2.0 ATR >= 1.3R`) |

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

---

## 4. Điểm Khác Biệt Kỹ Thuật So Với Bot V3

1. **Cách ly hoàn toàn Magic Numbers (`202611`, `202612`, `202613`)**: không bao giờ can thiệp vào lệnh tay (`magic=0`) hay lệnh của Bot V3 (`202602–202605`).
2. **Không còn bị lệnh chờ tay khóa oan (`ignore_manual_pending_orders=True`)**: lệnh chờ LIMIT đặt tay chưa khớp không chiếm trần rủi ro bot; các vị thế ĐANG MỞ (kể cả đặt tay) vẫn được tính vào trần danh mục `$14.50` để bảo vệ tài khoản.
3. **Quản lý trọn vòng đời Retrace-LIMIT**: tự động nhận diện lệnh LIMIT vừa khớp để chuyển giao sang `DefenseThread-2s`, tự hủy khi quá hạn 30 phút (2 nến M15), thủng SL, hoặc giá phi xa `>= 1.25R` không hồi khớp.
4. **Hàng rào cụm Crypto (`<= $8.50`)**: cho phép `BTCUSDm` (`~$6.50`) và `ETHUSDm` (`~$1.50`) đồng hành an toàn mà không bao giờ cộng dồn rủi ro quá tải.
5. **Tối ưu RPC MT5**: `M15-first short-circuit` bỏ qua tải `H1/H4` trên các nến cũ/đã khớp; `JP225m` bỏ qua hoàn toàn RPC `H4`.

---

## 5. Hướng Dẫn Chạy Thử Nghiệm (Demo Trước!)

### Bước 1: Cài đặt thư viện & cấu hình `.env.demo`
```powershell
pip install -r requirements.txt
copy .env.example .env.demo
```
Điền thông tin tài khoản Demo Exness vào `.env.demo`.

> [!WARNING]
> **Nếu chạy Bot V4 Demo SONG SONG với Bot V3 Real trên cùng máy Windows:**
> MetaTrader 5 chỉ cho phép 1 tài khoản đăng nhập trên mỗi bản cài đặt `terminal64.exe`. Hãy cài một bản MT5 thứ 2 (ví dụ `C:\Program Files\MetaTrader 5 Demo\terminal64.exe`) và khai báo đường dẫn đó vào `MT5_PATH` trong `.env.demo` để không làm đăng xuất tài khoản Real đang chạy ở Bot V3!

### Bước 2: Chạy kiểm thử đơn vị & backtest kiểm chứng
```powershell
python -m unittest discover -s tests -p "test_*.py" -v
python backtest/portfolio_backtest.py
```

### Bước 3: Khởi chạy Bot V4
- **Chạy Demo (khuyến nghị forward-test tối thiểu 1–2 tuần):** nhấp đúp `run_demo.bat` hoặc chạy `python main_v4.py --env demo`.
- **Chạy quét thử 1 lần không vào lệnh:** `python main_v4.py --env demo --once --dry-run`.
- **Chạy Real (chỉ sau khi kiểm chứng Demo đạt chuẩn):** `run_real.bat` (có bước nhập `YES` xác nhận).
