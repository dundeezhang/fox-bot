"""Links the group keeps, in the memory repo (memory.py) under links/: one page each, so a link is found by its name, by what it is, or by
the people it's about."""
from __future__ import annotations

import json
import logging
import re
from urllib.parse import parse_qsl, urlencode, urlsplit

from .memory import Memory, MemoryProblem, add_line, plain_title, relative, stamp_free

URL = re.compile(r"https?://[^\s<>()\[\]\"']+")
NOISE = re.compile(r"^(?:utm_.*|si|feature|fbclid|gclid|igsh|igshid|ref|ref_src|index|list|pp)$", re.I)


def same(url: str) -> str:
    """What makes it the same link: no tracking, no www, and one way to write a YouTube video."""
    u = urlsplit(url.strip())
    host, path = (u.hostname or "").lower().removeprefix("www.").removeprefix("m."), u.path.rstrip("/")
    q = dict(parse_qsl(u.query))
    if host == "youtu.be":
        host, path, q = "youtube.com", "/watch", {"v": path.strip("/")}
    elif host == "youtube.com" and path.startswith("/shorts/"):
        path, q = "/watch", {"v": path.split("/")[2]}
    keep = {"v": q["v"]} if host == "youtube.com" and "v" in q else {k: v for k, v in sorted(q.items()) if not NOISE.match(k)} \
        if path != "/playlist" else q
    return f"{host}{path}?{urlencode(keep)}".rstrip("?")


log = logging.getLogger("foxbot.links")
OEMBED = {"youtube.com": "https://www.youtube.com/oembed", "youtu.be": "https://www.youtube.com/oembed", "vimeo.com": "https://vimeo.com/api/oembed.json",
          "open.spotify.com": "https://open.spotify.com/oembed", "soundcloud.com": "https://soundcloud.com/oembed", "tiktok.com": "https://www.tiktok.com/oembed"}


async def _get(url: str, params: dict) -> bytes:
    import aiohttp
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=6)) as s:
        async with s.get(url, params=params, allow_redirects=False) as r:
            return await r.content.read(200_000) if r.status == 200 else b""


async def about(url: str, get=_get) -> dict:
    """{"title", "by", "image"} of a video or song, for a card of our own. Only the few sites above are asked, at fixed addresses: the link itself is never opened, since anybody
    may have sent it and this machine sees more than the internet does."""
    host = (urlsplit(url).hostname or "").lower().removeprefix("www.").removeprefix("m.")
    if host not in OEMBED:
        return {}
    try:
        d = json.loads(await get(OEMBED[host], {"format": "json", "url": f"https://www.{same(url)}" if host in ("youtube.com", "youtu.be") else url}))
        image = str(d.get("thumbnail_url") or "")
        return {"title": " ".join(str(d.get("title") or "").split())[:250], "by": " ".join(str(d.get("author_name") or "").split())[:250],
                "image": image if image.startswith("https://") and len(image) < 1500 else ""}
    except Exception as e:
        log.warning("asking about a link: %s", type(e).__name__)
        return {}


class Links:
    def __init__(self, memory: Memory):
        self.memory = memory

    def all(self) -> dict[str, str]:
        return self.memory.links()

    async def cards(self, text: str, get=_get) -> list[dict]:
        """Cards for the links in a message that Discord shows none for: what the site says, else what the group called it."""
        out = []
        for url in list(dict.fromkeys(URL.findall(text)))[:5]:
            card = await about(url, get)
            if not card.get("title"):
                page = next((t for t in self.all().values() if (u := URL.search(t)) and same(u.group(0)) == same(url)), "")
                card = {"title": plain_title(page.partition("\n")[0].lstrip("# ").strip()), "by": "", "image": ""} if page else {}
            if card.get("title"):
                out.append({"url": url, **card})
        return out

    async def save(self, url: str, title: str, what: str, people: str, tags: str, day: str) -> str:
        url, title = url.strip(), plain_title(title)
        if not URL.fullmatch(url) or len(url) > 1000:
            raise MemoryProblem("that isn't a link; it starts with https:// and goes in exactly as they sent it")
        if len(re.sub(r"[\W\d_]", "", title)) < 3:
            raise MemoryProblem("give it the name they'd ask for it by")
        slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:50].strip("-") or "link"
        saved: list[str] = []

        def edit(pages: dict[str, str]) -> dict:
            have = self.memory.links()
            for n, page in have.items():
                if (m := URL.search(page)) and same(m.group(0)) == same(url):
                    raise MemoryProblem(f"it's saved already, as links/{n}.md ({page.partition(chr(10))[0].lstrip('# ')}); add a name to it with edit_memory")
            name = stamp_free(slug, have)
            here = f"links/{name}.md"
            names = ", ".join(f"[[{x}]]" for x in dict.fromkeys(plain_title(n) for n in people.split(",")) if x)
            who, new = self.memory._with_links(names, {**pages, here: f"# {title}\n"}, here, day)
            about, more = self.memory._with_links(" ".join(what.split())[:600], {**pages, **new, here: f"# {title}\n"}, here, day)
            new = {**new, **more}
            for at, t in {**pages, **new}.items():
                if at.startswith("people/") and f"]({relative(here, at)})" in who:
                    new[at] = add_line(t, f"- [{title}]({relative(at, here)})", "Links")
            saved[:] = [name]
            return {**new, here: f"# {title}\n\n{url}\n\nWhat: {about}\nPeople: {who}\nTags: {' '.join(tags.split())[:200]}\nSince: {day}\n"}
        await self.memory.change(edit, f"Link: {title}")
        return saved[0]

    async def delete(self, name: str) -> None:
        name = name.strip().removeprefix("links/").removesuffix(".md")
        if name not in self.all():
            raise MemoryProblem(f"there is no saved link {name!r}; search finds them")
        await self.memory.change(self.memory.without(f"links/{name}.md"), f"Delete link {name}")

    @staticmethod
    def entry(page: str) -> str:
        """One line for search, with the link in it."""
        url = URL.search(page)
        rest = " ".join(x for x in page.splitlines()[1:] if x.startswith(("What: ", "People: ", "Tags: ")))
        return f"{page.partition(chr(10))[0].lstrip('# ')}: {url.group(0) if url else '(no link)'} . {rest}"
