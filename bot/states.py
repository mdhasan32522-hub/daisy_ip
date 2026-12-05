from aiogram.fsm.state import State, StatesGroup


class DepositSG(StatesGroup):
    amount = State()
    trx = State()


class AddProductSG(StatesGroup):
    name = State()
    country = State()
    ptype = State()
    duration = State()
    price = State()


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
