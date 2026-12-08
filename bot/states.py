from aiogram.fsm.state import State, StatesGroup


class DepositSG(StatesGroup):
    amount = State()
    trx = State()


class SmartFindSG(StatesGroup):
    query = State()


class AddProductSG(StatesGroup):
    name = State()
    country = State()
    ptype = State()
    duration = State()
    price = State()
    # API products (optional state/region code)
    region = State()


class MarkupSG(StatesGroup):
    value = State()


class BaseCostSG(StatesGroup):
    value = State()


class ProviderCheckSG(StatesGroup):
    link = State()
    key = State()


class ProxyGuardTestSG(StatesGroup):
    line = State()


class EditProductSG(StatesGroup):
    value = State()


class UploadSG(StatesGroup):
    data = State()


class RejectSG(StatesGroup):
    reason = State()


class BroadcastSG(StatesGroup):
    message = State()
    confirm = State()


class UserLookupSG(StatesGroup):
    query = State()


class BalanceSG(StatesGroup):
    amount = State()
