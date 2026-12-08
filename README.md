# 🧦 SOCKS5 প্রক্সি স্টোর বট (Telegram)

Python 3.11+ · aiogram 3 · SQLite (aiosqlite) দিয়ে তৈরি একটি প্রোডাকশন-রেডি টেলিগ্রাম বট, যেটা দিয়ে SOCKS5 প্রক্সি বিক্রি করা যায়। bKash, Nagad ও USDT (TRC20) ডিপোজিট সাপোর্ট করে।

## ✨ ফিচার

**ইউজার (English + Русский):**
- 🛒 প্রক্সি কেনা → দেশ → প্যাকেজ → দাম ও স্টক দেখা → কনফার্ম
- কেনার আগে প্রক্সিটি অটো টেস্ট হয় (১০ সেকেন্ড টাইমআউট)। ডেড হলে পরেরটা দেয়; কোনোটাই কাজ না করলে টাকা ফেরত দেয় ও অ্যাডমিনকে জানায়
- ডেলিভারি: `host:port:user:pass` এবং `socks5://user:pass@host:port`
- 💰 ব্যালেন্স, ➕ টাকা যোগ (bKash / Nagad / USDT), 📦 আমার অর্ডার (মেয়াদসহ), 🆘 সাপোর্ট
- মেয়াদ শেষ হওয়ার ২৪ ঘণ্টা আগে রিমাইন্ডার (প্রতি ঘণ্টায় চেক হয়)

**অ্যাডমিন (`/admin`):**
- প্রোডাক্ট যোগ / এডিট / বন্ধ-চালু
- স্টক আপলোড (টেক্সট বা `.txt` ফাইল, প্রতি লাইনে `host:port:user:pass`) — ডুপ্লিকেট অটো বাদ
- পেন্ডিং ডিপোজিট Approve / Reject (কারণসহ)
- স্ট্যাটস (আজ / ৭ দিন / ৩০ দিন বিক্রি ও আয়, প্রোডাক্টভিত্তিক স্টক)
- ব্রডকাস্ট, ইউজার ব্যান/আনব্যান, ম্যানুয়ালি ব্যালেন্স যোগ/কমানো

**নিরাপত্তা:**
- একই প্রক্সি কখনো দুইবার বিক্রি হয় না (লক করা ডাটাবেজ ট্রানজেকশন — ২০ জন একসাথে ৩টা প্রক্সি কেনার টেস্টে পাস)
- একই TrxID দ্বিতীয়বার জমা দেওয়া যায় না
- সব টাকার হিসাব পয়সায় (integer) রাখা হয় — দশমিকের ভুল হয় না
- স্প্যাম রেট-লিমিট, ব্যান করা ইউজার পুরোপুরি ইগনোর
- কোনো এরর হলে অ্যাডমিন সাথে সাথে নোটিফিকেশন পায়

---

## 🚀 সেটআপ (VPS — Ubuntu/Debian)

### ১. বট টোকেন ও অ্যাডমিন আইডি
1. [@BotFather](https://t.me/BotFather)-এ `/newbot` দিয়ে বট বানান, টোকেন কপি করুন।
2. [@userinfobot](https://t.me/userinfobot)-এ মেসেজ দিয়ে নিজের নিউমেরিক আইডি নিন।

### ২. কোড ও পাইথন সেটআপ
```bash
sudo apt update && sudo apt install -y python3 python3-venv python3-pip
sudo useradd -r -m -d /opt/proxybot -s /usr/sbin/nologin proxybot
sudo cp -r proxybot/* proxybot/.env.example /opt/proxybot/
cd /opt/proxybot
sudo python3 -m venv venv
sudo venv/bin/pip install -r requirements.txt
```

### ৩. `.env` ফাইল
```bash
sudo cp .env.example .env
sudo nano .env
```
কমপক্ষে এগুলো পূরণ করুন: `BOT_TOKEN`, `ADMIN_IDS`, `BKASH_NUMBER`, `NAGAD_NUMBER`, `USDT_TRC20_ADDRESS`, `SUPPORT_USERNAME`।
কোনো পেমেন্ট মেথডের নম্বর খালি রাখলে সেটা ইউজারের জন্য বন্ধ থাকবে।

### ৪. টেস্ট রান
```bash
sudo mkdir -p data logs && sudo chown -R proxybot:proxybot /opt/proxybot
sudo -u proxybot venv/bin/python main.py
```
"Bot started" দেখালে এবং আপনি টেলিগ্রামে ✅ মেসেজ পেলে সব ঠিক আছে। `Ctrl+C` দিয়ে থামান।

### ৫. systemd দিয়ে সবসময় চালু রাখা
```bash
sudo cp proxybot.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now proxybot
sudo systemctl status proxybot        # স্ট্যাটাস
sudo journalctl -u proxybot -f        # লাইভ লগ
sudo systemctl restart proxybot       # রিস্টার্ট
```
লগ ফাইল: `/opt/proxybot/logs/bot.log`

---

## 🐳 Docker দিয়ে চালানো (বিকল্প)
```bash
cp .env.example .env && nano .env
docker compose up -d --build
docker compose logs -f
```
ডাটাবেজ `./data` এবং লগ `./logs` ফোল্ডারে থাকবে — কন্টেইনার মুছলেও ডাটা থাকবে।

---

## 🧭 প্রথমবার ব্যবহার
1. বটে `/admin` লিখুন → **➕ Add product** → নাম, দেশ, টাইপ, মেয়াদ (দিন), দাম দিন।
2. **📤 Upload stock** → প্রোডাক্ট বাছুন → প্রক্সি লিস্ট পাঠান:
   ```
   1.2.3.4:1080:user1:pass1
   5.6.7.8:1080:user2:pass2
   ```
3. ইউজার টাকা পাঠিয়ে TrxID দিলে আপনার কাছে **Approve / Reject** বাটনসহ মেসেজ আসবে।

## ⚙️ গুরুত্বপূর্ণ সেটিংস (`.env`)
| ভ্যারিয়েবল | কাজ |
|---|---|
| `PROXY_CHECK_ENABLED` | ডেলিভারির আগে প্রক্সি টেস্ট (`true`/`false`) |
| `MAX_PROXY_CHECKS` | একটা অর্ডারে সর্বোচ্চ কয়টা প্রক্সি ট্রাই করবে, তারপর রিফান্ড |
| `RATE_LIMIT_SECONDS` | একজন ইউজারের দুইটা অ্যাকশনের মাঝে ন্যূনতম সময় |
| `DEFAULT_LANG` | নতুন ইউজারের ভাষা (`bn` / `en`) |
| `TIMEZONE` | তারিখ দেখানোর টাইমজোন (ডিফল্ট `Asia/Dhaka`) |

## 💾 ব্যাকআপ
পুরো ডাটা একটাই ফাইলে: `data/bot.db`। নিয়মিত কপি রাখুন:
```bash
sqlite3 /opt/proxybot/data/bot.db ".backup /root/bot-backup-$(date +%F).db"
```

## 📝 নোট
- USDT ডিপোজিটে ইউজার `CURRENCY` (যেমন BDT) হিসেবে পরিমাণ লেখে; অ্যাডমিন ওয়ালেটে যাচাই করে Approve করবেন।
- FSM স্টেট মেমোরিতে থাকে — বট রিস্টার্ট হলে কারো অর্ধেক-করা ধাপ (যেমন TrxID দেওয়ার মাঝে) বাতিল হয়ে যায়, আবার শুরু করতে হয়। ব্যালেন্স/অর্ডার কিছুই হারায় না।
- অ্যাডমিন প্যানেলের ভাষা ইংরেজি।

## Hosting on GitHub Actions (no VPS)

The workflow `.github/workflows/bot.yml` runs the bot on GitHub Actions:
each run lasts ~5h45m, stops cleanly, and the next queued run starts right after.
The SQLite database is saved between runs in the Actions cache, encrypted.

Repository secrets (Settings → Secrets and variables → Actions → New repository secret):

- `ENV_FILE` — the whole content of your `.env` file
- `DB_KEY` — a long random password used to encrypt the saved database (never change it, or the saved data can't be opened)

Start: Actions tab → "Run bot" → Run workflow. After that it keeps itself running.
