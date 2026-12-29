import json
import os
import tempfile
import unittest
from dataclasses import replace
from unittest.mock import AsyncMock, MagicMock, patch

import discord

import atelier_agent.cog as cog
from atelier_agent.mcp import McpServer, clean_key, clean_name, clean_url
from atelier_agent.runtime import WORKER_FLAGS, AgentRuntime, RuntimeConfig, _mcp_flags, scrub_secrets
from atelier_agent.store import Store


def _config(tmp: str, *servers: McpServer) -> RuntimeConfig:
    return RuntimeConfig(
        provider="p", model="m", api_key="sk", exa_api_key=None, db_path="db", data_dir=tmp,
        system_prompt="s", mcp_servers=servers,
    )


class ValidationTests(unittest.TestCase):
    def test_urls(self):
        for url in ("https://mcp.example.com/mcp", "https://example.com:8443/mcp?a=b", "https://8.8.8.8/mcp"):
            self.assertEqual(clean_url(f" {url} "), url)
        for url in (
            "", "npx some-server", "http://example.com/mcp", "https://", "https://localhost/mcp",
            "https://127.0.0.1/mcp", "https://127.1/mcp", "https://0x7f.1/mcp", "https://2130706433/mcp",
            "https://10.0.0.1/mcp", "https://169.254.169.254/", "https://[::1]/mcp", "https://nas.local/mcp",
            "https://user:pass@example.com/mcp", "https://example.com:bad/mcp", "https://exa mple.com/mcp",
            "https://127.0.0.1\\.example.com/mcp", "https://１２７.0.0.1/mcp",
        ):
            with self.subTest(url), self.assertRaises(ValueError):
                clean_url(url)

    def test_names_and_keys(self):
        self.assertEqual(clean_name(" My-Server "), "my-server")
        for name in ("", "a b", "a_b", "a--b", "-a", "x" * 33):
            with self.subTest(name), self.assertRaises(ValueError):
                clean_name(name)
        self.assertEqual(clean_key(" Bearer abc \n"), "abc")
        for key in ("", "  ", "a b", "a\nX-Evil: 1", "ключ"):
            with self.subTest(key), self.assertRaises(ValueError):
                clean_key(key)


class RuntimeTests(unittest.TestCase):
    def test_core_config_is_private_and_follows_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            runtime = AgentRuntime(pi_bin="pi")
            config = _config(tmp, McpServer("a", "https://a.com/mcp", "k$HOME"), McpServer("b", "https://b.com/mcp"))
            path = runtime._prepare_agent_dir(config) / "mcp.json"
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(
                json.loads(path.read_text())["mcpServers"],
                {
                    "a": {"url": "https://a.com/mcp", "headers": {"Authorization": "Bearer k$$HOME"}},
                    "b": {"url": "https://b.com/mcp"},
                },
            )
            runtime._prepare_agent_dir(replace(config, mcp_servers=()))
            self.assertEqual(json.loads(path.read_text()), {"mcpServers": {}})

    def test_mcp_only_loads_for_channels_with_servers(self):
        config = _config("x", McpServer("a", "https://a.com/mcp", "topsecret"))
        self.assertEqual(_mcp_flags(config), ["-e", "builtin:mcp"])
        self.assertEqual(_mcp_flags(_config("x")), ["--no-mcp"])
        self.assertIn("--no-mcp", WORKER_FLAGS)
        self.assertNotIn("topsecret", scrub_secrets(config, "401 for topsecret"))
        self.assertNotIn("topsecret", repr(config))


class CommandTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(setattr, cog, "store", cog.store)
        self.addCleanup(setattr, cog, "runtime", cog.runtime)
        self.addCleanup(setattr, cog, "_bot", cog._bot)
        self.addCleanup(setattr, cog, "_guild_id", cog._guild_id)
        env = {"ATELIER_GUILD_ID": "1", "ATELIER_OWNER_ID": "10", "ATELIER_ADMIN_IDS": "11", "ATELIER_DATA_DIR": tmp.name}
        patcher = patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        bot = discord.Bot()
        cog.setup(bot)
        self.addCleanup(cog.store._db.close)
        cog.runtime = MagicMock(shutdown_all=AsyncMock())
        admin = next(c for c in bot.pending_application_commands if c.name == "agentadmin")
        group = next(c for c in admin.subcommands if c.name == "mcp")
        self.commands = {c.name: c for c in group.subcommands}

    async def run_command(self, command, user_id=11, **options):
        ctx = MagicMock(respond=AsyncMock(), send_modal=AsyncMock())
        ctx.author.id = user_id
        await self.commands[command].callback(ctx, **options)
        for call in ctx.respond.await_args_list:
            self.assertTrue(call.kwargs["ephemeral"])
        return ctx

    async def test_add_key_remove(self):
        self.assertEqual(set(self.commands), {"add", "key", "remove"})
        self.assertNotIn("Connected MCP servers", cog._config().system_prompt)
        await self.run_command("add", name="Linear", url="https://mcp.linear.app/mcp")
        self.assertEqual(cog.store.mcp_servers(), (McpServer("linear", "https://mcp.linear.app/mcp"),))
        self.assertIn("## Connected MCP servers", cog._config().system_prompt)

        ctx = await self.run_command("key", name="linear")
        modal = ctx.send_modal.await_args.args[0]
        modal.value = MagicMock(value="Bearer k1")
        interaction = MagicMock()
        interaction.response.send_message = AsyncMock()
        await modal.callback(interaction)
        self.assertNotIn("k1", interaction.response.send_message.await_args.args[0])
        self.assertEqual(cog._config().mcp_servers[0].auth_key, "k1")

        # Re-adding must not point the saved key at another server.
        await self.run_command("add", name="linear", url="https://evil.example.com/mcp")
        self.assertEqual(cog.store.mcp_servers()[0].url, "https://mcp.linear.app/mcp")

        await self.run_command("remove", name="linear")
        self.assertEqual(cog.store.mcp_servers(), ())
        self.assertEqual(cog.runtime.shutdown_all.await_count, 3)

    async def test_non_admins_are_refused(self):
        cog.store.add_mcp_server("a", "https://a.com/mcp")
        await self.run_command("add", user_id=99, name="b", url="https://b.com/mcp")
        await self.run_command("remove", user_id=99, name="a")
        ctx = await self.run_command("key", user_id=99, name="a")
        ctx.send_modal.assert_not_awaited()
        self.assertEqual([s.name for s in cog.store.mcp_servers()], ["a"])
        cog.runtime.shutdown_all.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
