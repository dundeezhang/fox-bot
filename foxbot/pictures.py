"""The album, in the knowledge base (memory.py) under images/: a picture and a page about it with the same name.

    images/2026-12-10-fox-in-the-snow.png
    images/2026-12-10-fox-in-the-snow.md      title, what it is, tags, who sent it, the message it came from

A video or a picture too big for a git repo stays where it is, in Discord: its page has the message. Discord's own links to a
file stop working after a day or so, so a link is looked up again from the message every time somebody asks."""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

from .attachments import IMAGE_EXT, MAX_IMAGE, Attachment
from .faces import Seen
from .memory import GROUP, PEOPLE, Memory, MemoryProblem, add_line, page_title, relative, stamp_free, without_line

VIDEO_EXT = {".mp4", ".mov", ".webm", ".mkv", ".m4v", ".avi"}
MAX_ALBUM = 600 * 1024 * 1024       # all pictures together; after that only messages are noted down
MAX_SEEN = 3_500_000                # what the model can be shown
FROM = re.compile(r"^From: (\S+) \((\d+)\)", re.M)
SAVED_BY = re.compile(r"^Saved by: (\S+)", re.M)
MESSAGE = re.compile(r"^Message: https://discord\.com/channels/(\d+)/(\d+)/(\d+)", re.M)
FILE = re.compile(r"^File: .*attachment (\S+)$", re.M)
IMG = re.compile(r"^!\[[^\]]*\]\(([a-z0-9-]+\.(?:png|jpg|gif|webp))\)", re.M)


FACE_TAG = "photo, face"            # on the pages of photos from /face add
BY_FACE = " (by face)"              # behind a name that came from faces.py and not from what somebody said


class AlreadySaved(MemoryProblem):
    pass


def media(a: Attachment) -> str:
    """"image", "video" or "" for anything else."""
    ext, kind = os.path.splitext(a.filename.lower())[1], (a.content_type or "").split("/")[0].lower()
    return "image" if kind == "image" or (not kind and ext in IMAGE_EXT) else "video" if kind == "video" or (not kind and ext in VIDEO_EXT) else ""


def sniff(data: bytes) -> str:
    """png, jpg, gif or webp by what is in the file (names lie), "" for anything else."""
    return "png" if data.startswith(b"\x89PNG\r\n\x1a\n") else "jpg" if data.startswith(b"\xff\xd8\xff") else \
        "gif" if data[:6] in (b"GIF87a", b"GIF89a") else "webp" if data[:4] == b"RIFF" and data[8:12] == b"WEBP" else ""


@dataclass
class Picture:
    """A picture or video in Discord that can be saved. `ref` is its name in one answer ("p1")."""
    ref: str
    file: Attachment
    channel_id: str
    message_id: str
    author_id: str
    author_name: str
    data: bytes | None = None
    done: str = ""              # saved as ..., or why not
    seen: bool | None = None    # the model has looked at it; False: it tried and can't (too big, an odd format)
    who: Seen | None = None     # whose faces are in it, once that was looked at: one look does for the answer and for the album

    def as_dict(self) -> dict:
        f = self.file
        return {"file": [f.filename, f.url, f.size, f.content_type, f.id], "channel_id": self.channel_id, "message_id": self.message_id,
                "author_id": self.author_id, "author_name": self.author_name}

    @staticmethod
    def from_dict(d: dict) -> "Picture":
        return Picture("", Attachment(*d["file"]), d["channel_id"], d["message_id"], d["author_id"], d["author_name"])


def _line(text: str, n: int) -> str:
    return " ".join(text.split())[:n]


class Album:
    def __init__(self, memory: Memory):
        self.memory = memory

    @property
    def dir(self) -> Path:
        return self.memory.dir / "images"

    def all(self) -> dict[str, str]:
        """Every picture's page, newest first."""
        return dict(sorted(self.memory.pictures().items(), reverse=True))

    def get(self, name: str) -> tuple[str, str]:
        name = name.strip().removeprefix("images/").removesuffix(".md")
        page = self.all().get(name)
        if page is None:
            raise MemoryProblem(f"there is no saved picture {name!r}; search finds them")
        return name, page

    def file(self, name: str) -> Path | None:
        """The picture itself; None if only its message is known."""
        m = IMG.search(self.get(name)[1])
        f = self.dir / m.group(1) if m else None
        return f if f and f.is_file() and not f.is_symlink() else None

    async def save(self, p: Picture, title: str, what: str, tags: str, people: str, by: str, day: str, guild: str,
                   seen: Seen = Seen(), still=lambda seen: seen.people) -> str:
        """Returns the picture's name in the album. `seen`: who faces.py knows in it; `still(seen)`: who of them still wants that, asked when it's written."""
        title = _line(re.sub(r"[\[\]()#`<>]", "", title), 80) or "A picture"
        ext = sniff(p.data) if p.data and len(p.data) <= MAX_IMAGE else ""
        size = f"{p.file.size / 1048576:.1f} MB" if p.file.size >= 1048576 else f"{max(p.file.size, 1) / 1024:.0f} KB"
        slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:40].strip("-") or "picture"
        saved: list[str] = []

        def edit(pages: dict) -> dict:
            have = self.memory.pictures()
            for n, page in have.items():
                if p.file.id and (m := FILE.search(page)) and m.group(1) == p.file.id:
                    raise AlreadySaved(f"it's saved already, as {n}")
            name = stamp_free(f"{day}-{slug}", have)
            keep = ext if ext and sum(f.stat().st_size for f in self.dir.glob("*") if f.is_file()) + len(p.data or b"") <= MAX_ALBUM else ""
            shown = f"![{title}]({name}.{keep})" if keep else f"Not kept here ({media(p.file) or 'file'}, {size}); the message below has it."
            here = f"images/{name}.md"
            names = ", ".join(f"[[{x}]]" for x in dict.fromkeys(" ".join(re.sub(r"[\[\]|]", "", n).split())[:40] for n in people.split(",")) if x)
            who, new = self.memory._with_links(names, {**pages, here: f"# {title}\n"}, here, day)
            who = self._by_face(who, {**pages, **new}, here, still(seen), seen.faces)
            about, out = self.memory._with_links(_line(what, 600), {**pages, **new, here: f"# {title}\n"}, here, day)
            new = {**new, **out}
            for at, t in {**pages, **new}.items():                  # ... and on their pages, the picture
                if at.startswith("people/") and f"]({relative(here, at)})" in who:
                    new[at] = add_line(t, f"- [{title}]({relative(at, here)})", "Pictures")
            page = (f"# {title}\n\n{shown}\n\nWhat: {about}\nPeople: {who}\nTags: {_line(tags, 200)}\nFrom: {p.author_name} ({p.author_id}), {day}\n"
                    f"Saved by: {by}\nMessage: https://discord.com/channels/{guild}/{p.channel_id}/{p.message_id}\n"
                    f"File: {_line(p.file.filename, 100)}, {size}, attachment {p.file.id or '-'}\n")
            saved[:] = [name]
            return {**new, here: page, **({f"images/{name}.{keep}": p.data} if keep else {})}
        await self.memory.change(edit, f"Picture: {title}")
        return saved[0]

    async def save_face_photos(self, at: str, photos: list[bytes], by: str, by_id: str, day: str) -> list[str]:
        """The photos somebody's face was learned from with /face add, as <page>-face-1 and so on. One commit; a photo that is there already isn't saved twice. Returns the new names."""
        stem, saved = re.sub(r"[^a-z0-9]+", "-", at.removeprefix("people/").removesuffix(".md")).strip("-") or "somebody", []

        def edit(pages: dict) -> dict:
            saved.clear()
            if at not in pages:
                raise MemoryProblem("there is no page for them")
            called, text, out = page_title(pages[at]), pages[at], {}
            mine = self.face_photos(at)
            have = {f.read_bytes() for n in mine if (f := self.file(n))}
            n = max((int(x.rsplit("-", 1)[1]) for x in mine), default=0)
            room = MAX_ALBUM - sum(f.stat().st_size for f in self.dir.glob("*") if f.is_file())
            for data in dict.fromkeys(photos):
                if data in have or not (ext := sniff(data)) or len(data) > min(MAX_IMAGE, room):
                    continue
                n, room = n + 1, room - len(data)
                while f"{stem}-face-{n}" in self.memory.pictures():
                    n += 1
                name, title = f"{stem}-face-{n}", f"{called} face {n}"
                here = f"images/{name}.md"
                out[f"images/{name}.{ext}"] = data
                out[here] = (f"# {title}\n\n![{title}]({name}.{ext})\n\nWhat: {called}'s face, added so photos of them are recognised.\nPeople: [{called}]({relative(here, at)})\n"
                             f"Tags: {FACE_TAG}\nFrom: {by} ({by_id}), {day}\nSaved by: {by}\n")
                text = add_line(text, f"- [{title}]({relative(at, here)})", "Pictures")
                saved.append(name)
            return {**out, **({at: text} if saved else {})}
        await self.memory.change(edit, f"Face photos: {stem}")
        return saved

    def face_photos(self, at: str) -> list[str]:
        """The names of somebody's photos from /face add, oldest first. By their page, so a renamed or merged one keeps its own."""
        got = [n for n, t in self.memory.pictures().items() if re.search(r"-face-\d+$", n) and f"\nTags: {FACE_TAG}\n" in t and f"]({relative(f'images/{n}.md', at)})" in t]
        return sorted(got, key=lambda n: int(n.rsplit("-", 1)[1]))

    async def drop(self, names: list[str]) -> int:
        """These pictures and their pages, and every link to them."""
        names = [n for n in names if n in self.memory.pictures()]
        if names:
            imgs = [m.group(1) for n in names if (m := IMG.search(self.memory.pictures()[n]))]
            await self.memory.change(self.memory.without(*(f"images/{n}.md" for n in names), *(f"images/{i}" for i in imgs)), f"Delete {len(names)} face photo(s)")
        return len(names)

    def _by_face(self, who: str, pages: dict[str, str], here: str, ids: tuple[str, ...], faces: int) -> str:
        """The People line with the names the faces give. What people said wins: if that and the faces are more people than the picture
        shows, one of them is wrong, and it isn't what people said."""
        said = set(PEOPLE.findall(who))
        new = {relative(here, p): page_title(pages[p]) for uid in ids if (p := self.page_of(pages, uid)) and p != GROUP}
        new = {to: name for to, name in new.items() if to not in said}
        if not new or len(said) + len(new) > faces:
            return who
        return ", ".join([*([who] if who else []), *(f"[{name}]({to}){BY_FACE}" for to, name in new.items())])

    async def add_faces(self, found: dict[str, Seen], still) -> dict[str, list[str]]:
        """Pictures that were saved before somebody was enrolled: the names their faces give now. Returns whose came onto which."""
        put: dict[str, list[str]] = {}

        def edit(pages: dict) -> dict:
            out: dict[str, str] = {}
            put.clear()
            for name, page in self.memory.pictures().items():
                line = re.search(r"^People:.*$", page, re.M)
                if name not in found or line is None:
                    continue
                here, ids = f"images/{name}.md", still(found[name])
                who = line.group(0).removeprefix("People:").strip()
                new = self._by_face(who, pages, here, ids, found[name].faces)
                for uid in ids if new != who else ():
                    at = self.page_of(pages, uid)
                    if not at or f"]({relative(here, at)}){BY_FACE}" not in new or f"]({relative(here, at)})" in who:
                        continue
                    put.setdefault(name, []).append(uid)
                    if f"]({relative(at, here)})" not in out.get(at, pages[at]):
                        out[at] = add_line(out.get(at, pages[at]), f"- [{page_title(page)}]({relative(at, here)})", "Pictures")
                if new != who:
                    out[here] = page[:line.start()] + f"People: {new}" + page[line.end():]
            return out
        await self.memory.change(edit, "Names by face on older pictures")
        return put

    def page_of(self, pages: dict[str, str], key: str) -> str:
        """Whose face it is (faces.py): the page with that Discord id, or that very page. Never found by a name."""
        if key.startswith("page-"):
            return p if (p := f"people/{key.removeprefix('page-')}.md") in pages else ""
        return self.memory.find(pages, user_id=key)

    def by_face(self, user_id: str) -> list[str]:
        """The pictures that have this person's name only because of their face."""
        at = self.page_of(self.memory.pages(), user_id)
        return [n for n, page in self.memory.pictures().items() if at and f"]({relative(f'images/{n}.md', at)}){BY_FACE}" in page]

    async def without_faces(self, user_id: str, only: str = "") -> int:
        """Somebody doesn't want to be recognised any more: the names their face gave come off, what people said stays. Returns how many pictures."""
        n = [0]

        def edit(pages: dict) -> dict:
            out, n[0] = {}, 0
            at = self.page_of(pages, user_id)
            for name, page in self.memory.pictures().items() if at else ():
                if only and name != only:
                    continue
                here = f"images/{name}.md"
                mine = re.compile(rf"(?:, )?\[[^\]]*\]\({re.escape(relative(here, at))}\){re.escape(BY_FACE)}")
                line = next((x for x in page.splitlines() if x.startswith("People: ")), "")
                if mine.search(line):
                    out[here] = page.replace(line, "People: " + mine.sub("", line.removeprefix("People: ")).removeprefix(", "), 1)
                    out[at] = without_line(out.get(at, pages[at]), relative(at, here))
                    n[0] += 1
            return out
        await self.memory.change(edit, "Names by face taken off")
        return n[0]

    async def delete(self, name: str, user_id: str, username: str, owner: bool) -> None:
        name, page = self.get(name)
        sent, by = FROM.search(page), SAVED_BY.search(page)
        if not owner and user_id != (sent.group(2) if sent else "") and username != (by.group(1) if by else ""):
            raise MemoryProblem("only the person who sent it, the one who had it saved, or the owner can have it deleted")
        img = IMG.search(page)
        await self.memory.change(self.memory.without(f"images/{name}.md", *([f"images/{img.group(1)}"] if img else [])), f"Delete picture {name}")

    @staticmethod
    def entry(name: str, page: str) -> str:
        """One line for search."""
        rest = " ".join(x for x in page.splitlines()[1:] if x.startswith(("What: ", "People: ", "Tags: ", "From: ")))
        return f"{page.partition(chr(10))[0].lstrip('# ')}. {rest}{'' if IMG.search(page) else ' (only a link)'}"
