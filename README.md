# crypto-arb-scanner

**Sıfır dış kütüphane (saf Python 3)** ile çalışan, API anahtarı gerektirmeyen canlı:
1. **Çoklu Ağ DEX Havuzu (`BSC`, `Solana`, `Base`, `Arbitrum`) ↔ 5 Borsa (`Binance`, `Bybit`, `OKX`, `Gate.io`, `KuCoin`) Arbitraj Tarayıcısı**
2. **Borsalar Arası (`Binance ↔ Bybit ↔ OKX ↔ Gate ↔ KuCoin`) Spot Arbitraj Tarayıcısı**
3. **Polymarket Canlı CLOB Emir Defteri & Mantık Çelişkisi Tarayıcısı** (`src/polymarket_scanner.py`)

## Güvenlik & Tuzak Filtreleri
- **Doğrulanmış Resmi Kontrat Eşleştirmesi:** KuCoin ve Gate.io canlı ağ kayıtlarından çekilen doğrulanmış sözleşme adresleriyle eşleştirme yapar (sahte/klon BSC token tuzağını önler).
- **Canlı Yatırma/Çekme (`Deposit/Withdraw`) Kontrolü:** Gate.io ve KuCoin üzerinde ağ bazında yatırma/çekme kapalıysa otomatik **`KAPALI (TUZAK!)`** olarak işaretler veya gizler.
- **Gerçek Slipaj + Komisyon + Gas Hesabı:** Belirlediğin işlem tutarı (varsayılan `$500`) için AMM havuz likiditesine göre fiyat etkisini (slipaj), DEX swap ücretini (`%0.25`), borsa taker komisyonunu (`%0.10–%0.15`), ağ gas ücretini ve bilinen çekim ücretlerini düşerek **gerçek net kârı (`%` ve `$`)** hesaplar.

---

## Çalıştırma (Kurulum Gerektirmez — Python 3.10+)

### 1) Canlı Web HUD Paneli (Önerilen — Sesli Alarmlı)
```bash
python3 hud.py
```
Ardından kendi bilgisayarının tarayıcısında terminalin gösterdiği yerel adresi (`http://127.0.0.1:8765`) aç.

### 2) Terminal (CLI) Tarayıcısı
```bash
# Tek seferlik tarama ($500 işlem tutarı, min $100k havuz likiditesi):
python3 cli.py --trade-size 500 --min-liq 100000 --chains bsc,solana,base,arbitrum --hide-suspended

# 25 saniyede bir sürekli izleme:
python3 cli.py --watch 25 --alert-pct 0.60 --hide-suspended
```

### 3) Polymarket Canlı Emir Defteri Tarayıcısı
```bash
python3 src/polymarket_scanner.py --events 120 --shares 50 --min-edge 0.20 --watch 20
```

### 4) İsteğe Bağlı Telegram Bildirimi
Windows PowerShell'de ortam değişkenlerini ayarlayıp çalıştırabilirsin:
```powershell
$env:TELEGRAM_BOT_TOKEN="BOT_TOKENINIZ"
$env:TELEGRAM_CHAT_ID="CHAT_IDNIZ"
python hud.py
```
