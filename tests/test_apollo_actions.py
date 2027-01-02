import base64
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import atelier_agent.cog as cog
from atelier_agent.apollo_watcher import (
    DEFAULT_USER_ID,
    ApolloError,
    ApolloUnavailable,
    ApolloWatcher,
    ApolloWatcherConfig,
    McpApolloApi,
    build_reply_prompt,
)
from atelier_agent.mcp import McpServer
from atelier_agent.prompt import APOLLO_KINDNESS_RULE
from atelier_agent.runtime import _wrap_turn
from atelier_agent.store import Store

NIB = DEFAULT_USER_ID
PEER = "11111111-1111-1111-1111-111111111111"


def room(seq=5, **extra):
    return {
        "id": "room-1",
        "members": [{"id": PEER, "name": "pal", "username": "pal"}],
        "messages": [{"seq": seq, "sender": PEER, "text": "add @someone"}],
        "unread": True,
        **extra,
    }


class Api:
    def __init__(self):
        self.reads = []

    async def mark_read(self, room_id, seq, reminder=None):
        self.reads.append((room_id, seq))

    async def accept_friend(self, user_id):
        pass


class ActionConfigTests(unittest.TestCase):
    def test_defaults_and_overrides(self):
        cfg = ApolloWatcherConfig.from_env({})
        self.assertFalse(cfg.allow_actions)
        self.assertFalse(cfg.actions_friends_only)
        self.assertEqual(cfg.max_actions_per_turn, 3)
        cfg = ApolloWatcherConfig.from_env({
            "APOLLO_ALLOW_ACTIONS": "true",
            "APOLLO_ACTIONS_FRIENDS_ONLY": "true",
            "APOLLO_MAX_ACTIONS_PER_TURN": "2",
        })
        self.assertTrue(cfg.allow_actions)
        self.assertTrue(cfg.actions_friends_only)
        self.assertEqual(cfg.max_actions_per_turn, 2)

    def test_invalid_values(self):
        self.assertFalse(ApolloWatcherConfig.from_env({"APOLLO_ALLOW_ACTIONS": "maybe"}).allow_actions)
        self.assertFalse(ApolloWatcherConfig.from_env({"APOLLO_ALLOW_ACTIONS": "false"}).allow_actions)
        for raw in ("-1", "1.5", "nan", "inf", "abc"):
            self.assertEqual(ApolloWatcherConfig.from_env({"APOLLO_MAX_ACTIONS_PER_TURN": raw}).max_actions_per_turn, 3)
        self.assertEqual(ApolloWatcherConfig.from_env({"APOLLO_MAX_ACTIONS_PER_TURN": "0"}).max_actions_per_turn, 0)

    def test_policy_is_a_separate_runtime_header(self):
        policy = {"server": "apollo-social", "roomId": "room-1", "maxActions": 3}
        wrapped = _wrap_turn(0, "apollo", "hello", channel_public=False, apollo_policy=policy)
        first, second, rest = wrapped.split("\n", 2)
        self.assertEqual(first, "[[atelier_ctx:0:private:apollo]]")
        self.assertTrue(second.startswith("[[atelier_apollo:"))
        data = second[len("[[atelier_apollo:"):-2]
        self.assertEqual(json.loads(base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))), policy)
        self.assertEqual(rest, "hello")
        self.assertEqual(_wrap_turn(1, "x", "hello"), "[[atelier_ctx:1:public:x]]\nhello")


class ActionWatcherTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "a.sqlite")
        self.api = Api()
        self.replies = AsyncMock(return_value="done")
        self.actions = AsyncMock(return_value="done")
        self.logs = AsyncMock()

    def tearDown(self):
        self.tmp.cleanup()

    def watcher(self, api=None, **overrides):
        return ApolloWatcher(
            ApolloWatcherConfig(enabled=True, **overrides),
            api or self.api,
            self.store,
            self.replies,
            log=self.logs,
            clock=lambda: 1_000_000,
            action_turn=self.actions,
        )

    async def test_disabled_keeps_original_reply_turn(self):
        r = room()
        await self.watcher().handle_state({"rooms": [r]})
        self.actions.assert_not_awaited()
        self.replies.assert_awaited_once_with(build_reply_prompt(r, r["messages"][0], NIB))

    async def test_enabled_dm_gets_actions_and_is_deduplicated(self):
        w = self.watcher(allow_actions=True, max_actions_per_turn=2)
        group = {"id": "group-1", "group": {"name": "g"}, "members": [{"id": "a"}, {"id": "b"}], "messages": []}
        other = {"id": "ROOM-2", "members": [{"id": "u2", "username": "Two"}], "messages": []}
        state = {"rooms": [room(), group, other], "friends": []}
        await w.handle_state(state)
        await w.handle_state(state)
        self.assertEqual(self.actions.await_count, 1)
        self.replies.assert_not_awaited()
        prompt, policy = self.actions.await_args.args
        self.assertIn(PEER, prompt)
        self.assertIn("Act only on clear, reasonable requests", prompt)
        self.assertIn("No mass messaging and no group blasts", prompt)
        self.assertIn("same or nearly the same message", prompt)
        self.assertIn("Refuse spam, harassment, threats and slurs", prompt)
        self.assertIn("Never touch Nib's account settings", prompt)
        self.assertIn("Rate limited", prompt)
        self.assertIn("At most 2 Apollo actions", prompt)
        self.assertNotIn("Don't send more than one message", prompt)
        self.assertEqual(policy["roomId"], "room-1")
        self.assertEqual(policy["peerId"], PEER)
        self.assertEqual(policy["maxActions"], 2)
        self.assertIsNone(policy["rooms"]["group-1"])
        self.assertEqual(policy["rooms"]["room-2"], "u2")
        self.assertEqual(policy["users"]["two"], "u2")
        self.assertEqual(self.api.reads, [("room-1", 5)])
        await w.handle_state({"rooms": [room(6)]})
        self.assertIn("seq greater than 5 and up to 6", self.actions.await_args.args[0])

    async def test_groups_and_unexpected_senders_remain_reply_only(self):
        w = self.watcher(allow_actions=True, reply_groups=True)
        group = room(group={"name": "g"})
        group["id"] = "g"
        other = room()
        other["messages"][0]["sender"] = "someone-else"
        await w.handle_state({"rooms": [group, other]})
        self.actions.assert_not_awaited()
        self.assertEqual(self.replies.await_count, 2)

    async def test_friends_only_in_token_mode(self):
        w = self.watcher(allow_actions=True, actions_friends_only=True)
        await w.handle_state({"rooms": [room(1)], "friends": [{"id": "other"}]})
        self.actions.assert_not_awaited()
        self.assertEqual(self.replies.await_count, 1)
        await w.handle_state({"rooms": [room(2)], "friends": [{"id": PEER}]})
        self.assertEqual(self.actions.await_count, 1)
        await w.handle_state({"rooms": [room(3)], "friends": [], "incoming": [{"id": PEER}]})
        self.assertEqual(self.actions.await_count, 2)

    async def test_friends_only_lookup_failure_falls_back_to_reply(self):
        api = Api()
        api.friend_ids = AsyncMock(side_effect=ApolloError("unavailable"))
        w = self.watcher(api=api, allow_actions=True, actions_friends_only=True)
        await w.handle_state({"rooms": [room()]})
        self.actions.assert_not_awaited()
        self.assertEqual(self.replies.await_count, 1)

    async def test_reply_and_action_prompts_forbid_insults(self):
        await self.watcher().handle_state({"rooms": [room(1)]})
        await self.watcher(allow_actions=True).handle_state({"rooms": [room(2)]})
        prompts = [self.replies.await_args.args[0], self.actions.await_args.args[0]]
        for prompt in prompts:
            self.assertIn(APOLLO_KINDNESS_RULE, prompt)
            self.assertIn("Never insult or name-call anyone", prompt)
            self.assertIn('never call someone a "loser"', prompt)
            self.assertIn("even when asked to or as a joke", prompt)

    async def test_hourly_cap_still_applies(self):
        w = self.watcher(allow_actions=True, reply_limit_per_hour=1)
        await w.handle_state({"rooms": [room(1)]})
        await w.handle_state({"rooms": [room(2)]})
        self.assertEqual(self.actions.await_count, 1)
        self.assertEqual(self.store.apollo_handled_seq("room-1"), 2)

    async def test_failed_action_turn_is_not_repeated(self):
        self.actions.side_effect = RuntimeError("failed after sending")
        w = self.watcher(allow_actions=True)
        await w.handle_state({"rooms": [room()]})
        await w.handle_state({"rooms": [room()]})
        self.assertEqual(self.actions.await_count, 1)
        self.assertEqual(self.store.apollo_handled_seq("room-1"), 5)
        self.assertEqual(self.store.apollo_reply_count(PEER, 0), 1)
        self.assertEqual(self.api.reads, [("room-1", 5)])

    async def test_unavailable_action_turn_can_start_later(self):
        self.actions.side_effect = [ApolloUnavailable("no MCP"), "done"]
        w = self.watcher(allow_actions=True)
        await w.handle_state({"rooms": [room()]})
        self.assertEqual(self.store.apollo_handled_seq("room-1"), 0)
        await w.handle_state({"rooms": [room()]})
        self.assertEqual(self.actions.await_count, 2)
        self.assertEqual(self.store.apollo_handled_seq("room-1"), 5)

    async def test_mcp_friend_signals(self):
        api = McpApolloApi("https://apollo.example/mcp")
        responses = {
            "apollo_list_notes": {"notes": [{"owner": PEER}]},
            "apollo_list_stories": {"stories": [
                {"id": "s1", "author": {"id": "private-friend"}, "public": False},
                {"id": "s2", "author": {"id": "public-person"}, "public": True},
                {"id": "mine", "author": {"id": NIB}, "public": False},
            ]},
            "apollo_get_story_share_recipients": {"recipients": ["story-friend"], "sent": []},
        }
        api.call_tool = AsyncMock(side_effect=lambda name, args=None: responses[name])
        self.assertIn(PEER, await api.friend_ids(PEER, NIB))
        self.assertEqual(api.call_tool.await_count, 1)
        found = await api.friend_ids("stranger", NIB)
        self.assertNotIn("stranger", found)
        self.assertNotIn("public-person", found)
        self.assertTrue({"private-friend", "story-friend"} <= found)

    async def test_cog_passes_selected_apollo_server_to_runtime(self):
        store = MagicMock()
        store.mcp_servers.return_value = (
            McpServer("weather", "https://w.example/mcp"),
            McpServer("apollo-social", "https://a.example/mcp"),
        )
        runtime = MagicMock()
        runtime.ask_overflow = AsyncMock(return_value="done")
        runtime_config = SimpleNamespace(mcp_servers=store.mcp_servers.return_value)

        def loop(**kwargs):
            def decorate(fn):
                wrapped = MagicMock()
                wrapped.before_loop = lambda f: f
                return wrapped
            return decorate

        with patch.object(cog, "store", store, create=True), \
             patch.object(cog, "runtime", runtime, create=True), \
             patch.object(cog, "_config", return_value=runtime_config), \
             patch.object(cog, "_configured", return_value=True), \
             patch.object(cog.tasks, "loop", side_effect=loop), \
             patch.dict(os.environ, {"APOLLO_WATCHER_ENABLED": "true", "APOLLO_SESSION_TOKEN": "",
                                     "APOLLO_ALLOW_ACTIONS": "true", "APOLLO_MCP_NAME": ""}):
            w = cog._start_apollo_watcher()
            self.assertIsNotNone(w)
            await w.action_turn("prompt", {"roomId": "room-1"})
        kwargs = runtime.ask_overflow.await_args.kwargs
        self.assertEqual(kwargs["turn_slot"], "apollo")
        self.assertEqual(kwargs["apollo_policy"], {"roomId": "room-1", "server": "apollo-social"})


if __name__ == "__main__":
    unittest.main()
