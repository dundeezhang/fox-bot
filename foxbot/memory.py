"""What the chat part remembers: the knowledge base, a private git repo of plain Markdown about the server's people (README.md).

    group.md            the group: who is who, shared history, running jokes, plans
    people/<name>.md    one person each, found by the Discord id on the page (a name can change)
                        Everybody who is mentioned has one. Pages link to each other and to pictures: [[Name]] in what the model
                        writes becomes a normal link
    links/              links worth keeping (links.py), one page each
    people/faces/       their profile pictures, as they are now (older ones are in git's history)
    clips/              messages somebody had clipped (clips.py): a file per person who wrote them, and how they looked
    images/             the album (pictures.py): pictures, and a page about each

People read and edit it on GitHub like any file; git keeps every version. The pages themselves say each thing once and
only what holds now; older versions are in the history. Its clone is in the bot's own state folder. A knight never
sees it. Every change starts from what main is right now and goes out through the one push (trees.push_main). What is in
here is something the chat knows, never a permission."""
from __future__ import annotations

import asyncio
import logging
import posixpath
import re
import time
from pathlib import Path

from .settings import ConfigStore, LiveConfig, RepoConfig
from .trees import Trees

log = logging.getLogger("foxbot.memory")
GROUP = "group.md"
PAGE = re.compile(r"^(?:group\.md|people/[a-z0-9][a-z0-9._-]{0,39}\.md)$")
PICTURE = re.compile(r"^images/[a-z0-9][a-z0-9-]{0,79}\.(?:md|png|jpg|gif|webp)$")
LINKPAGE = re.compile(r"^links/[a-z0-9][a-z0-9-]{0,79}\.md$")
FACE = re.compile(r"^people/faces/[a-z0-9][a-z0-9._-]{0,39}\.(?:png|jpg|gif|webp)$")
RULES = "rules.md"                  # rules.py
CLIPFILE = re.compile(r"^clips/(?:[a-z0-9][a-z0-9._-]{0,39}\.md|pictures/[a-z0-9][a-z0-9._-]{0,49}\.png)$")
KEEP = re.compile(r"^(?:From|Saved by|Message|File): .*$|^!\[.*$|^Not kept here.*$", re.M)      # a picture page's facts
ID_LINE = re.compile(r"^Discord id: (\d{5,25})\s*$", re.M)
ALSO = re.compile(r"^Goes by: *(.*)$", re.M)
MAX_FACT, MAX_PAGE = 600, 1_000_000
PEOPLE = re.compile(r"\]\((\.\./people/[^)\s]+\.md)\)")          # who a picture's "People:" line links to
LINK = re.compile(r"\[\[([^\[\]\n]{1,90})\]\]")


class MemoryProblem(Exception):
    """Said to the model: what it wanted isn't possible, and why."""


class Memory:
    REFRESH_S = 120

    def __init__(self, state_dir: Path, token: str, config: ConfigStore, remote_base: str = "https://github.com/", is_private=None):
        self.config = config
        self.git = Trees(state_dir / "state" / "friends", token, remote_base=remote_base)
        self._lock = asyncio.Lock()
        self._fresh = float("-inf")
        self.problem = "not read yet"
        self._read: dict[str, tuple[str, dict[str, str]]] = {}
        self.public = False                 # GitHub said so: nothing is read or written until it's private again
        self._is_private = is_private or (lambda slug: github_private(slug, token))

    def repo(self) -> RepoConfig | None:
        slug = self.config.get().knowledge_repo
        return RepoConfig("friends", slug) if slug else None

    @property
    def dir(self) -> Path:
        return self.git.context(RepoConfig("friends", "x/x"))

    async def refresh(self, force: bool = False) -> bool:
        """What's on GitHub now. False (and `problem` says why) if it can't be read; the last copy stays."""
        rc = self.repo()
        if rc is None:
            self.problem = "no memory repo is set"
            return False
        if not force and not self.problem and time.monotonic() - self._fresh < self.REFRESH_S:
            return True
        try:
            async with self._lock:
                await self._check_private(rc)
                await self.git.refresh(rc)
        except Exception as e:
            self.problem = f"the memory repo can't be read ({str(e)[-160:]})"
            log.warning("%s", self.problem)
            return False
        self._fresh, self.problem = time.monotonic(), ""
        return True

    async def _check_private(self, rc: RepoConfig) -> None:
        """Before every read and every push: these are notes about friends. Anything but a clear "private" stops it."""
        private = await self._is_private(rc.slug)
        self.public = not private
        if not private:
            log.error("the memory repo %s is PUBLIC; the chat's memory is off", rc.slug)
            raise MemoryProblem("the memory repo is PUBLIC; make it private on GitHub")

    # ---------------------------------------------------------------- reading
    def head(self) -> str:
        """The commit the files here are from; everything read from them holds until it changes."""
        try:
            return "" if self.public else (self.dir / ".git" / "HEAD").read_text().strip()
        except OSError:
            return ""

    def _kept(self, what: str, read) -> dict[str, str]:
        """Read from disk once per commit: with hundreds of pages that's what takes the time."""
        head = self.head()
        if self._read.get(what, ("", {}))[0] != head or not head:
            self._read[what] = (head, read())
        return dict(self._read[what][1])

    def pages(self) -> dict[str, str]:
        return {} if self.public else self._kept("pages", self._read_pages)

    def links(self) -> dict[str, str]:
        """The link pages: name -> text."""
        return {} if self.public else self._kept("links", lambda: {
            f.stem: f.read_text(errors="replace") for f in sorted((self.dir / "links").glob("*.md"))
            if LINKPAGE.match(f"links/{f.name}") and f.is_file() and not f.is_symlink()})

    def clips(self) -> dict[str, str]:
        """The clips files: person -> text."""
        return {} if self.public else self._kept("clips", lambda: {
            f.stem: f.read_text(errors="replace") for f in sorted((self.dir / "clips").glob("*.md"))
            if CLIPFILE.match(f"clips/{f.name}") and f.is_file() and not f.is_symlink()})

    def rules(self) -> str:
        """rules.md, or ""."""
        f = self.dir / RULES
        return "" if self.public else self._kept("rules", lambda: {RULES: f.read_text(errors="replace")} if f.is_file() and not f.is_symlink() else {}).get(RULES, "")

    def _read_pages(self) -> dict[str, str]:
        out: dict[str, str] = {}
        for f in [self.dir / GROUP, *sorted((self.dir / "people").glob("*.md"))]:
            name = f.relative_to(self.dir).as_posix()
            if PAGE.match(name) and f.is_file() and not f.is_symlink():
                out[name] = f.read_text(errors="replace")
        return out

    def pictures(self) -> dict[str, str]:
        """The album's pages: name -> text."""
        return {} if self.public else self._kept("pictures", lambda: {
            f.stem: f.read_text(errors="replace") for f in sorted((self.dir / "images").glob("*.md"))
            if PICTURE.match(f"images/{f.name}") and f.is_file() and not f.is_symlink()})

    @staticmethod
    def find(pages: dict[str, str], name: str = "", user_id: str = "") -> str:
        """The page of a person, by Discord id first, then by page name, title or "Goes by"; "" if there is none."""
        if user_id:
            for p, text in pages.items():
                if (m := ID_LINE.search(text)) and m.group(1) == user_id:
                    return p
        n = name.strip().lstrip("@").lower()
        if not n:
            return ""
        if n in ("group", GROUP, "the group", "everyone"):
            return GROUP
        pages = {p: t for p, t in pages.items() if p.startswith("people/")}            # not the picture "Ann smiling" for "Ann"
        for p, text in pages.items():
            if n in (p, p[7:-3]) or text.partition("\n")[0].lstrip("# ").strip().lower() == n:
                return p
        for p, text in pages.items():
            if (m := ALSO.search(text)) and n in [x.strip().lower() for x in m.group(1).split(",")]:
                return p
        first = [p for p, text in pages.items() if any(x.lower().split()[:1] == [n] for x in names_of(text))]
        return first[0] if len(first) == 1 else ""              # "Ann" is Ann Lee as long as there is only one

    # ---------------------------------------------------------------- writing
    async def change(self, edit, message: str, merging: bool = False) -> list[str]:
        """`edit(pages)` returns {page: new text} (for the album also a file's bytes, or None to delete); it runs on the newest main, again if somebody else pushed meanwhile.
        Returns the pages that changed."""
        rc = self.repo()
        if rc is None:
            raise MemoryProblem("no memory repo is set")
        async with self._lock:
            try:
                for _ in range(4):
                    await self._check_private(rc)
                    tip = await self.git.main_tip(rc)
                    self._fresh, self.problem = time.monotonic(), ""
                    pages = self.pages()
                    new = {p: t for p, t in edit(pages).items() if (t is not None or (self.dir / p).exists()) and (t is None or pages.get(p) != t)}
                    if not new:
                        return []
                    for p, t in new.items():
                        extra = p == RULES and t is not None or PICTURE.match(p) or LINKPAGE.match(p) or CLIPFILE.match(p) or FACE.match(p)
                        if not PAGE.match(p) and not extra or t is None and not extra and not (merging and p != GROUP):
                            raise MemoryProblem(f"{p!r} isn't a page")
                        if isinstance(t, str) and len(t) > MAX_PAGE:
                            raise MemoryProblem(f"{p} is far too long")
                    tree = await self.git.with_files(rc, f"{tip}^{{tree}}", new)
                    commit = await self.git.commit_tree(self.git.context(rc), tree, tip, message + "\n")
                    if await self.git.push_main(LiveConfig(repos=[rc]), rc, commit, tip):
                        await self.git.refresh(rc)
                        return sorted(new)
            except MemoryProblem as e:
                if self.public:
                    self.problem = str(e)
                raise
            except Exception as e:
                self.problem = f"couldn't save ({str(e)[-160:]})"
                log.warning("memory: %s", self.problem)
                raise MemoryProblem("it couldn't be saved right now") from None
        raise MemoryProblem("it couldn't be saved right now: somebody keeps editing")

    async def know(self, people: list[tuple[str, str, str]]) -> list[str]:
        """A page for everybody in (Discord id, username, name in the server) who has none."""
        def edit(pages: dict[str, str]) -> dict[str, str]:
            out: dict[str, str] = {}
            for uid, user, shown in people:
                now = {**pages, **out}
                if self.find(now, user_id=uid):
                    continue
                at = self.find(now, user)
                if at and at != GROUP and not ID_LINE.search(now[at]):          # written about before they ever wrote
                    head, _, rest = now[at].partition("\n")
                    out[at] = f"{head}\n\nDiscord id: {uid}\n{rest.lstrip()}"
                    continue
                out[self._new_path(now, user)] = new_page(user, uid, shown)
            return out
        if all(self.find(self.pages(), user_id=uid) for uid, _, _ in people):
            return []
        return await self.change(edit, "New: " + ", ".join(sorted({u for _, u, _ in people})))

    async def faces(self, people: list[tuple[str, str, str, bytes, str]]) -> list[str]:
        """Profile pictures of (Discord id, username, name in the server, the picture, png/jpg/gif/webp), each shown at the top of the page."""
        await self.know([(uid, user, shown) for uid, user, shown, _, _ in people])

        def edit(pages: dict[str, str]) -> dict:
            out: dict = {}
            for uid, user, _, data, ext in people:
                p = self.find(pages, user, uid)
                if not p or p == GROUP:
                    continue
                file = f"people/faces/{p.removeprefix('people/').removesuffix('.md')}.{ext}"
                old = self._face_file(p)
                if old and old.name != Path(file).name:
                    out[old.relative_to(self.dir).as_posix()] = None
                out[file] = data
                line = f"![{page_title(pages[p])}]({relative(p, file)})"
                head, _, rest = pages[p].partition("\n")
                rest = re.sub(r"\A\s*!\[[^\]]*\]\(faces/[^)]*\)\n*", "\n", rest)
                out[p] = f"{head}\n\n{line}\n\n{rest.lstrip()}"
            return out
        return await self.change(edit, "Faces: " + ", ".join(sorted(user for _, user, _, _, _ in people))[:80])

    def face(self, person: str) -> Path | None:
        name = person.removeprefix("faces/")
        p = self.find(self.pages(), name) or self.find(self.pages(), re.sub(r"\.(?:png|jpg|gif|webp)$", "", name))
        return self._face_file(p) if p and p != GROUP else None

    def _face_file(self, page: str) -> Path | None:
        """Exactly this page's: usernames have dots, so alex.png is alex's and alex.k.png isn't."""
        for ext in ("png", "jpg", "gif", "webp"):
            f = self.dir / "people" / "faces" / f"{page.removeprefix('people/').removesuffix('.md')}.{ext}"
            if f.is_file() and not f.is_symlink():
                return f
        return None

    @staticmethod
    def _new_path(pages: dict[str, str], name: str) -> str:
        slug = re.sub(r"[^a-z0-9._-]+", "-", name.lower()).strip("-._")[:36] or "somebody"
        path, n = f"people/{slug}.md", 1
        while path in pages:
            n += 1
            path = f"people/{slug}-{n}.md"
        return path

    def _with_links(self, text: str, pages: dict[str, str], here: str, day: str) -> tuple[str, dict[str, str]]:
        """[[Name]] (or [[Name|words]]) becomes a link to that person's page or to a saved picture. A person without a page gets one
        here and now, so nobody who is mentioned is missing. Returns the text and the new pages."""
        new: dict[str, str] = {}
        album, kept = self.pictures(), self.links()

        called = {w: n for n, t in album.items() for w in (slug(page_title(t)), slug(re.sub(r"^\d{4}-\d\d-\d\d-", "", n)))}

        def link(m: re.Match) -> str:
            name, _, words = (x.strip() for x in m.group(1).partition("|"))
            words = re.sub(r"[\[\]]", "", words or name)
            pic = name.removeprefix("images/").removesuffix(".md")
            if pic in album:
                title = re.sub(r"[\[\]]", "", album[pic].partition("\n")[0].lstrip("# ").strip())
                return f"[{title if words == name else words}]({relative(here, f'images/{pic}.md')})"
            url = name.removeprefix("links/").removesuffix(".md")
            if url in kept or name.startswith("links/"):
                title = plain_title(page_title(kept.get(url, "")))
                return f"[{title if words == name and title else words}]({relative(here, f'links/{url}.md')})" if url in kept else words
            now = {**pages, **new}
            to = self.find(now, name)
            if not to and (pic := called.get(slug(name) or "-")):      # a picture's title, not somebody's name
                return f"[{words}]({relative(here, f'images/{pic}.md')})"
            if not to:
                if not re.search(r"[^\W\d_]{2}", name) or len(name) > 40:
                    return words
                to = self._new_path(now, name)
                new[to] = add_line(new_page(name, "", ""), f"- {day}: Came up on [{page_title(pages.get(here) or here)}]({relative(to, here)}).")
            return words if to == here else f"[{words}]({relative(here, to)})"
        return LINK.sub(link, text), new

    @staticmethod
    def checked(about: str, fact: str) -> tuple[str, str]:
        """(whose page, the fact), ready to be written, or why not."""
        fact = re.sub(r"^[-*] +", "", " ".join(fact.split()))
        if not fact:
            raise MemoryProblem("there is nothing to remember")
        if len(fact) > MAX_FACT:
            raise MemoryProblem(f"one fact at a time, {MAX_FACT} characters at most")
        if not re.sub(r"[^\w]", "", about):
            raise MemoryProblem("say who it is about, or \"group\"")
        return plain_title(about), fact

    async def remember(self, about: str, fact: str, day: str) -> str:
        """One fact, as it is. The chat part puts them on a queue instead (chat.flush_facts), where they're compared with the page first."""
        name, fact = self.checked(about, fact)
        if not (got := await self.put(name, [(fact, None)], day)):
            raise MemoryProblem("the page says that already")
        return ", ".join(got)

    def notes(self, about: str) -> list[str]:
        """The facts on somebody's page, without their dates, links as [[page|words]]: what a new one is compared with."""
        pages = self.pages()
        p = self.find(pages, about)
        return [readable(x, p) for x in notes_of(pages[p])] if p else []

    async def put(self, about: str, facts: list[tuple[str, dict | None]], day: str) -> list[str]:
        """Several facts onto one page in one commit. Each comes with what to do about it: None or {"do": "add"}, {"do": "skip"}, or
        {"do": "merge" | "replace", "lines": [as `notes` gave them], "text": the one line that stands there instead}."""
        def edit(pages: dict[str, str]) -> dict[str, str]:
            p = self.find(pages, about) or self._new_path(pages, about)
            text, new = pages.get(p) or (new_page(about, "", "") if p != GROUP else "# The group\n"), {}
            became: dict[str, str] = {}         # a line that an earlier fact of this batch was merged into
            for fact, what in facts:
                have = {readable(x, p): x for x in notes_of(text)}
                old = list(dict.fromkeys(have[y] for x in (what or {}).get("lines", []) if (y := became.get(x, x)) in have))
                do = (what or {}).get("do", "add")
                put = what["text"] if do in ("merge", "replace") and old and keeps_all(what["text"], [fact, *(x for x in have if have[x] in old and do == "merge")]) else fact
                if do == "skip" and old and not missing(fact, " ".join(readable(x, p) for x in old)):
                    continue
                line, more = self._with_links(put, {**pages, **new, p: text}, p, day)
                if put is fact and any(words_of(line) - SMALL <= words_of(x) for x in have.values()):
                    continue                            # the page has every word of it already
                new.update(more)
                if put is fact and not (do == "replace" and old):
                    text = add_line(text, f"- {day}: {line}")
                    continue
                text = text.replace(old[0] + "\n", f"- {day}: {line}\n", 1)
                for x in old[1:]:
                    text = text.replace(x + "\n", "", 1)
                became.update({x: readable(f"- {day}: {line}", p) for x in what["lines"]})
            return {**new, p: text}
        return await self.change(edit, f"About {about}")

    async def merge(self, one: str, other: str) -> str:
        """Two pages about the same person become one: every name and every line of both is kept, and links to the page that goes are
        turned to the one that stays (the one with a Discord id, else the first)."""
        kept: list[str] = []

        def edit(pages: dict[str, str]) -> dict[str, str | None]:
            a, b = self.find(pages, one), self.find(pages, other)
            if not a or not b or GROUP in (a, b) or a == b:
                raise MemoryProblem("name two different people's pages")
            if ID_LINE.search(pages[a]) and ID_LINE.search(pages[b]):
                raise MemoryProblem("those are two Discord accounts, so they stay two pages; note on each that it's the same person")
            if ID_LINE.search(pages[b]):
                a, b = b, a
            text, gone = pages[a], pages[b]
            names = [*names_of(text)]
            for n in names_of(gone):
                if n.lower() not in [x.lower() for x in names]:
                    names.append(n)
            text = with_names(text, names[1:])
            section = ""
            for line in gone.splitlines()[1:]:
                if line.startswith("## "):
                    section = line[3:].strip()
                elif re.search(rf": Came up on \[[^\]]*\]\({re.escape(relative(b, a))}\)\.$", line):
                    continue                # "came up on" the page it now is
                elif line.strip() and not ID_LINE.match(line) and not ALSO.match(line) and line not in text.splitlines():
                    text = add_line(text, line, section if section in SECTIONS else "")
            kept[:] = [a]
            out: dict[str, str | None] = {a: text, b: None}
            for p, t in {**pages, **self._extras(), **{f"clips/{n}.md": x for n, x in self.clips().items()}, a: text}.items():
                if p != b and (moved := t.replace(f"]({relative(p, b)})", f"]({relative(p, a)})")) != t:
                    out[p] = moved
            return out
        await self.change(edit, f"{one.strip()[:40]} and {other.strip()[:40]} are the same person", merging=True)
        return kept[0]

    async def also(self, about: str, name: str) -> str:
        """One more name on the page's "Goes by" line."""
        name = " ".join(re.sub(r"[^\w .'-]", "", name).split())[:40]
        about = plain_title(about)
        if not name or not re.sub(r"[^\w]", "", about):
            raise MemoryProblem("say who, and one name")

        def edit(pages: dict[str, str]) -> dict[str, str]:
            p = self.find(pages, about) or self._new_path(pages, about)
            if p == GROUP:
                raise MemoryProblem("that's for a person, not the group")
            text = pages.get(p) or new_page(about, "", "")
            have = names_of(text)
            if name.lower() in [x.lower() for x in have]:
                raise MemoryProblem("that name is on the page already")
            return {p: with_names(text, [*have[1:], name])}
        return ", ".join(await self.change(edit, f"About {about}"))

    async def edit(self, page: str, old: str, new: str, day: str) -> None:
        """Correct one exact piece of a page. The page then only says what's true now; what it
        said before is in git's history."""
        if not new.strip():
            raise MemoryProblem("that would lose it; take_off is for what somebody wants gone")
        await self._replace(page, old, new, day, False)

    def _extras(self) -> dict[str, str]:
        return {**{f"images/{n}.md": t for n, t in self.pictures().items()}, **{f"links/{n}.md": t for n, t in self.links().items()}}

    def without(self, *gone: str):
        """An edit for `change`: these files go, and no page points to nothing afterwards. A line that was only the link goes too; in a
        sentence the words stay."""
        def edit(pages: dict[str, str]) -> dict:
            out: dict = {g: None for g in gone}
            for p, t in pages.items():
                text = t
                for g in gone:
                    to = re.escape(f"]({relative(p, g)})")
                    text = re.sub(rf"^- \[[^\]]*{to}[ \t]*\n", "", text, flags=re.M)
                    text = re.sub(rf"\[([^\]]*){to}", r"\1", text)
                if text != t:
                    out[p] = text
            return out
        return edit

    async def take_off(self, page: str, old: str, left: str = "") -> None:
        """Somebody wants it gone, so it's gone from the page. `left` is what stays of that piece: only words it had, since whoever is
        asking may not write on their own page."""
        if words_of(left) - words_of(old):
            raise MemoryProblem("`left` can only have words that are in `old`")
        await self._replace(page, old, left, "", True)

    async def _replace(self, page: str, old: str, new: str, day: str, gone: bool) -> None:
        def edit(pages: dict[str, str]) -> dict[str, str]:
            album = self._extras()
            p = page if page in pages or page in album else "" if PICTURE.match(page) or LINKPAGE.match(page) else self.find(pages, page)
            if not p:
                raise MemoryProblem(f"there is no page {page!r}")
            was = album[p] if p in album else pages[p]
            if not old.strip() or was.count(old) != 1:
                raise MemoryProblem("`old` must be there exactly once, letter for letter; read the page")
            put, more = self._with_links(new, {**pages, p: was}, p, day)
            text = was.replace(old, put)
            if ID_LINE.findall(text) != ID_LINE.findall(was):
                raise MemoryProblem("the Discord id line stays as it is")
            if p in album and KEEP.findall(text) != KEEP.findall(was):
                raise MemoryProblem("only the title, What, Tags and People of a picture can change")
            text = re.sub(r"^- (?:\d{4}-\d\d-\d\d:)?[ \t]*$\n?", "", text, flags=re.M)         # a line with nothing left in it
            text = re.sub(r"\n{3,}", "\n\n", text).rstrip() + "\n"
            return {**more, p: text, **(self._pictures_of(p, was, text, {**pages, **more}) if PICTURE.match(p) else {})}
        if not await self.change(edit, f"Edit {page[:60]}"):
            raise MemoryProblem("that changes nothing")


    @staticmethod
    def _pictures_of(page: str, was: str, now: str, pages: dict[str, str]) -> dict[str, str]:
        """Somebody was put on a picture's "People:" line or taken off it: the list of pictures on their own page goes with it."""
        def people(text: str) -> set[str]:
            line = next((x for x in text.splitlines() if x.startswith("People: ")), "")
            return {p for to in PEOPLE.findall(line) if (p := posixpath.normpath(posixpath.join(posixpath.dirname(page), to))) in pages}
        out = {p: without_line(pages[p], relative(p, page)) for p in people(was) - people(now)}
        for p in people(now) - people(was):
            if without_line(pages[p], relative(p, page)) == pages[p]:           # not in the list yet
                out[p] = add_line(pages[p], f"- [{plain_title(page_title(now))}]({relative(p, page)})", "Pictures")
        return out


SECTIONS = ("Links", "Pictures", "Earlier")          # after a page's notes, in this order


def add_line(text: str, line: str, section: str = "") -> str:
    """One more line at the end of a page's notes, or of one of its SECTIONS."""
    lines = text.rstrip().splitlines()
    heads = {s: i for i, x in enumerate(lines) for s in SECTIONS if x.strip() == f"## {s}"}
    if section and section not in heads:
        at = min([heads[s] for s in SECTIONS[SECTIONS.index(section) + 1:] if s in heads], default=len(lines))
        lines[at:at] = ["", f"## {section}", ""] if at < len(lines) else ["", f"## {section}"]
        at = at + 2
    else:
        start = heads[section] if section else -1
        at = min([i for i in heads.values() if i > start], default=len(lines))
        while at > start + 1 and not lines[at - 1].strip():
            at -= 1
    lines.insert(at, line)
    return "\n".join(lines) + "\n"


def without_line(text: str, to: str) -> str:
    """Without the list entry that is only a link to `to`."""
    return re.sub(rf"^- \[[^\]]*\]\({re.escape(to)}\)[ \t]*\n", "", text, flags=re.M)


def relative(here: str, to: str) -> str:
    # from a made-up root: with bare names relpath asks for the folder the process is in, and after an install that folder is gone
    return posixpath.relpath(f"/{to}", posixpath.dirname(f"/{here}"))


def plain_title(name: str) -> str:
    return " ".join(re.sub(r"[\[\]#|`<>\n]", "", name).split()).lstrip("@")[:40]


def slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def page_title(text: str) -> str:
    return text.partition("\n")[0].lstrip("# ").strip()


def names_of(text: str) -> list[str]:
    """The page's title, and what else the person goes by."""
    m = ALSO.search(text)
    return [page_title(text), *(x.strip() for x in (m.group(1).split(",") if m else []) if x.strip())]


def with_names(text: str, also: list[str]) -> str:
    line = f"Goes by: {', '.join(also)}".rstrip()
    return ALSO.sub(lambda _: line, text, count=1) if ALSO.search(text) else text.replace("\n\n", f"\n\n{line}\n", 1)


SMALL = set("a an and are as at be he her his in is it its of on she so that the their them they this to too was with".split())


DATED = re.compile(r"^- (?:\d{4}-\d\d-\d\d: )?")


def notes_of(text: str) -> list[str]:
    """The lines with facts on a page, above its SECTIONS."""
    out = []
    for x in text.splitlines():
        if x.strip() in [f"## {s}" for s in SECTIONS]:
            break
        if x.startswith("- "):
            out.append(x)
    return out


def readable(line: str, here: str) -> str:
    def link(m: re.Match) -> str:
        to = posixpath.normpath(posixpath.join(posixpath.dirname(here), m.group(2)))
        name = to.removeprefix("people/").removesuffix(".md") if PAGE.match(to) else to if PICTURE.match(to) or LINKPAGE.match(to) else ""
        return f"[[{name}|{m.group(1)}]]" if name else m.group(0)
    return re.sub(r"\[([^\]]*)\]\(([^)\s]+)\)", link, DATED.sub("", line))


def missing(part: str, text: str) -> list[str]:
    """Links, email addresses and numbers that are in `part` and not in `text`: what no other wording makes up for."""
    def hard(s: str) -> list[str]:
        return [x.rstrip(".,") for x in re.findall(r"https?://\S+|[\w.+-]+@[\w.-]+\w|\d[\d.,]*", s)]
    there = set(hard(text))
    return [x for x in hard(part) if x not in there]


def keeps_all(text: str, parts: list[str]) -> bool:
    """Does one line still say what several did? Names, numbers and addresses have to be there, and most of the words."""
    if not text.strip() or len(text) > 2 * MAX_FACT:
        return False
    said = words_of(re.sub(r"\[\[[^\]|]*\|", "", text))
    for part in parts:
        words = words_of(re.sub(r"\[\[[^\]|]*\|", "", part)) - SMALL
        if missing(part, text) or words and len(words & said) < 0.6 * len(words):
            return False
    return True


def words_of(text: str) -> set[str]:
    return set(re.findall(r"\w+", re.sub(r"\]\([^)]*\)", "]", text).lower()))


def shortened(text: str, n: int = 14_000) -> str:
    """A page for the model. A very long one without its middle: said so, and only here; the page itself keeps everything."""
    return text if len(text) <= n else f"{text[:n // 4]}\n\n[... {len(text) - n} characters left out here; search finds them ...]\n\n{text[-3 * n // 4:]}"


def stamp_free(name: str, have) -> str:
    """`name`, or with a number behind it if it's taken."""
    n, out = 1, name
    while out in have:
        n += 1
        out = f"{name}-{n}"
    return out


async def github_private(slug: str, token: str) -> bool:
    """What GitHub says about the repo right now. Raises if it doesn't say."""
    import aiohttp
    head = {"Accept": "application/vnd.github+json", **({"Authorization": f"Bearer {token}"} if token else {})}
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as s:
        async with s.get(f"https://api.github.com/repos/{slug}", headers=head, allow_redirects=False) as r:
            if r.status != 200:
                raise MemoryProblem(f"GitHub answered {r.status} for {slug}; may the bot's token read it?")
            return (await r.json()).get("private") is True


def new_page(name: str, user_id: str, shown: str) -> str:
    also = shown if shown and shown.lower() != name.lower() else ""
    return f"# {name}\n\n" + (f"Discord id: {user_id}\n" if user_id else "") + f"Goes by: {also}".rstrip() + "\n\n## Notes\n"
