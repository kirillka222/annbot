"""
nsfw_check.py — локальная проверка кружка на откровенный контент.

Использует NudeNet (ONNX-модель, работает на CPU без интернета). Отдельно
от проверки лица (video_notes.py): та ищет лицо, эта — наготу. Кружок может
без проблем не пройти обе, одну или ни одной проверки.

Установка (нужно один раз на сервере, где крутится бот):

    pip install nudenet --break-system-packages

Первый запуск скачает веса модели (~80 МБ) в кэш `~/.NudeNet` — это
происходит один раз, дальше модель просто загружается с диска.

Если nudenet не установлен, проверка молча выключается: бот продолжает
работать, просто без автоматического отсева. Это НАМЕРЕННО fail-open —
лучше пропустить сомнительный кружок, чем закрыть всем создание анкеты
из-за отсутствующего пакета.

Философия порогов, как и в video_notes.py: автомат должен банить только
при высокой уверенности. Модели ошибаются на смуглой коже, спортивной
одежде, крупных планах лица. Ложный бан живого человека дороже, чем один
пропущенный кружок, который поймает жалоба.
"""

import asyncio
import logging
import os
import shutil
import tempfile

from aiogram import Bot

from config import config

logger = logging.getLogger(__name__)

try:
    from nudenet import NudeDetector

    _NUDENET_ERROR = None
except Exception as e:  # pragma: no cover - зависит от окружения
    NudeDetector = None
    _NUDENET_ERROR = e

# Модель грузится один раз и держится в памяти — инициализация не мгновенная
_DETECTOR = None

# Классы NudeNet, которые считаем откровенным контентом. Список НЕ включает
# «прикрытую» грудь/ягодицы и открытый живот — это бельё и купальники,
# банить за них нельзя.
EXPLICIT_LABELS = {
    "FEMALE_GENITALIA_EXPOSED",
    "MALE_GENITALIA_EXPOSED",
    "FEMALE_BREAST_EXPOSED",
    "BUTTOCKS_EXPOSED",
    "ANUS_EXPOSED",
}


def nsfw_check_available() -> bool:
    """Можно ли проверять кружки в этом окружении."""
    return NudeDetector is not None


def _get_detector():
    """Ленивая загрузка модели — при импорте модуля, а не при старте бота."""
    global _DETECTOR
    if _DETECTOR is None and NudeDetector is not None:
        _DETECTOR = NudeDetector()
    return _DETECTOR


def _extract_frames(path: str, count: int) -> list[str]:
    """Достаёт `count` кадров из видео как временные jpg-файлы.

    Кадры берём равномерно по всей длине — как и в проверке лица: человек
    может оголиться на секунду в середине ролика, а не только в начале.
    """
    import cv2  # тот же opencv-python-headless, что и для лица

    capture = cv2.VideoCapture(path)
    if not capture.isOpened():
        return []

    frame_paths = []
    try:
        total = int(capture.get(cv2.CAP_PROP_FRAME_COUNT)) or 0
        if total <= 0:
            return []

        step = max(1, total // count)
        frame_dir = os.path.dirname(path)

        for i, index in enumerate(range(0, total, step)):
            if i >= count:
                break
            capture.set(cv2.CAP_PROP_POS_FRAMES, index)
            ok, frame = capture.read()
            if not ok:
                continue

            frame_path = os.path.join(frame_dir, f"frame_{i}.jpg")
            cv2.imwrite(frame_path, frame)
            frame_paths.append(frame_path)

        return frame_paths
    finally:
        capture.release()


def _detect_in_file(path: str, frames: int, threshold: float, photo: bool) -> bool | None:
    """Проверяет фото или кадры из кружка. None — проверить не удалось."""
    detector = _get_detector()
    if detector is None:
        return None

    images = [path] if photo else _extract_frames(path, frames)
    checked = False
    for image in images:
        try:
            results = detector.detect(image)
        except Exception as exc:
            logger.debug("NudeNet не смог обработать изображение: %s", exc)
            continue
        checked = True
        if any(
            item.get("class") in EXPLICIT_LABELS and item.get("score", 0.0) >= threshold
            for item in results
        ):
            return True

    return False if checked else None


async def has_explicit_content(bot: Bot, file_id: str, *, photo: bool = False) -> bool | None:
    """Есть ли на фото или кружке откровенный контент. None — проверка невозможна.

    None означает «не смогли проверить» (нет nudenet, не скачалось видео,
    битый файл) — в этом случае кружок пропускаем, как и в video_notes.py:
    отказывать всем из-за сбоя одной проверки нельзя.
    """
    if not config.nsfw_check_enabled:
        return None

    if NudeDetector is None:
        logger.warning(
            "NSFW-проверка пропущена: пакет nudenet не установлен (%s). "
            "Установите: pip install nudenet --break-system-packages",
            _NUDENET_ERROR,
        )
        return None

    tmp_dir = tempfile.mkdtemp(prefix="nsfw_")
    path = os.path.join(tmp_dir, "photo.jpg" if photo else "note.mp4")

    try:
        await bot.download(file_id, destination=path)

        # Распознавание блокирующее — уводим в поток, чтобы не морозить бота
        return await asyncio.to_thread(
            _detect_in_file,
            path,
            config.nsfw_check_frames,
            config.nsfw_check_threshold,
            photo,
        )
    except Exception as e:
        logger.warning("Не удалось проверить медиа анкеты на NSFW: %s", e)
        return None
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)