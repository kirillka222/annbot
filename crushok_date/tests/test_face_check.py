from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from handlers import dating


class MediaFaceCheckTests(IsolatedAsyncioTestCase):
    async def test_face_check_miss_allows_confirmation(self):
        for media in ({"photo": True}, {"video": True}, {}):
            with self.subTest(media=media):
                status = SimpleNamespace(delete=AsyncMock())
                message = SimpleNamespace(answer=AsyncMock(return_value=status))
                with (
                    patch.object(dating.config, "face_check_enabled", True),
                    patch.object(dating.video_notes, "face_check_available", return_value=True),
                    patch.object(dating.video_notes, "has_face", AsyncMock(return_value=False)),
                    patch.object(dating.nsfw_check, "nsfw_check_available", return_value=False),
                ):
                    self.assertTrue(await dating.media_content_ok(message, object(), "attachment", **media))
                    message.answer.assert_awaited_with(dating.FACE_CHECK_HINT)
                    status.delete.assert_awaited_once()

    async def test_explicit_content_still_blocks_confirmation(self):
        status = SimpleNamespace(delete=AsyncMock())
        message = SimpleNamespace(answer=AsyncMock(return_value=status))
        with (
            patch.object(dating.config, "nsfw_check_enabled", True),
            patch.object(dating.nsfw_check, "nsfw_check_available", return_value=True),
            patch.object(dating.nsfw_check, "has_explicit_content", AsyncMock(return_value=True)),
            patch.object(dating.video_notes, "has_face", AsyncMock()) as face,
        ):
            self.assertFalse(await dating.media_content_ok(message, object(), "attachment", photo=True, managed=True))
            face.assert_not_awaited()
            status.delete.assert_awaited_once()
