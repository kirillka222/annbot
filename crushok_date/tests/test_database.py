"""Runs on a new temporary database, never on the production database."""
import asyncio
import tempfile
import time
import unittest
from pathlib import Path
import aiosqlite
import db
import dating_db
import economy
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
