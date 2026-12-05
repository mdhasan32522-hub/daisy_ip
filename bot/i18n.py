"""Bengali + English user-facing texts. Admin panel is English-only."""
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
        "btn_lang": "🌐 বাংলা",
        "btn_back": "⬅️ Back",
        "btn_home": "🏠 Menu",
        "btn_cancel": "✖️ Cancel",
        "btn_confirm": "✅ Confirm purchase",
        "choose_country": "🌍 Choose a country:",
        "no_products": "😔 No proxies are available right now. Please check back later.",
        "choose_product": "📦 <b>{country}</b> — choose a package:",
        "product_details": (
            "📦 <b>{name}</b>\n🌍 Country: {country}\n🔧 Type: {type}\n⏳ Duration: {days} days\n"
            "💵 Price: <b>{price}</b>\n📊 In stock: {stock}\n\n💰 Your balance: {balance}"
        ),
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
            "✅ <b>Order #{order_id} complete!</b>\n\n📦 {name}\n\n<b>host:port:user:pass</b>\n<code>{line}</code>\n\n"
            "<b>SOCKS5 URL</b>\n<code>{url}</code>\n\n⏳ Expires: {expires}\n💰 Remaining balance: {balance}"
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
        "cancelled": "✖️ Cancelled.",
        "error_generic": "⚠️ Something went wrong. Please try again later.",
        "use_menu": "Please use the menu buttons 👇",
        "balance_adjusted": "💰 Your balance was adjusted by an admin: {delta}\nNew balance: {balance}",
    },
    "bn": {
        "welcome": "👋 স্বাগতম, {name}!\n\nউচ্চমানের SOCKS5 প্রক্সি — তাৎক্ষণিক ডেলিভারি।\nনিচের মেনু থেকে একটি অপশন বেছে নিন:",
        "main_menu": "🏠 মূল মেনু — একটি অপশন বেছে নিন:",
        "btn_buy": "🛒 প্রক্সি কিনুন",
        "btn_balance": "💰 ব্যালেন্স",
        "btn_add_funds": "➕ টাকা যোগ করুন",
        "btn_orders": "📦 আমার অর্ডার",
        "btn_support": "🆘 সাপোর্ট",
        "btn_lang": "🌐 English",
        "btn_back": "⬅️ পেছনে",
        "btn_home": "🏠 মেনু",
        "btn_cancel": "✖️ বাতিল",
        "btn_confirm": "✅ কেনা নিশ্চিত করুন",
        "choose_country": "🌍 দেশ বেছে নিন:",
        "no_products": "😔 এই মুহূর্তে কোনো প্রক্সি পাওয়া যাচ্ছে না। পরে আবার চেষ্টা করুন।",
        "choose_product": "📦 <b>{country}</b> — একটি প্যাকেজ বেছে নিন:",
        "product_details": (
            "📦 <b>{name}</b>\n🌍 দেশ: {country}\n🔧 ধরন: {type}\n⏳ মেয়াদ: {days} দিন\n"
            "💵 দাম: <b>{price}</b>\n📊 স্টকে আছে: {stock}টি\n\n💰 আপনার ব্যালেন্স: {balance}"
        ),
        "type_residential": "রেসিডেনশিয়াল",
        "type_datacenter": "ডেটাসেন্টার",
        "out_of_stock": "❌ দুঃখিত, এই প্যাকেজটি স্টকে নেই।",
        "insufficient": "❌ পর্যাপ্ত ব্যালেন্স নেই। আগে ➕ টাকা যোগ করুন।",
        "product_unavailable": "❌ এই প্যাকেজটি আর পাওয়া যাচ্ছে না।",
        "refunded": (
            "⚠️ দুঃখিত, স্টকের কোনো প্রক্সি কোয়ালিটি টেস্টে পাস করেনি। "
            "আপনার টাকা ব্যালেন্সে ফেরত দেওয়া হয়েছে এবং অ্যাডমিনকে জানানো হয়েছে।"
        ),
        "checking": "⏳ অর্ডার প্রসেস হচ্ছে এবং প্রক্সি টেস্ট করা হচ্ছে… অনুগ্রহ করে অপেক্ষা করুন।",
        "processing": "⏳ আপনার আগের অর্ডারটি এখনো প্রসেস হচ্ছে…",
        "delivered": (
            "✅ <b>অর্ডার #{order_id} সম্পন্ন!</b>\n\n📦 {name}\n\n<b>host:port:user:pass</b>\n<code>{line}</code>\n\n"
            "<b>SOCKS5 URL</b>\n<code>{url}</code>\n\n⏳ মেয়াদ শেষ: {expires}\n💰 অবশিষ্ট ব্যালেন্স: {balance}"
        ),
        "balance": "💰 আপনার ব্যালেন্স: <b>{balance}</b>\n🆔 আপনার আইডি: <code>{tg_id}</code>",
        "choose_method": "➕ পেমেন্ট মেথড বেছে নিন:",
        "pay_mobile": (
            "📲 <b>{method}</b> — Send Money\nনম্বর: <code>{target}</code>\n\n"
            "১. উপরের নম্বরে Send Money করুন।\n২. তারপর কত টাকা পাঠিয়েছেন তা লিখুন ({currency}):"
        ),
        "pay_usdt": (
            "💎 <b>USDT (TRC20)</b>\nঠিকানা: <code>{target}</code>\n\n"
            "⚠️ শুধুমাত্র TRON (TRC20) নেটওয়ার্কে USDT পাঠান।\nতারপর জমার পরিমাণ {currency}-তে লিখুন:"
        ),
        "pay_usdt_bep20": (
            "💎 <b>USDT (BEP20)</b>\nঠিকানা: <code>{target}</code>\n\n"
            "⚠️ শুধুমাত্র BNB Smart Chain (BEP20) নেটওয়ার্কে USDT পাঠান।\nতারপর জমার পরিমাণ {currency}-তে লিখুন:"
        ),
        "method_unavailable": "❌ এই পেমেন্ট মেথডটি এখন বন্ধ আছে।",
        "ask_trx": "🧾 এখন ট্রানজেকশন আইডি (TrxID / TxHash) পাঠান:",
        "bad_amount": "❌ ভুল পরিমাণ। শুধু সংখ্যা লিখুন, যেমন 500 বা 250.50",
        "bad_trx": "❌ ট্রানজেকশন আইডি সঠিক নয়। আবার চেক করে পাঠান।",
        "dup_trx": "❌ এই ট্রানজেকশন আইডি আগেই জমা দেওয়া হয়েছে।",
        "deposit_created": (
            "✅ ডিপোজিট রিকোয়েস্ট #{id} জমা হয়েছে!\nপরিমাণ: {amount}\nTrxID: <code>{trx}</code>\n\n"
            "অ্যাডমিন যাচাই করলে আপনাকে জানানো হবে।"
        ),
        "deposit_approved": "✅ আপনার ডিপোজিট #{id} ({amount}) অনুমোদিত হয়েছে!\n💰 নতুন ব্যালেন্স: {balance}",
        "deposit_rejected": "❌ আপনার ডিপোজিট #{id} ({amount}) বাতিল করা হয়েছে।\nকারণ: {reason}",
        "no_reason": "উল্লেখ নেই",
        "orders_empty": "📦 আপনার কোনো সক্রিয় প্রক্সি নেই।",
        "orders_header": "📦 <b>আপনার সক্রিয় প্রক্সি</b>",
        "order_item": "<b>#{order_id}</b> {name} ({country})\n<code>{line}</code>\n<code>{url}</code>\n⏳ মেয়াদ শেষ: {expires}",
        "support": "🆘 সাহায্যের জন্য যোগাযোগ করুন: @{username}",
        "support_none": "🆘 সাপোর্ট কন্টাক্ট এখনো সেট করা হয়নি।",
        "expiry_reminder": (
            "⏰ রিমাইন্ডার: অর্ডার #{order_id} ({name})-এর প্রক্সির মেয়াদ {expires}-এ শেষ হবে "
            "(২৪ ঘণ্টার কম বাকি)।\n<code>{line}</code>\n\nনতুন প্রক্সি কিনতে 🛒 প্রক্সি কিনুন চাপুন।"
        ),
        "lang_changed": "✅ ভাষা বাংলা করা হয়েছে।",
        "slow_down": "⏳ খুব দ্রুত! একটু ধীরে চেষ্টা করুন।",
        "cancelled": "✖️ বাতিল করা হয়েছে।",
        "error_generic": "⚠️ কিছু একটা সমস্যা হয়েছে। একটু পরে আবার চেষ্টা করুন।",
        "use_menu": "অনুগ্রহ করে মেনুর বাটন ব্যবহার করুন 👇",
        "balance_adjusted": "💰 অ্যাডমিন আপনার ব্যালেন্স পরিবর্তন করেছেন: {delta}\nনতুন ব্যালেন্স: {balance}",
    },
}


def t(lang: str | None, key: str, **kwargs: object) -> str:
    table = TEXTS.get(lang or "bn", TEXTS["bn"])
    template = table.get(key) or TEXTS["en"].get(key, key)
    return template.format(**kwargs) if kwargs else template
