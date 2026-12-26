import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import discord

import atelier_agent.cog as cog
from atelier_agent.jev import JevResult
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
        for key in ("ATELIER_CHIME_CHANCE", "ATELIER_OWNER_ID", "ATELIER_ADMIN_IDS"):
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
            cog._reaction_cooldowns, cog._reaction_engaged, cog._jev_buffers, cog._job_notes,
        ):
            state.clear()

        self.store = cog.store
        self.store.set_opt(ALICE, "in")
        for key, value in (("provider", "p"), ("model", "m"), ("api_key", "k"), ("chime_chance", "100")):
            self.store.set_setting(key, value)
        cog.runtime = MagicMock()
        cog.runtime.is_primary_busy.return_value = False
        cog.runtime.ask = AsyncMock(return_value="you rang")
        cog.runtime.ask_overflow = AsyncMock(return_value="oh this is cunty")
        self._next_id = 1000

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
        await self.bot.listeners["on_message"](message)
        return message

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

    async def test_roll_is_compared_against_the_chance(self):
        channel = self._channel()
        self.store.set_setting("chime_chance", "25")
        with patch.object(cog.random, "random", return_value=0.25):
            (await self._send(self._message(channel))).reply.assert_not_awaited()
        with patch.object(cog.random, "random", return_value=0.2499):
            (await self._send(self._message(channel))).reply.assert_awaited_once()

        self.store.set_setting("chime_chance", "0")
        with patch.object(cog.random, "random", return_value=0.0):
            (await self._send(self._message(channel))).reply.assert_not_awaited()

    def test_chance_defaults_and_env_fallback(self):
        self.store.set_setting("chime_chance", None)
        self.assertEqual(cog._chime_chance(), cog.DEFAULT_CHIME_CHANCE)
        with patch.dict(os.environ, {"ATELIER_CHIME_CHANCE": "12.5"}):
            self.assertEqual(cog._chime_chance(), 12.5)
        with patch.dict(os.environ, {"ATELIER_CHIME_CHANCE": "500"}):
            self.assertEqual(cog._chime_chance(), cog.DEFAULT_CHIME_CHANCE)

    async def test_member_opt_out_blocks_chime_ins_but_not_pings(self):
        channel = self._channel()
        await self._command("agent chimein", ALICE, mode="off")
        with patch.object(cog, "_enqueue_jev_message") as enqueue:
            message = await self._send(self._message(channel))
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
        (await self._send(self._message(channel))).reply.assert_awaited_once()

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
            (await self._send(self._message(channel))).reply.assert_not_awaited()

        # A message sent while Nib is writing a chime-in doesn't get a second one.
        second = self._message(channel, "and another thing")

        async def answer(*_a, **_kw):
            await self._send(second)
            return "ok"

        cog.runtime.ask_overflow = AsyncMock(side_effect=answer)
        (await self._send(self._message(channel))).reply.assert_awaited_once()
        second.reply.assert_not_awaited()

    async def test_failures_and_declines_stay_silent(self):
        channel = self._channel()
        for outcome in (AgentError("the agent took too long to answer"), [NO_REPLY_TOKEN]):
            cog.runtime.ask_overflow = AsyncMock(side_effect=outcome)
            (await self._send(self._message(channel))).reply.assert_not_awaited()

        cog.runtime.ask_overflow = AsyncMock(return_value="hey")
        deleted = self._message(channel)
        deleted.reply.side_effect = discord.NotFound(MagicMock(status=404, reason="gone"), "unknown message")
        await self._send(deleted)
        self.assertFalse(cog._chiming_channels)

        self.store.set_setting("api_key", None)
        (await self._send(self._message(channel))).reply.assert_not_awaited()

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

        self.store.set_setting("jev_api_key", "ts")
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

    async def test_admin_command_sets_the_chance(self):
        self.assertEqual(await self._command("agentadmin chimein", ALICE, chance=50.0), "admin only")
        self.assertEqual(cog._chime_chance(), 100)
        self.store.add_admin(ALICE, 1)
        self.assertIn("0.5%", await self._command("agentadmin chimein", ALICE, chance=0.5))
        self.assertEqual(cog._chime_chance(), 0.5)
        self.assertIn("0.5%", await self._command("agentadmin chimein", ALICE, chance=None))
        self.assertIn("chime-in chance: 0.5%", await self._command("agentadmin status", ALICE))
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
