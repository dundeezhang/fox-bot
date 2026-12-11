"""What the bot does whenever somebody says a word or a phrase: "send the pickle pic whenever pickle is mentioned".

They're kept in the memory repo, in rules.md, one line each, so they last, have a history and can be edited by hand. Code matches them, never a model:
the file is read once per change and turned into a table by first word, so a message is looked up in microseconds however many rules there are."""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from .index import SKIP
from .memory import Memory, MemoryProblem, page_title

FILE = "rules.md"
HEAD = """# Rules

When somebody says one of the phrases to the bot, it sends what's behind the arrow. One line each: `- "phrase", "another" -> [title](images/name.md)`.
Also possible: a link's page (`links/name.md`), a clip (`clips/person.md#name`), or fixed words (`says: ...`). The bot picks up changes within two minutes.

"""
LINE = re.compile(r'^- (?P<phrases>"[^"\n]+"(?:, *"[^"\n]+")*) *-> *(?:\[(?P<title>[^\]\n]*)\]\((?P<to>[^)\s]+)\)|says: (?P<says>.+?))(?: *\((?P<by>[^()\n]*)\))?$', re.M)
MOST, PHRASES, LONG = 2000, 12, 60


def words(text: str) -> list[str]:
    """Plain words: no case, accents, apostrophes or signs, so "Pickle's!" is "pickles"."""
    text = "".join(c for c in unicodedata.normalize("NFKD", text.casefold()) if not unicodedata.combining(c))
    return re.findall(r"\w+", re.sub(r"['’`´]", "", text))


def same(said: str, want: str) -> bool:
    """One word, also with an s at the end: pickle, pickles, pickle's."""
    return said == want or len(want) > 2 and said == want + "s" or len(said) > 2 and want == said + "s"


def weak(want: list[str]) -> bool:
    """Too short or too common to go off inside a sentence ("gg", "the"): only when it's all somebody says."""
    return len("".join(want)) < 3 or all(w in SKIP for w in want)


@dataclass(frozen=True)
class Rule:
    phrases: tuple[str, ...]
    to: str = ""            # a page: images/..., links/..., clips/<person>.md#<clip>
    title: str = ""
    says: str = ""
    by: str = ""

    def line(self) -> str:
        what = f"says: {self.says}" if self.says else f"[{self.title}]({self.to})"
        return "- " + ", ".join(f'"{p}"' for p in self.phrases) + f" -> {what}" + (f" ({self.by})" if self.by else "")


def parse(text: str) -> list[Rule]:
    return [Rule(tuple(re.findall(r'"([^"]+)"', m["phrases"])), m["to"] or "", m["title"] or "", m["says"] or "", m["by"] or "") for m in LINE.finditer(text)]


class Rules:
    def __init__(self, memory: Memory):
        self.memory = memory
        self._text: str | None = None
        self._table: dict[str, list[tuple[list[str], Rule]]] = {}

    def text(self) -> str:
        return self.memory.rules()

    def all(self) -> list[Rule]:
        return parse(self.text())

    def match(self, said: str) -> list[tuple[Rule, bool]]:
        """The rules a message sets off, each with whether the phrase is all there is to the message."""
        text = self.text()
        if text != self._text:
            table: dict[str, list[tuple[list[str], Rule]]] = {}
            for r in parse(text):
                for p in r.phrases:
                    if w := words(p):
                        table.setdefault(w[0].rstrip("s"), []).append((w, r))
            self._text, self._table = text, table
        heard = words(said)
        out: dict[Rule, bool] = {}
        for i, w in enumerate(heard):
            for want, r in self._table.get(w.rstrip("s"), ()):
                if len(heard) - i >= len(want) and (len(want) == len(heard) or not weak(want)) and all(same(a, b) for a, b in zip(heard[i:], want)):
                    out[r] = out.get(r, False) or len(want) == len(heard)
        return list(out.items())

    async def set(self, phrases: str, to: str, title: str, says: str, by: str) -> Rule:
        """A new rule. A phrase that another rule has moves to this one; a rule that has none left goes."""
        want = list(dict.fromkeys(" ".join(re.sub(r'["\n]', "", p).split()) for p in phrases.split(",")))
        want = [p for p in want if words(p)]
        if not want or len(want) > PHRASES or any(len(p) > LONG for p in want):
            raise MemoryProblem(f"give one to {PHRASES} phrases of at most {LONG} characters, separated by commas")
        if any(len("".join(words(p))) < 2 for p in want):
            raise MemoryProblem("a phrase needs two letters at least")
        says = " ".join(says.split())[:500]
        rule = Rule(tuple(want), to, re.sub(r"[\[\]\n]", "", title), re.sub(r" *\([^()]*\)$", "", says) if says else "", re.sub(r"[()\n]", "", by))

        done = [rule]

        def edit(pages: dict[str, str]) -> dict:
            done[:] = [rule]                # it may run again, when somebody else wrote meanwhile
            text = self.text() or HEAD
            have = {tuple(words(p)) for p in want}
            for r in parse(text):
                if r.to == to and r.says == rule.says:              # the same thing already: its phrases come along
                    kept = r.phrases
                    done[:] = [Rule(tuple(dict.fromkeys([*kept, *(p for p in want if tuple(words(p)) not in {tuple(words(k)) for k in kept})])), to,
                                             rule.title, rule.says, r.by or rule.by)]
                    text = text.replace(r.line() + "\n", "")
                elif left := tuple(p for p in r.phrases if tuple(words(p)) not in have):
                    if left != r.phrases:
                        text = text.replace(r.line() + "\n", Rule(left, r.to, r.title, r.says, r.by).line() + "\n")
                else:
                    text = text.replace(r.line() + "\n", "")
            if len(parse(text)) >= MOST:
                raise MemoryProblem(f"there are {MOST} rules already; one has to go first")
            return {FILE: text.rstrip("\n") + ("\n\n" if not parse(text) else "\n") + done[0].line() + "\n"}
        await self.memory.change(edit, f"Rule: {want[0]}")
        return done[0]

    async def drop(self, phrase: str) -> Rule:
        """The rule with this phrase goes, all of it."""
        key = tuple(words(phrase))
        hit = next((r for r in self.all() if key and key in [tuple(words(p)) for p in r.phrases]), None)
        if hit is None:
            raise MemoryProblem(f"there is no rule for {phrase!r}; read rules.md shows them all")
        await self.memory.change(lambda pages: {FILE: "".join(x for x in self.text().splitlines(True) if x.strip() != hit.line())}, f"No rule: {phrase.strip()[:40]}")
        return hit


def target(memory: Memory, clips: dict, show: str) -> tuple[str, str]:
    """What the model called it -> (page, title)."""
    name = show.strip().removesuffix(".md")
    if (n := name.removeprefix("images/")) in (pics := memory.pictures()):
        return f"images/{n}.md", page_title(pics[n])
    if (n := name.removeprefix("links/")) in (links := memory.links()):
        return f"links/{n}.md", page_title(links[n])
    if (n := name.rpartition("#")[2].removeprefix("clips/")) in clips:
        return f"clips/{clips[n]['person']}.md#{n}", clips[n]["title"] or n
    raise MemoryProblem(f"there is no saved picture, link or clip {show!r}; save it first, or search for its name")
