"""Draws the picture for /mog: two faces side by side, and for /mog versus a bar for everything that was measured.

Drawn as a black and white "classified dossier". A tool of its own like render.py, whose fonts it uses: `python -m foxbot.card` reads JSON on stdin and writes a PNG to stdout, in a process with an empty environment.

    {"a": {"name": "Sam", "photo": <base64>, "score": "67%", "wins": true}, "b": {...}, "rows": [{"what": "Jaw", "a": 0.8, "b": 0.5, "a_is": "97°", "b_is": "125°",
     "best": "a"}], "end": "Sam mogs Alex by 1.4", "small": "..."}"""
from __future__ import annotations

import json
import sys

from PIL import Image, ImageDraw, ImageOps

from .render import FONTS, S, emoji, face, font, picture, pieces, runs

# a "classified dossier"
INK, DIM, FAINT, RED, BG, LINE = "#ebebe1", "#969690", "#5a5a56", "#ff3c3c", "#0e0e0e", "#3a3a38"
W, PAD, PHOTO = 560, 35, 225
FONTS.setdefault("monobold", [("/usr/share/fonts/truetype/noto/NotoSansMono-Bold.ttf", 0), ("/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf", 0),
                              ("/System/Library/Fonts/Menlo.ttc", 1)])


def mono(size: int, bold: bool = False):
    return font("monobold" if bold else "mono", size)


def line(im: Image.Image, x: float, base: float, text: str, size: int, color: str, bold: bool = False, limit: float = 0, right: bool = False) -> float:
    """One line of mono text, emoji and Chinese, Japanese or Korean included; cut with an ellipsis past `limit`. Returns its width."""
    text = " ".join(str(text).split())

    def parts(t: str):
        for kind, what, _ in pieces(t, frozenset()):
            if kind == "emoji":
                yield "emoji", what, size * 1.15 * S
            elif kind == "text":
                for r in runs(what):
                    f = face(frozenset({"bold"} if bold else ()), size, r[0]) if r and not r[0].isascii() and not r[0].isspace() else mono(size, bold)
                    yield "text", (r, f), f.getlength(r)

    def wide(t: str) -> float:
        return sum(w for _, _, w in parts(t))
    if limit and wide(text) > limit:
        while text and wide(text + "…") > limit:
            text = text[:-1]
        text = text.rstrip() + "…"
    at = x - wide(text) if right else x
    d = ImageDraw.Draw(im)
    for kind, what, w in parts(text):
        if kind == "emoji" and (e := emoji(what, round(size * 1.15))) is not None:
            im.alpha_composite(e, (round(at), round(base - size * S)))
        elif kind == "text":
            d.text((at, base), what[0], font=what[1], fill=color, anchor="ls")
        at += w
    return wide(text)


def stamp(im: Image.Image, x: float, y: float) -> None:
    """MOGGER in red, at an angle, like a rubber stamp."""
    s = Image.new("RGBA", (150 * S, 46 * S), (0, 0, 0, 0))
    d = ImageDraw.Draw(s)
    d.rectangle((2 * S, 2 * S, 148 * S, 44 * S), outline=RED, width=3 * S)
    d.text((75 * S, 24 * S), "MOGGER", font=mono(24, True), fill=RED, anchor="mm")
    s = s.rotate(14, expand=True, resample=Image.Resampling.BICUBIC)
    im.alpha_composite(s, (round(x * S), round(y * S)))


def dashed(d: ImageDraw.ImageDraw, a: tuple, b: tuple, dash: float = 5, gap: float = 4) -> None:
    (x0, y0), (x1, y1) = a, b
    n = max(abs(x1 - x0), abs(y1 - y0))
    at = 0.0
    while at < n:
        e = min(at + dash, n)
        d.line(((x0 + (x1 - x0) * at / n) * S, (y0 + (y1 - y0) * at / n) * S, (x0 + (x1 - x0) * e / n) * S, (y0 + (y1 - y0) * e / n) * S), fill=DIM, width=S)
        at = e + gap


def blocks(d: ImageDraw.ImageDraw, x: float, base: float, v: float, color: str, n: int = 6) -> None:
    """A little bar in cells, filled as far as the ratio is from perfect."""
    k = round(min(max(float(v), 0.0), 1.0) * n)
    for i in range(n):
        box = ((x + i * 7) * S, (base - 9) * S, (x + i * 7 + 5) * S, (base - 1) * S)
        d.rectangle(box, fill=color) if i < k else d.rectangle(box, outline=LINE, width=S)


def draw(data: dict) -> Image.Image:
    rows = (data.get("rows") or [])[:12]
    scored = any(data[s].get("score") for s in "ab")
    top = 58
    high = top + PHOTO + 74 + (24 + 21 * len(rows) + 10 if rows else 0) + (36 if data.get("end") else 0) + (18 if data.get("small") else 0) + 30
    im = Image.new("RGBA", (W * S, high * S), BG)
    d = ImageDraw.Draw(im)
    for yy in range(0, high * S, 3 * S):         # the faint lines of an old screen, under the photos, not on them
        d.line((0, yy, W * S, yy), fill="#141414")
    for a, b in (((14, 14), (W - 14, 14)), ((14, high - 14), (W - 14, high - 14)), ((14, 14), (14, high - 14)), ((W - 14, 14), (W - 14, high - 14))):
        dashed(d, a, b)
    line(im, PAD * S, 40 * S, "FILE://MOG :: COMPARISON DOSSIER", 13, INK, True)
    line(im, (W - PAD) * S, 40 * S, "CLASSIFIED", 11, RED, True, right=True)
    for n, (side, x) in enumerate((("a", PAD), ("b", W - PAD - PHOTO)), 1):
        who = data[side]
        if (p := picture(who["photo"])) is not None:
            k = min(p.size)
            p = p.crop(((p.width - k) // 2, (p.height - k) // 2, (p.width + k) // 2, (p.height + k) // 2)).resize((PHOTO * S, PHOTO * S), Image.Resampling.LANCZOS)
            im.paste(ImageOps.autocontrast(ImageOps.grayscale(p), cutoff=1).convert("RGBA"), (x * S, top * S))
        d.rectangle((x * S, top * S, (x + PHOTO) * S, (top + PHOTO) * S), outline=INK, width=S)
        base = top + PHOTO
        line(im, x * S, (base + 16) * S, f"SUBJECT_{n:02d}", 9, FAINT)
        score = str(who.get("score") or "")
        room = PHOTO - (70 if score else 0)
        line(im, x * S, (base + 40) * S, str(who["name"]).upper(), 19, INK, True, room * S)
        if score:
            line(im, (x + PHOTO) * S, (base + 40) * S, score, 19, RED if who.get("wins") else INK, True, right=True)
        line(im, x * S, (base + 58) * S, "|" * 37, 10, LINE)
        if who.get("wins"):
            stamp(im, x + PHOTO - 168, top + PHOTO - 84)         # inside the photo
    y = top + PHOTO + 74
    if rows:
        cols = (PAD, 250, 372, 470)             # what, left, right, verdict
        for x, said, right in ((cols[0], "METRIC", False), (cols[1], "S_01", True), (cols[2], "S_02", True), (cols[3], "VERDICT", False)):
            line(im, x * S, y * S, said, 10, FAINT, right=right)
        y += 24
        for r in rows:
            best = r.get("best") or ""
            line(im, cols[0] * S, y * S, str(r["what"]).upper(), 11, INK, limit=135 * S)
            for side, x in (("a", cols[1]), ("b", cols[2])):
                color = RED if best == side else DIM
                line(im, (x - 52) * S, y * S, str(r.get(f"{side}_is") or ""), 11, INK if best == side else DIM, right=True)
                blocks(d, x - 46, y, r[side], color)
            line(im, cols[3] * S, y * S, {"a": "S_01", "b": "S_02"}.get(best, "~ draw"), 11, RED if best else FAINT, best != "")
            y += 21
        y += 10
    if data.get("end"):
        line(im, PAD * S, (y + 14) * S, f"VERDICT >>> {str(data['end']).upper()}", 16, RED, True, (W - 2 * PAD) * S)
        y += 36
    if data.get("small"):
        line(im, PAD * S, (y + 6) * S, "note: " + str(data["small"]).lower(), 9, FAINT, limit=(W - 2 * PAD) * S)
    return im.convert("RGB")


def main() -> int:
    draw(json.loads(sys.stdin.buffer.read(30_000_000))).save(sys.stdout.buffer, "PNG")
    return 0


if __name__ == "__main__":
    sys.exit(main())
