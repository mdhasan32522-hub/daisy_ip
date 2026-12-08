from aiogram.types import InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from bot.keyboards.callbacks import Adm, AdmProduct, AdmSource, AdmType, Bcast, DepAction, UserAct
from bot.utils import fmt_money


def admin_menu(*, maintenance: bool = False) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.button(text="➕ Add product", callback_data=Adm(action="add"))
    b.button(text="✏️ Manage products", callback_data=Adm(action="products"))
    b.button(text="📤 Upload stock", callback_data=Adm(action="upload"))
    b.button(text="🧹 Clean dead stock", callback_data=Adm(action="cleandead"))
    b.button(text="💳 Pending deposits", callback_data=Adm(action="deposits"))
    b.button(text="📋 Recent orders", callback_data=Adm(action="orders"))
    b.button(text="📊 Stats", callback_data=Adm(action="stats"))
    b.button(text="📣 Broadcast", callback_data=Adm(action="broadcast"))
    b.button(text="👤 Users (Ban / Bal)", callback_data=Adm(action="users"))
    b.button(text="💾 Backup DB", callback_data=Adm(action="backup"))
    b.button(text="💹 Markup %", callback_data=Adm(action="markup"))
    b.button(text="💵 Base cost", callback_data=Adm(action="basecost"))
    b.button(text="🏦 Provider balance", callback_data=Adm(action="provbal"))
    b.button(text="🔄 Sync provider", callback_data=Adm(action="provsync"))
    b.button(text="🔎 Raw price", callback_data=Adm(action="rawprice"))
    b.button(text="🤖 AI & Sync", callback_data=Adm(action="aictrl"))
    b.button(text="🛡️ Proxy Guard", callback_data=Adm(action="pguard"))
    b.button(text="🧪 API checker", callback_data=Adm(action="provchk"))
    b.button(
        text="🚧 Maint: ON" if maintenance else "🟢 Shop: LIVE",
        callback_data=Adm(action="maint"),
    )
    b.adjust(2, 2, 2, 2, 2, 2, 2, 2, 2, 1)
    return b.as_markup()


def proxy_guard_kb(mode: str) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.button(
        text=("✅ " if mode == "balanced" else "") + "🟢 Balanced (Fraud ≤20%)",
        callback_data=Adm(action="pg_balanced"),
    )
    b.button(
        text=("✅ " if mode == "low" else "") + "🟡 Low (Zero Local Leak)",
        callback_data=Adm(action="pg_low"),
    )
    b.button(
        text=("✅ " if mode == "strict" else "") + "🔒 Strict (100% Hoster)",
        callback_data=Adm(action="pg_strict"),
    )
    b.button(text="🧪 Test a Proxy", callback_data=Adm(action="pgtest"))
    b.button(text="⬅️ Admin panel", callback_data=Adm(action="panel"))
    b.adjust(1)
    return b.as_markup()


def ai_control_kb(ai_on: bool) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.button(
        text="🔴 Pause AI" if ai_on else "🟢 Enable AI",
        callback_data=Adm(action="aitoggle"),
    )
    b.button(text="🧪 Test AI Gateway", callback_data=Adm(action="aitest"))
    b.button(text="🔄 Run Sync Now", callback_data=Adm(action="provsync"))
    b.button(text="⬅️ Admin panel", callback_data=Adm(action="panel"))
    b.adjust(2, 1, 1)
    return b.as_markup()


def clean_dead_kb(count: int) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    if count > 0:
        b.button(text=f"🧹 Delete {count} dead proxies", callback_data=Adm(action="cleandead_go"))
    b.button(text="⬅️ Admin panel", callback_data=Adm(action="panel"))
    b.adjust(1)
    return b.as_markup()


def base_cost_kb(has_override: bool) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    if has_override:
        b.button(text="🔄 Reset to Auto Base Cost", callback_data=Adm(action="basecost_auto"))
    b.button(text="✖️ Cancel", callback_data=Adm(action="cancel"))
    b.adjust(1)
    return b.as_markup()


def source_kb() -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.button(text="📦 Stock (manual price)", callback_data=AdmSource(source="stock"))
    b.button(text="⚡ API (auto price)", callback_data=AdmSource(source="api"))
    b.button(text="✖️ Cancel", callback_data=Adm(action="cancel"))
    b.adjust(1)
    return b.as_markup()


def provider_add_kb() -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.button(text="➕ Add to Provider Lists", callback_data=Adm(action="provadd"))
    b.button(text="⬅️ Admin panel", callback_data=Adm(action="panel"))
    b.adjust(1)
    return b.as_markup()


def skip_kb() -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.button(text="⏭ Skip (any)", callback_data=Adm(action="skip"))
    b.button(text="✖️ Cancel", callback_data=Adm(action="cancel"))
    b.adjust(1)
    return b.as_markup()


def back_to_panel() -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.button(text="⬅️ Admin panel", callback_data=Adm(action="panel"))
    return b.as_markup()


def cancel_admin() -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.button(text="✖️ Cancel", callback_data=Adm(action="cancel"))
    return b.as_markup()


def type_kb() -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.button(text="🏠 Residential", callback_data=AdmType(ptype="residential"))
    b.button(text="🖥 Datacenter", callback_data=AdmType(ptype="datacenter"))
    b.button(text="✖️ Cancel", callback_data=Adm(action="cancel"))
    b.adjust(2, 1)
    return b.as_markup()


def products_list_kb(products: list[dict], action: str, currency: str) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    for p in products:
        mark = "🟢" if p["is_active"] else "🔴"
        if p.get("source") == "api":
            st = f" ({p['region']})" if p.get("region") else ""
            info = f"⚡API {p.get('duration_hours') or 24}h{st}"
        else:
            info = f"{fmt_money(p['price'], currency)} · 📊{p['stock']}"
        b.button(
            text=f"{mark} #{p['id']} {p['country']} · {p['name']} · {info}",
            callback_data=AdmProduct(action=action, product_id=p["id"]),
        )
    b.button(text="⬅️ Admin panel", callback_data=Adm(action="panel"))
    b.adjust(1)
    return b.as_markup()


def product_edit_kb(product: dict) -> InlineKeyboardMarkup:
    pid = product["id"]
    b = InlineKeyboardBuilder()
    b.button(
        text="🔴 Disable" if product["is_active"] else "🟢 Enable",
        callback_data=AdmProduct(action="toggle", product_id=pid),
    )
    b.button(text="🗑️ Delete", callback_data=AdmProduct(action="delete", product_id=pid))
    if product.get("source") == "api":
        b.button(text="📍 Edit state/region", callback_data=AdmProduct(action="region", product_id=pid))
        b.button(text="⏳ Edit hours", callback_data=AdmProduct(action="hours", product_id=pid))
        b.button(text="📝 Edit name", callback_data=AdmProduct(action="name", product_id=pid))
        b.button(text="🌍 Edit country", callback_data=AdmProduct(action="country", product_id=pid))
        b.button(text="⬅️ Products", callback_data=Adm(action="products"))
        b.adjust(2, 2, 2, 1)
        return b.as_markup()
    b.button(text="💵 Edit price", callback_data=AdmProduct(action="price", product_id=pid))
    b.button(text="⏳ Edit duration", callback_data=AdmProduct(action="duration", product_id=pid))
    b.button(text="📝 Edit name", callback_data=AdmProduct(action="name", product_id=pid))
    b.button(text="🌍 Edit country", callback_data=AdmProduct(action="country", product_id=pid))
    b.button(text="📤 Upload stock", callback_data=AdmProduct(action="upload", product_id=pid))
    b.button(text="⬅️ Products", callback_data=Adm(action="products"))
    b.adjust(2, 2, 2, 1, 1)
    return b.as_markup()


def product_delete_confirm_kb(product_id: int) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.button(text="✅ Yes, delete", callback_data=AdmProduct(action="delok", product_id=product_id))
    b.button(text="✖️ Cancel", callback_data=AdmProduct(action="view", product_id=product_id))
    b.adjust(2)
    return b.as_markup()


def deposit_kb(deposit_id: int) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.button(text="✅ Approve", callback_data=DepAction(action="ok", deposit_id=deposit_id))
    b.button(text="❌ Reject", callback_data=DepAction(action="no", deposit_id=deposit_id))
    b.adjust(2)
    return b.as_markup()


def user_card_kb(user: dict) -> InlineKeyboardMarkup:
    tg = user["tg_id"]
    b = InlineKeyboardBuilder()
    if user["is_banned"]:
        b.button(text="✅ Unban", callback_data=UserAct(action="unban", tg_id=tg))
    else:
        b.button(text="🚫 Ban", callback_data=UserAct(action="ban", tg_id=tg))
    b.button(text="➕ Add balance", callback_data=UserAct(action="add", tg_id=tg))
    b.button(text="➖ Remove balance", callback_data=UserAct(action="sub", tg_id=tg))
    b.button(text="⬅️ Admin panel", callback_data=Adm(action="panel"))
    b.adjust(1, 2, 1)
    return b.as_markup()


def broadcast_confirm_kb() -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.button(text="📣 Send now", callback_data=Bcast(action="send"))
    b.button(text="✖️ Cancel", callback_data=Bcast(action="cancel"))
    b.adjust(2)
    return b.as_markup()
