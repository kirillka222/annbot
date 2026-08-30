"""
video_notes.py — работа с «настоящими» кружками (video note).

ГЛАВНОЕ ПРАВИЛО
---------------
Кружок остаётся кружком (круглый, без чёрных/белых полей) только если
file_id получен из настоящего video_note и отправлен методом sendVideoNote.
Если то же самое видео отправить через sendVideo — Telegram покажет обычный
прямоугольный плеер.

Поэтому в анкету принимается ТОЛЬКО video note:
  * записанный прямо в чате (иконка микрофона → камера);
  * либо пересланный из другого чата.

Обычные видео из галереи, файлы, GIF и фото отклоняются на входе — никакой
конвертации нет намеренно: любой другой источник рано или поздно даёт
прямоугольную картинку в ленте.
"""

import asyncio
import logging
import os
import shutil
import tempfile

from aiogram import Bot
from aiogram.types import Message

from config import config

# OpenCV нужен только для проверки лица. Если пакета нет, бот работает
# как раньше — просто без проверки, а не падает при запуске.
try:
    import cv2

    # В PyPI есть пустышка с именем «cv2» — она ставится по `pip install cv2`
    # и импортируется, но ничего не умеет. Проверяем, что перед нами
    # настоящий OpenCV, иначе на каждом кружке ловили бы AttributeError.
    if not hasattr(cv2, "CascadeClassifier"):
        raise ImportError(
            "установлен неправильный пакет cv2. Выполните:\n"
            "  pip uninstall -y cv2\n"
            "  pip install opencv-python-headless"
        )

    _CV2_ERROR = None
except Exception as e:  # pragma: no cover - зависит от окружения
    cv2 = None
    _CV2_ERROR = e

logger = logging.getLogger(__name__)


def is_circle(message: Message) -> bool:
    """True, если в сообщении именно кружок (video note).

    Работает одинаково и для только что записанного кружка, и для
    пересланного: Telegram в обоих случаях кладёт его в message.video_note.
    """
    return message.video_note is not None


def extract_note_id(message: Message) -> str | None:
    """Достаёт file_id кружка из сообщения, если это действительно кружок."""
    if message.video_note:
        return message.video_note.file_id
    return None


async def send_circle(bot: Bot, chat_id: int, file_id: str, **kwargs):
    """Отправляет кружок именно как video note.

    Единая точка отправки: если где-то в коде понадобится показать кружок,
    вызывается эта функция, а не send_video / send_document. Так исключается
    ситуация, когда кружок «превращается» в обычное видео с полями.
    """
    return await bot.send_video_note(chat_id, file_id, **kwargs)


# ==========================================================================
# ПРОВЕРКА ЛИЦА НА КРУЖКЕ
# ==========================================================================
#
# Зачем: половина «анкет» — ладонь, потолок или стена. Такие кружки
# бесполезны в ленте, а модерировать их вручную дорого.
#
# Как: из видео берём несколько кадров и ищем лицо каскадом Хаара — он
# идёт в комплекте с OpenCV, работает на CPU за доли секунды и не требует
# ни интернета, ни ключей. Ищем и анфас, и профиль: в кружке люди часто
# сняты вполоборота.
#
# ВАЖНО: проверка отклоняет кружок, но НЕ банит. Детектор ошибается на
# тёмных кадрах, в очках и масках, при сильном контровом свете. Отказ с
# просьбой переснять — цена ошибки маленькая, бан — большая.

_CASCADES: list = []


def face_check_available() -> bool:
    """Можно ли проверять лица в этом окружении."""
    return cv2 is not None


def _load_cascades() -> list:
    """Загружает каскады один раз и держит в памяти."""
    global _CASCADES

    if _CASCADES or cv2 is None:
        return _CASCADES

    for name in ("haarcascade_frontalface_default.xml",
                 "haarcascade_profileface.xml"):
        path = os.path.join(cv2.data.haarcascades, name)
        cascade = cv2.CascadeClassifier(path)
        if not cascade.empty():
            _CASCADES.append(cascade)
        else:
            logger.warning("Каскад %s не загрузился", name)

    return _CASCADES


def _detect_in_file(path: str, frames: int, min_hits: int) -> bool | None:
    """Ищет лицо в кадрах видео. None — проверить не удалось.

    Кадры берём равномерно по всей длине: человек может отвернуться в
    начале или в конце, но вряд ли за весь кружок ни разу не покажет лицо.
    """
    cascades = _load_cascades()
    if not cascades:
        return None

    capture = cv2.VideoCapture(path)
    if not capture.isOpened():
        return None

    try:
        total = int(capture.get(cv2.CAP_PROP_FRAME_COUNT)) or 0
        if total <= 0:
            return None

        step = max(1, total // frames)
        hits = 0

        for index in range(0, total, step):
            capture.set(cv2.CAP_PROP_POS_FRAMES, index)
            ok, frame = capture.read()
            if not ok:
                continue

            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            # Выравниваем гистограмму: кружки часто сняты в контровом свете
            gray = cv2.equalizeHist(gray)

            for cascade in cascades:
                found = cascade.detectMultiScale(
                    gray, scaleFactor=1.1, minNeighbors=5, minSize=(60, 60)
                )
                if len(found):
                    hits += 1
                    break

            if hits >= min_hits:
                return True

        return False
    finally:
        capture.release()


async def has_face(bot: Bot, file_id: str) -> bool | None:
    """Есть ли лицо на кружке. None — проверка невозможна.

    None означает «не смогли проверить» (нет OpenCV, не скачалось видео,
    битый файл) — в этом случае кружок пропускаем: лучше пропустить
    сомнительный, чем заблокировать всем возможность создать анкету.
    """
    if not config.face_check_enabled:
        return None

    if cv2 is None:
        logger.warning(
            "Проверка лица пропущена: не установлен opencv-python-headless (%s)",
            _CV2_ERROR,
        )
        return None

    tmp_dir = tempfile.mkdtemp(prefix="face_")
    path = os.path.join(tmp_dir, "note.mp4")

    try:
        await bot.download(file_id, destination=path)

        # Распознавание блокирующее — уводим в поток, чтобы не морозить бота
        return await asyncio.to_thread(
            _detect_in_file,
            path,
            config.face_check_frames,
            config.face_check_min_hits,
        )
    except Exception as e:
        logger.warning("Не удалось проверить лицо на кружке: %s", e)
        return None
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)