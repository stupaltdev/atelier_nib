import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import atelier_agent.cog as cog
from atelier_agent.apollo_watcher import (
    DEFAULT_USER_ID,
    ApolloApi,
    ApolloUnavailable,
    ApolloWatcher,
    ApolloWatcherConfig,
    build_reply_prompt,
)
from atelier_agent.runtime import STRIPPED_ENV
from atelier_agent.store import Store

NIB = DEFAULT_USER_ID
PEER = "11111111-1111-1111-1111-111111111111"


def _msg(seq, *, own=False, text="hi", **extra):
    return {"seq": seq, "sender": NIB if own else PEER, "sent": own, "text": text, **extra}


def _dm(room_id="room-1", messages=(), unread=True, peer=PEER):
    return {
        "id": room_id,
        "members": [{"id": peer, "name": "pal", "username": "pal"}],
        "messages": list(messages),
        "unread": unread,
        "canSend": True,
    }


def _group(room_id="group-1", messages=(), unread=True):
    return {
        "id": room_id,
        "members": [{"id": PEER}, {"id": "22222222-2222-2222-2222-222222222222"}],
        "messages": list(messages),
        "unread": unread,
        "group": {"name": "Atelier"},
    }


def _state(rooms=(), incoming=()):
    return {"rooms": list(rooms), "incoming": list(incoming), "friends": []}


class FakeApi:
    def __init__(self, responses):
        self.responses = list(responses)
        self.state_calls: list[str | None] = []
        self.accepted: list[str] = []
        self.reads: list[tuple[str, int, str | None]] = []

    async def get_state(self, etag):
        self.state_calls.append(etag)
        return self.responses.pop(0)

    async def accept_friend(self, user_id):
        self.accepted.append(user_id)

    async def mark_read(self, room_id, through, reminder=None):
        self.reads.append((room_id, through, reminder))


class WatcherTestCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "atelier.sqlite")
        self.turns: list[str] = []
        self.logs: list[str] = []
        self.now = 1_000_000.0

    def tearDown(self):
        self.tmp.cleanup()

    async def reply_turn(self, prompt):
        self.turns.append(prompt)
        return "done"

    async def log(self, line):
        self.logs.append(line)

    def watcher(self, api, **overrides):
        config = ApolloWatcherConfig(enabled=True, token="t", **overrides)
        return ApolloWatcher(config, api, self.store, self.reply_turn, log=self.log, clock=lambda: self.now)


class ConfigTests(unittest.TestCase):
    def test_off_by_default(self):
        self.assertFalse(ApolloWatcherConfig.from_env({}).enabled)
        self.assertFalse(ApolloWatcherConfig.from_env({"APOLLO_SESSION_TOKEN": "x"}).enabled)
        # Enabled without a token means MCP mode; startup then checks an Apollo MCP server is connected.
        no_token = ApolloWatcherConfig.from_env({"APOLLO_WATCHER_ENABLED": "true"})
        self.assertTrue(no_token.enabled)
        self.assertEqual(no_token.mode, "mcp")

    def test_on_with_flag_and_token(self):
        cfg = ApolloWatcherConfig.from_env({"APOLLO_WATCHER_ENABLED": "true", "APOLLO_SESSION_TOKEN": "secret-session-token"})
        self.assertTrue(cfg.enabled)
        self.assertEqual(cfg.poll_seconds, 30.0)
        self.assertTrue(cfg.accept_friends)
        self.assertTrue(cfg.auto_reply)
        self.assertFalse(cfg.reply_groups)
        self.assertEqual(cfg.user_id, NIB)
        self.assertEqual(cfg.mode, "token")
        self.assertNotIn("secret-session-token", repr(cfg))

    def test_overrides(self):
        cfg = ApolloWatcherConfig.from_env({
            "APOLLO_WATCHER_ENABLED": "1",
            "APOLLO_SESSION_TOKEN": "x",
            "APOLLO_POLL_SECONDS": "2",
            "APOLLO_AUTO_ACCEPT_FRIENDS": "off",
            "APOLLO_AUTO_REPLY": "false",
            "APOLLO_REPLY_LIMIT_PER_HOUR": "3",
            "APOLLO_LOG_CHANNEL_ID": "123",
        })
        self.assertEqual(cfg.poll_seconds, 5.0)
        self.assertFalse(cfg.accept_friends)
        self.assertFalse(cfg.auto_reply)
        self.assertEqual(cfg.reply_limit_per_hour, 3)
        self.assertEqual(cfg.log_channel_id, 123)

    def test_token_not_passed_to_pi(self):
        self.assertIn("APOLLO_SESSION_TOKEN", STRIPPED_ENV)


class PollTests(WatcherTestCase):
    async def test_304_is_noop(self):
        api = FakeApi([(200, "e1", _state([_dm(messages=[_msg(5)])])), (304, "e1", None)])
        w = self.watcher(api)
        self.assertEqual(await w.poll_once(), "handled")
        self.assertEqual(len(self.turns), 1)
        self.assertEqual(await w.poll_once(), "unchanged")
        self.assertEqual(len(self.turns), 1)
        self.assertEqual(api.state_calls, [None, "e1"])

    async def test_same_body_without_etag_is_noop(self):
        state = _state([_dm(messages=[_msg(5)], unread=False)])
        api = FakeApi([(200, None, state), (200, None, state)])
        w = self.watcher(api)
        self.assertEqual(await w.poll_once(), "handled")
        self.assertEqual(await w.poll_once(), "unchanged")


class FriendTests(WatcherTestCase):
    async def test_accepts_incoming_without_model(self):
        api = FakeApi([])
        w = self.watcher(api)
        await w.handle_state(_state(incoming=[{"id": "u1", "username": "one"}, {"id": "u2", "username": "two"}]))
        self.assertEqual(api.accepted, ["u1", "u2"])
        self.assertEqual(self.turns, [])
        self.assertEqual(len(self.logs), 2)

    async def test_accept_can_be_disabled(self):
        api = FakeApi([])
        w = self.watcher(api, accept_friends=False)
        await w.handle_state(_state(incoming=[{"id": "u1"}]))
        self.assertEqual(api.accepted, [])


class ReplyTests(WatcherTestCase):
    async def test_replies_to_unread_dm_and_marks_read(self):
        api = FakeApi([])
        w = self.watcher(api)
        await w.handle_state(_state([_dm(messages=[_msg(4, own=True), _msg(5)])]))
        self.assertEqual(len(self.turns), 1)
        self.assertIn("room-1", self.turns[0])
        self.assertIn("apollo_send_message", self.turns[0])
        self.assertEqual(api.reads, [("room-1", 5, None)])
        self.assertEqual(self.store.apollo_handled_seq("room-1"), 5)

    async def test_skips_when_latest_is_own(self):
        api = FakeApi([])
        w = self.watcher(api)
        await w.handle_state(_state([_dm(messages=[_msg(5), _msg(6, own=True)])]))
        self.assertEqual(self.turns, [])
        self.assertEqual(api.reads, [])

    async def test_skips_read_dms_and_groups(self):
        api = FakeApi([])
        w = self.watcher(api)
        await w.handle_state(_state([
            _dm("read", messages=[_msg(5)], unread=False),
            _group(messages=[_msg(9)]),
        ]))
        self.assertEqual(self.turns, [])

    async def test_groups_when_enabled(self):
        api = FakeApi([])
        w = self.watcher(api, reply_groups=True)
        await w.handle_state(_state([_group(messages=[_msg(9)])]))
        self.assertEqual(len(self.turns), 1)

    async def test_auto_reply_off(self):
        api = FakeApi([])
        w = self.watcher(api, auto_reply=False)
        await w.handle_state(_state([_dm(messages=[_msg(5)])]))
        self.assertEqual(self.turns, [])

    async def test_unsent_latest_is_marked_read_without_reply(self):
        api = FakeApi([])
        w = self.watcher(api)
        await w.handle_state(_state([_dm(messages=[_msg(5, unsent=True)])]))
        self.assertEqual(self.turns, [])
        self.assertEqual(api.reads, [("room-1", 5, None)])

    async def test_dedupe_same_seq(self):
        api = FakeApi([])
        w = self.watcher(api)
        room = _dm(messages=[_msg(5)])
        await w.handle_state(_state([room]))
        await w.handle_state(_state([room]))
        # A fresh watcher (restart) still remembers through the store.
        w2 = self.watcher(api)
        await w2.handle_state(_state([room]))
        self.assertEqual(len(self.turns), 1)
        # A newer message gets its own reply.
        await w.handle_state(_state([_dm(messages=[_msg(5), _msg(7)])]))
        self.assertEqual(len(self.turns), 2)

    async def test_rate_cap_skips_and_marks_read(self):
        api = FakeApi([])
        w = self.watcher(api, reply_limit_per_hour=2)
        for seq in (1, 2, 3):
            await w.handle_state(_state([_dm(messages=[_msg(seq)])]))
        self.assertEqual(len(self.turns), 2)
        self.assertEqual(api.reads[-1], ("room-1", 3, None))
        self.assertEqual(self.store.apollo_handled_seq("room-1"), 3)
        self.assertTrue(any("limit" in line for line in self.logs))
        # An hour later the cap resets.
        self.now += 3601
        await w.handle_state(_state([_dm(messages=[_msg(4)])]))
        self.assertEqual(len(self.turns), 3)

    async def test_failed_turn_retries_then_gives_up(self):
        api = FakeApi([])
        w = self.watcher(api)
        w.reply_turn = AsyncMock(side_effect=RuntimeError("boom"))
        room = _dm(messages=[_msg(5)])
        await w.handle_state(_state([room]))
        self.assertEqual(self.store.apollo_handled_seq("room-1"), 0)
        self.assertTrue(w._retry)
        await w.handle_state(_state([room]))
        await w.handle_state(_state([room]))
        self.assertEqual(w.reply_turn.await_count, 3)
        self.assertEqual(self.store.apollo_handled_seq("room-1"), 5)
        await w.handle_state(_state([room]))
        self.assertEqual(w.reply_turn.await_count, 3)

    async def test_retry_refetches_state_instead_of_304(self):
        api = FakeApi([(200, "e1", _state([_dm(messages=[_msg(5)])])), (200, "e1", _state([_dm(messages=[_msg(5)])]))])
        w = self.watcher(api)
        w.reply_turn = AsyncMock(side_effect=[RuntimeError("boom"), "ok"])
        await w.poll_once()
        await w.poll_once()
        self.assertEqual(api.state_calls, [None, None])
        self.assertEqual(w.reply_turn.await_count, 2)
        self.assertEqual(self.store.apollo_handled_seq("room-1"), 5)

    async def test_unavailable_leaves_chat_unread(self):
        api = FakeApi([])
        w = self.watcher(api)
        w.reply_turn = AsyncMock(side_effect=ApolloUnavailable("no MCP"))
        for _ in range(5):
            await w.handle_state(_state([_dm(messages=[_msg(5)])]))
        self.assertEqual(api.reads, [])
        self.assertEqual(self.store.apollo_handled_seq("room-1"), 0)
        self.assertEqual(self.store.apollo_reply_count(PEER, 0), 0)

    async def test_manual_unread_reminder_is_passed(self):
        api = FakeApi([])
        w = self.watcher(api)
        room = _dm(messages=[_msg(5)])
        room["reminder"] = "marker"
        await w.handle_state(_state([room]))
        self.assertEqual(api.reads, [("room-1", 5, "marker")])


class PromptTests(unittest.TestCase):
    def test_prompt_names_room_and_tools(self):
        text = build_reply_prompt(_dm(messages=[_msg(5)]), _msg(5), NIB)
        for needle in ("room-1", "apollo_read_chat", "apollo_send_message", "apollo_mark_chat_read", "@pal"):
            self.assertIn(needle, text)


class _FakeResponse:
    def __init__(self, status, headers, body=b""):
        self.status = status
        self.headers = headers
        self._body = body

    async def read(self):
        return self._body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class _FakeSession:
    closed = False

    def __init__(self, response):
        self.response = response
        self.calls = []

    def get(self, url, headers):
        self.calls.append((url, headers))
        return self.response

    def post(self, url, headers, json):
        self.calls.append((url, headers, json))
        return self.response


class HttpTests(unittest.IsolatedAsyncioTestCase):
    async def test_conditional_get_headers_and_304(self):
        session = _FakeSession(_FakeResponse(304, {"ETag": "e1"}))
        api = ApolloApi(ApolloWatcherConfig(enabled=True, token="secret"), session=session)
        status, etag, state = await api.get_state("e1")
        self.assertEqual((status, etag, state), (304, "e1", None))
        url, headers = session.calls[0]
        self.assertTrue(url.endswith("/state"))
        self.assertEqual(headers["If-None-Match"], "e1")
        self.assertEqual(headers["User-Agent"], "curl/8.4.0")
        self.assertEqual(headers["X-Huddle-Timeline"], "1")
        self.assertEqual(headers["Authorization"], "Bearer secret")

    async def test_accept_and_mark_read_bodies(self):
        session = _FakeSession(_FakeResponse(200, {}))
        api = ApolloApi(ApolloWatcherConfig(enabled=True, token="secret"), session=session)
        await api.accept_friend("u1")
        await api.mark_read("room-1", 7)
        self.assertEqual(session.calls[0][2], {"user": "u1", "action": "accept"})
        self.assertTrue(session.calls[0][0].endswith("/links"))
        self.assertEqual(session.calls[1][2], {"action": "read", "through": 7})
        self.assertTrue(session.calls[1][0].endswith("/rooms/room-1"))


class CogHookTests(unittest.TestCase):
    def test_start_is_noop_when_disabled(self):
        self.assertIsNone(cog._start_apollo_watcher())



from atelier_agent.apollo_watcher import ApolloError, McpApolloApi, _parse_mcp_response, pick_mcp_server
from atelier_agent.mcp import McpServer


def _tool_result(data, error=False):
    result = {"content": [{"type": "text", "text": json.dumps(data)}]}
    if error:
        result = {"content": [{"type": "text", "text": "Request unavailable."}], "isError": True}
    return {"jsonrpc": "2.0", "result": result}


class _McpResponse:
    def __init__(self, status, headers, body=""):
        self.status = status
        self.headers = headers
        self._body = body

    async def text(self):
        return self._body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class FakeMcpSession:
    """Answers initialize and tools/call. Tool replies can be JSON or SSE."""

    closed = False

    def __init__(self, tools, sse=False, expire_once=False):
        self.tools = tools
        self.sse = sse
        self.expire_once = expire_once
        self.requests: list[tuple[dict, dict]] = []
        self.sessions = 0

    def post(self, url, headers, json):
        payload = json
        self.requests.append((payload, dict(headers)))
        method = payload.get("method")
        if method == "initialize":
            self.sessions += 1
            body = {"jsonrpc": "2.0", "id": payload["id"], "result": {"protocolVersion": "2025-03-26"}}
            return _McpResponse(200, {"Content-Type": "application/json", "Mcp-Session-Id": f"s{self.sessions}"}, _dumps(body))
        if method == "notifications/initialized":
            return _McpResponse(202, {}, "")
        if self.expire_once:
            self.expire_once = False
            return _McpResponse(404, {}, "")
        name = payload["params"]["name"]
        reply = self.tools[name](payload["params"].get("arguments") or {})
        reply = {**reply, "id": payload["id"]}
        if self.sse:
            text = f"event: message\ndata: {_dumps(reply)}\n\n"
            return _McpResponse(200, {"Content-Type": "text/event-stream"}, text)
        return _McpResponse(200, {"Content-Type": "application/json"}, _dumps(reply))


def _dumps(obj):
    return json.dumps(obj)


def _tools(rooms=(), notifications=(), friend_requests=(), legacy=False):
    calls = []

    def list_chats(args):
        calls.append(("apollo_list_chats", args))
        return _tool_result({"count": len(rooms), "rooms": list(rooms)})

    def list_notifications(args):
        calls.append(("apollo_list_notifications", args))
        return _tool_result({"items": list(notifications), "more": False})

    def accept(args):
        calls.append(("apollo_accept_friend", args))
        return _tool_result({"ok": True})

    def mark(args):
        calls.append(("apollo_mark_chat_read", args))
        return _tool_result({"ok": True})

    def list_friend_requests(args):
        calls.append(("apollo_list_friend_requests", args))
        if legacy:
            # Live older servers return an MCP tool error for an unknown tool.
            return {
                "jsonrpc": "2.0",
                "result": {
                    "isError": True,
                    "content": [{"type": "text", "text": "MCP error -32602: Tool apollo_list_friend_requests not found"}],
                },
            }
        return _tool_result({"incoming": list(friend_requests), "outgoing": []})

    return calls, {
        "apollo_list_chats": list_chats,
        "apollo_list_friend_requests": list_friend_requests,
        "apollo_list_notifications": list_notifications,
        "apollo_accept_friend": accept,
        "apollo_mark_chat_read": mark,
    }


class McpPickTests(unittest.TestCase):
    def test_pick_by_name(self):
        servers = [McpServer("weather", "https://w.example/mcp"), McpServer("apollo-social", "https://a.example/mcp", "k")]
        self.assertEqual(pick_mcp_server(servers).name, "apollo-social")
        self.assertEqual(pick_mcp_server(servers, "weather").name, "weather")
        self.assertIsNone(pick_mcp_server(servers, "missing"))
        self.assertIsNone(pick_mcp_server([servers[0]]))

    def test_mcp_name_override_from_env(self):
        cfg = ApolloWatcherConfig.from_env({"APOLLO_WATCHER_ENABLED": "1", "APOLLO_MCP_NAME": "MyApollo"})
        self.assertEqual(cfg.mcp_name, "myapollo")


class McpApiTests(unittest.IsolatedAsyncioTestCase):
    async def test_initialize_session_auth_and_sse(self):
        calls, tools = _tools(rooms=[_dm(messages=[_msg(5)])], notifications=[
            {"kind": "request", "actor": PEER, "name": "pal"},
            {"kind": "message", "actor": "other"},
            {"kind": "request", "actor": {"id": "u9"}, "name": "nine"},
        ], legacy=True)
        session = FakeMcpSession(tools, sse=True)
        api = McpApolloApi("https://apollo.example/mcp", "mcp-key", session=session)
        status, etag, state = await api.get_state(None)
        self.assertEqual((status, etag), (200, None))
        self.assertEqual(state["rooms"][0]["id"], "room-1")
        self.assertEqual(state["incoming"], [{"id": PEER, "username": "pal"}, {"id": "u9", "username": "nine"}])
        methods = [p.get("method") for p, _ in session.requests]
        self.assertEqual(methods, ["initialize", "notifications/initialized", "tools/call", "tools/call", "tools/call"])
        self.assertEqual([name for name, _ in calls], ["apollo_list_chats", "apollo_list_friend_requests", "apollo_list_notifications"])
        self.assertEqual(session.requests[0][1]["Authorization"], "Bearer mcp-key")
        self.assertIn("text/event-stream", session.requests[0][1]["Accept"])
        self.assertEqual(session.requests[2][1]["Mcp-Session-Id"], "s1")
        # Second poll reuses the session.
        await api.get_state(None)
        self.assertEqual(session.sessions, 1)

    async def test_accept_and_mark_read_call_tools(self):
        calls, tools = _tools()
        api = McpApolloApi("https://apollo.example/mcp", "", session=FakeMcpSession(tools))
        await api.accept_friend("u1")
        await api.mark_read("room-1", 7, "marker")
        self.assertEqual(calls, [
            ("apollo_accept_friend", {"userId": "u1"}),
            ("apollo_mark_chat_read", {"roomId": "room-1", "through": 7, "reminder": "marker"}),
        ])

    async def test_expired_session_reinitializes(self):
        calls, tools = _tools()
        session = FakeMcpSession(tools, expire_once=True)
        api = McpApolloApi("https://apollo.example/mcp", "", session=session)
        await api.accept_friend("u1")
        self.assertEqual(session.sessions, 2)
        self.assertEqual(calls, [("apollo_accept_friend", {"userId": "u1"})])

    async def test_tool_error_raises(self):
        _, tools = _tools()
        tools["apollo_accept_friend"] = lambda args: _tool_result(None, error=True)
        api = McpApolloApi("https://apollo.example/mcp", "", session=FakeMcpSession(tools))
        with self.assertRaises(ApolloError):
            await api.accept_friend("u1")

    def test_parse_sse_picks_matching_id(self):
        body = 'data: {"jsonrpc":"2.0","method":"notifications/progress"}\n\ndata: {"jsonrpc":"2.0","id":4,"result":{}}\n\n'
        self.assertEqual(_parse_mcp_response("text/event-stream", body, 4)["id"], 4)

    async def test_friend_requests_jsonrpc_missing_tool_falls_back(self):
        calls, tools = _tools(notifications=[{"kind": "request", "actor": "u1", "name": "one"}], legacy=True)
        tools["apollo_list_friend_requests"] = lambda args: {
            "jsonrpc": "2.0", "error": {"code": -32601, "message": "Method not found"}
        }
        api = McpApolloApi("https://apollo.example/mcp", "", session=FakeMcpSession(tools, sse=True))
        _, _, state = await api.get_state(None)
        self.assertEqual(state["incoming"], [{"id": "u1", "username": "one"}])

    async def test_friend_requests_other_errors_do_not_fall_back(self):
        calls, tools = _tools(notifications=[{"kind": "request", "actor": "u1", "name": "one"}])
        tools["apollo_list_friend_requests"] = lambda args: _tool_result(None, error=True)
        api = McpApolloApi("https://apollo.example/mcp", "", session=FakeMcpSession(tools, sse=True))
        with self.assertRaises(ApolloError):
            await api.get_state(None)
        tools["apollo_list_friend_requests"] = lambda args: _tool_result({"unexpected": []})
        with self.assertRaises(ApolloError):
            await api.get_state(None)
        self.assertFalse(any(name == "apollo_list_notifications" for name, _ in calls))

    async def test_fallback_picks_up_server_upgrade(self):
        calls, tools = _tools(notifications=[], legacy=True)
        api = McpApolloApi("https://apollo.example/mcp", "", session=FakeMcpSession(tools, sse=True))
        _, _, state = await api.get_state(None)
        self.assertEqual(state["incoming"], [])
        tools["apollo_list_friend_requests"] = lambda args: _tool_result({
            "incoming": [{"userId": "u2", "username": None, "name": "Two"}],
            "outgoing": [{"userId": "u3", "username": "three", "name": "Three"}],
        })
        calls.clear()
        _, _, state = await api.get_state(None)
        self.assertEqual(state["incoming"], [{"id": "u2", "username": "", "name": "Two"}])
        self.assertEqual(calls, [("apollo_list_chats", {})])

    async def test_skips_friend_poll_when_accepting_is_disabled(self):
        calls, tools = _tools()
        api = McpApolloApi("https://apollo.example/mcp", "", session=FakeMcpSession(tools), include_friends=False)
        await api.get_state(None)
        self.assertEqual(calls, [("apollo_list_chats", {})])


class McpWatcherTests(WatcherTestCase):
    async def test_mcp_mode_accepts_friends_and_replies(self):
        calls, tools = _tools(
            rooms=[_dm(messages=[_msg(5)])],
            friend_requests=[{"userId": "u1", "username": "one", "name": "One", "created": 100}],
            notifications=[{"kind": "request", "actor": "stale", "name": "stale"}],
        )
        api = McpApolloApi("https://apollo.example/mcp", "k", session=FakeMcpSession(tools))
        w = self.watcher(api)
        self.assertEqual(await w.poll_once(), "handled")
        self.assertIn(("apollo_accept_friend", {"userId": "u1"}), calls)
        self.assertNotIn(("apollo_accept_friend", {"userId": "stale"}), calls)
        self.assertIn(("apollo_list_friend_requests", {}), calls)
        self.assertFalse(any(name == "apollo_list_notifications" for name, _ in calls))
        self.assertEqual(len(self.turns), 1)
        self.assertIn(("apollo_mark_chat_read", {"roomId": "room-1", "through": 5}), calls)
        # Nothing changed: the hashed poll result is a no-op.
        self.assertEqual(await w.poll_once(), "unchanged")
        self.assertEqual(len(self.turns), 1)

    async def test_volatile_fields_do_not_count_as_change(self):
        room = _dm(messages=[_msg(5)], unread=False)
        room["members"][0]["lastSeen"] = 1
        api = FakeApi([(200, None, _state([room]))])
        w = self.watcher(api)
        self.assertEqual(await w.poll_once(), "handled")
        room2 = _dm(messages=[_msg(5)], unread=False)
        room2["members"][0]["lastSeen"] = 2
        api.responses.append((200, None, _state([room2])))
        self.assertEqual(await w.poll_once(), "unchanged")


class CogMcpModeTests(unittest.TestCase):
    def test_no_token_without_apollo_server_stays_off(self):
        old_store = cog.store
        try:
            with tempfile.TemporaryDirectory() as tmp:
                cog.store = Store(Path(tmp) / "a.sqlite")
                with patch.dict(os.environ, {"APOLLO_WATCHER_ENABLED": "true", "APOLLO_SESSION_TOKEN": ""}):
                    self.assertIsNone(cog._start_apollo_watcher())
        finally:
            cog.store = old_store


if __name__ == "__main__":
    unittest.main()
