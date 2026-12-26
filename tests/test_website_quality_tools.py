import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from atelier_agent import copycheck, webfonts
from atelier_agent.prompt import build_worker_prompt
from atelier_agent.screenshot import render_screenshot
from atelier_agent.runtime import WORKER_TOOLS

LINK = '<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Fraunces:wght@700&amp;display=swap">'
CSS = """/* cyrillic */
@font-face { font-family: 'Fraunces'; src: url(https://fonts.gstatic.com/s/f/cyr.woff2) format('woff2'); unicode-range: U+0400-04FF; }
/* latin */
@font-face { font-family: 'Fraunces'; font-weight: 700; src: url(https://fonts.gstatic.com/l/font?kit=abc&v=1) format('woff2'); unicode-range: U+0000-00FF; }
"""


class WebFontTests(unittest.TestCase):
    def test_inlines_latin_face_and_reports_family(self):
        asked = []

        def fake_get(url, hosts, limit, deadline):
            asked.append(url)
            return CSS.encode() if "css2" in url else b"wOF2data"

        with patch.object(webfonts, "_get", side_effect=fake_get):
            out, families = webfonts.inline_web_fonts(f"<head>{LINK}</head>")
        self.assertEqual(families, ["Fraunces"])
        self.assertIn("data:font/woff2;base64,", out)
        self.assertNotIn("fonts.gstatic.com", out)
        self.assertNotIn("unicode-range", out)
        self.assertEqual(
            asked,
            ["https://fonts.googleapis.com/css2?family=Fraunces:wght@700&display=swap", "https://fonts.gstatic.com/l/font?kit=abc&v=1"],
        )

    def test_network_failure_and_other_hosts_leave_markup_alone(self):
        other = '<link rel="stylesheet" href="https://cdn.example.com/x.css">'
        with patch.object(webfonts, "_get", side_effect=OSError("offline")) as get:
            out, families = webfonts.inline_web_fonts(LINK + other)
        self.assertEqual((out, families), (LINK + other, []))
        self.assertEqual(get.call_count, 1)

    def test_only_https_font_hosts_are_fetched(self):
        for url in ("http://fonts.gstatic.com/a.woff2", "https://example.com/a.woff2", "https://fonts.gstatic.com:8443/a.woff2"):
            with patch.object(webfonts._opener, "open") as opened, self.assertRaises(ValueError):
                webfonts._get(url, webfonts.FILE_HOSTS, 10, float("inf"))
            opened.assert_not_called()


class CopyCheckTests(unittest.TestCase):
    def flagged(self, *texts):
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "copy.md"
            f.write_text("\n".join(texts), encoding="utf-8")
            return [line for _, line in copycheck.check(f)[0]]

    def test_flags_slogans_and_winks(self):
        bad = [
            "Hot Men, but better.",
            "It's not a bug, it's a feature.",
            "No swiping. No bios. Just kerning.",
            "Online, unfortunately",
            "We don't check the forecast. We check the pavement.",
            "Everything tastes better with thunder.",
            "The sky doesn't take bookings.",
            "Butter, sticky hands, no notes.",
        ]
        self.assertEqual(self.flagged(*bad), bad)

    def test_leaves_plain_facts_and_real_speech_alone(self):
        good = [
            "Butter croissant, €2.60",
            "The south landing floods first. By +3 m it is two islands.",
            "Frank kept the flat above the bar and Bunny kept the cellar. They still share the door.",
            "Martine's ex-wife Odile keeps the books on Thursdays and stays for lunch.",
            "you left your hoodie at mine again. i'm not giving it back until you answer a text.",
            "Last orders are thirty minutes after the rain stops, or at 12:40 a.m., whichever comes first.",
        ]
        self.assertEqual(self.flagged(*good), [])

    def test_folder_report_reads_js_strings_and_skips_code(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "app.js").write_text(
                "const bio = \"Two husbands, one oven, no notes.\";\nel.querySelector('.this-site .page > li');\n", encoding="utf-8"
            )
            (root / "index.html").write_text("<style>.kerning{}</style><p>Open Tuesday to Sunday</p>", encoding="utf-8")
            out = copycheck.report(root)
        self.assertIn("app.js [stock-bit]", out)
        self.assertIn("1 lines", out)

    def test_flags_small_labels_over_headings_only(self):
        self.assertEqual(len(copycheck.eyebrows('<p class="a">Tonight</p>\n<p class="lb-title">Quiz</p>')), 1)
        self.assertEqual(len(copycheck.eyebrows("<span>No. 12</span><h1>Guest check</h1>")), 1)
        self.assertEqual(len(copycheck.eyebrows('<div class="eyebrow">Our work</div><div>Things</div>')), 1)
        self.assertEqual(copycheck.eyebrows('<span>1.</span><span class="song-title">Track</span>'), [])
        self.assertEqual(copycheck.eyebrows("<h2>Quiz tonight</h2><p>8 till late</p>"), [])
        self.assertEqual(copycheck.eyebrows("<p>The bar opens at the first drop of rain and shuts after.</p><h2>Prices</h2>"), [])

    def test_label_rows_flags_sentences_and_leaves_short_values(self):
        row = "<div><dt>{}</dt><dd>{}</dd></div>"
        wordy = "Take a wig home for three days and leave the name card on."
        policies = "<dl>" + "".join(row.format(x, wordy) for x in ("Fittings", "Approval", "Returns")) + "</dl>"
        hours = "<dl>" + "".join(row.format(x, "8am to 6pm") for x in ("Mon", "Tue", "Wed")) + "</dl>"
        self.assertEqual(copycheck.label_rows(policies), ["sentences in label rows: Fittings, Approval, Returns"])
        self.assertEqual(copycheck.label_rows(hours), [])

    def test_block_shadows_in_css_files_and_style_tags(self):
        self.assertEqual(copycheck.block_shadows("a{box-shadow:9px 9px 0 var(--ink)}"), ["solid offset shadow 9px 9px 0"])
        self.assertEqual(copycheck.block_shadows("a{filter:drop-shadow(6px 6px 0 #000)}"), ["solid offset shadow 6px 6px 0"])
        soft = "a{box-shadow: 0 0 0 2px red, 0 2px 0 #111}b{box-shadow: 6px 6px 18px rgba(0,0,0,.3)}c{box-shadow:inset 4px 4px 0 red}"
        self.assertEqual(copycheck.block_shadows(soft), [])
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "styles.css").write_text(".b{box-shadow:4px 4px 0 #000}", encoding="utf-8")
            self.assertIn("styles.css [block-shadow]", copycheck.report(tmp))

    def test_accent_words_inside_names_and_headings(self):
        css = ".wm em{font-style:italic}.hot{color:red}.wide{letter-spacing:1px}"
        self.assertEqual(copycheck.accent_words('<a class="brand">Gay <em>Ferry</em></a>', css), ['"Ferry" styled differently inside "Gay Ferry"'])
        self.assertEqual(len(copycheck.accent_words('<h1>Bread for <span class="hot">everyone</span></h1>', css)), 1)
        self.assertEqual(copycheck.accent_words('<h1><span class="hot">Ferry</span></h1>', css), [])
        self.assertEqual(copycheck.accent_words('<h1>Atelier <span class="wide">Bakery</span></h1>', css), [])
        self.assertEqual(copycheck.accent_words("<p>I <em>said</em> no.</p>", css), [])

    def test_workers_get_the_tool(self):
        self.assertIn("check_copy", WORKER_TOOLS.split(","))


class FieldWidthTests(unittest.TestCase):
    def render(self, css):
        html = (
            "<!doctype html><html><head><style>*{box-sizing:border-box}body{margin:0}button{white-space:nowrap}"
            f"input{{font-size:16px}}.row{{display:flex}}{css}</style></head><body><main class='row'>"
            "<input type='text'><button>Add this to the bill</button></main></body></html>"
        )
        return render_screenshot(html=html, width=280, height=300)

    def test_a_text_field_that_pushes_the_page_wide_is_reported(self):
        self.assertTrue(self.render("input{flex:none}")["overflow_x"])

    def test_the_page_can_still_size_its_own_fields(self):
        self.assertFalse(self.render("input{flex:none;width:60px}")["overflow_x"])


class WebsitePromptTests(unittest.TestCase):
    def test_website_job_carries_the_guide_and_the_request(self):
        task = "make a site for {my cat}"
        prompt = build_worker_prompt("cat", task, "someone", "general", None, site="cat")
        self.assertIn("served under /cat/", prompt)
        self.assertIn("# Website guide", prompt)
        self.assertTrue(prompt.endswith("# The request\n\n" + task))
        self.assertNotIn("{name}", prompt)

    def test_plain_coding_job_does_not_get_the_guide(self):
        self.assertNotIn("# Website guide", build_worker_prompt("x", "y", "someone", "general", None))
