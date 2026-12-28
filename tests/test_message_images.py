import asyncio
import base64
import io
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import discord
from PIL import Image

import atelier_agent.cog as cog
from atelier_agent.images import MAX_SIDE, prepare_image
from atelier_agent.jev import JevCandidate, JevResult
from tests import test_chime_in as chime

BEA = chime.BEA


def png(size=(8, 8), fmt="PNG") -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, "red").save(out, fmt)
    return out.getvalue()


def attachment(attachment_id, data=None, filename="code.png", content_type="image/png"):
    data = png() if data is None else data
    return SimpleNamespace(
        id=attachment_id, filename=filename, content_type=content_type, size=len(data), read=AsyncMock(return_value=data)
    )


class PrepareImageTests(unittest.TestCase):
    def test_small_image_is_kept_and_mime_comes_from_the_bytes(self):
        data = png(fmt="WEBP")
        self.assertEqual(prepare_image(data), (data, "image/webp"))

    def test_large_image_is_shrunk(self):
        data, mime = prepare_image(png((4000, 1000)))
        self.assertEqual(mime, "image/jpeg")
        self.assertEqual(Image.open(io.BytesIO(data)).size, (MAX_SIDE, 500))

    def test_broken_or_unsupported_files_are_skipped(self):
        self.assertIsNone(prepare_image(b"not an image"))
        self.assertIsNone(prepare_image(png((50, 50))[:60]))
        self.assertIsNone(prepare_image(png(fmt="BMP")))


class MessageImageTests(chime.ChimeInTests):
    def setUp(self):
        super().setUp()
        cog._image_tasks.clear()
        self.store.set_opt(BEA, "in")

    async def _post_image(self, channel, *attachments, author_id=chime.ALICE):
        message = self._message(channel, "look at this code i got an error", author_id)
        message.attachments = list(attachments)
        await self._send(message)
        await cog._wait_for_images(channel.id)
        return message

    def _count(self, message):
        return self.store.image_counts([message.id]).get(message.id, 0)

    async def test_mention_right_after_an_image_waits_and_marks_it_in_context(self):
        self.jev.side_effect = None
        self.jev.return_value = JevResult()
        channel = self._channel()
        slow = attachment(1)

        async def read():
            await asyncio.sleep(0.05)
            return png()

        slow.read = read
        photo = self._message(channel, "look at this code i got an error")
        photo.attachments = [slow]
        await self.bot.listeners["on_message"](photo)
        self.assertEqual(self._count(photo), 0)
        ping = self._message(channel, f"<@{chime.BOT_ID}> what's up with alice's code?", BEA)
        ping.mentions = [self.bot.user]
        await self._send(ping)
        turn = cog.runtime.ask.await_args.args[2]
        self.assertIn(f"[msg:{photo.id}]: look at this code i got an error [attachment: code.png] [1 image saved]", turn)

    async def test_oldest_images_are_dropped_per_channel(self):
        with patch.dict("os.environ", {"ATELIER_SAVED_IMAGES": "2"}):
            channel, other = self._channel(100), self._channel(200)
            elsewhere = await self._post_image(other, attachment(9))
            messages = [await self._post_image(channel, attachment(i)) for i in (1, 2, 3)]
        self.assertEqual([self._count(m) for m in messages], [0, 1, 1])
        self.assertEqual(self._count(elsewhere), 1)

    async def test_zero_limit_private_channels_and_strangers_save_nothing(self):
        with patch.dict("os.environ", {"ATELIER_SAVED_IMAGES": "0"}):
            self.assertEqual(self._count(await self._post_image(self._channel(), attachment(1))), 0)
        self.assertEqual(self._count(await self._post_image(self._channel(300, public=False), attachment(2))), 0)
        self.assertEqual(self._count(await self._post_image(self._channel(), attachment(3), author_id=777)), 0)

    async def test_images_go_away_with_the_message_attachment_or_author(self):
        channel = self._channel()
        deleted, edited, opted_out = [
            await self._post_image(channel, attachment(i), attachment(i + 1)) for i in (1, 3, 5)
        ]
        await self.bot.listeners["on_raw_message_delete"](SimpleNamespace(message_id=deleted.id))
        self.assertEqual(self._count(deleted), 0)
        await self.bot.listeners["on_raw_message_edit"](
            SimpleNamespace(message_id=edited.id, data={"content": "hi", "attachments": [{"id": "4"}]})
        )
        self.assertEqual(self._count(edited), 1)
        self.store.set_opt(chime.ALICE, "out")
        self.assertEqual(self._count(opted_out), 0)
        # A download that finishes after the opt-out must not bring anything back.
        self.store.add_image(opted_out.id, 5, "a.png", "image/png", b"x", 30)
        self.assertEqual(self._count(opted_out), 0)

    async def test_jev_reaction_turn_gets_the_image(self):
        self.jev.side_effect = lambda _cfg, messages, **_kw: JevResult(
            candidate=JevCandidate(messages[-1].id, "sob", "sob=0.9", 0.9)
        )
        await self._post_image(self._channel(), attachment(1))
        _cid, _cfg, turn, images = cog.runtime.ask_overflow.await_args.args
        self.assertEqual([base64.b64decode(i["data"]) for i in images], [png()])
        self.assertIn("[1 image attached]", turn)

    async def test_joining_in_on_a_reaction_gets_the_image(self):
        self.jev.side_effect = None
        self.jev.return_value = JevResult()
        channel = self._channel()
        photo = await self._post_image(channel, attachment(1))
        reactor = SimpleNamespace(id=BEA, name="bea", global_name="Bea", bot=False)
        channel.guild.get_channel = lambda _cid: channel
        await self.bot.listeners["on_raw_reaction_add"](
            SimpleNamespace(
                guild_id=1, channel_id=channel.id, message_id=photo.id, user_id=BEA, member=reactor,
                emoji=discord.PartialEmoji(name="😭"),
            )
        )
        self.assertEqual(len(cog.runtime.ask_overflow.await_args.args[3]), 1)


# Only the setup is shared; the parent's own tests already run in their own file.
for _name in dir(chime.ChimeInTests):
    if _name.startswith("test_") and _name not in vars(MessageImageTests):
        setattr(MessageImageTests, _name, None)


if __name__ == "__main__":
    unittest.main()
