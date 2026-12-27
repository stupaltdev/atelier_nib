import io
import tempfile
import unittest

import cv2
import numpy as np
from PIL import Image

import bot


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
        with tempfile.NamedTemporaryFile(suffix=".mp4") as video:
            writer = cv2.VideoWriter(video.name, cv2.VideoWriter_fourcc(*"mp4v"), 10, (64, 48))
            for shade in range(0, 200, 10):
                writer.write(np.full((48, 64, 3), shade, np.uint8))
            writer.release()
            data = video.read()

        result = Image.open(bot.to_gif(data, is_video=True))

        self.assertEqual((result.format, result.size, result.n_frames), ("GIF", (64, 48), 20))
        self.assertEqual(result.info["duration"], 100)


if __name__ == "__main__":
    unittest.main()
