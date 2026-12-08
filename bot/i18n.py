"""English + Russian user-facing texts. Admin panel is English-only."""
from __future__ import annotations

TEXTS: dict[str, dict[str, str]] = {
    "en": {
        "welcome": "👋 Welcome, {name}!\n\nHigh-quality SOCKS5 proxies with instant delivery.\nChoose an option below:",
        "main_menu": "🏠 Main menu — choose an option:",
        "btn_buy": "🛒 Buy Proxy",
        "btn_balance": "💰 Balance",
        "btn_add_funds": "➕ Add Funds",
        "btn_orders": "📦 My Orders",
        "btn_support": "🆘 Support",
        "btn_lang": "🌐 Русский",
        "btn_back": "⬅️ Back",
        "btn_home": "🏠 Menu",
        "btn_cancel": "✖️ Cancel",
        "btn_confirm": "✅ Confirm purchase",
        "btn_confirm_price": "✅ Confirm & Buy ({price})",
        "btn_auto_pick": "⚡ Auto-Pick Best IP",
        "btn_prev": "◀️ Prev",
        "btn_next": "Next ▶️",
        "choose_masked_ip": (
            "🔒 <b>{name}</b> ({country})\n"
            "💵 Price: <b>{price}</b> · 📊 Available: <b>{total}</b>\n\n"
            "Select a masked IP below (page {page}/{pages}) or choose Auto-Pick:"
        ),
        "selected_ip_line": "🔒 Selected IP: <code>{masked}</code>",
        "api_fresh_ip_line": "🔒 IP Preview: <code>xxx.xxx.xxx.xxx</code> (fresh residential IP assigned on confirm)",
        "btn_smart_find": "🤖 Smart Proxy Finder",
        "btn_search_again": "🔄 Search Again",
        "btn_browse_all": "🛒 Browse All",
        "smart_find_prompt": (
            "🤖 <b>Smart Proxy Finder (USA)</b>\n\n"
            "Type any US state or city you need:\n"
            "• <code>US California 24h</code>\n"
            "• <code>Miami</code> or <code>New York</code>\n"
            "• <code>Texas</code> / <code>Chicago</code>\n\n"
            "Or tap a quick US location below 👇"
        ),
        "smart_find_no_quick": (
            "🤖 <b>Smart Proxy Finder (USA)</b>\n\n"
            "Type any US state or city you need:\n"
            "• <code>US California 24h</code>\n"
            "• <code>Miami</code> or <code>New York</code>\n"
            "• <code>Texas</code> / <code>Chicago</code>"
        ),
        "ai_searching": "🤖 Checking live inventory for <b>{query}</b>…",
        "ai_exact_found": "✨ <b>Exact Match Available</b>",
        "ai_smart_suggestions": "🤖 <b>Closest Available US Options</b>\n{note}",
        "ai_no_match": (
            "🔍 I couldn't find an active US proxy matching <b>{query}</b> right now.\n\n"
            "Try typing another US state/city (e.g. <code>CA</code>, <code>NY</code>, <code>Texas</code>) or browse all packages below:"
        ),
        "ai_alternatives_header": (
            "❌ Exact location is currently unavailable at the provider. You have not been charged.\n\n"
            "🤖 <b>AI Recommended Closest Alternatives</b>{note}"
        ),
        "choose_country": "🌍 Choose a country:",
        "no_products": "😔 No proxies are available right now. Please check back later.",
        "choose_product": "📦 <b>{country}</b> — choose a package:",
        "product_details": (
            "📦 <b>{name}</b>\n🌍 Country: {country}\n🔧 Type: {type}\n⏳ Duration: {days} days\n"
            "💵 Price: <b>{price}</b>\n📊 In stock: {stock}\n\n💰 Your balance: {balance}"
        ),
        "product_details_api": (
            "📦 <b>{name}</b>\n🌍 Country: {country}\n⏳ Duration: {hours} hours\n"
            "💵 Price: <b>{price}</b>\n⚡ Instant delivery\n\n💰 Your balance: {balance}"
        ),
        "price_changed": (
            "⚠️ The price for this proxy changed: <b>{old}</b> → <b>{new}</b>.\n"
            "You have not been charged. Press Confirm to buy at the new price."
        ),
        "api_failed": (
            "⚠️ Sorry, we could not get a proxy right now. You have not been charged "
            "(or your balance has been refunded). The admin has been notified."
        ),
        "api_no_proxy": "❌ No proxy matching this package is available right now. You have not been charged. Please try later.",
        "type_residential": "Residential",
        "type_datacenter": "Datacenter",
        "out_of_stock": "❌ Sorry, this package is out of stock.",
        "insufficient": "❌ Insufficient balance. Please use ➕ Add Funds first.",
        "product_unavailable": "❌ This package is no longer available.",
        "refunded": (
            "⚠️ Sorry, none of the proxies in stock passed our quality check. "
            "Your balance has been refunded and the admin has been notified."
        ),
        "checking": "⏳ Processing your order and testing the proxy… please wait.",
        "processing": "⏳ Your previous order is still processing…",
        "delivered": (
            "✅ <b>Order #{order_id} complete!</b>\n\n📦 {name}\n🛡️ Guard: {guard}\n\n"
            "<b>host:port:user:pass</b>\n<code>{line}</code>\n\n"
            "<b>SOCKS5H URL (DNS-safe)</b>\n<code>{url}</code>\n\n"
            "<b>HTTP URL</b>\n<code>{http_url}</code>\n\n"
            "⏳ Expires: {expires}\n💰 Remaining balance: {balance}"
        ),
        "balance": "💰 Your balance: <b>{balance}</b>\n🆔 Your ID: <code>{tg_id}</code>",
        "choose_method": "➕ Choose a payment method:",
        "pay_mobile": (
            "📲 <b>{method}</b> — Send Money\nNumber: <code>{target}</code>\n\n"
            "1. Send money to the number above.\n2. Then type the amount you sent (in {currency}):"
        ),
        "pay_usdt": (
            "💎 <b>USDT (TRC20)</b>\nAddress: <code>{target}</code>\n\n"
            "⚠️ Send USDT on the TRON (TRC20) network only.\nThen type the deposit value in {currency}:"
        ),
        "pay_usdt_bep20": (
            "💎 <b>USDT (BEP20)</b>\nAddress: <code>{target}</code>\n\n"
            "⚠️ Send USDT on the BNB Smart Chain (BEP20) network only.\nThen type the deposit value in {currency}:"
        ),
        "method_unavailable": "❌ This payment method is currently unavailable.",
        "ask_trx": "🧾 Now send the Transaction ID (TrxID / TxHash):",
        "bad_amount": "❌ Invalid amount. Send a number only, e.g. 500 or 250.50",
        "bad_trx": "❌ Invalid Transaction ID. Please check and send it again.",
        "dup_trx": "❌ This Transaction ID has already been submitted.",
        "deposit_created": (
            "✅ Deposit request #{id} submitted!\nAmount: {amount}\nTrxID: <code>{trx}</code>\n\n"
            "You'll be notified once an admin verifies it."
        ),
        "deposit_approved": "✅ Your deposit #{id} ({amount}) has been approved!\n💰 New balance: {balance}",
        "deposit_rejected": "❌ Your deposit #{id} ({amount}) was rejected.\nReason: {reason}",
        "no_reason": "not specified",
        "orders_empty": "📦 You have no active proxies.",
        "orders_header": "📦 <b>Your active proxies</b>",
        "order_item": "<b>#{order_id}</b> {name} ({country})\n<code>{line}</code>\n<code>{url}</code>\n⏳ Expires: {expires}",
        "support": "🆘 Need help? Contact support: @{username}",
        "support_none": "🆘 Support contact is not configured yet.",
        "expiry_reminder": (
            "⏰ Reminder: your proxy from order #{order_id} ({name}) expires on {expires} "
            "(less than 24h left).\n<code>{line}</code>\n\nBuy a new one anytime via 🛒 Buy Proxy."
        ),
        "lang_changed": "✅ Language set to English.",
        "slow_down": "⏳ Too fast! Please slow down.",
        "maintenance": "🚧 The shop is temporarily under maintenance. Please check back shortly.",
        "cancelled": "✖️ Cancelled.",
        "error_generic": "⚠️ Something went wrong. Please try again later.",
        "use_menu": "Please use the menu buttons 👇",
        "balance_adjusted": "💰 Your balance was adjusted by an admin: {delta}\nNew balance: {balance}",
    },
    "ru": {
        "welcome": "👋 Добро пожаловать, {name}!\n\nКачественные SOCKS5-прокси с мгновенной выдачей.\nВыберите действие ниже:",
        "main_menu": "🏠 Главное меню — выберите действие:",
        "btn_buy": "🛒 Купить прокси",
        "btn_balance": "💰 Баланс",
        "btn_add_funds": "➕ Пополнить",
        "btn_orders": "📦 Мои заказы",
        "btn_support": "🆘 Поддержка",
        "btn_lang": "🌐 English",
        "btn_back": "⬅️ Назад",
        "btn_home": "🏠 Меню",
        "btn_cancel": "✖️ Отмена",
        "btn_confirm": "✅ Подтвердить покупку",
        "btn_confirm_price": "✅ Купить ({price})",
        "btn_auto_pick": "⚡ Автовыбор лучшего IP",
        "btn_prev": "◀️ Назад",
        "btn_next": "Далее ▶️",
        "choose_masked_ip": (
            "🔒 <b>{name}</b> ({country})\n"
            "💵 Цена: <b>{price}</b> · 📊 В наличии: <b>{total}</b>\n\n"
            "Выберите маскированный IP ниже (стр. {page}/{pages}) или автовыбор:"
        ),
        "selected_ip_line": "🔒 Выбранный IP: <code>{masked}</code>",
        "api_fresh_ip_line": "🔒 IP: <code>xxx.xxx.xxx.xxx</code> (свежий резидентный IP выдаётся при покупке)",
        "btn_smart_find": "🤖 Умный подбор прокси",
        "btn_search_again": "🔄 Искать снова",
        "btn_browse_all": "🛒 Все страны",
        "smart_find_prompt": (
            "🤖 <b>Умный подбор прокси (США)</b>\n\n"
            "Напишите нужный штат или город США:\n"
            "• <code>US California 24h</code>\n"
            "• <code>Miami</code> или <code>New York</code>\n"
            "• <code>Texas</code> / <code>Chicago</code>\n\n"
            "Или выберите быструю локацию ниже 👇"
        ),
        "smart_find_no_quick": (
            "🤖 <b>Умный подбор прокси (США)</b>\n\n"
            "Напишите нужный штат или город США:\n"
            "• <code>US California 24h</code>\n"
            "• <code>Miami</code> или <code>New York</code>\n"
            "• <code>Texas</code> / <code>Chicago</code>"
        ),
        "ai_searching": "🤖 Проверяем наличие для <b>{query}</b>…",
        "ai_exact_found": "✨ <b>Точное совпадение доступно</b>",
        "ai_smart_suggestions": "🤖 <b>Ближайшие доступные варианты в США</b>\n{note}",
        "ai_no_match": (
            "🔍 Не удалось найти активный прокси США по запросу <b>{query}</b>.\n\n"
            "Попробуйте другой штат/город США (например, <code>CA</code>, <code>NY</code>, <code>Texas</code>) или откройте каталог ниже:"
        ),
        "ai_alternatives_header": (
            "❌ Точная локация сейчас недоступна у провайдера. Средства не списаны.\n\n"
            "🤖 <b>Рекомендованные ближайшие альтернативы</b>{note}"
        ),
        "choose_country": "🌍 Выберите страну:",
        "no_products": "😔 Сейчас нет доступных прокси. Загляните позже.",
        "choose_product": "📦 <b>{country}</b> — выберите тариф:",
        "product_details": (
            "📦 <b>{name}</b>\n🌍 Страна: {country}\n🔧 Тип: {type}\n⏳ Срок: {days} дн.\n"
            "💵 Цена: <b>{price}</b>\n📊 В наличии: {stock}\n\n💰 Ваш баланс: {balance}"
        ),
        "product_details_api": (
            "📦 <b>{name}</b>\n🌍 Страна: {country}\n⏳ Срок: {hours} ч.\n"
            "💵 Цена: <b>{price}</b>\n⚡ Мгновенная выдача\n\n💰 Ваш баланс: {balance}"
        ),
        "price_changed": (
            "⚠️ Цена на этот прокси изменилась: <b>{old}</b> → <b>{new}</b>.\n"
            "Средства не списаны. Нажмите «Подтвердить», чтобы купить по новой цене."
        ),
        "api_failed": (
            "⚠️ К сожалению, сейчас не удалось получить прокси. Средства не списаны "
            "(или возвращены на баланс). Администратор уведомлён."
        ),
        "api_no_proxy": "❌ Сейчас нет доступных прокси для этого тарифа. Средства не списаны. Попробуйте позже.",
        "type_residential": "Резидентные",
        "type_datacenter": "Дата-центр",
        "out_of_stock": "❌ К сожалению, этот тариф закончился.",
        "insufficient": "❌ Недостаточно средств. Сначала нажмите ➕ Пополнить.",
        "product_unavailable": "❌ Этот тариф больше недоступен.",
        "refunded": (
            "⚠️ К сожалению, ни один прокси из наличия не прошёл проверку качества. "
            "Средства возвращены на баланс, администратор уведомлён."
        ),
        "checking": "⏳ Обрабатываем заказ и проверяем прокси… подождите.",
        "processing": "⏳ Ваш предыдущий заказ ещё обрабатывается…",
        "delivered": (
            "✅ <b>Заказ #{order_id} выполнен!</b>\n\n📦 {name}\n🛡️ Проверка: {guard}\n\n"
            "<b>host:port:user:pass</b>\n<code>{line}</code>\n\n"
            "<b>SOCKS5H URL (без DNS-утечек)</b>\n<code>{url}</code>\n\n"
            "<b>HTTP URL</b>\n<code>{http_url}</code>\n\n"
            "⏳ Действует до: {expires}\n💰 Остаток баланса: {balance}"
        ),
        "balance": "💰 Ваш баланс: <b>{balance}</b>\n🆔 Ваш ID: <code>{tg_id}</code>",
        "choose_method": "➕ Выберите способ оплаты:",
        "pay_mobile": (
            "📲 <b>{method}</b> — перевод\nНомер: <code>{target}</code>\n\n"
            "1. Отправьте деньги на номер выше.\n2. Затем введите отправленную сумму (в {currency}):"
        ),
        "pay_usdt": (
            "💎 <b>USDT (TRC20)</b>\nАдрес: <code>{target}</code>\n\n"
            "⚠️ Отправляйте USDT только в сети TRON (TRC20).\nЗатем введите сумму пополнения в {currency}:"
        ),
        "pay_usdt_bep20": (
            "💎 <b>USDT (BEP20)</b>\nАдрес: <code>{target}</code>\n\n"
            "⚠️ Отправляйте USDT только в сети BNB Smart Chain (BEP20).\nЗатем введите сумму пополнения в {currency}:"
        ),
        "method_unavailable": "❌ Этот способ оплаты сейчас недоступен.",
        "ask_trx": "🧾 Теперь отправьте ID транзакции (TxHash):",
        "bad_amount": "❌ Неверная сумма. Отправьте только число, например 50 или 25.50",
        "bad_trx": "❌ Неверный ID транзакции. Проверьте и отправьте ещё раз.",
        "dup_trx": "❌ Этот ID транзакции уже был отправлен.",
        "deposit_created": (
            "✅ Заявка на пополнение #{id} отправлена!\nСумма: {amount}\nTxHash: <code>{trx}</code>\n\n"
            "Мы сообщим, когда администратор её проверит."
        ),
        "deposit_approved": "✅ Пополнение #{id} ({amount}) подтверждено!\n💰 Новый баланс: {balance}",
        "deposit_rejected": "❌ Пополнение #{id} ({amount}) отклонено.\nПричина: {reason}",
        "no_reason": "не указана",
        "orders_empty": "📦 У вас нет активных прокси.",
        "orders_header": "📦 <b>Ваши активные прокси</b>",
        "order_item": "<b>#{order_id}</b> {name} ({country})\n<code>{line}</code>\n<code>{url}</code>\n⏳ Действует до: {expires}",
        "support": "🆘 Нужна помощь? Напишите в поддержку: @{username}",
        "support_none": "🆘 Контакт поддержки пока не настроен.",
        "expiry_reminder": (
            "⏰ Напоминание: прокси из заказа #{order_id} ({name}) истекает {expires} "
            "(осталось меньше 24 ч).\n<code>{line}</code>\n\nКупить новый можно в любое время: 🛒 Купить прокси."
        ),
        "lang_changed": "✅ Язык изменён на русский.",
        "slow_down": "⏳ Слишком быстро! Подождите немного.",
        "maintenance": "🚧 Магазин временно на техническом обслуживании. Пожалуйста, загляните чуть позже.",
        "cancelled": "✖️ Отменено.",
        "error_generic": "⚠️ Что-то пошло не так. Попробуйте позже.",
        "use_menu": "Пожалуйста, используйте кнопки меню 👇",
        "balance_adjusted": "💰 Администратор изменил ваш баланс: {delta}\nНовый баланс: {balance}",
    },
}


def t(lang: str | None, key: str, **kwargs: object) -> str:
    table = TEXTS.get(lang or "en", TEXTS["en"])
    template = table.get(key) or TEXTS["en"].get(key, key)
    return template.format(**kwargs) if kwargs else template
