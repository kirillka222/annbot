from aiogram.fsm.state import State, StatesGroup


class UploadStates(StatesGroup):
    """Загрузка дополнительного кружка (старый режим «Кружки»)."""
    waiting_video = State()


class AnketaStates(StatesGroup):
    """Мастер создания анкеты знакомств (аналог «Дайвинчика»).

    Отличие от классического Дайвинчика: последним шагом пользователь не
    присылает фото, а ЗАПИСЫВАЕТ КРУЖОК — он и становится «лицом» анкеты.
    """
    waiting_name = State()
    waiting_age = State()
    waiting_gender = State()
    waiting_looking_for = State()
    waiting_bio = State()
    waiting_media = State()
    waiting_confirm = State()


class EditStates(StatesGroup):
    """Точечное редактирование уже существующей анкеты."""
    name = State()
    age = State()
    bio = State()
    media = State()
    media_confirm = State()


class BrowseStates(StatesGroup):
    """Просмотр ленты анкет.

    В data хранится:
      target_id — чья анкета сейчас на экране;
      mode      — 'feed' (обычная лента) или 'incoming' (ответ на входящий лайк).
    """
    viewing = State()
    complaint = State()


class ManagedBrowseStates(StatesGroup):
    viewing = State()


class ManagedDeleteStates(StatesGroup):
    confirming = State()
