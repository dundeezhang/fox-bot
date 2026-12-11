"""/mog: who has the bigger eyes, and who the friends vote for.

Two things that are kept apart:
* `/mog versus` measures. Google's face mesh (Apache 2.0, on this machine, with OpenCV) puts 478 points on a face, and what comes out is ratios and angles. Who
  wins is whose are closer to the golden ratio, a joke; nobody's model says who is good-looking.
* `/mog vote` asks. Two people of this server, everybody taps one; a rating like in chess makes the board.

Nobody joins and nobody opts out. Two pictures somebody attaches, of anybody;
or people, with the best of five random saved pictures of them. They're measured there and then, and neither picture nor measurement is kept. Who had their face unlearned isn't
looked up in the album; with a picture attached they can still be compared. Who voted for whom is deleted when that vote closes, the board when its title is finished.
Nothing about skin."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import json
import logging
import math
import os
import random
import re
import shutil
import tempfile
import time
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from .clips import drawn
from .faces import ALIKE, TAKEN, Face, FaceProblem, Faces, alike, match, unit
from .pictures import sniff

log = logging.getLogger("foxbot.mog")
MESH = "face_landmarker.task"
MESH_SHA256 = "64184e229b263107bc2b804c6625db1341ff2bb731874b0bcc2fe6544e0bc9ff"
POOR_BIG, POOR_TURN = 40, 0.7  # ... and for one that's taken when there is none better, with a word about it
BIG, TURN = 60, 0.3             # pixels across, and how far a head may be turned, for a photo that is measured


@dataclass(frozen=True)
class Ratio:
    """One of GigaChad's. `best`: from where to where it's his. `off`: this far from it
    is half the points; what isn't in the owner's list comes from 118 pictures of 108 people: the average person gets about half
    there. `photo`: how far apart two photos of one person are."""
    said: str
    best: tuple[float, float]
    off: float
    photo: float
    show: str                   # how a number is written

    def points(self, v: float) -> float:
        low, high = self.best
        return max(0.0, 100 - 50 * max(low - v, v - high, 0.0) / self.off)


# a photo from the front has no hairline and no side view. The mesh's points end on the forehead: the hairline is put half that height again above them, which makes the forehead
# a little under a third of the face for the average person. GigaChad's lower third doesn't use that (it came first), nor do his jaw, which is the angle seen from the
# front less the 12.5 degrees that the average face has more there than from the side. Symmetry is mostly how straight the head is
STATS = {
    # the golden ratio face
    "face length": Ratio("Face length ÷ cheekbones (1.618)", (1.618, 1.618), 0.23, 0.05, "{:.2f}"),
    "mouth to nose": Ratio("Mouth ÷ nose width (1.618)", (1.618, 1.618), 0.18, 0.067, "{:.2f}"),
    "chin to philtrum": Ratio("Lips to chin ÷ nose to lips (1.618)", (1.618, 1.618), 1.7, 0.42, "{:.2f}"),
    "eye spacing": Ratio("Eye gap ÷ eye width (1.0)", (1.0, 1.0), 0.29, 0.036, "{:.2f}"),
    "thirds": Ratio("Facial thirds (1:1:1)", (0.0, 0.0), 0.106, 0.039, "{:.0%} off"),
    "pupils to mouth": Ratio("Pupils to mouth ÷ face length (36%)", (0.36, 0.36), 0.04, 0.021, "{:.1%}"),
    "pupil gap": Ratio("Pupil gap ÷ face width (46%)", (0.46, 0.46), 0.034, 0.006, "{:.1%}"),
    # GigaChad's
    "midface": Ratio("Midface (1:1 is perfect)", (1.0, 1.0), 0.14, 0.07, "1:{:.2f}"), "lower third": Ratio("Lower third (45%+)", (0.45, 9), 0.037, 0.022, "{:.0%}"),
    "face width": Ratio("Face width to height (2.1+)", (2.1, 9), 0.36, 0.07, "{:.2f}"), "mouth width": Ratio("Mouth to nose width (1.5 to 1.6)", (1.5, 1.6), 0.2, 0.067, "{:.2f}x"),
    "jaw": Ratio("Jaw angle (90°)", (0, 90), 35, 3, "{:.0f}°"), "eye tilt": Ratio("Eye tilt (8°+)", (8, 90), 3.2, 2, "{:.0f}°"),
    "symmetry": Ratio("Symmetry (97%+)", (0.97, 1), 0.054, 0.021, "{:.0%}"),
}
PRESETS = {     # what "/mog formula golden ratio" or "/mog formula gigachad" gives
    "golden ratio": dict.fromkeys(("face length", "mouth to nose", "chin to philtrum", "eye spacing", "thirds", "pupils to mouth", "pupil gap"), 1.0),
    "gigachad": dict.fromkeys(("midface", "lower third", "face width", "mouth width", "jaw", "eye spacing", "eye tilt", "symmetry"), 1.0),
}
FORMULA = PRESETS["golden ratio"]           # how much each counts; the owner can change that
IDEAL = {"golden ratio": "the golden ratio", "gigachad": "GigaChad's"}
START, K = 1000.0, 32.0


def title_of(text: str) -> str:
    """What the vote is about, as it stands after "Who's the": people also write the whole question, and that's the same board."""
    t = " ".join(re.sub(r"[^\w '!?&-]", "", text.replace("’", "'")).split()).lower().rstrip(" ?")
    return re.sub(r"^(?:who(?:'s|s| is)(?:\s+|$))?(?:the(?:\s+|$))?", "", t)[:40].strip() or "hottest"


def parse_formula(text: str) -> dict[str, float]:
    if (preset := " ".join(text.lower().split())) in PRESETS:
        return dict(PRESETS[preset])
    out = {}
    for part in text.split(","):
        m = re.fullmatch(r"\s*([a-z ]+?)\s*[:=]?\s*(\d{1,2}(?:\.\d)?)\s*", part.lower())
        if not m or m.group(1) not in STATS or float(m.group(2)) > 10:
            raise FaceProblem(f"Write it like \"jaw 3, eye tilt 1\": how much each counts, up to 10. Or one of: {', '.join(PRESETS)}. I can measure: {', '.join(STATS)}.")
        if float(m.group(2)):
            out[m.group(1)] = float(m.group(2))
    if not out:
        raise FaceProblem("Something in it has to count.")
    return out


def preset(f: dict[str, float]) -> str:
    return next((name for name, p in PRESETS.items() if p == f), "")


def said_formula(f: dict[str, float]) -> str:
    if name := preset(f):
        return name
    return ", ".join(f"{k} {v:g}" for k, v in f.items())


def mark(data: bytes) -> str:
    """Which photo it was, for another round with other ones."""
    return hashlib.sha256(data).hexdigest()[:16]


@dataclass
class Person:
    """Somebody to compare, and photos that may be of them. `given`: the photo came with the command. `id` is "" for a picture of nobody in particular."""
    id: str
    name: str
    photos: list[bytes]
    given: bool = False


class Mog:
    LIMIT = 24 * 60             # minutes a vote can be open
    BATCH = 5                   # random saved pictures of somebody that are tried; the best one counts

    def __init__(self, state_dir: Path, db, hub, faces: Faces, config, named=lambda key: ""):
        self.db, self.hub, self.faces, self.config, self.named = db, hub, faces, config, named
        self._forget_joined(state_dir / "state" / "mog")
        for r in self.db.q("SELECT DISTINCT title FROM mog_scores"):            # a board from before titles lost their "who's the"
            if (t := title_of(r["title"])) != r["title"]:
                self.db.x("UPDATE OR IGNORE mog_scores SET title=? WHERE title=?", (t, r["title"]))
                self.db.x("DELETE FROM mog_scores WHERE title=?", (r["title"],))

    def _forget_joined(self, old: Path) -> None:
        """Nothing is kept about people but what they're called on a board."""
        for f in old.glob("*.json"):
            try:
                self._call(f.stem, str(json.loads(f.read_text())["name"]))
            except (OSError, ValueError, KeyError, TypeError):
                pass
        shutil.rmtree(old, ignore_errors=True)

    # ---------------------------------------------------------------- who
    def _call(self, user_id: str, name: str) -> None:
        self.db.set_kv(f"mogname:{user_id}", name[:40])

    def name(self, user_id: str) -> str:
        return self.db.get_kv(f"mogname:{user_id}") or "somebody"

    async def clear(self, user_id: str) -> int:
        """/face unlearn: their places on the boards and the messages that show them. Returns how many messages wouldn't go."""
        self.db.x("DELETE FROM mog_scores WHERE user_id=?", (user_id,))
        self.db.x("DELETE FROM kv WHERE k=?", (f"mogname:{user_id}",))
        rows = self.db.q("SELECT * FROM mog_posts WHERE ? IN (a, b)", (user_id,))
        for r in rows:
            self.db.x("DELETE FROM mog_votes WHERE post=?", (r["id"],))
            self.db.x("DELETE FROM mog_posts WHERE id=?", (r["id"],))
        return sum([not await self._take_down(r) for r in rows])

    async def _take_down(self, post) -> bool:
        try:
            await self.hub.chat.delete(post["channel_id"], post["message_id"])
            return True
        except Exception as e:
            log.warning("taking a /mog message down: %s", type(e).__name__)
            return False

    async def _look(self, data: bytes, who: Person) -> tuple[dict | None, str]:
        """(what was measured, why it won't do). A photo that shows somebody else who is known isn't this person's."""
        try:
            got = json.loads(await self.faces.run(data, "--measure"))
        except Exception as e:
            log.warning("/mog: %s", type(e).__name__)
            return None, "couldn't be opened"
        if len(got["faces"]) != 1:
            return None, "has no face I can find" if not got["faces"] else "has more than one face"
        f, known = got["faces"][0], self.faces.known()
        me = unit(f["numbers"])
        if who.id and (who.id in known and alike(me, known[who.id]) < ALIKE or any(alike(me, v) >= TAKEN for k, v in known.items() if k.isdigit() and k != who.id)):
            return None, "doesn't look like them"
        return got, "has to be closer and straight at the camera" if int(f["size"]) < BIG or got["turn"] > TURN else ""

    def _points(self, stats: dict) -> float:
        """How close a face is to the ideal of the formula, 0 to 100."""
        f = self.formula()
        return sum(w * STATS[k].points(stats[k]) for k, w in f.items()) / sum(f.values())

    async def best(self, who: Person) -> dict:
        """{"name", "stats", "photo": cut to the face, "poor": it was the least bad one, "mark": which photo} of their best picture. Nothing of it is kept."""
        top, why, poor = None, "", None
        for data in who.photos[:self.BATCH]:
            got, why = await self._look(data, who)
            if got:
                got["mark"] = mark(data)
            if not why and (top is None or self._points(got["stats"]) > self._points(top["stats"])):
                top = got
            if why and got and int(got["faces"][0]["size"]) >= POOR_BIG and got["turn"] <= POOR_TURN and (poor is None or got["turn"] < poor["turn"]):
                poor = got
        bad, top = top is None, top or poor
        if top is None:
            raise FaceProblem(f"The picture of {who.name} {why}." if who.given and why else f"I have no picture of {who.name} that I can measure. Attach one: one face, "
                              "looking at the camera.")
        name = who.name
        if not who.id:                  # just a picture: is it somebody whose face is known?
            f = top["faces"][0]
            name = next((x for k in match(self.faces.known(), [Face(unit(f["numbers"]), int(f["size"]), float(f["sure"]))]).people if (x := self.named(k))), name)
        return {"name": name, "stats": {k: float(top["stats"][k]) for k in STATS}, "photo": base64.b64decode(top["photo"]), "poor": bad, "mark": top["mark"]}

    async def shown(self, who: Person) -> bytes:
        """A picture for a vote: the best one, or any that shows them."""
        try:
            return (await self.best(who))["photo"]
        except FaceProblem:
            for data in who.photos[:self.BATCH]:
                got, why = await self._look(data, who)
                if got:
                    return base64.b64decode(got["photo"])
            raise

    # ---------------------------------------------------------------- measured
    def formula(self) -> dict[str, float]:
        try:
            return parse_formula(self.db.get_kv("mog_formula") or "")
        except FaceProblem:
            return dict(FORMULA)

    def set_formula(self, text: str) -> str:
        f = parse_formula(text)
        self.db.set_kv("mog_formula", said_formula(f))
        return f"The formula is now: {said_formula(f)}."

    def compare(self, a: dict, b: dict) -> tuple[dict, str, str]:
        """(the card, the result, the same with every ratio in words for when the card can't be drawn)."""
        f, lines, rows = self.formula(), [], []
        for k in f:
            r, x, y = STATS[k], a["stats"][k], b["stats"][k]
            diff = r.points(x) - r.points(y)
            sure = abs(diff) > 50 * r.photo / r.off * math.sqrt(2)              # more than two photos of one person differ
            lines.append(f"{r.said}: {r.show.format(x)} vs {r.show.format(y)}, {(a if diff > 0 else b)['name'] if sure else 'too close to call'}")
            rows.append({"what": k.capitalize(), "a": r.points(x) / 100, "b": r.points(y) / 100, "a_is": r.show.format(x), "b_is": r.show.format(y),
                         "best": "" if not sure else "a" if diff > 0 else "b"})
        x, y = self._points(a["stats"]), self._points(b["stats"])
        (win, lose), by = ((a, b) if x > y else (b, a)), abs(x - y)
        name, won = win["name"][0].upper() + win["name"][1:], by >= 0.5
        how = f"{'barely ' if by < 5 else ''}mogs {lose['name']}"
        end = f"**{name} {how}** by {by:.0f}" if won else "**Nobody mogs anybody**"
        which = preset(f)
        said = (f"{'Golden ratio' if which == 'golden ratio' else 'GigaChad' if which else 'Mog'} score: {a['name']} {x:.0f}%, {b['name']} {y:.0f}%\n{end}, by a made-up formula: "
                f"how close each ratio is to {IDEAL.get(which, 'its ideal')}." + ("" if which else f" Counted: {said_formula(f)}."))
        card = {"a": {"name": a["name"], "score": f"{x:.0f}%", "wins": won and win is a}, "b": {"name": b["name"], "score": f"{y:.0f}%", "wins": won and win is b}, "rows": rows,
                # who it is shows on the stamp
                "end": f"Mogged by {by:.0f}" if won else "Nobody mogs anybody", "small": f"made-up formula. Full bar: {IDEAL.get(which, 'the ideal')}. Both grey: too close to call"}
        return card, said, f"**{a['name']}** (left) vs **{b['name']}** (right)\n" + "\n".join(lines) + "\n" + said


    async def _versus(self, a: Person, b: Person) -> tuple[dict, str, str, dict, dict]:
        if a.id and a.id == b.id:
            raise FaceProblem("That takes two different people.")
        one, two = await self.best(a), await self.best(b)
        card, said, words = self.compare(one, two)
        if bad := " and ".join(x["name"] for x in (one, two) if x["poor"]):
            poor = f"\nNo good picture of {bad}, looking away or too far off, so don't take this one seriously."
            said, words = said + poor, words + poor
        return card, said, words, one, two

    @staticmethod
    def _under(post: int, a: str, b: str) -> tuple:
        """The buttons under a comparison: another round needs saved pictures of both, a vote two people of this server."""
        return (*((("again", post),) if a and b else ()), *((("ask", post),) if a.isdigit() and b.isdigit() else ()))

    async def versus(self, channel_id: str, a: Person, b: Person) -> None:
        card, said, words, one, two = await self._versus(a, b)
        await self._post(channel_id, said, a, b, one["photo"], two["photo"], card, words=words, used={"a": [one["mark"]], "b": [two["mark"]]})

    def shown_post(self, post: int):
        """A comparison that still stands, for its buttons."""
        r = self.db.q("SELECT * FROM mog_posts WHERE id=? AND closes=0 AND title=''", (post,))
        if not r or not r[0]["message_id"]:
            raise FaceProblem("That one is gone.")
        return r[0]

    def used(self, post: int) -> dict[str, list[str]]:
        return {"a": [], "b": [], **json.loads(self.shown_post(post)["used"] or "{}")}

    async def again(self, post: int, a: Person, b: Person) -> None:
        """Another round in the same message, with other saved photos if there are any."""
        row, used = self.shown_post(post), self.used(post)
        card, said, words, one, two = await self._versus(a, b)
        now = {"a": ([*used["a"], one["mark"]])[-40:], "b": ([*used["b"], two["mark"]])[-40:]}
        with tempfile.TemporaryDirectory(prefix="mog-") as d:
            files, text = await self._files(Path(d), card, one["photo"], two["photo"], said, words)
            self.shown_post(post)               # unlearned meanwhile: then it stays gone
            await self.hub.chat.redo(row["channel_id"], row["message_id"], self.hub.privacy.redact(text), files, self._under(post, row["a"], row["b"]))
        self.db.x("UPDATE mog_posts SET used=? WHERE id=?", (json.dumps(now), post))

    async def _files(self, d: Path, card: dict, one: bytes, two: bytes, said: str, words: str) -> tuple[tuple[str, ...], str]:
        """What is attached, and the text that goes with it: the drawn card, or the two photos and everything in words."""
        red = self.hub.privacy.redact
        try:
            sides = {k: {**card[k], "name": red(card[k]["name"]), "photo": base64.b64encode(p).decode()} for k, p in (("a", one), ("b", two))}
            png = await drawn({**card, **sides, **{k: red(card[k]) for k in ("end", "small") if card.get(k)}}, "card")
            (d / "mog.png").write_bytes(png)
            return (str(d / "mog.png"),), said
        except Exception as e:
            log.warning("drawing a /mog card: %s", str(e)[:200])
        files = []
        for side, data in (("left", one), ("right", two)):
            files.append(str(d / f"{side}.{sniff(data) or 'jpg'}"))
            Path(files[-1]).write_bytes(data)
        return tuple(files), words

    async def _post(self, channel_id: str, text: str, a: Person, b: Person, one: bytes, two: bytes, card: dict, words: str = "", title: str = "", closes: float = 0,
                    used: dict | None = None) -> None:
        """A message with both faces. It's noted down first, so that unlearning always finds it."""
        for x in (a, b):
            if x.id:
                self._call(x.id, x.name)
        pid = self.db._insert("mog_posts", {"channel_id": channel_id, "message_id": "", "a": a.id, "b": b.id, "title": title, "closes": closes, "created": time.time(),
                                            "used": json.dumps(used or {})})
        under = (("pick", pid, "a", a.name), ("pick", pid, "b", b.name)) if title else self._under(pid, a.id, b.id)
        try:
            with tempfile.TemporaryDirectory(prefix="mog-") as d:           # only as long as it takes to send them
                files, text = await self._files(Path(d), card, one, two, text, words or text)
                mid = await self.hub.send_channel(channel_id, self.hub.privacy.redact(text), files=files, **({"under": under} if under else {}))
        except Exception:
            self.db.x("DELETE FROM mog_posts WHERE id=?", (pid,))
            raise
        if not self.db.x("UPDATE mog_posts SET message_id=? WHERE id=?", (mid, pid)):         # somebody had their face unlearned while it was on its way
            await self._take_down({"channel_id": channel_id, "message_id": mid})

    # ---------------------------------------------------------------- voted
    def _score(self, title: str, user_id: str) -> dict:
        r = self.db.q("SELECT * FROM mog_scores WHERE title=? AND user_id=?", (title, user_id))
        return dict(r[0]) if r else {"title": title, "user_id": user_id, "rating": START, "won": 0, "votes": 0}

    def open_here(self, channel_id: str) -> None:
        if self.db.q("SELECT id FROM mog_posts WHERE channel_id=? AND closes>0", (channel_id,)):
            raise FaceProblem("There's a vote going on here already. Finish that one first.")

    def next_two(self, title: str, ids: list[str], first: str = "") -> tuple[str, str]:
        """Who is up next: whoever was in the fewest votes (or `first`, who was picked), and somebody close to them on the board."""
        title, ids = title_of(title), list(dict.fromkeys(ids))
        if len(ids) < 2:
            raise FaceProblem("I have pictures of fewer than two people here. Pick two, or attach pictures.")
        first = first or min(ids, key=lambda u: (self._score(title, u)["votes"], random.random()))
        mine = self._score(title, first)["rating"]
        rest = sorted((u for u in ids if u != first), key=lambda u: (abs(self._score(title, u)["rating"] - mine), random.random()))
        a, b = random.sample([first, random.choice(rest[:3])], 2)
        return a, b

    async def vote(self, channel_id: str, title: str, a: Person, b: Person, minutes: int = 10) -> None:
        title, minutes = title_of(title), max(1, min(int(minutes), self.LIMIT))
        self.open_here(channel_id)
        if a.id == b.id:
            raise FaceProblem("That takes two different people.")
        for x in (a, b):
            if x.given and x.id not in self.faces.known():          # or anybody's little brother could be put in as them
                raise FaceProblem(f"In a vote I only take an attached picture of somebody whose face I know, and I don't know {x.name}'s. /mog versus takes any picture.")
        one, two = await self.shown(a), await self.shown(b)
        self.open_here(channel_id)
        closes = time.time() + minutes * 60
        await self._post(channel_id, self._asked(title, 0, closes), a, b, one, two, {"a": {"name": a.name}, "b": {"name": b.name}}, title=title, closes=closes)

    @staticmethod
    def _asked(title: str, votes: int, closes: float) -> str:
        """Over an open vote. How many, never for whom: that's what the end is for."""
        return f"**Who's the {title}?**\n{votes or 'No'} vote{'' if votes == 1 else 's'} so far, ends <t:{int(closes)}:R>. Nobody sees who you pick."

    def open_text(self, post: int) -> str:
        """An open vote's text as it is now, "" if it's over."""
        r = self.db.q("SELECT * FROM mog_posts WHERE id=? AND closes>?", (post, time.time()))
        n = self.db.q("SELECT COUNT(*) AS n FROM mog_votes WHERE post=?", (post,))[0]["n"]
        return self.hub.privacy.redact(self._asked(r[0]["title"], n, r[0]["closes"])) if r else ""

    def titles(self, typed: str = "") -> list[str]:
        """For the list while somebody types a title: the ones that have a board, most voted first."""
        want = "" if not typed.strip() else title_of(typed)
        return [r["title"] for r in self.db.q("SELECT title, SUM(votes) AS n FROM mog_scores GROUP BY title ORDER BY n DESC, title") if want in r["title"]][:25]

    def pick(self, post: int, side: str, user_id: str) -> str:
        if self.hub.paused:
            return "I'm paused by the owner right now."
        r = self.db.q("SELECT * FROM mog_posts WHERE id=? AND closes>?", (post, time.time()))
        if not r:
            return "That vote is over."
        if user_id in (r[0]["a"], r[0]["b"]):
            return "Nice try. You can't vote when you're in it."
        self.db.x("INSERT INTO mog_votes(post, user_id, side) VALUES (?,?,?) ON CONFLICT(post, user_id) DO UPDATE SET side=excluded.side", (post, user_id, side))
        return f"You picked {self.name(r[0][side])}. Tap the other one to change your mind."

    async def close_due(self) -> int:
        if self.hub.paused:            # it closes when the bot is back
            return 0
        rows = self.db.q("SELECT * FROM mog_posts WHERE closes>0 AND closes<=?", (time.time(),))
        for r in rows:
            votes = Counter(v["side"] for v in self.db.q("SELECT side FROM mog_votes WHERE post=?", (r["id"],)))
            self.db.x("DELETE FROM mog_votes WHERE post=?", (r["id"],))
            if not r["message_id"]:             # a restart cut off the posting
                self.db.x("DELETE FROM mog_posts WHERE id=?", (r["id"],))
                continue
            if self.db.x("UPDATE mog_posts SET closes=0 WHERE id=? AND closes>0", (r["id"],)):          # else somebody was unlearned just now
                await self._result(r, votes["a"], votes["b"])
        return len(rows)

    async def _result(self, r, a: int, b: int) -> None:
        """In the same message, under the same picture."""
        one, two, title = self.name(r["a"]), self.name(r["b"]), r["title"]
        if a + b:
            x, y = self._score(title, r["a"]), self._score(title, r["b"])
            move = K * ((a > b) + 0.5 * (a == b) - 1 / (1 + 10 ** ((y["rating"] - x["rating"]) / 400)))
            for s, by, won in ((x, move, a > b), (y, -move, b > a)):
                self.db.x("INSERT OR REPLACE INTO mog_scores(title, user_id, rating, won, votes) VALUES (?,?,?,?,?)",
                          (title, s["user_id"], s["rating"] + by, s["won"] + won, s["votes"] + 1))
        said = f"Nobody voted, so {one} and {two} stay where they are." if not a + b else f"It's a tie between {one} and {two}, {a} each." if a == b else \
            f"👑 **{one if a > b else two}** beats {two if a > b else one}, {max(a, b)} to {min(a, b)}."
        text, under = self.hub.privacy.redact(f"**Who's the {title}?**\n{said}\n{self.board(title, 5)}"), (("next", title), ("board", title))
        try:
            await self.hub.chat.redo(r["channel_id"], r["message_id"], text, None, under)
        except Exception as e:                  # somebody deleted it
            log.warning("a vote's result: %s", type(e).__name__)
            self.db.x("DELETE FROM mog_posts WHERE id=?", (r["id"],))
            await self.hub.send_channel(r["channel_id"], text, under=under)

    def _rows(self, title: str) -> list:
        return self.db.q("SELECT * FROM mog_scores WHERE title=? ORDER BY rating DESC", (title,))

    def board(self, title: str, most: int = 15) -> str:
        title = title_of(title)
        rows = self._rows(title)
        if not rows:
            return f"No results for {title} yet. /mog vote starts one."
        return f"**The {title}, so far**\n" + "\n".join(
            f"{'🥇🥈🥉'[i] if i < 3 else f'{i + 1}.'} {self.name(r['user_id'])}, won {r['won']} of {r['votes']}" for i, r in enumerate(rows[:most]))

    async def finish(self, title: str) -> str:
        """The winner, and then the title's whole board is gone."""
        title = title_of(title)
        if self.db.q("SELECT id FROM mog_posts WHERE title=? AND closes>0", (title,)):
            raise FaceProblem("A vote for that one is still open.")
        said, rows = self.board(title), self._rows(title)
        self.db.x("DELETE FROM mog_scores WHERE title=?", (title,))
        return f"{said}\n👑 **{self.name(rows[0]['user_id'])}** is the {title}!" if rows else said


# ------------------------------------------------------------------------------------------------ the process that opens the picture (faces.py starts it)
def measure(data: bytes, models: Path) -> dict:
    """{"faces": as faces.look, and for one person's picture only their face, with "stats", "turn": 0 is straight at the camera, "photo": the face, 480 pixels, base64}."""
    import zipfile
    import cv2
    import numpy as np
    from .faces import FIND, alone, look, upright
    out: dict = {"faces": sorted(look(data, models), key=lambda f: -f["size"])}
    if not alone([f["size"] for f in out["faces"]]):
        return out
    del out["faces"][1:]            # people passing by: most real photos have some
    im = upright(data)
    bgr = np.ascontiguousarray(np.asarray(im)[:, :, ::-1])
    r = max(cv2.FaceDetectorYN.create(str(models / FIND), "", im.size, 0.7, 0.3, 200).detect(bgr)[1], key=lambda r: r[2] * r[3])
    x, y, w, h = (float(v) for v in r[:4])
    (ax, ay), (bx, by) = r[4:6], r[6:8]             # both eyes: the head is turned so they're level
    m = cv2.getRotationMatrix2D((x + w / 2, y + h / 2), math.degrees(math.atan2(by - ay, bx - ax)), 256 / (1.5 * max(w, h)))
    m[:, 2] += 128 - np.array([x + w / 2, y + h / 2])
    net = cv2.dnn.readNetFromTFLite(np.frombuffer(zipfile.ZipFile(models / MESH).read("face_landmarks_detector.tflite"), np.uint8))
    net.setInput(cv2.dnn.blobFromImage(cv2.warpAffine(bgr, m, (256, 256)), 1 / 255, (256, 256), swapRB=True))
    p = next(o for o in net.forward(net.getUnconnectedOutLayersNames()) if o.size == 478 * 3).reshape(-1, 3)[:, :2].astype(float)
    out.update(stats=stats(p), turn=abs(dist(p, 1, 234) - dist(p, 1, 454)) / dist(p, 234, 454))
    side = int(max(w, h) * 1.9)
    left, top = int(x + w / 2 - side / 2), int(y + h / 2 - side / 2)
    buf = io.BytesIO()
    im.crop((max(left, 0), max(top, 0), min(left + side, im.width), min(top + side, im.height))).resize((480, 480)).save(buf, "JPEG", quality=88)
    out["photo"] = base64.b64encode(buf.getvalue()).decode()
    return out


def dist(p, a: int, b: int) -> float:
    return math.hypot(p[a][0] - p[b][0], p[a][1] - p[b][1])


def stats(p) -> dict[str, float]:
    """The ratios from the mesh's points (their numbers are Google's; 468 and 473 are the pupils). Only ratios and angles, so it doesn't matter how big the photo is."""
    def half(a: int, b: int) -> tuple[float, float]:
        return (p[a][0] + p[b][0]) / 2, (p[a][1] + p[b][1]) / 2

    def tilt(outer: int, inner: int) -> float:              # degrees the outer corner is higher
        return math.degrees(math.atan2(p[inner][1] - p[outer][1], abs(p[inner][0] - p[outer][0])))

    def angle(a: int, at: int, b: int) -> float:
        one, two = (math.atan2(p[i][1] - p[at][1], p[i][0] - p[at][0]) for i in (a, b))
        return abs((math.degrees(one - two) + 180) % 360 - 180)

    def side(i: int) -> float:                              # how far from the line down the middle of the face
        (x, y), (u, v) = p[10][:2], p[152][:2]
        return abs((p[i][0] - x) * (v - y) - (p[i][1] - y) * (u - x))

    (x0, y0), (x1, y1) = p[10][:2], p[152][:2]
    down = math.hypot(x1 - x0, y1 - y0)

    def h(q) -> float:                                      # how far down the face's middle line, from its top point
        return ((q[0] - x0) * (x1 - x0) + (q[1] - y0) * (y1 - y0)) / down
    wide, brow, nose, mouth, eyes = dist(p, 234, 454), h(half(105, 334)), h(p[2]), h(p[13]), h(half(468, 473))
    hair = -0.5 * brow                                      # the hairline, guessed (above)
    long = down - hair
    thirds = [(brow - hair) / long, (nose - brow) / long, (down - nose) / long]
    pairs = [(side(a), side(b)) for a, b in ((33, 263), (133, 362), (61, 291), (129, 358), (234, 454), (172, 397), (58, 288), (70, 300))]
    return {"face length": long / wide, "mouth to nose": dist(p, 61, 291) / dist(p, 129, 358), "chin to philtrum": (down - mouth) / (mouth - nose) if mouth > nose else 0.0,
            "eye spacing": dist(p, 133, 362) * 2 / (dist(p, 33, 133) + dist(p, 263, 362)), "thirds": max(thirds) - min(thirds), "pupils to mouth": (mouth - eyes) / long,
            "pupil gap": dist(p, 468, 473) / wide,
            "midface": math.dist(half(468, 473), p[13][:2]) / dist(p, 468, 473), "lower third": dist(p, 2, 152) / dist(p, 10, 152),
            "face width": wide / math.dist(half(105, 334), p[0][:2]), "mouth width": dist(p, 61, 291) / dist(p, 129, 358),
            "jaw": (angle(234, 58, 152) + angle(454, 288, 152)) / 2 - 12.5, "eye tilt": (tilt(33, 133) + tilt(263, 362)) / 2,
            "symmetry": 1 - sum(abs(a - b) / (a + b) for a, b in pairs) / len(pairs)}
