from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from bot.i18n import t
from bot.keyboards.callbacks import BuyConfirm, BuyCountry, BuyProduct, DepMethod, Menu
from bot.utils import fmt_money


def main_menu(lang: str) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.button(text=t(lang, "btn_buy"), callback_data=Menu(action="buy"))
    b.button(text=t(lang, "btn_balance"), callback_data=Menu(action="balance"))
    b.button(text=t(lang, "btn_add_funds"), callback_data=Menu(action="funds"))
    b.button(text=t(lang, "btn_orders"), callback_data=Menu(action="orders"))
    b.button(text=t(lang, "btn_support"), callback_data=Menu(action="support"))
    b.button(text=t(lang, "btn_lang"), callback_data=Menu(action="lang"))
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


def countries_kb(lang: str, countries: list[str]) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    for c in countries:
        b.button(text=f"🌍 {c}", callback_data=BuyCountry(country=c))
    b.adjust(2)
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


def confirm_kb(lang: str, product: dict, can_buy: bool) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    if can_buy:
        max_price = int(product["price"]) if product.get("source") == "api" else 0
        b.button(text=t(lang, "btn_confirm"), callback_data=BuyConfirm(product_id=product["id"], max_price=max_price))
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
