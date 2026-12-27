import io
import unittest

from PIL import Image

import bot

SIDEWAYS = Image.Exif()
SIDEWAYS[0x0112] = 6  # Orientation: turn 90 degrees clockwise to view


def phone_photo(fmt: str = "JPEG", **options) -> bytes:
    """A 40x60 photo, red on top and blue below, stored on its side like phones do."""
    photo = Image.new("RGB", (40, 60), "blue")
    photo.paste("red", (0, 0, 40, 30))
    out = io.BytesIO()
    photo.transpose(Image.Transpose.ROTATE_90).save(out, fmt, exif=SIDEWAYS, **options)
    return out.getvalue()


class PhonePhotoTests(unittest.TestCase):
    def assert_upright(self, result: io.BytesIO):
        image = Image.open(result)
        self.assertEqual(getattr(image, "n_frames", 1), 1)
        self.assertEqual(image.size, (40, 60))
        image = image.convert("RGB")
        self.assertGreater(image.getpixel((35, 5))[0], 200)
        self.assertGreater(image.getpixel((35, 55))[2], 200)

    def test_tint_keeps_phone_photos_upright(self):
        self.assert_upright(bot.apply_tint(phone_photo(), (0, 0, 0), 0.01, "jpeg", is_video=False))

    def test_sticker_keeps_phone_photos_upright(self):
        sticker = next(iter(bot.STICKERS.values()))
        self.assert_upright(bot.apply_sticker(phone_photo(), sticker, "top left", 10, "gif"))

    def test_extra_picture_in_a_photo_is_not_a_frame(self):
        hdr_data = Image.new("RGB", (30, 20), "gray")
        photo = phone_photo("MPO", save_all=True, append_images=[hdr_data])
        self.assert_upright(bot.apply_tint(photo, (0, 0, 0), 0.01, "gif", is_video=False))

    def test_animations_with_an_orientation_tag_still_work(self):
        animation = phone_photo("PNG", save_all=True, append_images=[Image.new("RGB", (60, 40), "gray")])
        result = bot.apply_tint(animation, (0, 0, 0), 0.01, "gif", is_video=False)
        self.assertEqual(Image.open(result).n_frames, 2)

    def test_photo_with_damaged_exif_still_works(self):
        photo = io.BytesIO()
        Image.new("RGB", (40, 60)).save(photo, "PNG", exif=b"Exif\x00\x00damaged")
        result = bot.apply_tint(photo.getvalue(), (0, 0, 0), 0.01, "jpeg", is_video=False)
        self.assertEqual(Image.open(result).size, (40, 60))


if __name__ == "__main__":
    unittest.main()
