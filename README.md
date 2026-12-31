# ARB TERMINAL — Crypto Arbitrage Scanner (v3.0)

**Sıfır dış kütüphane (saf Python 3)** ile çalışan, API anahtarı gerektirmeyen ve **yalnızca net kârlı arbitraj fırsatlarını** listeleyen canlı çoklu borsa ve çoklu ağ terminali.

## Özellikler

- **8 Canlı Borsa (Tümü L2 Emir Defteri Destekli):** Binance, Bybit, OKX, Gate.io, KuCoin, Bitget, MEXC + **BtcTurk (`USDT` + `TRY`)**
- **7 Blokzincir Ağı:** Solana, BSC, Base, Arbitrum, Polygon, Avalanche, Ethereum (DexScreener canlı havuzları)
- **Yalnızca Kârlı Fırsatlar:** Komisyon, ağ gas/çekim ücreti, AMM slipajı ve gerçek L2 emir defteri VWAP slipajı düşüldükten sonra **net kârı pozitif (`> 0%`)** olan fırsatlar listelenir. Kapalı ağlar (`SUSPENDED_TRAP`) ve sığ emir defterleri (`THIN_BOOK`) otomatik olarak elenir.
- **3 Kaynaklı Kontrat & Transfer Doğrulaması:** KuCoin + Gate.io + Bitget kayıtlarından çoğunluk konsensüsüyle doğrulanmış kontrat adresleri ve canlı yatırma/çekme durumu
- **Sade & Profesyonel Web Terminali (`hud.py` + `web/`):**
  - Tek temiz tabloda `Tümü`, `DEX ↔ Borsa`, `Borsa ↔ Borsa`, `BtcTurk` ve `Geçmiş` görünümleri
  - Satıra tıklayınca 3 adımlı alış-transfer-satış planı, tek tık kontrat kopyalama, USD/TL net kâr ve maliyet dökümü
  - Üst barda canlı `USDT/TRY` kuru, hızlı işlem tutarı ayarı, sesli bildirim ve CSV dışa aktarım

## Proje Yapısı

```text
crypto-arb-scanner/
├── hud.py                  # Web sunucusu ve arka plan tarayıcısı
├── cli.py                  # Terminal (CLI) tarayıcısı
├── web/
│   ├── index.html          # Sade, tek ekran terminal arayüzü
│   ├── styles.css          # Koyu finansal arayüz stilleri
│   └── app.js              # Canlı filtreleme, detay penceresi ve bildirimler
├── src/
│   ├── cex_feeds.py        # 8 borsa canlı fiyat & 3 kaynaklı kontrat kayıtları
│   ├── dex_cex_engine.py   # Kâr hesaplama, skorlama ve tuzak eleme motoru
│   ├── orderbook_verifier.py # Gerçek Level-2 emir defteri VWAP doğrulaması
│   └── alerts.py           # İsteğe bağlı Telegram bildirimi
└── tests/
    └── test_engine.py      # Birim testleri
```

---

## Kurulum & Çalıştırma (Python 3.10+ — Ek Paket Yok)

```powershell
git clone https://github.com/memikk/crypto-arb-scanner.git
cd crypto-arb-scanner
```
*(Bilgisayarında zaten varsa `git pull` yapman yeterli.)*

### 1) Web Terminali (Önerilen)
```powershell
python hud.py
```
Tarayıcında `http://127.0.0.1:8765` adresini aç.

İsteğe bağlı parametreler:
```powershell
python hud.py --port 8765 --interval 25 --trade-size 500 --contracts 900 --min-net 10
```

### 2) Terminal (CLI) Tarayıcısı
```powershell
# Tüm 8 borsa + 7 ağ (900 kontrat, yalnızca >= %10 net kârlı anomaliler):
python cli.py --trade-size 500 --contracts 900 --min-liq 15000 --min-net 10 --watch 25

# Sadece BtcTurk (DEX <-> BtcTurk + BtcTurk <-> Global):
python cli.py --only-btcturk --min-net 10 --watch 25
```

### 3) İsteğe Bağlı Telegram Bildirimi
```powershell
$env:TELEGRAM_BOT_TOKEN="BOT_TOKENINIZ"
$env:TELEGRAM_CHAT_ID="CHAT_IDNIZ"
python hud.py
```

### Testleri Çalıştırma
```powershell
python -m unittest discover -s tests -v
```
