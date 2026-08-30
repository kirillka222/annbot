import os
from dataclasses import dataclass, field

from dotenv import load_dotenv

load_dotenv()


def _parse_admin_ids(raw: str) -> set[int]:
    return {int(p.strip()) for p in raw.split(",") if p.strip().isdigit()}


def _parse_channels(raw: str) -> list[dict]:
    channels = []
    if not raw:
        return channels
    for line in raw.split(","):
        line = line.strip()
        if not line:
            continue
        parts = line.split("|")
        if len(parts) == 3:
            channels.append({
                "id": parts[0].strip(),
                "name": parts[1].strip(),
                "url": parts[2].strip()
            })
    return channels


def _parse_sponsors(raw: str) -> list[dict]:
    """Парсит спонсоров из строки формата: channel_id|channel_name|channel_url"""
    sponsors = []
    if not raw:
        return sponsors
    for line in raw.split(","):
        line = line.strip()
        if not line:
            continue
        parts = line.split("|")
        if len(parts) == 3:
            sponsors.append({
                "id": parts[0].strip(),
                "name": parts[1].strip(),
                "url": parts[2].strip()
            })
    return sponsors


# ==========================================================================
# ПУТИ К ДАННЫМ
# ==========================================================================
# Модульные константы. Хостинги (например, bothost.ru) переживают перезапуск
# только для выделенной папки с данными и просят использовать:
#     DATA_DIR = os.getenv('DATA_DIR', '/app/data')
# Экспортируем их на уровне модуля, чтобы работал импорт вида
#     from config import config, DATA_DIR

DATA_DIR = os.getenv("DATA_DIR", "/app/data")


def _resolve_db_path() -> str:
    """Определяет путь к файлу базы данных.

    Логика (нужна для хостингов вроде bothost.ru, где переживает перезапуск
    только выделенная папка с данными):

    1. Если DB_PATH задан абсолютным путём (/app/data/crushok.db) - берём как есть.
    2. Иначе имя файла из DB_PATH кладём внутрь DATA_DIR
       (DATA_DIR по умолчанию = /app/data, если такая папка существует).
    3. Если DATA_DIR нет и создать не удалось - кладём файл РЯДОМ С КОДОМ.

    Пункт 3 важен: раньше возвращался относительный путь, и база бралась
    из текущей рабочей папки. Запуск из другого каталога (или второй копии
    бота) открывал ДРУГОЙ файл - данные выглядели то пропавшими, то
    вернувшимися. Теперь путь всегда абсолютный и не зависит от того,
    откуда запущен бот.

    Папка создаётся автоматически, так что вручную ничего готовить не нужно.
    """
    raw_path = os.getenv("DB_PATH", "crushok.db")

    # Абсолютный путь задан явно - ничего не выдумываем
    if os.path.isabs(raw_path):
        parent = os.path.dirname(raw_path)
        if parent:
            try:
                os.makedirs(parent, exist_ok=True)
            except OSError:
                pass
        return raw_path

    data_dir = DATA_DIR

    try:
        os.makedirs(data_dir, exist_ok=True)
        # Проверяем, что в папку реально можно писать
        if os.access(data_dir, os.W_OK):
            return os.path.join(data_dir, os.path.basename(raw_path))
    except OSError:
        pass

    # Локальный запуск или нет прав: кладём рядом с кодом, а не в текущую
    # папку — иначе файл базы зависит от того, откуда запустили бот
    project_dir = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(project_dir, os.path.basename(raw_path))


@dataclass
class Config:
    bot_token: str = os.getenv("BOT_TOKEN", "")
    admin_ids: set[int] = field(
        default_factory=lambda: _parse_admin_ids(os.getenv("ADMIN_IDS", ""))
    )
    data_dir: str = DATA_DIR
    db_path: str = _resolve_db_path()
    start_coins: int = int(os.getenv("START_COINS", "0"))
    view_cost: int = int(os.getenv("VIEW_COST", "1"))
    reveal_author_cost: int = int(os.getenv("REVEAL_AUTHOR_COST", "5"))
    search_delay_seconds: int = int(os.getenv("SEARCH_DELAY_SECONDS", "5"))
    mask_style: int = int(os.getenv("MASK_STYLE", "2"))

    channels: list[dict] = field(
        default_factory=lambda: _parse_channels(os.getenv("CHANNELS", ""))
    )

    ads_after_views: int = int(os.getenv("ADS_AFTER_VIEWS", "4"))

    # ===== РЕЖИМ ЗНАКОМСТВ (анкета с кружком) =====
    # Прогонять ли обязательную подписку перед показом ленты анкет.
    # False - лента знакомств полностью бесплатна и без ОП.
    dating_force_sub: bool = os.getenv("DATING_FORCE_SUB", "True").lower() == "true"

    # Минимальный и максимальный возраст в анкете
    min_age: int = int(os.getenv("MIN_AGE", "16"))
    max_age: int = int(os.getenv("MAX_AGE", "99"))

    # ===== ЛИМИТ АНКЕТ В СУТКИ =====
    # Сколько анкет можно посмотреть за день без премиума.
    daily_profile_limit: int = int(os.getenv("DAILY_PROFILE_LIMIT", "30"))

    # Контакт поддержки: показывается забаненным
    support_username: str = os.getenv("SUPPORT_USERNAME", "")

    # Снятие блокировки за звёзды. 0 - кнопку не показывать
    unban_price_stars: int = int(os.getenv("UNBAN_PRICE_STARS", "29"))

    # ===== ТОП НЕДЕЛИ =====
    # Место в топе - по лайкам за текущую неделю.
    # Призы победителям в днях премиума, 0 - без награды.
    top_prize_first: int = int(os.getenv("TOP_PRIZE_FIRST", "7"))
    top_prize_second: int = int(os.getenv("TOP_PRIZE_SECOND", "3"))
    top_prize_third: int = int(os.getenv("TOP_PRIZE_THIRD", "1"))

    # ===== БУСТ АНКЕТЫ =====
    # На это время анкета поднимается в начало ленты. Кто включил буст
    # позже - тот выше: включивший раньше сдвигается на вторую позицию.
    boost_minutes: int = int(os.getenv("BOOST_MINUTES", "30"))
    # Цена буста в Telegram Stars (для тех, у кого нет премиума)
    boost_price_stars: int = int(os.getenv("BOOST_PRICE_STARS", "29"))

    # ===== ПРЕМИУМ-ПОДПИСКА (покупается за Telegram Stars) =====
    premium_price_day: int = int(os.getenv("PREMIUM_PRICE_DAY", "29"))
    premium_price_week: int = int(os.getenv("PREMIUM_PRICE_WEEK", "99"))
    premium_price_month: int = int(os.getenv("PREMIUM_PRICE_MONTH", "249"))
    # Бессрочная подписка вместо годовой
    premium_price_lifetime: int = int(os.getenv("PREMIUM_PRICE_LIFETIME", "549"))

    # Проценты выгоды в подписи тарифа. 0 - не показывать.
    premium_discount_month: int = int(os.getenv("PREMIUM_DISCOUNT_MONTH", "70"))
    premium_discount_lifetime: int = int(os.getenv("PREMIUM_DISCOUNT_LIFETIME", "85"))

    # ===== МОДЕРАЦИЯ АНКЕТ =====
    # ВЫКЛЮЧЕНА. Анкета сразу становится активной и попадает в ленту.
    # Код модерации никуда не делся (dating_db + handlers/moderation.py):
    # чтобы включить обратно, поставьте MODERATION_ENABLED=True - анкеты
    # снова начнут уходить на проверку в /moderation.
    moderation_enabled: bool = os.getenv("MODERATION_ENABLED", "False").lower() == "true"

    # ===== ЗНАКОМСТВО НОВИЧКА =====
    # Две демо-анкеты приходят сами: сначала женская, потом мужская,
    # следом предложение создать свою. Значения в секундах.
    onboarding_first_delay: int = int(os.getenv("ONBOARDING_FIRST_DELAY", "5"))
    onboarding_second_delay: int = int(os.getenv("ONBOARDING_SECOND_DELAY", "7"))
    onboarding_cta_delay: int = int(os.getenv("ONBOARDING_CTA_DELAY", "5"))

    # Какие анкеты показывать новичку. Через запятую user_id — например
    # «123456789,987654321». Первым идёт первый в списке.
    # Пусто — берутся случайные: женская, затем мужская.
    onboarding_profiles: list[int] = field(
        default_factory=lambda: [
            int(x) for x in os.getenv("ONBOARDING_PROFILES", "").replace(" ", "").split(",")
            if x.strip().lstrip("-").isdigit()
        ]
    )

    # ===== ПРОВЕРКА ЛИЦА НА КРУЖКЕ =====
    # Кружок без лица (ладонь, потолок, стена) не пропускается в анкету.
    # Требует пакета opencv-python-headless; без него проверка молча
    # отключается и бот работает как раньше.
    face_check_enabled: bool = os.getenv("FACE_CHECK_ENABLED", "True").lower() == "true"
    # Сколько кадров смотреть и в скольких найти лицо, чтобы засчитать
    face_check_frames: int = int(os.getenv("FACE_CHECK_FRAMES", "8"))
    face_check_min_hits: int = int(os.getenv("FACE_CHECK_MIN_HITS", "1"))

    # ===== NSFW-ПРОВЕРКА КРУЖКА =====
    # Отдельно от проверки лица: та ищет лицо, эта — откровенный контент.
    # Требует пакета nudenet; без него проверка молча отключается.
    nsfw_check_enabled: bool = os.getenv("NSFW_CHECK_ENABLED", "True").lower() == "true"
    nsfw_check_frames: int = int(os.getenv("NSFW_CHECK_FRAMES", "6"))
    # Порог уверенности модели (0.0-1.0). Выше — меньше ложных банов,
    # но больше пропущенного. 0.75 — компромисс по умолчанию.
    nsfw_check_threshold: float = float(os.getenv("NSFW_CHECK_THRESHOLD", "0.75"))

    # Максимальная длина сообщения, которое уходит вместе с лайком
    message_max_length: int = int(os.getenv("MESSAGE_MAX_LENGTH", "100"))

    # Максимальная длина описания «о себе»
    bio_max_length: int = int(os.getenv("BIO_MAX_LENGTH", "50"))

    # Бесплатный премиум за выполнение всех заданий (выдаётся один раз)
    tasks_premium_days: int = int(os.getenv("TASKS_PREMIUM_DAYS", "3"))

    # Сколько раз показывать пояснение про лайки новичку
    # Сколько первых лайков сопровождать пояснением про симпатию.
    # Дальше бот молчит: подтверждение на каждый лайк засоряет ленту.
    like_hint_times: int = int(os.getenv("LIKE_HINT_TIMES", "1"))

    # Как часто напоминать о непросмотренных лайках, часов.
    # Общее напоминание вместо уведомления на каждый лайк. 0 - выключить.
    likes_digest_hours: int = int(os.getenv("LIKES_DIGEST_HOURS", "4"))

    # Зазывающие сообщения («там кое-что интересное», «Глянуть»).
    # teaser_hours - как часто звать одного человека, 0 - выключить.
    # teaser_inactive_hours - не трогать тех, кто заходил недавно.
    teaser_hours: int = int(os.getenv("TEASER_HOURS", "2"))
    teaser_inactive_hours: int = int(os.getenv("TEASER_INACTIVE_HOURS", "2"))

    # Длительность кружка в анкете, секунды.
    # Слишком короткие кружки (0-2 сек) выглядят как случайное нажатие
    # и портят ленту, поэтому есть нижний порог.
    min_circle_seconds: int = int(os.getenv("MIN_CIRCLE_SECONDS", "5"))
    max_circle_seconds: int = int(os.getenv("MAX_CIRCLE_SECONDS", "60"))

    # ===== СТАРЫЙ РЕЖИМ «ПРОСТО КРУЖКИ» =====
    # Платная лента кружков из прежней версии бота. По умолчанию выключена:
    # основной сценарий теперь - анкеты знакомств, а старая лента живёт на
    # накопленных file_id, часть которых может быть мёртвой.
    enable_circles_feed: bool = os.getenv("ENABLE_CIRCLES_FEED", "False").lower() == "true"

    # Фоновая рассылка «тебе прислали новый кружок» каждые 2 часа.
    circle_notifications: bool = os.getenv("CIRCLE_NOTIFICATIONS", "False").lower() == "true"
    force_subscription: bool = os.getenv("FORCE_SUBSCRIPTION", "True").lower() == "true"

    # ===== SUBGRAM (рекламная сеть) =====
    # Ключ бота из личного кабинета subgram.org / subgram.ru.
    # Если пусто - интеграция с SubGram отключена, реклама не показывается.
    subgram_api_key: str = os.getenv("SUBGRAM_API_KEY", "")

    # ===== FLYER (рекламная сеть, @FlyerServiceBot) =====
    # Ключ бота из @FlyerServiceBot ("FL-..."). Если пусто - интеграция
    # с Flyer отключена.
    flyer_api_key: str = os.getenv("FLYER_API_KEY", "")

    # ===== BOTOHUB (рекламная сеть, botohub.me) =====
    # Токен бота из личного кабинета botohub.me. Если пусто - интеграция
    # с BotoHub отключена.
    botohub_api_key: str = os.getenv("BOTOHUB_API_KEY", "")

    # ===== СПОНСОРЫ ДЛЯ ЗАДАНИЙ =====
    sponsors: list[dict] = field(
        default_factory=lambda: _parse_sponsors(os.getenv("SPONSORS", ""))
    )

    # ===== КАСТОМНЫЕ ПРЕМИУМ ЭМОДЗИ ДЛЯ КНОПОК =====
    icon_like: str = os.getenv("ICON_EMOJI_LIKE", "")
    icon_dislike: str = os.getenv("ICON_EMOJI_DISLIKE", "")
    icon_next: str = os.getenv("ICON_EMOJI_NEXT", "")
    icon_reveal: str = os.getenv("ICON_EMOJI_REVEAL", "")
    icon_more: str = os.getenv("ICON_EMOJI_MORE", "")
    icon_message: str = os.getenv("ICON_EMOJI_MESSAGE", "")

    # Премиум-эмодзи для кнопки «Отдохнуть» в главном меню
    icon_sleep: str = os.getenv("ICON_EMOJI_SLEEP", "")

    # Премиум-эмодзи для кнопки «Мои симпатии»
    icon_matches: str = os.getenv("ICON_EMOJI_MATCHES", "")

    # Премиум-эмодзи кнопок под анкетой: жалоба и «свернуть»
    icon_report: str = os.getenv("ICON_EMOJI_REPORT", "")
    icon_collapse: str = os.getenv("ICON_EMOJI_COLLAPSE", "")

    # Премиум-эмодзи перед описанием в анкете
    icon_bio: str = os.getenv("ICON_EMOJI_BIO", "")

    # Премиум-эмодзи заголовка экрана «Твоя анкета».
    # Отдельный ключ: ICON_EMOJI_ANKETA - это кнопка меню «Смотреть анкеты»,
    # а ICON_EMOJI_MY_ANKETA используется в профиле.
    icon_anketa_header: str = os.getenv("ICON_EMOJI_ANKETA_HEADER", "")

    # «Просмотрено анкет» в статистике анкеты
    icon_viewed: str = os.getenv("ICON_EMOJI_VIEWED", "")

    # Экран «Твоя анкета»: имя, строка «Ищешь», строка «Анкет сегодня»
    icon_anketa_name: str = os.getenv("ICON_EMOJI_ANKETA_NAME", "")
    icon_looking: str = os.getenv("ICON_EMOJI_LOOKING", "")
    icon_daily_limit: str = os.getenv("ICON_EMOJI_DAILY_LIMIT", "")

    # Кнопки под анкетой
    icon_faq: str = os.getenv("ICON_EMOJI_FAQ", "")
    icon_rules: str = os.getenv("ICON_EMOJI_RULES", "")
    icon_buy_premium: str = os.getenv("ICON_EMOJI_BUY_PREMIUM", "")
    icon_boost: str = os.getenv("ICON_EMOJI_BOOST", "")

    # Кнопки меню «Моя анкета»
    # «Анкета скрыта» и «Новых симпатий нет»
    icon_hidden: str = os.getenv("ICON_EMOJI_HIDDEN", "")
    icon_no_matches: str = os.getenv("ICON_EMOJI_NO_MATCHES", "")
    icon_empty_feed: str = os.getenv("ICON_EMOJI_EMPTY_FEED", "")

    # Заголовок «Взаимная симпатия!»
    icon_match_header: str = os.getenv("ICON_EMOJI_MATCH_HEADER", "")

    # Битва кружков: кубок, медали, счётчики
    icon_cup: str = os.getenv("ICON_EMOJI_CUP", "")
    icon_top: str = os.getenv("ICON_EMOJI_TOP", "")
    icon_place_1: str = os.getenv("ICON_EMOJI_PLACE_1", "")
    icon_place_2: str = os.getenv("ICON_EMOJI_PLACE_2", "")
    icon_place_3: str = os.getenv("ICON_EMOJI_PLACE_3", "")
    icon_champion: str = os.getenv("ICON_EMOJI_CHAMPION", "")
    icon_members: str = os.getenv("ICON_EMOJI_MEMBERS", "")
    icon_timer: str = os.getenv("ICON_EMOJI_TIMER", "")

    # Сердце в заголовке «Твоя анкета кому-то понравилась»
    icon_like_header: str = os.getenv("ICON_EMOJI_LIKE_HEADER", "")

    # «Тебя лайкнули» в разделе «Мои симпатии»
    icon_liked_you: str = os.getenv("ICON_EMOJI_LIKED_YOU", "")

    # Премиум-эмодзи в списке привилегий подписки
    icon_perk_unlimited: str = os.getenv("ICON_EMOJI_PERK_UNLIMITED", "")
    icon_perk_back: str = os.getenv("ICON_EMOJI_PERK_BACK", "")
    icon_perk_boost: str = os.getenv("ICON_EMOJI_PERK_BOOST", "")
    icon_perk_write: str = os.getenv("ICON_EMOJI_PERK_WRITE", "")
    icon_perk_nosub: str = os.getenv("ICON_EMOJI_PERK_NOSUB", "")
    icon_perk_badge: str = os.getenv("ICON_EMOJI_PERK_BADGE", "")

    # Заголовок мастера создания анкеты
    icon_wizard: str = os.getenv("ICON_EMOJI_WIZARD", "")

    icon_edit: str = os.getenv("ICON_EMOJI_EDIT", "")
    icon_hide: str = os.getenv("ICON_EMOJI_HIDE", "")

    # Имя на экране «Твой профиль» (/profile)
    icon_profile_name: str = os.getenv("ICON_EMOJI_PROFILE_NAME", "")

    # Премиум-эмодзи пола — ставятся перед именем в анкете.
    # Имена намеренно с суффиксом GENDER_: переменная ICON_EMOJI_MALE
    # уже занята другим разделом .env.
    icon_gender_male: str = os.getenv("ICON_EMOJI_GENDER_MALE", "")
    icon_gender_female: str = os.getenv("ICON_EMOJI_GENDER_FEMALE", "")
    icon_coin: str = os.getenv("ICON_EMOJI_COIN", "")
    icon_video: str = os.getenv("ICON_EMOJI_VIDEO", "")

    # Цвета кнопок
    button_color_like: str = os.getenv("BUTTON_COLOR_LIKE", "green")
    button_color_dislike: str = os.getenv("BUTTON_COLOR_DISLIKE", "red")
    button_color_next: str = os.getenv("BUTTON_COLOR_NEXT", "green")

    # ===== ЭМОДЗИ ДЛЯ МЕНЮ =====
    icon_video: str = os.getenv("ICON_EMOJI_VIDEO", "")
    icon_anketa: str = os.getenv("ICON_EMOJI_ANKETA", "")
    icon_profile: str = os.getenv("ICON_EMOJI_PROFILE", "")
    icon_upload: str = os.getenv("ICON_EMOJI_UPLOAD", "")
    icon_tasks: str = os.getenv("ICON_EMOJI_TASKS", "")
    icon_shop: str = os.getenv("ICON_EMOJI_SHOP", "")
    icon_record: str = os.getenv("ICON_EMOJI_RECORD", "")
    icon_fill: str = os.getenv("ICON_EMOJI_FILL", "")
    icon_back: str = os.getenv("ICON_EMOJI_BACK", "")

    # ===== ПРЕМИУМ ЭМОДЗИ ДЛЯ ПРОФИЛЯ (с ID) =====
    icon_emoji_profile: str = os.getenv("ICON_EMOJI_PROFILES", "")
    icon_emoji_user: str = os.getenv("ICON_EMOJI_USER", "")
    icon_emoji_upload: str = os.getenv("ICON_EMOJI_UPLOAD", "")
    icon_emoji_like: str = os.getenv("ICON_EMOJI_LIKE", "️")
    icon_emoji_dislike: str = os.getenv("ICON_EMOJI_DISLIKE", "")
    icon_emoji_balance: str = os.getenv("ICON_EMOJI_BALANCE", "")
    icon_emoji_author_views: str = os.getenv("ICON_EMOJI_AUTHOR_VIEWS", "")
    icon_emoji_circle_views: str = os.getenv("ICON_EMOJI_CIRCLE_VIEWS", "")
    icon_emoji_friends: str = os.getenv("ICON_EMOJI_FRIENDS", "")
    icon_emoji_admin: str = os.getenv("ICON_EMOJI_ADMIN", "")
    icon_emoji_next: str = os.getenv("ICON_EMOJI_NEXT", "⏭")
    icon_emoji_reveal: str = os.getenv("ICON_EMOJI_REVEAL", "")
    icon_emoji_more: str = os.getenv("ICON_EMOJI_MORE", "")

    # Приветственное меню
    icon_emoji_user_greeting: str = os.getenv("ICON_EMOJI_USER_GREETING", "")
    icon_emoji_arrow: str = os.getenv("ICON_EMOJI_ARROW", "👉")
    icon_emoji_welcome: str = os.getenv("ICON_EMOJI_WELCOME", "❤️")
    icon_emoji_coin: str = os.getenv("ICON_EMOJI_COIN", "💎")
    icon_emoji_link: str = os.getenv("ICON_EMOJI_LINK", "🔗")

    icon_emoji_sponsor: str = os.getenv("ICON_EMOJI_SPONSOR", "")

    # ===== ПРЕМИУМ ЭМОДЗИ ДЛЯ ПРОФИЛЯ =====
    icon_emoji_my_circles: str = os.getenv("ICON_EMOJI_MY_CIRCLES", "📹")
    icon_emoji_my_anketa: str = os.getenv("ICON_EMOJI_MY_ANKETA", "🎭")
    icon_emoji_buy_views: str = os.getenv("ICON_EMOJI_BUY_VIEWS", "⭐")
    icon_emoji_back_menu: str = "«"

    # ===== ПРЕМИУМ ЭМОДЗИ ДЛЯ МАГАЗИНА =====
    icon_emoji_shop: str = os.getenv("ICON_EMOJI_SHOP", "")
    icon_emoji_coin: str = os.getenv("ICON_EMOJI_COIN", "")
    icon_emoji_course: str = os.getenv("ICON_EMOJI_COURSE", "")
    icon_emoji_balance: str = os.getenv("ICON_EMOJI_BALANCE", "")
    icon_emoji_purchase: str = os.getenv("ICON_EMOJI_PURCHASE", "")

    icon_emoji_no_anketa: str = os.getenv("ICON_EMOJI_NO_ANKETA", "")
    icon_emoji_fill_anketa: str = os.getenv("ICON_EMOJI_FILL_ANKETA", "")

    # ===== ПРЕМИУМ ЭМОДЗИ ДЛЯ АНКЕТ =====
    icon_emoji_desc: str = os.getenv("ICON_EMOJI_DESC", "")
    icon_emoji_price: str = os.getenv("ICON_EMOJI_PRICE", "")
    icon_emoji_bought: str = os.getenv("ICON_EMOJI_BOUGHT", "")
    icon_emoji_circles_author: str = os.getenv("ICON_EMOJI_CIRCLES_AUTHOR", "")
    icon_emoji_male: str = os.getenv("ICON_EMOJI_MALE", "")
    icon_emoji_info: str = os.getenv("ICON_EMOJI_INFO", "")
    icon_emoji_buy: str = os.getenv("ICON_EMOJI_BUY", "")

    icon_emoji_circle_video: str = os.getenv("ICON_EMOJI_CIRCLE_VIDEO", "📹")  # <-- ДОБАВИТЬ ЭТУ СТРОКУ
    icon_emoji_calendar: str = os.getenv("ICON_EMOJI_CALENDAR", "📅")  # <-- ДОБАВИТЬ
    icon_emoji_delete: str = os.getenv("ICON_EMOJI_DELETE", "🗑")  # <-- ДОБАВИТЬ
    #icon_emoji_circle_views_count: str = os.getenv("ICON_EMOJI_CIRCLE_VIEWS_COUNT", "👀")

    icon_emoji_contact: str = os.getenv("ICON_EMOJI_CONTACT", "👤")
    icon_emoji_contact_coin: str = os.getenv("ICON_EMOJI_CONTACT_COIN", "💰")
    unlock_circles_cost: int = int(os.getenv("UNLOCK_CIRCLES_COST", "40"))

    # Уведомления посмотреть кружок
    icon_emoji_notification: str = os.getenv("ICON_EMOJI_NOTIFICATION", "📩")

    # ===== ОБЯЗАТЕЛЬНАЯ ПОДПИСКА (ОП) =====
    # Сколько кружков новый пользователь смотрит БЕСПЛАТНО до первого показа ОП.
    # 2 = ОП всплывёт при попытке посмотреть 3-й кружок.
    # (ADS_AFTER_VIEWS оставлен как запасной вариант для совместимости со старым .env)
    force_sub_after_views: int = int(
        os.getenv("FORCE_SUB_AFTER_VIEWS", os.getenv("ADS_AFTER_VIEWS", "2"))
    )

    # Сколько часов не трогаем пользователя после того, как он прошёл проверку
    # подписки. По истечении таймаута ОП всплывает снова.
    force_sub_cooldown_hours: int = int(os.getenv("FORCE_SUB_COOLDOWN_HOURS", "24"))

    # Страховка от "залипшей" блокировки: если пользователь висит в состоянии
    # "показана ОП" дольше указанного времени (бот перезапускали, сеть отвалилась
    # и т.п.) - блокировка снимается автоматически.
    gate_pending_ttl_minutes: int = int(os.getenv("GATE_PENDING_TTL_MINUTES", "180"))

    # Как часто (в секундах) повторно напоминать заблокированному пользователю
    # о том, что нужно подписаться, если он продолжает жать кнопки.
    gate_hint_cooldown_seconds: int = int(os.getenv("GATE_HINT_COOLDOWN_SECONDS", "20"))

    # ===== НАГРАДА ЗА ЛАЙК =====
    # 0 = за лайк кружка монеты НЕ начисляются (значение по умолчанию).
    like_reward: int = int(os.getenv("LIKE_REWARD", "0"))

    # Слать ли владельцу уведомление о новом лайке (без монет).
    like_notify: bool = os.getenv("LIKE_NOTIFY", "True").lower() == "true"

    # ===== АДМИНКА =====
    # Сколько кружков показывать на одной странице в /circles
    admin_circles_per_page: int = int(os.getenv("ADMIN_CIRCLES_PER_PAGE", "5"))


config = Config()


# Путь к файлу базы после всех подстановок. Экспортируется отдельно, чтобы
# работали импорты вида `from config import DB_PATH`.
DB_PATH = config.db_path