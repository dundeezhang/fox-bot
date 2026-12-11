"""Draws a Discord message the way Discord shows it.

A tool of its own: `python -m foxbot.render` reads one message as JSON on stdin and writes a PNG to stdout. clips.py runs it as a separate process
with an empty environment and a time limit, because it opens pictures that anybody may have sent. Nothing here reads a file but the fonts.

    {"who": "Ann", "color": "#e91e63", "at": "12/10/2026 9:30 PM", "text": "...", "bot": false, "avatar": <base64>, "pictures": [<base64>],
     "files": ["win.mp4"], "emojis": {"123": <base64>}, "mentions": ["Sam"], "reply": {"who": ..., "color": ..., "text": ..., "avatar": ...}}"""
from __future__ import annotations

import base64
import io
import json
import re
import sys
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

Image.MAX_IMAGE_PIXELS = 40_000_000
KINDS = ("PNG", "JPEG", "GIF", "WEBP")
S = 2                           # everything is drawn at twice Discord's size, so it's sharp on a phone
WIDTH, LEFT, RIGHT = 620, 72, 24
BG, TEXT, MUTED, BRIGHT = "#313338", "#dbdee1", "#949ba4", "#f2f3f5"
LINK, PILL, PILL_TEXT, CODE_BG, CARD, SPOILER = "#00a8fc", "#3c4270", "#c9cdfb", "#2b2d31", "#2b2d31", "#1e1f22"
NOTO, MAC = "/usr/share/fonts/truetype/noto/", "/System/Library/Fonts/"
FONTS = {               # the first that is there; on a Mac only for looking at it while working on this
    "regular": [(NOTO + "NotoSans-Regular.ttf", 0), (MAC + "HelveticaNeue.ttc", 0)],
    "bold": [(NOTO + "NotoSans-Bold.ttf", 0), (MAC + "HelveticaNeue.ttc", 1)],
    "name": [(NOTO + "NotoSans-SemiBold.ttf", 0), (NOTO + "NotoSans-Bold.ttf", 0), (MAC + "HelveticaNeue.ttc", 10), (MAC + "HelveticaNeue.ttc", 1)],
    "italic": [(NOTO + "NotoSans-Italic.ttf", 0), (MAC + "HelveticaNeue.ttc", 2)],
    "bolditalic": [(NOTO + "NotoSans-BoldItalic.ttf", 0), (MAC + "HelveticaNeue.ttc", 3)],
    "mono": [(NOTO + "NotoSansMono-Regular.ttf", 0), ("/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf", 0), (MAC + "Menlo.ttc", 0)],
    "cjk": [("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", 2), (MAC + "Hiragino Sans GB.ttc", 0), (MAC + "STHeiti Light.ttc", 0)],
    "cjkbold": [("/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc", 2), (MAC + "Hiragino Sans GB.ttc", 2), (MAC + "STHeiti Medium.ttc", 0)],
}
EMOJI_FONTS = [(NOTO + "NotoColorEmoji.ttf", 109), (MAC + "Apple Color Emoji.ttc", 160)]
CJK = re.compile("[ᄀ-ᇿ⺀-鿿가-힯豈-﫿＀-￯\U00020000-\U0003ffff]")
_E = "(?:[\U0001f1e6-\U0001f1ff]{2}|[0-9#*]️?⃣|(?:[\U0001f000-\U0001faff☀-➿⬀-⯿⌀-⏿←-⇿〰〽㊗㊙]" \
     "[️\U0001f3fb-\U0001f3ff]*)(?:‍[\U0001f000-\U0001faff☀-➿♀♂⬀-⯿][️\U0001f3fb-\U0001f3ff]*)*)"
CUSTOM = r"<a?:(\w+):(\d+)>"
EMOJI = re.compile(f"{CUSTOM}|({_E})")


class NoFonts(Exception):
    pass


@lru_cache(64)
def font(style: str, size: int) -> ImageFont.FreeTypeFont:
    for path, index in FONTS[style]:
        if Path(path).exists():
            try:
                return ImageFont.truetype(path, size * S, index=index)
            except OSError:
                continue
    if style.startswith("cjk"):
        return font("bold" if style == "cjkbold" else "regular", size)
    raise NoFonts(f"no font for {style}: apt install fonts-noto-core fonts-noto-mono fonts-noto-color-emoji fonts-noto-cjk")


def picture(data: str) -> Image.Image | None:
    """One picture somebody sent, its first frame; None if it isn't one."""
    try:
        im = Image.open(io.BytesIO(base64.b64decode(data)), formats=KINDS)
        im.seek(0)
        return im.convert("RGBA")
    except Exception:
        return None


@lru_cache(256)
def emoji(text: str, size: int) -> Image.Image | None:
    for path, native in EMOJI_FONTS:
        if Path(path).exists():
            f = ImageFont.truetype(path, native)
            im = Image.new("RGBA", (native * 2, native * 2))
            ImageDraw.Draw(im).text((native // 4, native // 4), text, font=f, embedded_color=True)
            box = im.getbbox()
            if box:
                im = im.crop(box)
                side = max(im.size)
                out = Image.new("RGBA", (side, side))
                out.paste(im, ((side - im.width) // 2, (side - im.height) // 2))
                return out.resize((size * S, size * S), Image.Resampling.LANCZOS)
    return None


def rounded(im: Image.Image, radius: int) -> Image.Image:
    mask = Image.new("L", (im.width * 3, im.height * 3), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, mask.width - 1, mask.height - 1), radius * 3, fill=255)
    out = im.copy()
    out.putalpha(Image.composite(im.getchannel("A"), Image.new("L", im.size, 0), mask.resize(im.size, Image.Resampling.LANCZOS)))
    return out


def avatar(data: str, size: int, name: str) -> Image.Image:
    im = picture(data) if data else None
    if im is None:              # Discord's own stand-in: a plain circle, here with a letter
        im = Image.new("RGBA", (size * S, size * S), "#5865f2")
        letter = next((c for c in EMOJI.sub("", name) if c.isalnum()), "?").upper()
        ImageDraw.Draw(im).text((size * S // 2, size * S // 2), letter, font=face(frozenset({"name"}), max(size // 2, 8), letter), fill="white", anchor="mm")
    side = min(im.size)
    im = im.crop(((im.width - side) // 2, (im.height - side) // 2, (im.width + side) // 2, (im.height + side) // 2))
    return rounded(im.resize((size * S, size * S), Image.Resampling.LANCZOS), size * S // 2)


# ------------------------------------------------------------------------------------------------ Discord's Markdown, the part people use
INLINE = re.compile(r"(`+)(?P<code>.+?)\1|\*\*\*(?P<bi>.+?)\*\*\*|\*\*(?P<b>.+?)\*\*|__(?P<u>.+?)__|\*(?P<i>[^\s*](?:.*?[^\s*])?)\*|"
                    r"(?<!\w)_(?P<i2>[^\s_](?:.*?[^\s_])?)_(?!\w)|~~(?P<s>.+?)~~|\|\|(?P<sp>.+?)\|\||(?P<url>https?://[^\s<>]+)", re.S)


def spans(text: str, mentions: list[str], style: frozenset = frozenset()) -> list[tuple[str, frozenset]]:
    """Text in pieces that look the same: (text, {"bold", "italic", "under", "strike", "code", "spoiler", "link", "pill"})."""
    out, at = [], 0
    for m in INLINE.finditer(text):
        out += pills(text[at:m.start()], mentions, style)
        g = m.groupdict()
        if g["code"] is not None:
            out.append((g["code"], style | {"code"}))
        elif g["url"]:
            out.append((g["url"], style | {"link"}))
        else:
            key, add = next((k, a) for k, a in (("bi", {"bold", "italic"}), ("b", {"bold"}), ("u", {"under"}), ("i", {"italic"}), ("i2", {"italic"}),
                                                ("s", {"strike"}), ("sp", {"spoiler"})) if g[k] is not None)
            out += spans(g[key], mentions, style | add)
        at = m.end()
    return out + pills(text[at:], mentions, style)


def pills(text: str, mentions: list[str], style: frozenset) -> list[tuple[str, frozenset]]:
    names = sorted((re.escape("@" + n) for n in [*mentions, "everyone", "here"] if n), key=len, reverse=True)
    out, at = [], 0
    for m in re.finditer("|".join(names), text):
        out += [(text[at:m.start()], style), (m.group(0), style | {"pill"})]
        at = m.end()
    return [x for x in [*out, (text[at:], style)] if x[0]]


def pieces(text: str, style: frozenset):
    """Words, spaces and emojis, the things a line is broken between."""
    if "code" in style:
        yield from (("text", w, style) for w in re.findall(r"\n|[^\S\n]+|[^\s]+", text))
        return
    at = 0
    for m in EMOJI.finditer(text):
        yield from (("text", w, style) for w in re.findall(r"\n|[^\S\n]+|[^\s]+", text[at:m.start()]))
        yield ("custom", m.group(2), style) if m.group(2) else ("emoji", m.group(3), style)
        at = m.end()
    for w in re.findall(r"\n|[^\S\n]+|[^\s]+", text[at:]):
        yield "text", w, style


def face(style: frozenset, size: int, ch: str = "") -> ImageFont.FreeTypeFont:
    if ch and CJK.match(ch):
        return font("cjkbold" if "bold" in style or "name" in style else "cjk", size)
    if "code" in style:
        return font("mono", size - 2)
    return font("name" if "name" in style else "bolditalic" if {"bold", "italic"} <= style else "bold" if "bold" in style else
                "italic" if "italic" in style else "regular", size)


def runs(word: str) -> list[str]:
    return [x for x in re.split(f"({CJK.pattern}+)", word) if x]


def width(word: str, style: frozenset, size: int) -> float:
    return sum(face(style, size, r[0]).getlength(r) for r in runs(word))


class Page:
    """A drawing that grows downwards."""
    def __init__(self, data: dict):
        self.im = Image.new("RGBA", (WIDTH * S, 6000 * S), BG)
        self.d = ImageDraw.Draw(self.im)
        self.emojis = {k: picture(v) for k, v in (data.get("emojis") or {}).items()}
        self.right = 0.0                # how far anything reaches, so a short message makes a small picture

    def paste(self, im: Image.Image, x: float, y: float) -> None:
        self.im.alpha_composite(im, (round(x), round(y)))
        self.right = max(self.right, x + im.width)

    def word(self, x: float, base: float, word: str, style: frozenset, size: int, color: str) -> float:
        w = width(word, style, size)
        top, bottom = base - size * 1.08 * S, base + size * 0.34 * S
        if "spoiler" in style:
            self.d.rectangle((x, top, x + w, bottom), fill=SPOILER)
        elif "pill" in style:
            self.d.rounded_rectangle((x, top, x + w, bottom), 3 * S, fill=PILL)
        elif "code" in style and "block" not in style:
            self.d.rectangle((x, top, x + w, bottom), fill=CODE_BG)
        color = "#8e9297" if "spoiler" in style else PILL_TEXT if "pill" in style else LINK if "link" in style else color
        at = x
        for r in runs(word):
            f = face(style, size, r[0])
            self.d.text((at, base), r, font=f, fill=color, anchor="ls")
            at += f.getlength(r)
        for mark, y in (("under", base + 2 * S), ("strike", base - size * 0.32 * S)):
            if mark in style:
                self.d.line((x, y, x + w, y), fill=color, width=S)
        self.right = max(self.right, x + w)
        return w

    def name(self, x: float, base: float, name: str, size: int, color: str) -> float:
        """Somebody's name, with the emojis people put in it. Returns its width."""
        at, em = x, round(size * 1.15)
        for kind, what, style in pieces(name.replace("\n", " "), frozenset({"name"})):
            im = emoji(what, em) if kind == "emoji" else None
            if im is not None:
                self.paste(im, at, base - em * 0.86 * S)
                at += em * S
            elif kind == "text":
                at += self.word(at, base, what, style, size, color)
        return at - x

    def text(self, parts: list[tuple[str, frozenset]], x0: float, y: float, limit: float, size: int = 16, line: int = 22, color: str = TEXT,
             big: bool = False, most: int = 0) -> float:
        """Draws and wraps; returns where the next thing goes. `most`: no more than that many lines, then "…"."""
        em = 48 if big else round(size * 1.375)
        x, n, high = x0, 1, (54 if big else line) * S
        base = y + (40 if big else size + 1) * S
        for text, style in parts:
            for kind, what, st in pieces(text, style):
                if what == "\n" and kind == "text":
                    x, y, base, n = x0, y + high, base + high, n + 1
                    continue
                w = width(what, st, size) if kind == "text" else em * S
                if x + w > x0 + limit and x > x0:
                    if most and n >= most:
                        self.word(x, base, "…", frozenset(), size, color)
                        return y + high
                    x, y, base, n = x0, y + high, base + high, n + 1
                    if kind == "text" and what.isspace():
                        continue
                if kind == "text":
                    while w > limit:                        # one endless word
                        cut = next((i for i in range(len(what), 0, -1) if width(what[:i], st, size) <= limit), 1)
                        self.word(x, base, what[:cut], st, size, color)
                        what, x, y, base, n = what[cut:], x0, y + high, base + high, n + 1
                        w = width(what, st, size)
                    x += self.word(x, base, what, st, size, color)
                else:
                    im = self.emojis.get(what) if kind == "custom" else emoji(what, em)
                    if im is None:
                        x += self.word(x, base, "□" if kind == "emoji" else ":emoji:", st, size, color)
                        continue
                    if kind == "custom":
                        r = min(em * S / im.width, em * S / im.height)
                        im = im.resize((max(1, round(im.width * r)), max(1, round(im.height * r))), Image.Resampling.LANCZOS)
                    self.paste(im, x, base - em * (0.8 if big else 0.82) * S)
                    x += em * S
        return y + high


def draw(data: dict) -> bytes:
    p, y = Page(data), 16.0 * S
    limit = (WIDTH - LEFT - RIGHT) * S
    mentions = [str(x) for x in data.get("mentions") or []]
    reply = data.get("reply")
    if reply:               # the little line above, with its spine
        p.d.arc((36 * S, y + 9 * S, 48 * S, y + 21 * S), 180, 270, fill="#4e5058", width=2 * S)
        p.d.line((42 * S, y + 10 * S, 68 * S, y + 10 * S), fill="#4e5058", width=2 * S)
        p.d.line((37 * S, y + 15 * S, 37 * S, y + 24 * S), fill="#4e5058", width=2 * S)
        p.paste(avatar(reply.get("avatar") or "", 16, reply["who"]), LEFT * S, y + 2 * S)
        x = (LEFT + 20) * S
        x += p.name(x, y + 15 * S, str(reply["who"])[:40], 14, reply.get("color") or BRIGHT) + 5 * S
        p.text(spans(" ".join(str(reply.get("text") or "Click to see attachment").split()), mentions), x, y - 1 * S, (WIDTH - RIGHT) * S - x, 14, 20, "#b5bac1", most=1)
        y += 26 * S
    p.paste(avatar(data.get("avatar") or "", 40, data["who"]), 16 * S, y + 2 * S)
    x = LEFT * S
    x += p.name(x, y + 17 * S, str(data["who"])[:40], 16, data.get("color") or BRIGHT) + 6 * S
    if data.get("bot"):
        w = width("APP", frozenset({"name"}), 10) + 9 * S
        p.d.rounded_rectangle((x, y + 4 * S, x + w, y + 19 * S), 3 * S, fill="#5865f2")
        p.word(x + 4.5 * S, y + 15.4 * S, "APP", frozenset({"name"}), 10, "white")
        x += w + 6 * S
    p.word(x, y + 17 * S, data.get("at") or "", frozenset(), 12, MUTED)
    y += 24 * S
    text = str(data.get("text") or "").strip("\n")[:4000]
    if text:
        only = not EMOJI.sub("", text).strip() and len(EMOJI.findall(text)) <= 27
        for i, block in enumerate(re.split(r"```(?:\w*\n)?(.*?)```", text, flags=re.S)):
            if i % 2:
                top = y + 4 * S
                end = p.text([(block.strip("\n"), frozenset({"code", "block"}))], (LEFT + 9) * S, top + 7 * S, limit - 18 * S, 16, 18, CODE_BG)        # measured first
                p.d.rounded_rectangle((LEFT * S, top, LEFT * S + limit, end + 8 * S), 4 * S, fill=CODE_BG, outline="#1e1f22", width=S)
                p.text([(block.strip("\n"), frozenset({"code", "block"}))], (LEFT + 9) * S, top + 7 * S, limit - 18 * S, 16, 18, TEXT)
                p.right = max(p.right, LEFT * S + limit)
                y = end + 12 * S
                continue
            for part in re.split(r"(?m)((?:^> ?.*\n?)+)", block.strip("\n")) if block.strip("\n") else []:
                if not part.strip("\n"):
                    continue
                quote = part.startswith(">")
                body = re.sub(r"(?m)^> ?", "", part).strip("\n") if quote else part.strip("\n")
                end = p.text(spans(body, mentions), (LEFT + (16 if quote else 0)) * S, y, limit - (16 * S if quote else 0), big=only)
                if quote:
                    p.d.rounded_rectangle((LEFT * S, y + S, (LEFT + 4) * S, end - S), 2 * S, fill="#4e5058")
                y = end
    for data_ in (data.get("pictures") or [])[:4]:
        im = picture(data_)
        if im is None:
            continue
        r = min(400 * S / im.width, 300 * S / im.height, S)
        im = im.resize((max(1, round(im.width * r)), max(1, round(im.height * r))), Image.Resampling.LANCZOS)
        p.paste(rounded(im, 8 * S), LEFT * S, y + 4 * S)
        y += im.height + 8 * S
    for name in (data.get("files") or [])[:4]:
        p.d.rounded_rectangle((LEFT * S, y + 4 * S, (LEFT + 400) * S, y + 56 * S), 8 * S, fill=CARD, outline="#1e1f22", width=S)
        p.d.rounded_rectangle(((LEFT + 16) * S, y + 16 * S, (LEFT + 38) * S, y + 44 * S), 3 * S, fill="#5865f2")
        p.text([(str(name)[:60], frozenset({"link"}))], (LEFT + 50) * S, y + 18 * S, 334 * S, most=1)
        p.right = max(p.right, (LEFT + 400) * S)
        y += 60 * S
    out = p.im.crop((0, 0, round(min(WIDTH * S, max(p.right + RIGHT * S, 300 * S))), round(y + 14 * S))).convert("RGB")
    buf = io.BytesIO()
    out.save(buf, "PNG", optimize=True)
    return buf.getvalue()


def main() -> int:
    if "--check" in sys.argv:           # for the doctor: is everything there that it needs?
        missing = [s for s in ("regular", "bold", "name", "italic", "bolditalic", "mono", "cjk") if not any(Path(p).exists() for p, _ in FONTS[s])]
        if not any(Path(p).exists() for p, _ in EMOJI_FONTS):
            missing.append("emoji")
        print("missing fonts: " + ", ".join(missing) if missing else "ok")
        return bool(missing)
    sys.stdout.buffer.write(draw(json.loads(sys.stdin.buffer.read(60_000_000))))
    return 0


if __name__ == "__main__":
    sys.exit(main())
