from aiogram.types import KeyboardButton, ReplyKeyboardMarkup, ReplyKeyboardRemove

from config import config


def _create_btn(text: str, emoji_id: str = None, style: str = None) -> KeyboardButton:
    """Создает кнопку с премиум эмодзи и стилем."""
    btn = KeyboardButton(text=text)
    if emoji_id:
        btn.icon_custom_emoji_id = emoji_id
    if style:
        btn.style = style  # "primary", "success", "danger"
    return btn


# ==========================================================================
# ТЕКСТЫ КНОПОК (используются и в клавиатурах, и в фильтрах хендлеров)
# ==========================================================================

# В подписях главного меню обычных эмодзи нет: слева от текста стоит
# премиум-эмодзи (icon_custom_emoji_id), и обычный давал бы дубль.
BTN_SEARCH = "Смотреть анкеты"
BTN_INCOMING = "Меня оценили"
BTN_MY_ANKETA = "Моя анкета"
BTN_MATCHES = "Взаимные симпатии"
BTN_SLEEP = "Отдохнуть"   # осталось для совместимости, из меню убрано
BTN_TOP = "Топ"
BTN_CIRCLES = "🎥 Смотреть кружки"
BTN_TASKS = "Задания"
BTN_PREMIUM = "Премиум"
BTN_SHOP = BTN_PREMIUM  # старое имя оставлено для совместимости
BTN_BACK = "« Назад в меню"

BTN_LIKE = "❤️"
BTN_DISLIKE = "👎"
BTN_SLEEP_SHORT = "💤"
BTN_REPORT = "⚠️"
BTN_GIFT = "🎁"

# Подписи без обычных эмодзи: слева ставится премиум-эмодзи, и обычный
# давал бы дубль.
BTN_EDIT_ANKETA = "Изменить анкету"
BTN_NEW_CIRCLE = "Перезаписать кружок"
BTN_NEW_MEDIA = "Заменить фото или кружок"
BTN_HIDE = "Скрыть анкету"
BTN_SHOW = "👀 Снова показывать анкету"

BTN_MALE = "👨 Я парень"
BTN_FEMALE = "👩 Я девушка"
BTN_LOOK_MALE = "👨 Парней"
BTN_LOOK_FEMALE = "👩 Девушек"
BTN_LOOK_ANY = "🤝 Всех"

BTN_SKIP = "⏭ Пропустить"
BTN_CONFIRM_YES = "✅ Всё верно"
BTN_CONFIRM_REDO = "🔄 Заполнить заново"
BTN_CONFIRM_VIDEO_REDO = "🎥 Заменить кружок"
BTN_CONFIRM_MEDIA_REDO = "🔄 Заменить вложение"
BTN_CONFIRM_MEDIA_REDO_LEGACY = "🔄 Заменить фото или кружок"


# ==========================================================================
# ГЛАВНОЕ МЕНЮ
# ==========================================================================

MAIN_MENU = ReplyKeyboardMarkup(
    keyboard=[
        [_create_btn(BTN_SEARCH, config.icon_anketa, "success")],
        [
            _create_btn(BTN_INCOMING, config.icon_liked_you),
            _create_btn(BTN_MATCHES, config.icon_matches),
        ],
        [
            _create_btn(BTN_MY_ANKETA, config.icon_profile),
            _create_btn(BTN_TOP, config.icon_top),
        ],
        [
            _create_btn(BTN_TASKS, config.icon_tasks),
            _create_btn(BTN_PREMIUM, config.icon_shop),
        ],
    ],
    resize_keyboard=True,
)

# Меню при выключенной («спящей») анкете
SLEEP_MENU = ReplyKeyboardMarkup(
    keyboard=[
        [_create_btn(BTN_SHOW, None, "success")],
        [_create_btn(BTN_MY_ANKETA)],
    ],
    resize_keyboard=True,
)


# ==========================================================================
# ПРОСМОТР ЛЕНТЫ
# ==========================================================================
# Действия под анкетой (❤️ 👎 💤 ⚠️) теперь inline-кнопки прямо под карточкой —
# см. _feed_kb() в handlers/dating.py. Отдельная reply-клавиатура для ленты
# больше не нужна: во время просмотра внизу остаётся обычное главное меню,
# а поле ввода свободно для сообщения, которое уйдёт вместе с лайком.


# ==========================================================================
# АНКЕТА
# ==========================================================================

GENDER_MENU = ReplyKeyboardMarkup(
    keyboard=[[_create_btn(BTN_MALE), _create_btn(BTN_FEMALE)]],
    resize_keyboard=True,
)

LOOKING_FOR_MENU = ReplyKeyboardMarkup(
    keyboard=[
        [_create_btn(BTN_LOOK_MALE), _create_btn(BTN_LOOK_FEMALE)],
        [_create_btn(BTN_LOOK_ANY)],
    ],
    resize_keyboard=True,
)

SKIP_MENU = ReplyKeyboardMarkup(
    keyboard=[[_create_btn(BTN_SKIP)]],
    resize_keyboard=True,
)

CONFIRM_MENU = ReplyKeyboardMarkup(
    keyboard=[
        [_create_btn(BTN_CONFIRM_YES, None, "success")],
        [_create_btn(BTN_CONFIRM_MEDIA_REDO)],
        [_create_btn(BTN_CONFIRM_REDO)],
    ],
    resize_keyboard=True,
)

MY_ANKETA_MENU = ReplyKeyboardMarkup(
    keyboard=[
        [_create_btn(BTN_EDIT_ANKETA, config.icon_edit), _create_btn(BTN_HIDE, config.icon_hide)],
        [_create_btn(BTN_BACK)],
    ],
    resize_keyboard=True,
)

# Клавиатура во время записи кружка — только «назад»
RECORD_MENU = ReplyKeyboardMarkup(
    keyboard=[[_create_btn(BTN_BACK)]],
    resize_keyboard=True,
)

REMOVE_MENU = ReplyKeyboardRemove()

# Оставлено для обратной совместимости со старым кодом (handlers/profile.py)
UPLOAD_MENU = ReplyKeyboardMarkup(
    keyboard=[
        [_create_btn("Записать кружок", config.icon_record)],
        [_create_btn(BTN_BACK)],
    ],
    resize_keyboard=True,
)
