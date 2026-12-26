"""Find website copy that sounds like a slogan or winks at the reader. Heuristic: some hits are ordinary facts.

Usage: copycheck.py <file or folder> [...]
"""

from __future__ import annotations

import os
import re
import sys
from html.parser import HTMLParser
from pathlib import Path

MAX_FILE_BYTES = 1024 * 1024
MAX_FILES = 40
MAX_REPORTED = 40
TEXT_SUFFIXES = (".html", ".htm", ".md", ".txt", ".js", ".css")

WINK = r"allegedly|unfortunately|obviously|probably|apparently|sadly|somehow|supposedly|in theory|technically|honestly|frankly"
RULES = [
    ("but-slogan", r"^[^.!?]{2,45}, but (?!not\b)(?:(?:make|for|with|worse|better|gay|sad|cute|it|in|as|without|also)\b)"),
    ("contrast", r"\b(?:it|this|that|we|they|he|she|i)(?:'s|’s| is|'re|’re| are|'m|’m| am) not\b[^.!?\n]{1,60}[,.;:—–-]+\s*(?:it|this|that|we|they|he|she|i)(?:'s|’s| is|'re|’re| are|'m|’m| am)\b"),
    ("contrast", r"\b(?:is|are|was)(?:n't|n’t| not) (?:just |only |a |an |the )?[^.!?\n]{1,40}[.;—–]\s*(?:it|this|that|they)(?:'s|’s| is|'re|’re| are)\b"),
    ("x-not-y", r"^[^.!?,]{3,60}, not (?:a |an |the |just )?[^.!?,]{2,30}[.!]?$|\b(?:it's|it’s|is) (?:a|an) [\w ]{2,25}, not (?:a|an) [\w ]{2,25}"),
    ("no-no", r"\bno [\w' ]{2,25}[.,;·] (?:and )?no [\w' ]{2,25}"),
    ("contrast", r"\b(?:we|you|i|they|it) (?:don't|don’t|doesn't|doesn’t|never|won't|won’t) [^.!?\n]{2,40}[.;—–] (?:we|you|i|they|it) (?!don't|don’t|doesn't|doesn’t|won't|won’t|can't|can’t)\w+"),
    ("maxim", r"^(?:everything|everyone|nothing|nobody|every \w+|all \w+) (?:\w+ ){1,3}(?:better|best|worse|different|gay|prettier)\b(?! than)|\ball [\w]+, all [\w]+\b"),
    ("cute-agent", r"\bthe (?:sky|weather|rain|sea|moon|sun|night|oven|dough|bread|butter|crumb|font|grid|internet|algorithm) (?:does(?:n't|n’t)?|is|has|knows|follows|decides|takes|wants|says|disagrees|agrees|remembers|forgives|waits)\b|\bfollows? the (?:sky|weather|rain|moon|sea)\b|\bwhen(?:ever)? the (?:sky|sea|moon|weather) (?:is|does|says)\b"),
    ("two-beat", r"^[^.!?]{3,40}[.] (?:no|not|just|only|still|always|never|barely) [^.!?]{2,25}[.]$"),
    ("less-more", r"\b(?:less|fewer) [\w ]{2,25}[,.] more \w+|\bmore [\w ]{2,20}[,.] less \w+"),
    ("x-meets-y", r"\bwhere [\w ]{2,25} meets? \w+|^[\w ]{2,20} meets [\w ]{2,20}[.!]?$"),
    ("wink", rf"(?:[,(·.]\s*)(?:{WINK})\s*[).]?\s*(?:$|[.!?·★✦♥])"),
    ("stock-bit", r"\bno notes\b|not monsters|\bon purpose\b|were harmed|normal about (?:it|that|being)|(?:care|cares|cared) (?:far |way )?too much|not a bug|we don't talk about|you're welcome\b|ask us (?:about|how)|\bi said what i said|not negotiable|no further questions|(?:it's|it’s) fine[.!]? (?:it's|it’s|everything)"),
    ("self-aware", r"\b(?:this|the) (?:web ?site|web ?page|page|site)\b|\bparody\b|\bsimulation\b|\bfictional\b|\bpretend\b|\bthe brief\b|#[0-9a-f]{6}\b|\btypeface\b.*\btracking\b"),
    ("shop-talk", r"\bkern(?:ing|ed)?\b|\bpixels?\b|pixel-perfect|\bfigma\b|\bletter-?spacing\b|\bstroke weight\b|\bhierarchy\b|\bdark mode\b|\bui/?ux\b|\bux\b|\bwhite ?space\b"),
]
RULES = [(n, re.compile(p, re.I)) for n, p in RULES]
BLOCK = set("p h1 h2 h3 h4 h5 li div section td th dt dd button a figcaption blockquote label tr header footer main nav article summary option small legend br title dialog aside form".split())


class Text(HTMLParser):
    def __init__(self):
        super().__init__()
        self.out, self.skip = [], 0

    def handle_starttag(self, tag, attrs):
        self.skip += tag in ("script", "style", "svg")
        if tag in BLOCK:
            self.out.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "svg"):
            self.skip = max(0, self.skip - 1)
        if tag in BLOCK:
            self.out.append("\n")

    def handle_data(self, data):
        if not self.skip:
            self.out.append(re.sub(r"\s+", " ", data))


# A short label sitting directly on top of a heading, or anything classed as one.
_EYEBROW = re.compile(
    r"<(p|span|div|small|strong|time)\b[^>]*>\s*([^<]{1,60}?)\s*</\1>\s*"
    r"<(?:h[1-4]\b[^>]*|\w+\b[^>]*\bclass=[\"'][^\"']*(?:title|heading|headline)[^>]*)>\s*([^<]{0,60})",
    re.I,
)
_EYEBROW_CLASS = re.compile(r"<(\w+)\b[^>]*\bclass=[\"'][^\"']*(?:eyebrow|kicker|overline)[^>]*>\s*([^<]{1,60})", re.I)
_NOT_MARKUP = re.compile(r"<(script|style|svg)\b[\s\S]*?</\1>|<!--[\s\S]*?-->", re.I)


def eyebrows(raw: str) -> list[str]:
    markup = _NOT_MARKUP.sub("", raw)
    found = [(m[2], m[3].strip()) for m in _EYEBROW.finditer(markup) if len(m[2].split()) <= 6]
    found += [(m[2].strip(), "") for m in _EYEBROW_CLASS.finditer(markup) if m[2].strip() not in {f[0] for f in found}]
    return [f'small label "{label}" above ' + (f'"{title}"' if title else "a heading") for label, title in found if re.search(r"[^\W\d_]", label)]


# A name or heading with one word picked out in italics or another colour.
_TITLE = re.compile(
    r"<(h[1-4])\b[^>]*>([\s\S]{1,400}?)</\1>"
    r"|<(a|p|div|span)\b[^>]*\bclass=[\"'][^\"']*(?:brand|logo|wordmark|title|masthead|site-name)[^>]*>([\s\S]{1,400}?)</\3>",
    re.I,
)
_PART = re.compile(r"<(em|i|span|b|strong)\b([^>]*)>([^<]*[^\W\d_][^<]*)</\1>", re.I)
_CLASS = re.compile(r"\bclass=[\"']([^\"']*)", re.I)
_ACCENT = re.compile(r"(?<![\w-])(?:color\s*:|font-style\s*:\s*italic)", re.I)


def accent_words(raw: str, css: str) -> list[str]:
    accented = set()
    for rule in css.split("}"):
        selector, _, body = rule.rpartition("{")
        if len(selector) < 2000 and _ACCENT.search(body):
            accented.update(re.findall(r"\.([\w-]+)\s*(?:,|$)", selector.strip()))
    found = []
    for m in _TITLE.finditer(_NOT_MARKUP.sub("", raw)):
        inner = m[2] or m[4]
        whole = " ".join(re.sub(r"<[^>]*>", " ", inner).split())
        for tag, attrs, text in _PART.findall(inner):
            part = " ".join(text.split())
            classes = _CLASS.search(attrs)
            styled = tag.lower() in ("em", "i") or _ACCENT.search(attrs) or accented & set(classes[1].split() if classes else ())
            line = f'"{part}" styled differently inside "{whole[:80]}"'
            if styled and part != whole and line not in found:
                found.append(line)
    return found


# A shadow with no blur, pushed diagonally: a solid block behind the box.
_SHADOW = re.compile(r"(?:box-shadow\s*:|drop-shadow\()([^;}\n]{1,300})", re.I)
_OFFSET = re.compile(r"(?:^|,)\s*(-?[\d.]+)px\s+(-?[\d.]+)px\s+0(?:px)?(?=[\s)])")
MIN_BLOCK_SHADOW_PX = 3


def block_shadows(css: str) -> list[str]:
    found = []
    for shadow in _SHADOW.findall(css):
        for m in _OFFSET.finditer(shadow):
            if min(abs(float(m[1])), abs(float(m[2]))) >= MIN_BLOCK_SHADOW_PX:
                line = f"solid offset shadow {m[1]}px {m[2]}px 0"
                if line not in found:
                    found.append(line)
    return found


_LIST = re.compile(r"<dl\b[\s\S]*?</dl>", re.I)
_LIST_LABEL = re.compile(r"<dt\b[^>]*>([\s\S]*?)</dt>", re.I)
_LIST_TEXT = re.compile(r"<dd\b[^>]*>([\s\S]*?)</dd>", re.I)
MIN_LABEL_ROWS = 3
MAX_LABEL_ROW_WORDS = 9


def label_rows(raw: str) -> list[str]:
    """Label lists whose values are sentences. Short values such as prices and hours are fine."""

    def plain(markup: str) -> str:
        return " ".join(re.sub(r"<[^>]*>", " ", markup).split())

    found = []
    for block in _LIST.findall(_NOT_MARKUP.sub("", raw)):
        texts = [plain(t) for t in _LIST_TEXT.findall(block)]
        if len(texts) >= MIN_LABEL_ROWS and sum(len(t.split()) for t in texts) / len(texts) >= MAX_LABEL_ROW_WORDS:
            found.append("sentences in label rows: " + ", ".join(plain(t) for t in _LIST_LABEL.findall(block)))
    return found


_JS_COMMENT = re.compile(r"/\*[\s\S]*?\*/|(?m:^\s*//.*$)")
_JS_STRING = re.compile(r'''"((?:[^"\\\n]|\\.)*)"|'((?:[^'\\\n]|\\.)*)'|`((?:[^`\\]|\\.)*)`''')


def _js_text(raw: str) -> str:
    out = []
    for m in _JS_STRING.finditer(_JS_COMMENT.sub("", raw)):
        value = re.sub(r"\\(.)", r"\1", next((g for g in m.groups() if g), ""))
        value = re.sub(r"<[^>]*>|\$\{[^}]*\}", " ", value)
        # Selectors, class lists and paths are not copy; sentences have several plain words.
        if len(re.findall(r"(?<![\w.#\[-])[A-Za-z’']{2,}(?![\w\]=(-])", value)) >= 3 and not re.search(r"[{};=]|^\s*[.#\[]", value):
            out.append(re.sub(r"\s+", " ", value))
    return "\n".join(out)


def lines(path: str | Path) -> list[str]:
    path = Path(path)
    raw = path.read_text(encoding="utf-8", errors="replace")
    suffix = path.suffix.lower()
    if suffix in (".html", ".htm"):
        p = Text()
        p.feed(raw)
        inline_js = "\n".join(re.findall(r"<script\b[^>]*>([\s\S]*?)</script>", raw, re.I))
        raw = "".join(p.out) + "\n" + _js_text(inline_js)
    elif suffix == ".js":
        raw = _js_text(raw)
    seen: list[str] = []
    for line in raw.split("\n"):
        line = re.sub(r"\s+", " ", line).strip(" -*#>")
        if line and line not in seen:
            seen.append(line)
    return seen


def check(path: str | Path) -> tuple[list[tuple[list[str], str]], int]:
    """Return ([(reasons, line)], word count) for one file."""
    found = []
    suffix = Path(path).suffix.lower()
    if suffix == ".css":
        css = Path(path).read_text(encoding="utf-8", errors="replace")
        return [(["block-shadow"], line) for line in block_shadows(css)], 0
    all_lines = lines(path)
    for line in all_lines:
        hits = {name for name, rule in RULES if rule.search(line)}
        run = best = 0
        for sentence in re.split(r"(?<=[.!?])\s+", line):
            run = run + 1 if sentence and len(sentence.split()) <= 4 else 0
            best = max(best, run)
        if best >= 3:
            hits.add("staccato")
        if hits:
            found.append((sorted(hits), line))
    if suffix in (".html", ".htm"):
        raw = Path(path).read_text(encoding="utf-8", errors="replace")
        found += [(["eyebrow"], line) for line in eyebrows(raw)]
        found += [(["label-rows"], line) for line in label_rows(raw)]
        found += [(["block-shadow"], line) for line in block_shadows(raw)]
        sheets = [p.read_text(encoding="utf-8", errors="replace") for p in Path(path).parent.glob("*.css") if p.stat().st_size <= MAX_FILE_BYTES]
        inline = re.findall(r"<style\b[^>]*>([\s\S]*?)</style>", raw, re.I)
        found += [(["accent-word"], line) for line in accent_words(raw, "\n}".join([*inline, *sheets]))]
    return found, sum(len(line.split()) for line in all_lines)


def collect(target: str | Path) -> list[Path]:
    target = Path(target)
    if target.is_file():
        return [target]
    files: list[Path] = []
    for root, dirs, names in os.walk(target, followlinks=False):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        for name in sorted(names):
            p = Path(root) / name
            if (
                p.suffix.lower() in TEXT_SUFFIXES
                and name.lower() != "readme.md"
                and not p.is_symlink()
                and p.stat().st_size <= MAX_FILE_BYTES
            ):
                files.append(p)
    return files[:MAX_FILES]


def report(target: str | Path) -> str:
    base = Path(target)
    out: list[str] = []
    seen: set[str] = set()
    for path in collect(base):
        for reasons, line in check(path)[0]:
            if line not in seen:
                seen.add(line)
                name = path.relative_to(base) if base.is_dir() else path.name
                out.append(f"- {name} [{', '.join(reasons)}]: {line[:220]}")
    if not out:
        return "no flagged lines. the checker only knows common shapes, so still read the copy yourself"
    more = f"\n...and {len(out) - MAX_REPORTED} more" if len(out) > MAX_REPORTED else ""
    return (
        f"{len(out)} lines sound like advertising, wink at the reader, or are laid out by habit. delete each one or replace it "
        "with a plain fact, and leave a line alone only if it already is one. for an eyebrow, put the words in the heading "
        "itself or in the details below it, or drop them. for label-rows, keep the two or three things someone would ask and "
        "write them as ordinary sentences without labels. for block-shadow, use a soft shadow or none. for accent-word, set the whole name or heading in one style and one colour\n" + "\n".join(out[:MAX_REPORTED]) + more
    )


def main() -> int:
    if len(sys.argv) < 2:
        sys.stderr.write("give a file or folder\n")
        return 2
    for target in sys.argv[1:]:
        if not Path(target).exists():
            sys.stderr.write(f"not found: {target}\n")
            return 1
        print(report(target))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
