import asyncio
import gzip
import io
import socket
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import cv2
import numpy as np
from aiohttp import web
from aiohttp.test_utils import TestServer
from PIL import Image

import bot


def png(color: str) -> bytes:
    data = io.BytesIO()
    Image.new("RGB", (40, 30), color).save(data, "PNG")
    return data.getvalue()


def mp4() -> bytes:
    with tempfile.NamedTemporaryFile(suffix=".mp4") as video:
        writer = cv2.VideoWriter(video.name, cv2.VideoWriter_fourcc(*"mp4v"), 10, (64, 48))
        for shade in range(0, 200, 10):
            writer.write(np.full((48, 64, 3), shade, np.uint8))
        writer.release()
        return video.read()


class GifCommandTests(unittest.TestCase):
    def test_transparent_image_gets_a_white_background(self):
        image = Image.new("RGBA", (40, 30))
        image.paste("red", (0, 0, 20, 30))
        data = io.BytesIO()
        image.save(data, "PNG")

        result = Image.open(bot.to_gif(data.getvalue(), is_video=False))

        self.assertEqual((result.format, result.size), ("GIF", (40, 30)))
        result = result.convert("RGB")
        self.assertEqual(result.getpixel((5, 15)), (255, 0, 0))
        self.assertEqual(result.getpixel((35, 15)), (255, 255, 255))

    def test_still_picture_of_an_animated_png_is_not_a_frame(self):
        still, first, second = (Image.new("RGB", (40, 30), c) for c in ("green", "red", "blue"))
        data = io.BytesIO()
        still.save(data, "PNG", save_all=True, append_images=[first, second], default_image=True)

        result = Image.open(bot.to_gif(data.getvalue(), is_video=False))

        self.assertEqual(result.n_frames, 2)
        self.assertEqual(result.convert("RGB").getpixel((5, 5)), (255, 0, 0))

    def test_video_becomes_a_gif(self):
        result = Image.open(bot.to_gif(mp4(), is_video=True))

        self.assertEqual((result.format, result.size, result.n_frames), ("GIF", (64, 48), 20))
        self.assertEqual(result.info["duration"], 100)


class GifLinkTests(unittest.IsolatedAsyncioTestCase):
    """The internet is one local server: whatever address the bot connects to, it ends up there.

    The check for public addresses is never patched. Without it, the blocked links below
    would reach the server, which self.connections would show.
    """

    PUBLIC = "http://93.184.216.34"
    FAILED = "Couldn't download that link. Try another one."

    async def asyncSetUp(self):
        app = web.Application()
        app.router.add_get("/{name}", self.serve)
        server = TestServer(app)
        await server.start_server()
        self.addAsyncCleanup(server.close)

        self.connections, self.requests = [], []
        loop = asyncio.get_running_loop()
        connect = loop.sock_connect

        def reroute(sock, address):
            self.connections.append(address[0])
            return connect(sock, (server.host, server.port))

        patcher = patch.object(loop, "sock_connect", reroute)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def serve(self, request: web.Request) -> web.StreamResponse:
        self.requests.append(request)
        match request.match_info["name"]:
            case "image":
                return web.Response(body=png("red"), content_type="image/png")
            case "video":
                return web.Response(body=mp4(), content_type="video/mp4")
            case "page":
                return web.Response(text="<html></html>", content_type="text/html")
            case "to":
                raise web.HTTPFound(request.query["url"])
            case "loop":
                raise web.HTTPFound("/loop")
            case "broken":
                return web.Response(body=b"not an image", content_type="image/png")
            case "gzip":
                headers = {"Content-Type": "image/png", "Content-Encoding": "gzip"}
                return web.Response(body=gzip.compress(png("red")), headers=headers)
            case "large-header":  # announces a big file, but never sends it
                response = web.StreamResponse(headers={"Content-Type": "image/png", "Content-Length": "2000"})
                await response.prepare(request)
                return response
            case "large-stream":  # doesn't say how big it is
                response = web.StreamResponse(headers={"Content-Type": "image/png"})
                await response.prepare(request)
                await response.write(bytes(2000))
                return response
            case "slow":
                await asyncio.sleep(2)
                return web.Response(body=png("red"), content_type="image/png")
        raise web.HTTPNotFound

    async def gif(self, file=None, link=None) -> SimpleNamespace:
        self.connections.clear()
        self.requests.clear()
        ctx = SimpleNamespace(respond=AsyncMock(), defer=AsyncMock(), followup=SimpleNamespace(send=AsyncMock()))
        await bot.gif.callback(ctx, file=file, link=link)
        return ctx

    async def result(self, **options) -> tuple[str, Image.Image]:
        ctx = await self.gif(**options)
        file = ctx.followup.send.await_args.kwargs["file"]
        return file.filename, Image.open(file.fp)

    async def error(self, link: str) -> str:
        ctx = await self.gif(link=link)
        ctx.followup.send.assert_awaited_once()
        self.assertEqual(ctx.followup.send.await_args.kwargs, {})
        return ctx.followup.send.await_args.args[0]

    async def test_image_link(self):
        name, image = await self.result(link=f"{self.PUBLIC}/image")
        self.assertEqual((name, image.format, image.size), ("converted.gif", "GIF", (40, 30)))
        self.assertEqual(self.requests[0].headers["Accept-Encoding"], "identity")

    async def test_video_link(self):
        _, image = await self.result(link=f"{self.PUBLIC}/video")
        self.assertEqual((image.format, image.size, image.n_frames), ("GIF", (64, 48), 20))

    async def test_file_wins_over_link(self):
        file = SimpleNamespace(content_type="image/png", filename="cat.png", read=AsyncMock(return_value=png("blue")))
        name, image = await self.result(file=file, link=f"{self.PUBLIC}/image")
        self.assertEqual((name, image.convert("RGB").getpixel((5, 5))), ("cat.gif", (0, 0, 255)))
        self.assertEqual(self.connections, [])

    async def test_neither_file_nor_link(self):
        ctx = await self.gif()
        ctx.respond.assert_awaited_once_with("Attach an image or video, or paste a link to one.", ephemeral=True)
        ctx.defer.assert_not_awaited()

    async def test_web_page_link(self):
        self.assertIn("straight to an image or video file", await self.error(f"{self.PUBLIC}/page"))

    async def test_unreadable_link(self):
        self.assertIn("Couldn't read that file", await self.error(f"{self.PUBLIC}/broken"))

    async def test_compressed_answers_are_not_unpacked(self):
        self.assertIn("Couldn't read that file", await self.error(f"{self.PUBLIC}/gzip"))

    async def test_redirects_are_followed(self):
        await self.result(link=f"{self.PUBLIC}/to?url=http://1.1.1.1/image")
        self.assertEqual(self.connections, ["93.184.216.34", "1.1.1.1"])

    async def test_too_many_redirects(self):
        self.assertEqual(await self.error(f"{self.PUBLIC}/loop"), self.FAILED)
        self.assertEqual(len(self.requests), 6)

    async def test_blocked_addresses(self):
        for host in (
            "127.0.0.1", "10.0.0.5", "169.254.169.254", "100.64.0.1", "0.0.0.0", "224.0.0.1",
            "[::1]", "[::ffff:10.0.0.5]", "[2606:4700:4700::1111]", "2130706433", "127.1", "localhost",
        ):
            with self.subTest(host):
                self.assertEqual(await self.error(f"http://{host}/image"), self.FAILED)
                self.assertEqual(self.connections, [])

    async def test_redirect_to_a_blocked_address(self):
        for url in ("http://10.0.0.5/image", "http://localhost/image", "ws://1.1.1.1/image", "http://me:pw@1.1.1.1/image"):
            with self.subTest(url):
                self.assertEqual(await self.error(f"{self.PUBLIC}/to?url={url}"), self.FAILED)
                self.assertEqual(self.connections, ["93.184.216.34"])

    async def test_host_name_is_checked_where_it_resolves_to(self):
        for address, blocked in (("10.0.0.5", True), ("93.184.216.34", False)):
            answer = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 80))]
            with self.subTest(address), patch("socket.getaddrinfo", return_value=answer):
                if blocked:
                    self.assertEqual(await self.error("http://example.com/image"), self.FAILED)
                    self.assertEqual(self.connections, [])
                else:
                    await self.result(link="http://example.com/image")
                    self.assertEqual(self.connections, [address])

    async def test_other_links_that_fail(self):
        self.assertEqual(await self.error(f"{self.PUBLIC}/missing"), self.FAILED)
        for link in ("ws://1.1.1.1/image", "file:///etc/passwd", "http://me:pw@1.1.1.1/image", "cat", "http://"):
            with self.subTest(link):
                self.assertEqual(await self.error(link), self.FAILED)
                self.assertEqual(self.connections, [])

    async def test_too_large(self):
        with patch.object(bot, "LINK_MAX_BYTES", 1000):
            for name in ("large-header", "large-stream"):
                with self.subTest(name):
                    self.assertIn("too large", await self.error(f"{self.PUBLIC}/{name}"))

    async def test_timeout(self):
        with patch.object(bot, "LINK_TIMEOUT", 0.1):
            self.assertEqual(await self.error(f"{self.PUBLIC}/slow"), self.FAILED)


if __name__ == "__main__":
    unittest.main()
