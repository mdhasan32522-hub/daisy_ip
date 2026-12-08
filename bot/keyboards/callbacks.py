from aiogram.filters.callback_data import CallbackData


# ---------- user ----------
class Menu(CallbackData, prefix="m"):
    action: str  # home | buy | balance | funds | orders | support | lang | cancel


class BuyCountry(CallbackData, prefix="bc"):
    country: str


class BuyProduct(CallbackData, prefix="bp"):
    product_id: int


class BuyConfirm(CallbackData, prefix="bk"):
    product_id: int
    max_price: int = 0  # API products: the price (minor units) the customer saw and accepted
    proxy_id: int = 0  # Stock products: optional masked IP chosen by the customer


class BuyProxy(CallbackData, prefix="bx"):
    product_id: int
    proxy_id: int  # 0 = auto-pick best available


class BuyProxyPage(CallbackData, prefix="bp2"):
    product_id: int
    page: int


class SmartQuick(CallbackData, prefix="sq"):
    query: str  # short location query (<= 24 chars), e.g. "US CA" or "UK"


class DepMethod(CallbackData, prefix="dm"):
    method: str  # bkash | nagad | usdt | usdt_bep20


# ---------- admin ----------
class Adm(CallbackData, prefix="a"):
    action: str  # panel | add | products | upload | deposits | stats | broadcast | users | cancel


class AdmProduct(CallbackData, prefix="ap"):
    action: str  # view | toggle | price | duration | name | upload
    product_id: int


class AdmType(CallbackData, prefix="at"):
    ptype: str  # residential | datacenter


class AdmSource(CallbackData, prefix="as"):
    source: str  # stock | api


class DepAction(CallbackData, prefix="da"):
    action: str  # ok | no
    deposit_id: int


class UserAct(CallbackData, prefix="ua"):
    action: str  # ban | unban | add | sub
    tg_id: int


class Bcast(CallbackData, prefix="bb"):
    action: str  # send | cancel
