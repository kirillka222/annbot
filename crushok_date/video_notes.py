"""Работа с настоящими Telegram video_note. В ленту попадает только file_id
полученного от Telegram кружка; обычные видео не конвертируются."""

import asyncio
import logging
import os
import shutil
import tempfile
import threading
from pathlib import Path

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
    if not hasattr(cv2, "FaceDetectorYN"):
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
# ПРОВЕРКА ЛИЦА В АНКЕТЕ
# ==========================================================================

# YuNet из OpenCV Zoo. Лицензия модели хранится рядом с ONNX-файлом.
_MODEL = Path(__file__).resolve().parent / "media" / "face_check" / "face_detection_yunet_2023mar.onnx"
_DETECTORS = threading.local()


def face_check_available() -> bool:
    """Можно ли проверять лица в этом окружении."""
    return cv2 is not None and _MODEL.is_file()


def _get_detector():
    detector = getattr(_DETECTORS, "yunet", None)
    if detector is None:
        # Размер входа меняется на каждом кадре, поэтому модель принадлежит потоку.
        detector = cv2.FaceDetectorYN.create(str(_MODEL), "", (320, 320), 0.60)
        _DETECTORS.yunet = detector
    return detector


def _frame_has_face(frame, detector) -> bool:
    height, width = frame.shape[:2]
    longest = max(width, height)
    first_size = min(640, longest)
    # Мелкие лица лучше видны на большем кадре, крупные планы — на меньшем.
    sizes = (first_size, 320) if first_size > 320 else (first_size,)
    for size in sizes:
        dimensions = (max(1, round(width * size / longest)), max(1, round(height * size / longest)))
        resized = frame if size == longest else cv2.resize(frame, dimensions, interpolation=cv2.INTER_AREA)
        detector.setInputSize(dimensions)
        _, faces = detector.detect(resized)
        if faces is not None and len(faces) > 0:
            return True
    return False


def _detect_in_file(path: str, frames: int, min_hits: int, photo: bool) -> bool | None:
    """Ищет лицо в кадрах видео. None — проверить не удалось.

    Кадры берём равномерно по всей длине: человек может отвернуться в
    начале или в конце, но вряд ли за весь кружок ни разу не покажет лицо.
    """
    detector = _get_detector()
    if photo:
        image = cv2.imread(path)
        return _frame_has_face(image, detector) if image is not None else None

    capture = cv2.VideoCapture(path)
    try:
        if not capture.isOpened():
            return None
        total = int(capture.get(cv2.CAP_PROP_FRAME_COUNT)) or 0
        if total <= 0:
            return None

        count = min(max(1, frames), total)
        min_hits = min(max(1, min_hits), count)
        decoded = 0
        hits = 0

        for sample in range(count):
            index = (2 * sample + 1) * total // (2 * count)
            capture.set(cv2.CAP_PROP_POS_FRAMES, index)
            ok, frame = capture.read()
            if not ok or frame is None:
                continue
            decoded += 1

            if _frame_has_face(frame, detector):
                hits += 1

            if hits >= min_hits:
                return True

        return False if decoded else None
    finally:
        capture.release()


async def has_face(bot: Bot, file_id: str, *, photo: bool = False) -> bool | None:
    """Ищет лицо на фото, видео или кружке. None — проверка недоступна."""
    if not config.face_check_enabled:
        return None

    if cv2 is None:
        logger.warning(
            "Проверка лица пропущена: не установлен opencv-python-headless (%s)",
            _CV2_ERROR,
        )
        return None
    if not _MODEL.is_file():
        logger.warning("Проверка лица пропущена: файл модели YuNet не найден")
        return None

    tmp_dir = tempfile.mkdtemp(prefix="face_")
    path = os.path.join(tmp_dir, "photo.jpg" if photo else "note.mp4")

    try:
        await bot.download(file_id, destination=path)

        # Распознавание блокирующее — уводим в поток, чтобы не морозить бота
        return await asyncio.to_thread(
            _detect_in_file,
            path,
            config.face_check_frames,
            config.face_check_min_hits,
            photo,
        )
    except Exception as e:
        logger.warning("Не удалось проверить лицо в анкете: %s", e)
        return None
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
