"""Clipped messages.

    clips/<person>.md               everything clipped that this person wrote, newest last: the words, a link to the message, and
    clips/pictures/<person>-3.png   the message as Discord showed it, drawn when it was clipped (render.py), so it stays the way it was: the name,
                                    the face and the pictures of that day, also when the message is deleted"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
import sys
from datetime import datetime
from pathlib import Path
from .settings import zone

from . import attachments
from .attachments import MAX_IMAGE, Attachment, Seen
from .memory import Memory, MemoryProblem, add_line, page_title, plain_title
from .pictures import media
from .procs import spawn

log = logging.getLogger("foxbot.clips")
ENTRY = re.compile(r"^## (?P<title>.+?) \{(?P<name>[a-z0-9._-]+)\}$", re.M)
WHO = re.compile(r"<!-- wrote (\d+), clipped (\d+) -->")
EMOJI_ID = re.compile(r"<a?:\w+:(\d+)>")
RENDER_S = 30


async def drawn(data: dict, tool: str = "render") -> bytes:
    """render.py (or card.py) in a process of its own: no environment, so no keys, whatever is in the pictures."""
    p = await spawn(sys.executable, "-m", f"foxbot.{tool}", cwd=str(Path(__file__).resolve().parent.parent), env={"PATH": "/usr/bin:/bin"},
                    stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        out, err = await asyncio.wait_for(p.communicate(json.dumps(data).encode()), RENDER_S)
    except asyncio.TimeoutError:
        p.kill()
        raise RuntimeError("drawing took too long") from None
    if p.returncode != 0 or not out.startswith(b"\x89PNG"):
        raise RuntimeError(f"drawing failed: {err.decode(errors='replace')[-300:]}")
    return out


async def _get(url: str, limit: int = MAX_IMAGE) -> str:
    """A file from Discord as base64, "" if it can't be had: a clip without a face is still a clip."""
    if not url:
        return ""
    try:
        data, more = await attachments.http_get(url, limit)
        return "" if more else base64.b64encode(data).decode()
    except Exception as e:
        log.info("a clip's picture: %s", type(e).__name__)
        return ""


class Clips:
    def __init__(self, memory: Memory):
        self.memory = memory

    def all(self) -> dict[str, dict]:
        """Every clip: name -> {"who", "title", "body", "file", "wrote", "by"}."""
        out = {}
        for person, text in self.memory.clips().items():
            heads = list(ENTRY.finditer(text))
            for m, end in zip(heads, [*(h.start() for h in heads[1:]), len(text)]):
                body, ids = text[m.end():end].strip(), WHO.search(text[m.end():end])
                f = self.memory.dir / "clips" / "pictures" / f"{m.group('name')}.png"
                out[m.group("name")] = {"who": page_title(text).removesuffix("'s clips"), "person": person, "title": m.group("title"), "body": body,
                                        "file": f if f.is_file() and not f.is_symlink() else None,
                                        "wrote": ids.group(1) if ids else "", "by": ids.group(2) if ids else ""}
        return out

    @staticmethod
    def entry(c: dict) -> str:
        """One line for search."""
        said = " ".join(x.lstrip("> ") for x in c["body"].splitlines() if x.startswith(">"))
        tags = " ".join(x for x in c["body"].splitlines() if x.startswith("Tags: "))
        return f"{c['who']}, {c['title']}: \"{said[:400]}\" {tags}"

    async def picture(self, s: Seen) -> bytes:
        """The message drawn, with everything it needs fetched from Discord now."""
        pics = [a for a in s.files if isinstance(a, Attachment) and media(a) == "image" and 0 < a.size <= MAX_IMAGE][:4]
        ids = list(dict.fromkeys(EMOJI_ID.findall(s.text)))[:30]
        face, reply_face, *rest = await asyncio.gather(_get(s.avatar), _get((s.reply or {}).get("avatar", "")), *(_get(a.url) for a in pics),
                                                       *(_get(f"https://cdn.discordapp.com/emojis/{i}.png?size=96") for i in ids))
        t = datetime.fromtimestamp(s.at, zone())
        return await drawn({
            "who": s.name or s.who, "color": s.color, "bot": s.bot, "at": f"{t.month}/{t.day}/{t.year} {t.hour % 12 or 12}:{t:%M} {'AM' if t.hour < 12 else 'PM'}",
            "text": s.text, "avatar": face, "pictures": [x for x in rest[:len(pics)] if x], "emojis": {i: x for i, x in zip(ids, rest[len(pics):]) if x},
            "files": [a.filename for a in s.files if a not in pics], "mentions": list(s.names),
            "reply": {**s.reply, "avatar": reply_face} if s.reply else None})

    async def save(self, s: Seen, channel_id: str, guild: str, title: str, tags: str, by: str, day: str) -> str:
        """Returns the clip's name. Without the picture (no fonts, say) the words are kept all the same."""
        title = re.sub(r"[{}]", "", plain_title(title))
        if len(re.sub(r"[\W\d_]", "", title)) < 3:
            raise MemoryProblem("give it a title somebody would ask for it by")
        link = f"https://discord.com/channels/{guild}/{channel_id}/{s.message_id}"
        for name, c in self.all().items():
            if f"]({link})" in c["body"]:
                raise MemoryProblem(f"that message is clipped already, as {name}")
        try:
            png: bytes | None = await self.picture(s)
        except Exception as e:
            log.warning("drawing a clip: %s", str(e)[:300])
            png = None
        if not s.bot:
            await self.memory.know([(s.author_id, s.who, s.name)])
        saved: list[str] = []

        def edit(pages: dict[str, str]) -> dict:
            page = "" if s.bot else self.memory.find(pages, s.who, s.author_id)
            person = page.removeprefix("people/").removesuffix(".md") or re.sub(r"[^a-z0-9._-]+", "-", s.who.lower()).strip("-._")[:36] or "somebody"
            here, files = f"clips/{person}.md", self.memory.clips()
            called = page_title(pages[page]) if page else plain_title(s.name) or person
            text = files.get(person) or f"# {called}'s clips\n" + (f"\n[{called}](../people/{person}.md)\n" if page else "")
            n = max([int(m.group("name").rsplit("-", 1)[1]) for m in ENTRY.finditer(text) if m.group("name").rsplit("-", 1)[1].isdigit()], default=0) + 1
            name = f"{person}-{n}"
            t = datetime.fromtimestamp(s.at, zone())
            # a heading or a comment somebody wrote in the message can't pass for one of the file's own
            quote = "\n".join(f"> {x}" for x in (s.text.strip() or "(no words)").replace("<!--", "<! --").splitlines())
            lines = [f"## {title} {{{name}}}", "", f"{t:%Y-%m-%d} at {t.hour % 12 or 12}:{t:%M} {'AM' if t.hour < 12 else 'PM'}, [the message]({link})", "", quote]
            lines += [f"\nWith: {', '.join(a.filename for a in s.files)}"] if s.files else []
            lines += [f"\n![{title}](pictures/{name}.png)"] if png else []
            lines += [f"\nTags: {' '.join(tags.split())[:200]}", f"\n<!-- wrote {s.author_id}, clipped {by} -->"]
            saved[:] = [name]
            out = {here: text.rstrip() + "\n\n" + "\n".join(lines) + "\n", **({f"clips/pictures/{name}.png": png} if png else {})}
            if page in pages and f"](../{here})" not in pages[page]:
                out[page] = add_line(pages[page], f"- [{page_title(text)}](../{here})", "Links")
            return out
        await self.memory.change(edit, f"Clip: {title}")
        return saved[0]

    async def delete(self, name: str, user_id: str, owner: bool) -> None:
        name = name.strip()
        c = self.all().get(name)
        if c is None:
            raise MemoryProblem(f"there is no clip {name!r}; search finds them")
        if not owner and user_id not in (c["wrote"], c["by"]):
            raise MemoryProblem("only whoever wrote it, whoever clipped it, or the owner can have it deleted")

        def edit(pages: dict[str, str]) -> dict:
            text = self.memory.clips()[c["person"]]
            heads = list(ENTRY.finditer(text))
            i = next(i for i, m in enumerate(heads) if m.group("name") == name)
            end = heads[i + 1].start() if i + 1 < len(heads) else len(text)
            return {f"clips/{c['person']}.md": (text[:heads[i].start()].rstrip() + "\n\n" + text[end:]).rstrip() + "\n", f"clips/pictures/{name}.png": None}
        await self.memory.change(edit, f"Delete clip {name}")
