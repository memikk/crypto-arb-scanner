# crypto-arb-scanner (v2.0 — Pro Quant Arbitraj Terminali)

**Sıfır dış kütüphane (saf Python 3)** ile çalışan, API anahtarı gerektirmeyen canlı çoklu borsa ve çoklu ağ arbitraj terminali:

- **9 Canlı Borsa:** Binance, Bybit, OKX, Gate.io, KuCoin, Bitget, MEXC + **BtcTurk (`USDT` + `TRY`)** + **Paribu (`USDT` + `TL`)**
- **7 Blokzincir Ağı:** BSC, Solana, Base, Arbitrum, Polygon, Avalanche, Ethereum (DexScreener canlı havuzları)
- **3 Kaynaklı Doğrulanmış Kontrat & Transfer Kontrolü:** KuCoin + Gate.io + Bitget ağ kayıtlarından çoğunluk konsensüsüyle doğrulanmış kontrat adresleri ve canlı yatırma/çekme (`deposit/withdraw`) durumu
- **Gerçek Level-2 Emir Defteri VWAP Doğrulaması (`src/orderbook_verifier.py`):** Sadece vitrin fiyatına bakmaz; en iyi adaylarda BtcTurk, Binance, Bybit, OKX, Gate, KuCoin, Bitget ve MEXC'in gerçek 20 kademeli emir defterini çekip işlem tutarın (`$500`) için gerçek dolum fiyatını (VWAP) hesaplar ve **sığ defter (`SIG DEFTER`)** tuzaklarını eler
- **Kalite Skoru & Notlandırma (`A+`, `A`, `B`, `C`, `TUZAK`):** Net kâr, açık ağ doğrulaması, L2 defter derinliği, havuz likiditesi ve ağ hızına göre otomatik puanlar
- **5 Sekmeli Pro Web Terminali (`hud.py`):**
  1. `DEX Havuzu ↔ 9 Borsa` (satıra tıkla → adım adım USD/TL kâr & kontrat kopyalama penceresi)
  2. `9 Borsa Arası Spot Matris`
  3. `🇹🇷 BtcTurk & Paribu Özel` (DEX ↔ TR + TR ↔ Global + canlı `USDT/TRY` kuru ve TL kâr hesabı)
  4. `Fırsat Geçmişi & CSV İndirme` (bir fırsatın kaç saniye açık kaldığını ve tepe makasını kaydeder)
  5. `Polymarket Canlı CLOB Emir Defteri & Mantık Çelişkisi`

---

## Kurulum & Çalıştırma (Ek Paket Yok — Python 3.10+)

```powershell
cd C:\Users\gamer
git clone https://github.com/memikk/crypto-arb-scanner.git
cd crypto-arb-scanner
```
*(Zaten indirdiysen sadece `git pull` yapman yeterli.)*

### 1) Pro Web Terminali (Önerilen)
```powershell
python hud.py
```
Ardından tarayıcında `http://127.0.0.1:8765` adresini aç.

### 2) Terminal (CLI) Tarayıcısı
```powershell
# Sadece BtcTurk (DEX <-> BtcTurk + BtcTurk <-> Global):
python cli.py --only-btcturk --hide-suspended --watch 25

# Sadece Türkiye borsaları (BtcTurk + Paribu):
python cli.py --only-tr --hide-suspended --watch 25

# Tüm 9 borsa + 7 ağ:
python cli.py --trade-size 500 --min-liq 100000 --hide-suspended --watch 25
```

### 3) İsteğe Bağlı Telegram Bildirimi
```powershell
$env:TELEGRAM_BOT_TOKEN="BOT_TOKENINIZ"
$env:TELEGRAM_CHAT_ID="CHAT_IDNIZ"
python hud.py
```
