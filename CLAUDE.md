# daisy_ip — Telegram proxy shop bot

Owner is non-technical. Reply in the issue in simple Bengali (বাংলা), short, no jargon.

## What this is
- Python 3.12 + aiogram 3 Telegram bot (polling), SQLite via aiosqlite. Entry: `main.py`.
- Hosted on GitHub Actions, no VPS: `.github/workflows/bot.yml` runs the bot ~5h45m per run and
  restarts on every push to `main`. The database is kept between runs in the Actions cache, encrypted.
  Do not change `bot.yml` unless the owner asks for a hosting change.
- Settings come from the `ENV_FILE` secret (a `.env`). Never hardcode tokens, IDs or wallet addresses.

## Rules
- Customer-facing text lives in `bot/i18n.py` with two languages: `en` and `ru`.
  Every text change must be made in BOTH, with the same `{placeholders}`. No Bangla in the bot.
- Admin panel text is English only.
- Payment methods: bkash, nagad, usdt (TRC20), usdt_bep20. A method with no address in `.env` is hidden.
- Keep changes small and focused. Run `python -m compileall -q bot main.py` before finishing.
- The repo is public: never commit secrets, customer data, `data/` or `.env`.
