from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from bot.i18n import t
from bot.keyboards.callbacks import (
    BuyConfirm,
    BuyCountry,
    BuyProduct,
    BuyProxy,
    BuyProxyPage,
    DepMethod,
    Menu,
    SmartQuick,
)
from bot.utils import fmt_money, mask_ip


def main_menu(lang: str, *, smart_enabled: bool = True) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.button(text=t(lang, "btn_buy"), callback_data=Menu(action="buy"))
    if smart_enabled:
        b.button(text=t(lang, "btn_smart_find"), callback_data=Menu(action="smart"))
    b.button(text=t(lang, "btn_balance"), callback_data=Menu(action="balance"))
    b.button(text=t(lang, "btn_add_funds"), callback_data=Menu(action="funds"))
    b.button(text=t(lang, "btn_orders"), callback_data=Menu(action="orders"))
    b.button(text=t(lang, "btn_support"), callback_data=Menu(action="support"))
    b.button(text=t(lang, "btn_lang"), callback_data=Menu(action="lang"))
    if smart_enabled:
        b.adjust(1, 1, 2, 2, 1)
    else:
        b.adjust(1, 2, 2, 1)
    return b.as_markup()


def home_kb(lang: str) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.button(text=t(lang, "btn_home"), callback_data=Menu(action="home"))
    return b.as_markup()


def cancel_kb(lang: str) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.button(text=t(lang, "btn_cancel"), callback_data=Menu(action="cancel"))
    return b.as_markup()


def countries_kb(lang: str, countries: list[str], *, smart_enabled: bool = False) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    for c in countries:
        b.button(text=f"🌍 {c}", callback_data=BuyCountry(country=c))
    b.adjust(2)
    if smart_enabled:
        b.row(InlineKeyboardButton(text=t(lang, "btn_smart_find"), callback_data=Menu(action="smart").pack()))
    b.row(InlineKeyboardButton(text=t(lang, "btn_home"), callback_data=Menu(action="home").pack()))
    return b.as_markup()


def smart_finder_kb(lang: str, quick_items: list[tuple[str, str]]) -> InlineKeyboardMarkup:
    """Quick location chips + Browse All / Cancel for Smart Proxy Finder."""
    b = InlineKeyboardBuilder()
    for label, query in quick_items[:6]:
        b.button(text=label, callback_data=SmartQuick(query=query[:24]))
    if quick_items:
        b.adjust(2)
    b.row(
        InlineKeyboardButton(text=t(lang, "btn_browse_all"), callback_data=Menu(action="buy").pack()),
        InlineKeyboardButton(text=t(lang, "btn_cancel"), callback_data=Menu(action="cancel").pack()),
    )
    return b.as_markup()


def smart_no_match_kb(lang: str) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.button(text=t(lang, "btn_browse_all"), callback_data=Menu(action="buy"))
    b.button(text=t(lang, "btn_home"), callback_data=Menu(action="home"))
    b.adjust(2)
    return b.as_markup()


def smart_exact_kb(lang: str, product: dict, can_buy: bool, currency: str) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    if can_buy:
        max_price = int(product["price"]) if product.get("source") == "api" else 0
        price_str = fmt_money(int(product["price"]), currency)
        b.button(
            text=t(lang, "btn_confirm_price", price=price_str),
            callback_data=BuyConfirm(product_id=product["id"], max_price=max_price),
        )
    else:
        b.button(text=t(lang, "btn_add_funds"), callback_data=Menu(action="funds"))
    b.button(text=t(lang, "btn_search_again"), callback_data=Menu(action="smart"))
    b.button(text=t(lang, "btn_home"), callback_data=Menu(action="home"))
    b.adjust(1, 2)
    return b.as_markup()


def suggested_products_kb(lang: str, products: list[dict], currency: str) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    for p in products:
        if p.get("source") == "api":
            label = f"⚡ {p['name']} • {fmt_money(p['price'], currency)}"
        else:
            label = f"🟢 {p['name']} • {fmt_money(p['price'], currency)} • 📊 {p['stock']}"
        b.button(text=label, callback_data=BuyProduct(product_id=p["id"]))
    b.adjust(1)
    b.row(
        InlineKeyboardButton(text=t(lang, "btn_search_again"), callback_data=Menu(action="smart").pack()),
        InlineKeyboardButton(text=t(lang, "btn_browse_all"), callback_data=Menu(action="buy").pack()),
    )
    b.row(InlineKeyboardButton(text=t(lang, "btn_home"), callback_data=Menu(action="home").pack()))
    return b.as_markup()


def products_kb(lang: str, products: list[dict], currency: str) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    for p in products:
        stock = p["stock"]
        mark = "🟢" if stock > 0 else "🔴"
        if p.get("source") == "api":  # live from provider: no stock number, price already computed
            label = f"{mark} {p['name']} • {fmt_money(p['price'], currency)}" if stock > 0 else f"{mark} {p['name']}"
        else:
            label = f"{mark} {p['name']} • {fmt_money(p['price'], currency)} • 📊 {stock}"
        b.button(text=label, callback_data=BuyProduct(product_id=p["id"]))
    b.button(text=t(lang, "btn_back"), callback_data=Menu(action="buy"))
    b.adjust(1)
    return b.as_markup()


def masked_ips_kb(
    lang: str, product: dict, proxies: list[dict], page: int, total: int, page_size: int = 8
) -> InlineKeyboardMarkup:
    """Paginated masked IP selector for stock products."""
    pid = int(product["id"])
    b = InlineKeyboardBuilder()
    for x in proxies:
        b.button(
            text=f"🟢 {mask_ip(x['host'])} • #{x['id']}",
            callback_data=BuyProxy(product_id=pid, proxy_id=int(x["id"])),
        )
    if proxies:
        b.adjust(2)
    nav: list[InlineKeyboardButton] = []
    if page > 0:
        nav.append(InlineKeyboardButton(text=t(lang, "btn_prev"), callback_data=BuyProxyPage(product_id=pid, page=page - 1).pack()))
    if (page + 1) * page_size < total:
        nav.append(InlineKeyboardButton(text=t(lang, "btn_next"), callback_data=BuyProxyPage(product_id=pid, page=page + 1).pack()))
    if nav:
        b.row(*nav)
    b.row(InlineKeyboardButton(text=t(lang, "btn_auto_pick"), callback_data=BuyProxy(product_id=pid, proxy_id=0).pack()))
    b.row(
        InlineKeyboardButton(text=t(lang, "btn_back"), callback_data=BuyCountry(country=product["country"]).pack()),
        InlineKeyboardButton(text=t(lang, "btn_home"), callback_data=Menu(action="home").pack()),
    )
    return b.as_markup()


def confirm_kb(lang: str, product: dict, can_buy: bool, *, proxy_id: int = 0) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    if can_buy:
        max_price = int(product["price"]) if product.get("source") == "api" else 0
        b.button(
            text=t(lang, "btn_confirm"),
            callback_data=BuyConfirm(product_id=product["id"], max_price=max_price, proxy_id=proxy_id),
        )
    else:
        b.button(text=t(lang, "btn_add_funds"), callback_data=Menu(action="funds"))
    if product.get("source") != "api" and proxy_id:
        b.button(text=t(lang, "btn_back"), callback_data=BuyProduct(product_id=product["id"]))
    else:
        b.button(text=t(lang, "btn_back"), callback_data=BuyCountry(country=product["country"]))
    b.button(text=t(lang, "btn_home"), callback_data=Menu(action="home"))
    b.adjust(1, 2)
    return b.as_markup()


METHOD_BUTTONS = (
    ("bkash", "📲 bKash"),
    ("nagad", "📲 Nagad"),
    ("usdt", "💎 USDT (TRC20)"),
    ("usdt_bep20", "💎 USDT (BEP20 · BNB Smart Chain)"),
)


def methods_kb(lang: str, config=None) -> InlineKeyboardMarkup:
    """Payment method buttons; methods without a number/address in .env are hidden."""
    b = InlineKeyboardBuilder()
    for method, label in METHOD_BUTTONS:
        if config is None or config.payment_target(method):
            b.button(text=label, callback_data=DepMethod(method=method))
    b.button(text=t(lang, "btn_home"), callback_data=Menu(action="home"))
    b.adjust(1)
    return b.as_markup()
