"""Runs on a new temporary database, never on the production database."""
import asyncio
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from aiogram.types import Chat, Message
import aiosqlite
import db
import dating_db
import economy
from handlers import admin, common, dating, premium
from profile_visibility import delete_card_messages, track_card
from config import config


class DatabaseTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.previous = config.db_path
        self.addCleanup(setattr,config,'db_path',self.previous)
        self.previous_moderation = config.moderation_enabled
        self.addCleanup(setattr,config,'moderation_enabled',self.previous_moderation)
        config.db_path = str(Path(self.tmp.name)/'test.db')
        config.moderation_enabled = False
        await db.init_db()
        await dating_db.init_dating_db()
        await economy.init_economy_db()
        for uid,gender,looking in [(1001,'male','female'),(1002,'female','male')]:
            await db.get_or_create_user(uid,None)
            await dating_db.save_profile(uid,'Тест',23,gender,looking,None,f'fake{uid}')

    async def test_feed_stops_at_100_silently_and_premium_keeps_browsing(self):
        async with aiosqlite.connect(config.db_path) as conn:
            await conn.execute(
                "INSERT INTO dating_daily (user_id, day, shown) VALUES (?, ?, ?)",
                (1001, economy._today(), 99),
            )
            await conn.commit()

        now = datetime.now(timezone.utc)
        bot = SimpleNamespace(
            send_message=AsyncMock(),
            send_video_note=AsyncMock(return_value=SimpleNamespace(message_id=7, date=now)),
        )
        state = SimpleNamespace(
            get_data=AsyncMock(return_value={}), update_data=AsyncMock(),
            set_state=AsyncMock(), clear=AsyncMock(),
        )
        card = SimpleNamespace(message_id=8, date=now)
        with patch.object(dating, "_send_anketa_description", AsyncMock(return_value=card)) as send:
            await dating.show_next_profile(bot, 1001, 1001, state, mode="feed")
            self.assertEqual(await economy.daily_shown(1001), 100)
            send.assert_awaited_once()

            await dating.show_next_profile(bot, 1001, 1001, state, mode="feed")
            send.assert_awaited_once()
            state.clear.assert_awaited_once()
            self.assertEqual(
                bot.send_message.await_args.args[1],
                "Вы просмотрели слишком много анкет. Подождите и вернитесь снова.",
            )

            await economy.grant_premium(1001, 1)
            self.assertIsNone(await economy.daily_left(1001))
            await dating.show_next_profile(bot, 1001, 1001, state, mode="feed")
            self.assertEqual(send.await_count, 2)

        premium_menu = await premium.build_premium_text(1001, until=0)
        self.assertIn("<b>Безлимит анкет</b>", premium_menu)
        self.assertNotIn("Без подписки", premium_menu)

    async def test_start_uses_numbered_circles_in_order_before_creation(self):
        # Both pinned circles belong to the same person, so a gender filter
        # or deduplication by owner would replace one of the chosen circles.
        first = await db.add_kruzhok(1002, "pinned_first")
        second = await db.add_kruzhok(1002, "pinned_second")
        await db.admin_set_pin_order(first, 1)
        await db.admin_set_pin_order(second, 2)

        events = []
        message = SimpleNamespace(
            from_user=SimpleNamespace(id=9001, username=None, first_name="Тест"),
            chat=Chat(id=9001, type="private"),
            answer=AsyncMock(side_effect=lambda *args, **kwargs: events.append("welcome")),
        )
        state = SimpleNamespace(clear=AsyncMock())
        bot = SimpleNamespace(send_message=AsyncMock(side_effect=lambda *args, **kwargs: events.append("create")))
        async def send_example(bot, chat_id, profile, *args, **kwargs):
            events.append(profile["video_note_id"])
            return object()

        with (
            patch.object(dating, "send_anketa_card", side_effect=send_example),
            patch.object(dating_db, "random_onboarding_circles", AsyncMock()) as random_examples,
        ):
            await common.cmd_start(message, state, bot)
            self.assertEqual(events, ["welcome", "pinned_first", "pinned_second", "create"])

            events.clear()
            await common.cmd_start_ref(message, SimpleNamespace(args="1001"), state, bot)
            self.assertEqual(events, ["create"])
            random_examples.assert_not_awaited()

    async def test_explicit_start_slots_override_numbered_circles_and_skip_banned(self):
        first = await db.add_kruzhok(1001, "numbered_first")
        second = await db.add_kruzhok(1001, "numbered_second")
        await db.admin_set_pin_order(first, 1)
        await db.admin_set_pin_order(second, 2)
        await dating_db.pin_onboarding_profile(1, 1002)
        bot = SimpleNamespace(send_message=AsyncMock())

        with patch.object(dating, "send_anketa_card", AsyncMock(return_value=object())) as send:
            await dating.onboarding_flow(bot, 9001, 9001)
            self.assertEqual([call.args[2]["video_note_id"] for call in send.await_args_list],
                             ["numbered_first", "fake1002"])
            await db.set_banned(1002, True)
            send.reset_mock()
            await dating.onboarding_flow(bot, 9001, 9001)
            self.assertEqual([call.args[2]["video_note_id"] for call in send.await_args_list],
                             ["numbered_first", "numbered_second"])

    async def test_pinboard_previews_start_pins_in_slot_order(self):
        older = await db.add_kruzhok(1001, "numbered_first")
        newer = await db.add_kruzhok(1001, "numbered_second")
        await db.admin_set_pin_order(older, 1)
        await db.admin_set_pin_order(newer, 2)
        await dating_db.pin_onboarding_profile(1, 1002)
        message = SimpleNamespace(
            chat=Chat(id=9001, type="private"), from_user=SimpleNamespace(id=9001),
            answer=AsyncMock(),
        )

        with (
            patch.object(admin.config, "admin_ids", [9001]),
            patch.object(dating, "send_anketa_card", AsyncMock()) as send,
        ):
            await admin.cmd_onboard_pins(message, object())
            self.assertEqual([call.args[2]["video_note_id"] for call in send.await_args_list],
                             ["numbered_first", "fake1002"])
            self.assertIn("Позиция 1", send.await_args_list[0].args[3])
            self.assertIn("Позиция 2", send.await_args_list[1].args[3])

    async def test_weekly_top_separates_genders_and_keeps_all_media(self):
        for user_id, gender, media in (
            (1003, "female", {"dating_photo_id": "photo"}),
            (1004, "female", {"dating_video_id": "video"}),
            (1005, "male", {"dating_video_id": "male_video"}),
        ):
            await db.get_or_create_user(user_id, None)
            await dating_db.save_profile(user_id, "Тест", 22, gender, "any", None, **media)
        for user_id in (1001, 1002, 1003, 1004, 1005):
            await dating_db.add_like(2001, user_id)
        await dating_db.add_like(2002, 1005)
        await dating_db.add_like(2002, 1003)
        await dating_db.add_like(2002, 1004)
        await dating_db.add_like(2003, 1003)

        girls = await dating_db.top_by_likes("female")
        boys = await dating_db.top_by_likes("male")
        self.assertEqual([row["user_id"] for row in girls], [1003, 1004, 1002])
        self.assertEqual([row["user_id"] for row in boys], [1005, 1001])
        self.assertEqual(girls[0]["dating_photo_id"], "photo")
        self.assertEqual(girls[1]["dating_video_id"], "video")
        self.assertEqual(girls[2]["video_note_id"], "fake1002")
        rank = await dating_db.top_position(1001)
        self.assertEqual((rank["place"], rank["participants"]), (2, 2))

        await db.set_banned(1002, True)
        self.assertEqual((await dating_db.top_position(1003))["place"], 1)
        self.assertIsNone(await dating_db.top_position(1002))

        bot = object()
        message = Message(
            message_id=5, date=datetime.now(timezone.utc), chat=Chat(id=1001, type="private"),
        )
        callback = SimpleNamespace(data="top:female:0", message=message, answer=AsyncMock())
        with patch.object(dating, "send_anketa_card", AsyncMock()) as send_card:
            await dating.cb_top_page(callback, bot)
            card = send_card.await_args.args
            self.assertEqual(card[2]["dating_photo_id"], "photo")
            self.assertEqual(card[4].inline_keyboard[0][0].callback_data, "top:female:1")

        season = dating_db.current_season()
        results = await asyncio.gather(
            dating_db.award_top_season(season, (7, 3, 1)),
            dating_db.award_top_season(season, (7, 3, 1)),
        )
        self.assertEqual(sorted(map(len, results)), [0, 4])
        winners = next(result for result in results if result)
        self.assertEqual({row["user_id"] for row in winners if row["place"] == 1}, {1003, 1005})
        winning_profile = await dating_db.get_profile(1003)
        self.assertGreaterEqual(winning_profile["premium_until"], int(time.time()) + 7 * 86400 - 1)

    async def test_legacy_top_awards_are_not_reissued_after_migration(self):
        season = dating_db.current_season()
        async with aiosqlite.connect(config.db_path) as conn:
            await conn.execute("DROP TABLE top_awards")
            await conn.execute(
                "CREATE TABLE top_awards (season INT, place INT, user_id INT, days INT, created_at INT,"
                " PRIMARY KEY (season, place))"
            )
            await conn.execute("INSERT INTO top_awards VALUES (?, 1, 1002, 7, 100)", (season,))
            await conn.commit()
        await dating_db.add_like(1002, 1001)
        await dating_db.init_dating_db()
        self.assertEqual(await dating_db.award_top_season(season, (7, 3, 1)), [])
        self.assertEqual((await dating_db.get_profile(1001))["premium_until"], 0)

    async def test_admin_media_lists_use_upload_date_and_open_video(self):
        for user_id in (1003, 1004):
            await db.get_or_create_user(user_id, None)
        with patch.object(dating_db.time, "time", return_value=400):
            await dating_db.save_profile(1004, "Видео", 22, "male", "any", None, dating_video_id="video")
        await dating_db.save_profile(1003, "Фото", 22, "female", "any", None, dating_photo_id="old")
        with patch.object(dating_db.time, "time", return_value=300):
            await dating_db.replace_profile_media(1001, dating_video_id="old_video")
        with patch.object(dating_db.time, "time", return_value=500):
            await dating_db.replace_profile_media(1002, dating_photo_id="new_photo")
        async with aiosqlite.connect(config.db_path) as conn:
            await conn.execute("UPDATE users SET last_active = 999, created_at = 100, media_added_at = NULL WHERE user_id = 1003")
            await conn.commit()

        for kind, newest in (("photo", 1002), ("video", 1004)):
            total, _, rows = await dating_db.admin_media_profiles_page(kind, 0, 10)
            _, _, old_first = await dating_db.admin_media_profiles_page(kind, 0, 10, oldest_first=True)
            self.assertEqual(total, 2)
            self.assertEqual(rows[0]["user_id"], newest)
            self.assertEqual(rows, list(reversed(old_first)))
        self.assertIn("дата загрузки неизвестна", admin._media_date(await dating_db.get_profile(1003)))
        self.assertIn("Добавлено", admin._media_date(await dating_db.get_profile(1004)))

        bot = object()
        message = Message(
            message_id=5, date=datetime.now(timezone.utc), chat=Chat(id=9001, type="private"),
        )
        callback = SimpleNamespace(data="avv:1004:0:old", message=message,
                                   from_user=SimpleNamespace(id=9001), answer=AsyncMock())
        with patch.object(admin.config, "admin_ids", [9001]), patch.object(
            dating, "send_anketa_card", AsyncMock(),
        ) as send_card:
            await admin.cb_media_profile(callback, bot)
            card = send_card.await_args.args
            self.assertEqual(card[2]["dating_video_id"], "video")
            self.assertIn("Добавлено", card[3])
            self.assertEqual(card[4].inline_keyboard[0][0].callback_data, "avp:0:old")

    async def test_banlist_opens_exact_upload_or_saved_profile(self):
        await db.set_banned(1001, True)
        bot = object()
        private_chat = Chat(id=9001, type="private")
        message = Message(message_id=5, date=datetime.now(timezone.utc), chat=private_chat)
        callback = SimpleNamespace(
            from_user=SimpleNamespace(id=9001), message=message, answer=AsyncMock(),
        )
        with patch.object(admin.config, "admin_ids", [9001]), patch.object(
            dating, "send_anketa_card", AsyncMock(),
        ) as send_card:
            for kind, field in (
                ("photo", "dating_photo_id"),
                ("video", "dating_video_id"),
                ("circle", "video_note_id"),
            ):
                with self.subTest(kind=kind):
                    await dating_db.ban_for_media(1002, "Правила", kind, f"rejected_{kind}")
                    self.assertEqual((await dating_db.get_profile(1002))["video_note_id"], "fake1002")
                    text, keyboard = await admin._banlist_page(0)
                    self.assertIn("Заблокировано: 2", text)
                    self.assertEqual(
                        {button.callback_data for row in keyboard.inline_keyboard for button in row},
                        {"banmedia:1001", "banmedia:1002"},
                    )
                    callback.data = "banmedia:1002"
                    await admin.cb_ban_media(callback, bot)
                    self.assertEqual(send_card.await_args.args[2], {field: f"rejected_{kind}"})
                    self.assertIn("Вложение, вызвавшее автобан", send_card.await_args.args[3])

            callback.data = "banmedia:1001"
            await admin.cb_ban_media(callback, bot)
            self.assertEqual(send_card.await_args.args[2]["video_note_id"], "fake1001")
            self.assertIn("Сохранённая анкета", send_card.await_args.args[3])

            await db.set_banned(1002, False)
            await db.set_banned(1002, True)
            self.assertIsNone((await db.get_user(1002))["ban_media_id"])

            send_card.reset_mock()
            callback.from_user.id = 4000
            await admin.cb_ban_media(callback, bot)
            send_card.assert_not_awaited()
            callback.answer.assert_awaited_with("⛔ Нет доступа", show_alert=True)

    async def test_ban_hides_cards_for_existing_and_new_viewers(self):
        self.assertTrue(await dating_db.pin_onboarding_profile(0, 1002))
        self.assertEqual(len(await dating_db.get_onboarding_pins(public=True)), 1)
        await db.get_or_create_user(1003, None)
        await dating_db.save_profile(1003, "Новый", 20, "male", "female", None, "circle")
        for viewer in (1001, 1003):
            self.assertEqual((await dating_db.next_candidate(viewer))["user_id"], 1002)
        await dating_db.add_like(1002, 1001)
        self.assertEqual((await dating_db.get_pending_like(1001))["user_id"], 1002)
        await dating_db.add_like(1001, 1002)
        self.assertEqual((await dating_db.get_matches(1001))[0]["user_id"], 1002)

        bot = SimpleNamespace(delete_messages=AsyncMock(return_value=True))
        sent_at = datetime.now(timezone.utc)
        circle = SimpleNamespace(message_id=11, date=sent_at)
        description = SimpleNamespace(message_id=12, date=sent_at)
        self.assertTrue(await track_card(bot, 1002, 1001, circle, description))
        self.assertTrue(await dating_db.record_card_messages(
            1002, 1001, [(10, int(sent_at.timestamp()) - dating_db.CARD_DELETE_WINDOW - 1)],
        ))

        await db.set_banned(1002, True)

        self.assertIsNone(await dating_db.next_candidate(1003))
        self.assertIsNone(await dating_db.get_pending_like(1001))
        self.assertEqual(await dating_db.get_matches(1001), [])
        self.assertEqual(await dating_db.get_onboarding_pins(public=True), [])
        self.assertEqual(len(await dating_db.get_onboarding_pins()), 1)

        self.assertEqual(await dating_db.blocked_card_messages(), [(1001, 11), (1001, 12)])
        await delete_card_messages(bot, 1001, [11, 12])
        bot.delete_messages.assert_awaited_once_with(1001, [11, 12])
        self.assertEqual(await dating_db.blocked_card_messages(), [])

        # A card sent concurrently with the ban is removed immediately.
        self.assertFalse(await track_card(bot, 1002, 1003, description))
        bot.delete_messages.assert_awaited_with(1003, [12])
        self.assertEqual(await dating_db.blocked_card_messages(), [])

    async def test_feed_and_preservation(self):
        self.assertEqual((await dating_db.next_candidate(1001))['user_id'],1002)
        self.assertIsNone(await dating_db.next_candidate(1001,(1002,)))
        await dating_db.add_like(1001,1002)
        await dating_db.mark_seen(1001,1002,'like')
        await dating_db.replace_circle(1002,'new_fake_id')
        self.assertEqual((await dating_db.get_profile(1002))['video_note_id'],'new_fake_id')
        self.assertEqual(await dating_db.was_seen(1001,1002),'like')
        async with aiosqlite.connect(config.db_path) as c:
            row=await (await c.execute('SELECT COUNT(*) FROM dating_likes WHERE from_id=1001 AND to_id=1002')).fetchone()
            self.assertEqual(row[0],1)

    async def test_video_profiles_work_for_users_and_admin(self):
        config.moderation_enabled = True
        await dating_db.replace_profile_media(1002, dating_video_id="user_video")
        await dating_db.init_dating_db()
        self.assertTrue(await dating_db.has_profile(1002))
        profile = await dating_db.get_profile(1002)
        self.assertIsNone(profile["video_note_id"])
        self.assertIsNone(profile["dating_photo_id"])
        self.assertIsNone(await dating_db.next_candidate(1001))
        pending = (await dating_db.moderation_queue())[0]
        self.assertEqual(pending["dating_video_id"], "user_video")
        self.assertTrue(await dating_db.set_moderation(
            1002, dating_db.MOD_APPROVED, revision=pending["moderation_revision"],
        ))
        self.assertEqual((await dating_db.next_candidate(1001))["dating_video_id"], "user_video")
        await dating_db.add_like(1002, 1001)
        self.assertEqual((await dating_db.get_pending_like(1001))["dating_video_id"], "user_video")
        self.assertTrue(await dating_db.add_like(1001, 1002))
        self.assertEqual((await dating_db.get_matches(1001))[0]["dating_video_id"], "user_video")
        self.assertTrue(await dating_db.pin_onboarding_profile(0, 1002))
        self.assertEqual((await dating_db.get_onboarding_pins())[0]["dating_video_id"], "user_video")

        managed_id = await dating_db.save_profile(
            None, "Демо", 20, "female", "male", None,
            dating_video_id="managed_video", managed_by=1001,
        )
        profile = await dating_db.get_profile(managed_id)
        self.assertEqual(profile["moderation"], dating_db.MOD_APPROVED)
        self.assertEqual(profile["dating_video_id"], "managed_video")
        self.assertTrue(await dating_db.set_managed_profile_active(managed_id, False))
        self.assertTrue(await dating_db.set_managed_profile_active(managed_id, True))
        await dating_db.replace_profile_media(1002, dating_photo_id="replacement_photo")
        self.assertIsNone((await dating_db.get_profile(1002))["dating_video_id"])

    async def test_photo_survives_restart_and_works_in_dating_sections(self):
        await dating_db.replace_profile_media(1002, dating_photo_id="photo")
        await dating_db.init_dating_db()
        self.assertTrue(await dating_db.has_profile(1002))
        candidate = await dating_db.next_candidate(1001)
        self.assertEqual(candidate["dating_photo_id"], "photo")
        self.assertIsNone(candidate["video_note_id"])
        self.assertEqual(await dating_db.candidates_left(1001), 1)
        self.assertTrue(await dating_db.pin_onboarding_profile(0, 1002))
        self.assertEqual((await dating_db.get_onboarding_pins())[0]["dating_photo_id"], "photo")

        await dating_db.add_like(1002, 1001, "Привет")
        self.assertEqual((await dating_db.get_pending_like(1001))["dating_photo_id"], "photo")
        self.assertTrue(await dating_db.add_like(1001, 1002))
        self.assertEqual((await dating_db.get_matches(1001))[0]["dating_photo_id"], "photo")
        await dating_db.replace_circle(1002, "new_circle")
        profile = await dating_db.get_profile(1002)
        self.assertEqual(profile["video_note_id"], "new_circle")
        self.assertIsNone(profile["dating_photo_id"])
        self.assertEqual(await dating_db.matches_count(1001), 1)

    async def test_replacing_media_requires_moderation_of_the_new_version(self):
        config.moderation_enabled = True
        await dating_db.replace_profile_media(1002, dating_photo_id="first_photo")
        revision = (await dating_db.moderation_queue())[0]["moderation_revision"]
        await dating_db.replace_profile_media(1002, dating_photo_id="second_photo")
        self.assertFalse(await dating_db.set_moderation(1002, dating_db.MOD_APPROVED, revision=revision))
        self.assertIsNone(await dating_db.next_candidate(1001))
        revision = (await dating_db.moderation_queue())[0]["moderation_revision"]
        self.assertTrue(await dating_db.set_moderation(1002, dating_db.MOD_APPROVED, revision=revision))
        self.assertEqual((await dating_db.next_candidate(1001))["dating_photo_id"], "second_photo")

    async def test_task_reward_once(self):
        user_id = 1001
        now = int(time.time())
        max_gap = 900
        start = now - economy.DAY
        await db.complete_task(user_id, "invite_friend", 3)
        await db.complete_task(user_id, "subscribe_channels", 2)
        coins = (await db.get_user(user_id))["coins"]
        self.assertIsNone(await economy.claim_tasks_reward(user_id, now))

        for checked_at in range(start, now, 300):
            self.assertEqual(await db.record_ref_bio_check(user_id, True, checked_at, max_gap), start)
        self.assertIsNone(await economy.claim_tasks_reward(user_id, checked_at))
        await db.record_ref_bio_check(user_id, True, now, max_gap)
        self.assertIsNone(await economy.claim_tasks_reward(user_id, now - 1))
        previous_until = await economy.grant_premium(user_id, 2)
        results = await asyncio.gather(
            economy.claim_tasks_reward(user_id, now), economy.claim_tasks_reward(user_id, now)
        )
        self.assertCountEqual(results, [previous_until + economy.DAY, None])
        self.assertEqual((await db.get_user(user_id))["coins"], coins)

    async def test_ref_bio_removal_and_unmonitored_gap_reset_timer(self):
        user_id = 1001
        self.assertEqual(await db.record_ref_bio_check(user_id, True, 1000, 900), 1000)
        self.assertEqual(await db.pending_ref_bio_checks(1300), [user_id])
        self.assertIsNone(await db.record_ref_bio_check(user_id, False, 1300, 900))
        self.assertEqual(await db.pending_ref_bio_checks(1500), [])
        self.assertEqual(await db.record_ref_bio_check(user_id, True, 1500, 900), 1500)
        self.assertEqual(await db.record_ref_bio_check(user_id, True, 2401, 900), 2401)

    async def test_analytics(self):
        await dating_db.record_circle_source(1002,'native','registration','attempt','female')
        await dating_db.record_circle_source(1002,'native','registration','confirmed','female')
        self.assertEqual({x['stage'] for x in await dating_db.circle_source_stats()}, {'attempt','confirmed'})

    async def test_managed_profile_ratings_are_separate_and_atomic(self):
        actor = await dating_db.save_profile(
            None, "Персонаж", 25, "male", "female", None,
            dating_photo_id="managed_photo", managed_by=1001,
        )
        self.assertTrue(dating_db.is_managed_profile_id(actor))
        self.assertIsNone((await dating_db.get_profile(actor))["username"])
        self.assertEqual((await dating_db.get_profile(1001))["name"], "Тест")
        self.assertEqual((await dating_db.next_candidate(actor, real_only=True))["user_id"], 1002)

        await dating_db.add_like(1002, actor)
        self.assertEqual((await dating_db.get_pending_like(actor, real_only=True))["user_id"], 1002)
        self.assertIsNone(await dating_db.rate_from_managed_profile(actor, 1002, like=True, incoming=False))
        results = await asyncio.gather(*(
            dating_db.rate_from_managed_profile(actor, 1002, like=True, incoming=True)
            for _ in range(2)
        ))
        self.assertCountEqual(results, [True, None])
        self.assertEqual(await dating_db.matches_count(actor), 1)
        self.assertEqual(await dating_db.matches_count(1001), 0)

    async def test_delete_managed_profile_requires_matching_revision(self):
        actor = await dating_db.save_profile(
            None, "Персонаж", 25, "male", "any", None,
            dating_photo_id="managed_photo", managed_by=1001,
        )
        before = await dating_db.get_profile(actor)
        await dating_db.save_profile(
            actor, "Другой ник", 25, "male", "any", None,
            dating_photo_id="managed_photo", managed_by=1001,
        )
        self.assertFalse(await dating_db.delete_managed_profile(actor, before["moderation_revision"]))
        real = await dating_db.get_profile(1001)
        self.assertFalse(await dating_db.delete_managed_profile(1001, real["moderation_revision"]))
        await dating_db.add_like(1002, actor)
        await dating_db.rate_from_managed_profile(actor, 1002, like=True, incoming=True)
        await dating_db.pin_onboarding_profile(0, actor)

        current = await dating_db.get_profile(actor)
        self.assertTrue(await dating_db.delete_managed_profile(actor, current["moderation_revision"]))
        self.assertIsNone(await dating_db.get_profile(actor))
        self.assertEqual(await dating_db.matches_count(1002), 0)
        self.assertEqual(await dating_db.get_onboarding_pins(), [])
        await dating_db.mark_seen(1002, actor, "like")
        await dating_db.add_like(1002, actor)
        self.assertIsNone(await dating_db.was_seen(1002, actor))
        self.assertEqual(await dating_db.likes_given_count(1002), 0)

    async def test_separate_feed_incoming_and_matches(self):
        await db.get_or_create_user(1003, None)
        await dating_db.save_profile(1003, 'Тест', 23, 'female', 'male', None, 'fake1003')
        await dating_db.add_like(1002, 1001, 'Привет')
        self.assertEqual((await dating_db.next_candidate(1001))['user_id'], 1003)
        self.assertEqual(await dating_db.candidates_left(1001), 1)
        self.assertEqual(await dating_db.pending_likes_count(1001), 1)
        self.assertEqual((await dating_db.get_pending_like(1001))['message'], 'Привет')
        self.assertIsNone(await dating_db.get_pending_like(1001, (1002,)))
        await dating_db.mark_seen(1001, 1003, 'dislike')
        self.assertIsNone(await dating_db.next_candidate(1001))
        self.assertTrue(await dating_db.add_like(1001, 1002))
        await dating_db.mark_seen(1001, 1002, 'like')
        self.assertIsNone(await dating_db.get_pending_like(1001))
        self.assertEqual(await dating_db.pending_likes_count(1001), 0)
        self.assertEqual((await dating_db.get_matches(1001))[0]['user_id'], 1002)
        self.assertFalse(await dating_db.undo_decision(1001, 1002, 'incoming'))

    async def test_incoming_dislike_and_hidden(self):
        await dating_db.add_like(1002, 1001)
        await dating_db.set_active(1002, False)
        self.assertEqual(await dating_db.pending_likes_count(1001), 0)
        self.assertIsNone(await dating_db.get_pending_like(1001))
        await dating_db.set_active(1002, True)
        self.assertEqual(await dating_db.pending_likes_count(1001), 1)
        await dating_db.mark_seen(1001, 1002, 'dislike')
        await dating_db.mark_like_seen(1002, 1001)
        self.assertIsNone(await dating_db.get_pending_like(1001))
        self.assertIsNone(await dating_db.next_candidate(1001))
        self.assertEqual(await dating_db.get_matches(1001), [])
