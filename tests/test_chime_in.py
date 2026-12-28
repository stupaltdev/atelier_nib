import asyncio
import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import discord

import atelier_agent.cog as cog
from atelier_agent.jev import REPLY_HINT, JevCandidate, JevResult
from atelier_agent.prompt import CHIME_IN_REMINDER, NO_REPLY_TOKEN
from atelier_agent.runtime import AgentError
from atelier_agent.store import Store, StoredMessage

BOT_ID = 999
ALICE = 50
BEA = 51


class FakeGroup:
    def __init__(self, name: str, commands: dict):
        self.name = name
        self.commands = commands

    def command(self, *, name, **_kw):
        def decorator(fn):
            self.commands[f"{self.name} {name}"] = fn
            return fn

        return decorator

    def create_subgroup(self, name, *_a, **_kw):
        return FakeGroup(f"{self.name} {name}", self.commands)


class FakeBot:
    def __init__(self):
        self.user = SimpleNamespace(id=BOT_ID, name="nib", global_name="Nib")
        self.listeners: dict[str, object] = {}
        self.commands: dict[str, object] = {}
        self.guild = None

    def listen(self, name):
        def decorator(fn):
            self.listeners[name] = fn
            return fn

        return decorator

    def slash_command(self, **_kw):
        return lambda fn: fn

    def create_group(self, name, *_a, **_kw):
        return FakeGroup(name, self.commands)

    def get_guild(self, _gid):
        return self.guild

    def get_channel(self, _cid):
        return None

    async def is_owner(self, _user):
        return False


class ChimeInTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        env = patch.dict(os.environ, {"ATELIER_GUILD_ID": "1", "ATELIER_DATA_DIR": self._tmp.name})
        env.start()
        self.addCleanup(env.stop)
        for key in (
            "ATELIER_CHIME_CHANCE", "ATELIER_CHIME_ENABLED", "ATELIER_OWNER_ID", "ATELIER_ADMIN_IDS",
            "JEV_API_KEY", "JEV_ENABLED", "JEV_SHADOW_MODE", "TYPESAFE_API_KEY",
        ):
            os.environ.pop(key, None)

        originals = (cog.store, cog.runtime, cog._bot, cog._guild_id)

        def restore():
            cog.store._db.close()
            cog.store, cog.runtime, cog._bot, cog._guild_id = originals

        self.bot = FakeBot()
        cog.setup(self.bot)
        self.addCleanup(restore)
        for state in (
            cog._channel_locks, cog._channel_overflow_sems, cog._overflow_bot_msgs, cog._chiming_channels,
            cog._reaction_cooldowns, cog._reaction_engaged, cog._jev_buffers, cog._jev_tasks, cog._jev_flushes,
            cog._chime_cooldowns, cog._job_notes,
        ):
            state.clear()

        self.store = cog.store
        self.store.set_opt(ALICE, "in")
        for key, value in (("provider", "p"), ("model", "m"), ("api_key", "k"), ("jev_api_key", "ts"), ("jev_batch_wait", "0")):
            self.store.set_setting(key, value)
        cog.runtime = MagicMock()
        cog.runtime.is_primary_busy.return_value = False
        cog.runtime.ask = AsyncMock(return_value="you rang")
        cog.runtime.ask_overflow = AsyncMock(return_value="oh this is cunty")
        self._next_id = 1000
        # Jev finds every newest message worth a reply unless a test says otherwise.
        jev_patch = patch.object(cog, "jev_evaluate_batch", AsyncMock(side_effect=self._pick_newest))
        self.jev = jev_patch.start()
        self.addCleanup(jev_patch.stop)

    async def _pick_newest(self, _cfg, messages, *, replies, **_kw):
        if not replies:
            return JevResult()
        return JevResult(candidate=JevCandidate(messages[-1].id, REPLY_HINT, "reply=0.90", 0.9))

    def _channel(self, channel_id=100, public=True):
        perms = SimpleNamespace(view_channel=public, read_message_history=public)
        guild = SimpleNamespace(
            id=1, default_role=SimpleNamespace(id=1), emojis=[], self_role=None,
            get_channel=lambda _cid: channel, get_member=lambda _uid: None,
        )
        channel = SimpleNamespace(
            id=channel_id, name="general", guild=guild, permissions_for=lambda _role: perms,
            trigger_typing=AsyncMock(), fetch_message=AsyncMock(), send=AsyncMock(),
        )
        self.bot.guild = guild
        return channel

    def _message(self, channel, content="new icon set is done", author_id=ALICE):
        self._next_id += 1
        m = MagicMock(spec=discord.Message)
        m.id = self._next_id
        m.guild = channel.guild
        m.channel = channel
        m.type = discord.MessageType.default
        m.content = content
        m.reference = None
        m.attachments = []
        m.mentions = []
        m.channel_mentions = []
        m.role_mentions = []
        m.raw_role_mentions = []
        m.mention_everyone = False
        m.created_at = discord.utils.utcnow()
        m.author = SimpleNamespace(id=author_id, name="alice", global_name="Alice", bot=False, guild=channel.guild)
        m.reply = AsyncMock(return_value=SimpleNamespace(id=self._next_id + 100_000))
        m.add_reaction = AsyncMock()
        return m

    async def _send(self, message):
        message.channel.fetch_message.return_value = message
        await self.bot.listeners["on_message"](message)
        while tasks := [t for t in (*cog._jev_tasks.values(), *cog._jev_flushes) if t is not asyncio.current_task()]:
            await asyncio.gather(*tasks)
            await asyncio.sleep(0)  # let finished tasks run their done callbacks
        return message

    async def _send_fresh(self, message):
        """Send a message as if the last chime-in was long ago."""
        cog._chime_cooldowns.clear()
        return await self._send(message)

    async def _command(self, name, user_id, **kwargs):
        ctx = SimpleNamespace(author=SimpleNamespace(id=user_id), respond=AsyncMock())
        await self.bot.commands[name](ctx, **kwargs)
        return ctx.respond.await_args.args[0]

    async def test_chimes_in_on_an_unprompted_message_without_pinging(self):
        message = await self._send(self._message(self._channel()))

        message.reply.assert_awaited_once()
        self.assertEqual(message.reply.await_args.args[0], "oh this is cunty")
        self.assertFalse(message.reply.await_args.kwargs["allowed_mentions"].replied_user)
        cog.runtime.ask.assert_not_awaited()
        turn = cog.runtime.ask_overflow.await_args.args[2]
        self.assertIn("new icon set is done", turn)
        self.assertIn(CHIME_IN_REMINDER, turn)
        # The primary session hears about its own chime-in on the next real turn.
        self.assertIn(message.id + 100_000, cog._overflow_bot_msgs)
        self.assertFalse(cog._chiming_channels)

    async def test_only_replies_to_the_message_jev_picks(self):
        channel = self._channel()
        self.jev.side_effect = None
        self.jev.return_value = JevResult()
        (await self._send(self._message(channel, "brb"))).reply.assert_not_awaited()
        cog.runtime.ask_overflow.assert_not_awaited()
        self.assertTrue(self.jev.await_args.kwargs["replies"])

        self.jev.return_value = JevResult(candidate=JevCandidate(1002, REPLY_HINT, "reply=0.90", 0.9))
        message = await self._send(self._message(channel, "anyone know a good font?"))
        self.assertEqual(message.id, 1002)
        message.reply.assert_awaited_once()
        self.assertEqual(self.store.jev_daily_stats()["replied"], 1)

    async def test_cooldown_stops_back_to_back_replies(self):
        channel = self._channel()
        (await self._send(self._message(channel))).reply.assert_awaited_once()
        (await self._send(self._message(channel))).reply.assert_not_awaited()
        self.assertFalse(self.jev.await_args.kwargs["replies"])
        self.assertTrue(self.jev.await_args.kwargs["reactions"])

        # A recent reaction doesn't use up the reply.
        cog._reaction_cooldowns[channel.id] = time.time()
        (await self._send_fresh(self._message(channel))).reply.assert_awaited_once()
        self.assertFalse(self.jev.await_args.kwargs["reactions"])

    async def test_no_replies_when_off_or_jev_is_unavailable(self):
        channel = self._channel()
        for key, value in (("chime_enabled", "false"), ("jev_enabled", "false"), ("jev_shadow_mode", "true")):
            with self.subTest(key):
                self.store.set_setting(key, value)
                (await self._send_fresh(self._message(channel))).reply.assert_not_awaited()
                self.store.set_setting(key, None)

    async def test_new_messages_do_not_cancel_a_reply_being_written(self):
        channel = self._channel()
        writing, finish = asyncio.Event(), asyncio.Event()

        async def answer(*_a, **_kw):
            writing.set()
            await finish.wait()
            return "ok"

        cog.runtime.ask_overflow = AsyncMock(side_effect=answer)
        first = self._message(channel)
        sending = asyncio.create_task(self._send(first))
        await writing.wait()
        for _ in range(12):
            await self.bot.listeners["on_message"](self._message(channel))
        finish.set()
        await sending
        first.reply.assert_awaited_once()

    async def test_sees_what_was_said_after_the_message(self):
        channel = self._channel()
        message = self._message(channel, "what time is it in tokyo?")
        later = StoredMessage(5000, 1, channel.id, "general", ALICE, "Alice", "nvm its 9pm", int(time.time()), False)
        self.store.add_message(later)
        await self._send(message)
        self.assertIn("nvm its 9pm", cog.runtime.ask_overflow.await_args.args[2])

    def test_enabled_by_default_and_old_zero_chance_stays_off(self):
        self.assertTrue(cog._chime_enabled())
        self.store.set_setting("chime_chance", "0")
        self.assertFalse(cog._chime_enabled())
        self.store.set_setting("chime_enabled", "true")
        self.assertTrue(cog._chime_enabled())

    async def test_member_opt_out_blocks_chime_ins_but_not_pings(self):
        channel = self._channel()
        await self._command("agent chimein", ALICE, mode="off")
        with patch.object(cog, "_enqueue_jev_message") as enqueue:
            message = await self._send_fresh(self._message(channel))
        message.reply.assert_not_awaited()
        enqueue.assert_not_called()
        # Unlike /agent optout, messages are still stored.
        self.assertIsNotNone(self.store.message_by_id(message.id))

        ping = self._message(channel, f"<@{BOT_ID}> thoughts?")
        ping.mentions = [self.bot.user]
        await self._send(ping)
        self.assertEqual(ping.reply.await_args.args[0], "you rang")
        self.assertTrue(ping.reply.await_args.kwargs["allowed_mentions"].replied_user)
        self.assertNotIn(CHIME_IN_REMINDER, cog.runtime.ask.await_args.args[2])

        await self._command("agent chimein", ALICE, mode="on")
        (await self._send_fresh(self._message(channel))).reply.assert_awaited_once()

    async def test_never_chimes_in_where_it_should_not(self):
        public = self._channel()
        everyone = self._message(public)
        everyone.mention_everyone = True
        self.store.set_opt(BEA, "out")
        cases = {
            "never opted in": self._message(public, author_id=77),
            "opted out": self._message(public, author_id=BEA),
            "private channel": self._message(self._channel(200, public=False)),
            "broadcast": everyone,
        }
        for label, message in cases.items():
            with self.subTest(label):
                await self._send(message)
                message.reply.assert_not_awaited()
        cog.runtime.ask_overflow.assert_not_awaited()
        self.assertIsNone(self.store.opt_status(77))

    async def test_skips_while_busy(self):
        channel = self._channel()
        async with cog._channel_lock(channel.id):
            (await self._send_fresh(self._message(channel))).reply.assert_not_awaited()

        # A message sent while Nib is writing a chime-in doesn't get a second one.
        second = self._message(channel, "and another thing")

        async def answer(*_a, **_kw):
            cog._chime_cooldowns.clear()
            await self.bot.listeners["on_message"](second)
            await asyncio.gather(*cog._jev_tasks.values())
            return "ok"

        cog.runtime.ask_overflow = AsyncMock(side_effect=answer)
        (await self._send_fresh(self._message(channel))).reply.assert_awaited_once()
        second.reply.assert_not_awaited()

    async def test_failures_and_declines_stay_silent(self):
        channel = self._channel()
        for outcome in (AgentError("the agent took too long to answer"), [NO_REPLY_TOKEN]):
            cog.runtime.ask_overflow = AsyncMock(side_effect=outcome)
            (await self._send_fresh(self._message(channel))).reply.assert_not_awaited()

        cog.runtime.ask_overflow = AsyncMock(return_value="hey")
        deleted = self._message(channel)
        deleted.reply.side_effect = discord.NotFound(MagicMock(status=404, reason="gone"), "unknown message")
        await self._send_fresh(deleted)
        self.assertFalse(cog._chiming_channels)

        self.store.set_setting("api_key", None)
        (await self._send_fresh(self._message(channel))).reply.assert_not_awaited()

    async def test_chime_ins_cannot_start_jobs_or_send_files(self):
        async def answer(cid, _cfg, _turn, _images, *, turn_slot, **_kw):
            with self.store._lock, self.store._db:
                self.store._db.execute(
                    "INSERT INTO coding_jobs(guild_id, channel_id, title, task, status, created_at, turn_slot)"
                    " VALUES (1, ?, 'site', 'build it', 'pending', 0, ?)", (cid, turn_slot),
                )
                self.store._db.execute(
                    "INSERT INTO pending_files(guild_id, channel_id, filename, data, created_at, turn_slot)"
                    " VALUES (1, ?, 'a.txt', x'00', 0, ?)", (cid, turn_slot),
                )
            return "on it"

        cog.runtime.ask_overflow = AsyncMock(side_effect=answer)
        with patch.object(cog, "_launch_job") as launch:
            message = await self._send(self._message(self._channel(), "i should make a site for my cat"))
        launch.assert_not_called()
        self.assertNotIn("files", message.reply.await_args.kwargs)
        for table in ("coding_jobs", "pending_files"):
            self.assertEqual(self.store._db.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0)

    async def test_member_opt_out_also_covers_autonomous_reactions(self):
        channel = self._channel()
        self.store.set_opt(BEA, "in")
        self.store.set_quiet(BEA, True)
        stored = StoredMessage(5, 1, channel.id, "general", BEA, "Bea", "shipped it", int(time.time()), False)
        self.store.add_message(stored)

        payload = SimpleNamespace(
            guild_id=1, channel_id=channel.id, message_id=5, user_id=ALICE, emoji="😭",
            member=SimpleNamespace(id=ALICE, name="alice", global_name="Alice", bot=False),
        )
        await self.bot.listeners["on_raw_reaction_add"](payload)
        channel.fetch_message.assert_not_awaited()
        self.assertEqual(self.store.reactions_for_messages([5]), {5: [("😭", ALICE)]})

        cog._jev_buffers[channel.id] = [stored]
        with patch.object(cog, "jev_evaluate_batch", AsyncMock(return_value=JevResult())) as evaluate:
            await cog._flush_jev_channel(channel)
        evaluate.assert_not_awaited()

        # Chiming in on Alice can't be used to react to Bea, but someone asking Nib to react to Bea still works.
        target = self._message(channel, author_id=BEA)
        trigger = self._message(channel)
        channel.fetch_message = AsyncMock(return_value=target)
        pending = [cog.PendingReaction(1, channel.id, target.id, "😭")]
        self.assertEqual(await cog._apply_pending_reactions(channel, trigger, pending, unprompted=True), 0)
        self.assertEqual(await cog._apply_pending_reactions(channel, trigger, pending), 1)

    async def test_admin_command_turns_chime_ins_on_and_off(self):
        self.assertEqual(await self._command("agentadmin chimein", ALICE, mode="off"), "admin only")
        self.assertTrue(cog._chime_enabled())
        self.store.add_admin(ALICE, 1)
        self.assertEqual(await self._command("agentadmin chimein", ALICE, mode="off"), "chime-ins: off")
        self.assertFalse(cog._chime_enabled())
        self.assertEqual(await self._command("agentadmin chimein", ALICE, mode="on"), "chime-ins: on")
        self.assertIn("chime-ins: on", await self._command("agentadmin status", ALICE))
        self.store.set_setting("jev_enabled", "false")
        self.assertIn("won't chime in", await self._command("agentadmin chimein", ALICE, mode=None))
        self.assertIn("nib chiming in on you: on", await self._command("agent status", ALICE))

    def test_quiet_survives_restart_and_opting_out(self):
        self.store.set_quiet(ALICE, True)
        self.store.set_opt(ALICE, "out")
        self.store.set_opt(ALICE, "in")
        reopened = Store(Path(self._tmp.name) / "atelier.sqlite")
        self.addCleanup(reopened._db.close)
        self.assertTrue(reopened.is_quiet(ALICE))
        self.assertFalse(reopened.is_quiet(BEA))


if __name__ == "__main__":
    unittest.main()
