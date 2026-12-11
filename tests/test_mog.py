"""/mog (foxbot/mog.py): who can be picked, measuring two people against each other, votes. As in test_faces.py nobody's photo is in here: the process that opens
pictures is stood in for."""
import base64
import json
import time
import unittest
from types import SimpleNamespace as NS
from unittest import mock

import discord

from foxbot import mog as M
from foxbot.discord_app import FoxClient, NextTwo, Pick, buttons
from foxbot.faces import FaceProblem
from foxbot.pictures import BY_FACE as M_BY_FACE

from helpers import CHANNEL, FRIEND, OWNER, STRANGER
from test_chat import says
from test_faces import FaceBed, face

PLAIN = {"face length": 1.39, "mouth to nose": 1.435, "chin to philtrum": 3.3, "thirds": 0.106, "pupils to mouth": 0.334, "pupil gap": 0.457, "midface": 1.1, "lower third": 0.413, "face width": 1.74, "mouth width": 1.3, "jaw": 125.0, "eye spacing": 1.29, "eye tilt": 4.8, "symmetry": 0.94}       # an average person
GOLDEN = {**PLAIN, "face length": 1.618, "mouth to nose": 1.618, "chin to philtrum": 1.618, "eye spacing": 1.0, "thirds": 0.0, "pupils to mouth": 0.36, "pupil gap": 0.46}
GIGACHAD = {**PLAIN, "midface": 1.0, "lower third": 0.47, "face width": 2.2, "mouth width": 1.55, "jaw": 90.0, "eye spacing": 1.0, "eye tilt": 9.0, "symmetry": 0.98}


class MogBed(FaceBed):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.mog, self.gone = self.talk.mog, []
        self.sent, self.redone, self.drew = [], [], []

        async def post(cid, text, files=(), under=(), **k):
            self.sent.append(NS(channel=cid, text=text, files=[open(f, "rb").read() for f in files], under=under, id=str(5000 + len(self.sent))))
            return self.sent[-1].id

        async def redo(cid, mid, text, files=None, under=()):
            """The same message says something else now."""
            s = next(x for x in self.sent if x.id == mid)
            s.text, s.under = text, under
            s.files = s.files if files is None else [open(f, "rb").read() for f in files]
            self.redone.append(mid)

        async def drawn(data, tool):            # most tests look at the words, which stand in for a card that can't be drawn
            self.drew.append(data)
            raise RuntimeError("no fonts here")

        async def delete(cid, mid):
            self.gone.append(mid)
        p = mock.patch("foxbot.mog.drawn", drawn)
        p.start()
        self.addCleanup(p.stop)
        for name, f in (("post", post), ("delete", delete), ("redo", redo)):
            p = mock.patch.object(self.chat, name, f, create=True)
            p.start()
            self.addCleanup(p.stop)

    def three(self, n, name, turn=0.1, size=200, **stats):
        """Three photos of person n, as the real process would answer."""
        out = []
        for i in range(3):
            a = self.photo(f"{name}-{i}.png")
            self.shown[self.web[a.url]] = {"faces": [face(n, 0.1 * i, size)], "stats": {**PLAIN, **{k.replace("_", " "): v for k, v in stats.items()}}, "turn": turn,
                                           "photo": base64.b64encode(b"\xff\xd8\xff" + f"{name}{i}".encode()).decode()}
            out.append(a)
        return out

    def person(self, uid=FRIEND, name="Pal", n=1, photos=3, given=False, **k):
        """Somebody with photos that show person n."""
        return M.Person(uid, name, [self.web[a.url] for a in self.three(n, name, **k)][:photos], given)

    async def both(self, **k):
        await self.mog.vote(CHANNEL, k.pop("title", "hottest"), self.person(), self.person(STRANGER, "Sam", 2), **k)

    async def close(self):
        self.app.db.x("UPDATE mog_posts SET closes=1 WHERE closes>0")
        return await self.mog.close_due()


class Who(MogBed):
    """Nobody joins: two random pictures, or the best of a random batch of saved ones, whenever somebody asks."""

    async def test_nothing_about_a_face_is_kept(self):
        before = {f for f in self.env.state_dir.rglob("*") if f.is_file()}
        with mock.patch("tempfile.tempdir", str(self.tmp)):
            await self.mog.versus(CHANNEL, self.person(), self.person(STRANGER, "Sam", 2))
            self.assertEqual(list(self.tmp.glob("mog-*")), [])
        new = {f.name for f in self.env.state_dir.rglob("*") if f.is_file()} - {f.name for f in before}
        self.assertFalse([n for n in new if n.endswith((".jpg", ".png", ".json")) and n != "busy.json"], new)
        db = json.dumps([[dict(r) for r in self.app.db.q(f"SELECT * FROM {t}")] for t in ("kv", "mog_posts", "mog_scores", "audit")], default=str)
        for part in ("eye size", "0.2", "stats"):
            self.assertNotIn(part, db)

    async def test_what_people_who_joined_had_here_is_gone_at_the_start(self):
        old = self.env.state_dir / "state" / "mog"
        old.mkdir(parents=True)
        (old / f"{FRIEND}.json").write_text(json.dumps({"name": "Pal", "photo": "a.jpg", "n": 3, "stats": PLAIN}))
        (old / "a.jpg").write_bytes(b"x")
        (old / "1.json").write_text("{broken")
        again = M.Mog(self.app.env.state_dir, self.app.db, self.app.hub, self.talk.faces, self.app.config)
        self.assertEqual((old.exists(), again.name(FRIEND), again.name("1")), (False, "Pal", "somebody"))

    async def test_photos_that_wont_do(self):
        sam = self.person(STRANGER, "Sam", 2)
        for why, who in (("closer and straight at the camera", self.person(given=True, turn=0.8)), ("closer and straight", self.person(given=True, size=30)),
                         ("no picture of Pal that I can measure", self.person(turn=0.8)), ("no picture of Pal", M.Person(FRIEND, "Pal", []))):
            with self.assertRaisesRegex(FaceProblem, why):
                await self.mog.versus(CHANNEL, who, sam)
        half = self.person(turn=0.6)                                            # the least bad one, if there is none better, and it says so
        self.shown[half.photos[1]]["turn"] = 0.5
        await self.mog.versus(CHANNEL, half, sam)
        self.assertEqual(self.sent[-1].files[0], b"\xff\xd8\xffPal1")
        self.assertIn("No good picture of Pal, looking away or too far off, so don't take this one seriously.", self.sent.pop().text)
        two = self.person(given=True)
        for p in two.photos:
            self.shown[p] = {"faces": [face(1), face(2)]}
        with self.assertRaisesRegex(FaceProblem, "more than one face"):
            await self.mog.versus(CHANNEL, two, sam)
        await self.learn(STRANGER, "stranger", 2)
        with self.assertRaisesRegex(FaceProblem, "doesn't look like them"):     # somebody else's face, sent as Pal's
            await self.mog.versus(CHANNEL, self.person(n=2, given=True), sam)
        await self.learn(FRIEND, "pal", 1)
        with self.assertRaisesRegex(FaceProblem, "doesn't look like them"):     # not the face they taught it
            await self.mog.versus(CHANNEL, self.person(n=3, given=True), sam)
        self.assertEqual(self.sent, [])
        await self.mog.versus(CHANNEL, self.person(), sam)
        self.assertEqual(len(self.sent), 1)
        self.assertNotIn("No good picture", self.sent[0].text)

    async def test_five_random_saved_pictures_and_the_best_one_counts(self):
        await self.talk.memory.know([(FRIEND, "pal", "Buddy"), (STRANGER, "stranger", "S")])
        only, both = "People: [pal](../people/pal.md)", "People: [pal](../people/pal.md), [stranger](../people/stranger.md)"
        album = {**{f"p{i}": only for i in range(8)}, "face": only + M_BY_FACE, "two": both, "none": "People:"}
        files = {n: self.tmp / f"{n}.png" for n in album}
        for n, f in files.items():
            f.write_bytes(n.encode())
        me = b"\x89PNG\r\n\x1a\nme"
        with mock.patch.object(type(self.talk.album), "all", lambda s: album), mock.patch.object(type(self.talk.album), "file", lambda s, n: files[n]):
            got = [tuple((await self.talk.mog_person(FRIEND, "Buddy", [], me)).photos) for _ in range(12)]
            self.assertEqual({len(set(g)) for g in got}, {5})
            self.assertTrue(len(set(got)) > 1 and not {b"two", b"none", me} & {x for g in got for x in g})
            self.assertEqual(self.talk.mog_people(), [FRIEND])
            await self.talk.forget_face(FRIEND)                                 # unlearned: the album isn't searched for them, and they don't come up by themselves
            self.assertEqual(((await self.talk.mog_person(FRIEND, "Buddy", [], me)).photos, self.talk.mog_people()), ([me], []))
        one = self.photo("mine.png", face(1))
        who = await self.talk.mog_person(FRIEND, "Buddy", [one], me)            # an attached one comes first
        self.assertEqual((who.photos, who.given), ([self.web[one.url]], True))
        pal, sam = self.person(photos=5), self.person(STRANGER, "Sam", 2)
        for i, thirds in enumerate((0.106, 0.0, 0.2)):
            self.shown[pal.photos[i]] = {**self.shown[pal.photos[i]], "stats": {**PLAIN, "thirds": thirds}}
        self.shown[pal.photos[1]]["turn"] = 0.1
        await self.mog.versus(CHANNEL, pal, sam)
        self.assertEqual(self.sent[-1].files[0], b"\xff\xd8\xffPal1")
        self.assertIn("Facial thirds (1:1:1): 0% off vs 11% off, Pal", self.sent[-1].text)

    async def test_two_pictures_of_anybody(self):
        await self.learn(STRANGER, "stranger", 2)
        await self.talk.memory.know([(STRANGER, "stranger", "S")])
        left, right = self.three(5, "x")[0], self.three(2, "y", mouth_to_nose=1.618)[0]
        await self.mog.versus(CHANNEL, await self.talk.mog_picture([left], "left"), await self.talk.mog_picture([right], "right"))
        self.assertIn("**the left one** (left) vs **stranger** (right)", self.sent[-1].text)        # whose face it knows gets the name
        self.assertIn("**Stranger mogs the left one**", self.sent[-1].text)
        self.assertEqual({r["a"] for r in self.app.db.q("SELECT a FROM mog_posts")}, {""})

    async def test_in_a_vote_an_attached_picture_has_to_be_them(self):
        pal, sam = self.person(given=True), self.person(STRANGER, "Sam", 2)
        with self.assertRaisesRegex(FaceProblem, "whose face I know"):
            await self.mog.vote(CHANNEL, "hottest", pal, sam)
        await self.learn(FRIEND, "pal", 1)
        with self.assertRaisesRegex(FaceProblem, "doesn't look like them"):         # somebody else in the picture
            await self.mog.vote(CHANNEL, "hottest", self.person(n=3, given=True), sam)
        self.assertEqual(self.sent, [])
        await self.mog.vote(CHANNEL, "hottest", self.person(given=True), sam)
        self.assertEqual(len(self.sent), 1)

    async def test_unlearning_still_takes_down_what_shows_them(self):
        await self.mog.versus(CHANNEL, self.person(), self.person(STRANGER, "Sam", 2))
        await self.talk.forget_face(FRIEND)
        self.assertEqual((self.gone, self.app.db.q("SELECT * FROM mog_posts")), ([self.sent[0].id], []))


class Versus(MogBed):
    async def test_measured_with_what_is_too_close_to_call(self):
        self.mog.set_formula("GigaChad")
        pal, sam = self.person(jaw=110, eye_tilt=5.0), self.person(STRANGER, "Sam", 2, mouth_width=1.55, lower_third=0.45)
        await self.mog.versus(CHANNEL, pal, sam)
        s = self.sent[-1]
        self.assertEqual(s.files, [b"\xff\xd8\xffPal0", b"\xff\xd8\xffSam0"])
        for line in ("**Pal** (left) vs **Sam** (right)", "Jaw angle (90°): 110° vs 125°, Pal\n", "Mouth to nose width (1.5 to 1.6): 1.30x vs 1.55x, Sam\n",
                     "Eye tilt (8°+): 5° vs 5°, too close to call\n", "GigaChad score: Pal 58%, Sam 67%\n**Sam mogs Pal** by 9", "made-up formula: how close each ratio is to GigaChad's."):
            self.assertIn(line, s.text)
        self.assertNotIn("Counted", s.text)
        self.assertIn("is now: jaw 3.", self.mog.set_formula("jaw 3, mouth width 0"))
        await self.mog.versus(CHANNEL, pal, sam)
        self.assertIn("**Pal mogs Sam** by 21", self.sent[-1].text)
        self.assertIn("Counted: jaw 3.", self.sent[-1].text)
        self.assertNotIn("Midface", self.sent[-1].text)
        with self.assertRaisesRegex(FaceProblem, "different people"):
            await self.mog.versus(CHANNEL, pal, pal)

    async def test_a_title_written_as_the_whole_question_is_the_same_board(self):
        for t in ("who's the hottest", "Who is the hottest?", "whos the hottest??", "who’s hottest", "the hottest", "hottest", "", "who's the?"):
            self.assertEqual(M.title_of(t), "hottest", t)
        self.assertEqual([M.title_of(t) for t in ("whose fault it is", "theatre kid", "best smile!", "most likely to be who?")],
                         ["whose fault it is", "theatre kid", "best smile!", "most likely to be who"])
        for title, uid, rating in (("who's the hottest", FRIEND, 1016), ("who's the hottest", STRANGER, 984), ("hottest", STRANGER, 1000)):
            self.app.db.x("INSERT INTO mog_scores(title, user_id, rating, won, votes) VALUES (?,?,?,1,1)", (title, uid, rating))
        M.Mog(self.app.env.state_dir, self.app.db, self.app.hub, self.talk.faces, self.app.config)
        self.assertEqual({(r["title"], r["user_id"], r["rating"]) for r in self.app.db.q("SELECT * FROM mog_scores")}, {("hottest", FRIEND, 1016), ("hottest", STRANGER, 1000)})

    def test_the_formula_is_only_what_can_be_measured(self):
        self.assertEqual(M.parse_formula("Eye tilt 2, lower third: 1.5"), {"eye tilt": 2.0, "lower third": 1.5})
        for bad in ("", "skin tone 5", "chin height 2", "eye tilt", "eye tilt 99", "eye tilt 0", "jaw -1"):
            with self.assertRaises(FaceProblem):
                M.parse_formula(bad)

    async def test_the_golden_ratio_face(self):
        """The golden ratio face is the default formula."""
        self.assertEqual((M.FORMULA, self.mog.formula()), (M.PRESETS["golden ratio"], M.PRESETS["golden ratio"]))
        self.assertEqual(self.mog._points(GOLDEN), 100)
        self.assertTrue(40 < self.mog._points(PLAIN) < 60, self.mog._points(PLAIN))
        pal, sam = self.person(thirds=0.03, pupil_gap=0.46), self.person(STRANGER, "Sam", 2, mouth_to_nose=1.6, chin_to_philtrum=2.0)
        await self.mog.versus(CHANNEL, pal, sam)
        s = self.sent[-1].text
        for line in ("Facial thirds (1:1:1): 3% off vs 11% off, Pal\n", "Mouth ÷ nose width (1.618): 1.44 vs 1.60, Sam\n", "Lips to chin ÷ nose to lips (1.618): 3.30 vs 2.00, Sam\n",
                     "Pupil gap ÷ face width (46%): 46.0% vs 45.7%, too close to call\n", "Golden ratio score: ", "how close each ratio is to the golden ratio."):
            self.assertIn(line, s)
        self.assertNotIn("Jaw", s)
        for name in ("gigachad", "Golden  Ratio"):
            self.assertEqual(self.mog.set_formula(name), f"The formula is now: {name.lower().replace('  ', ' ')}.")
        self.assertEqual(self.mog.formula(), M.PRESETS["golden ratio"])
        self.mog.set_formula("thirds 3, jaw 1")                             # mixed: it says what counts
        await self.mog.versus(CHANNEL, pal, sam)
        self.assertIn("Mog score: ", self.sent[-1].text)
        self.assertIn("Counted: thirds 3, jaw 1.", self.sent[-1].text)

    def test_gigachad_gets_everything_and_the_average_person_about_half(self):
        """GigaChad's ratios, as a preset."""
        self.mog.set_formula("gigachad")
        self.assertEqual(self.mog._points(GIGACHAD), 100)
        self.assertTrue(50 < self.mog._points(PLAIN) < 65)
        a, b = ({"name": n, "stats": s} for n, s in (("x", PLAIN), ("y", {**PLAIN, "jaw": 115})))
        self.assertIn("**Y barely mogs x** by 2", self.mog.compare(a, b)[1])
        self.assertIn("**Nobody mogs anybody**", self.mog.compare(a, a)[1])
        self.assertEqual([round(M.STATS["midface"].points(v)) for v in (1.0, 0.86, 1.14, 2.0)], [100, 50, 50, 0])         # too short is as far off as too long
        self.app.db.set_kv("mog_formula", "eye size 2, chin height 1")         # from before: what it measured isn't there any more
        self.assertEqual(self.mog.formula(), M.FORMULA)

    def test_the_stats_dont_depend_on_the_photos_size(self):
        import random
        r = random.Random(1)
        p = [(r.random() * 200, r.random() * 200) for _ in range(478)]
        for k, v in M.stats(p).items():
            self.assertAlmostEqual(v, M.stats([(x * 3 + 7, y * 3 - 2) for x, y in p])[k])
        self.assertEqual(set(M.stats(p)), set(M.STATS))


class Cards(MogBed):
    async def drawing(self, data, tool):
        self.drew.append(data)
        return b"\x89PNG card " + str(len(self.drew)).encode()

    async def test_versus_is_one_card_with_the_winner_on_it(self):
        self.mog.set_formula("gigachad")
        with mock.patch("foxbot.mog.drawn", self.drawing):
            await self.mog.versus(CHANNEL, self.person(jaw=110, eye_tilt=5.0), self.person(STRANGER, "Sam", 2, mouth_width=1.55, lower_third=0.45))
        card, s = self.drew[-1], self.sent[-1]
        self.assertEqual((card["a"]["name"], card["a"]["wins"], card["b"]["name"], card["b"]["wins"], card["end"]), ("Pal", False, "Sam", True, "Mogged by 9"))
        self.assertEqual((card["a"]["score"], card["b"]["score"]), ("58%", "67%"))
        best = {r["what"]: r["best"] for r in card["rows"]}
        self.assertEqual((best["Jaw"], best["Mouth width"], best["Eye tilt"], len(best)), ("a", "b", "", len(M.PRESETS["gigachad"])))
        self.assertEqual([(r["a_is"], r["b_is"]) for r in card["rows"] if r["what"] == "Jaw"], [("110°", "125°")])
        for r in card["rows"]:
            self.assertTrue(0 <= r["a"] <= 1 and 0 <= r["b"] <= 1)
        self.assertIn("made-up formula", card["small"])
        self.assertIn("too close to call", card["small"])
        self.assertIn("Full bar: GigaChad's", card["small"])
        self.assertEqual(s.files, [b"\x89PNG card 1"])
        self.assertTrue(s.text.startswith("GigaChad score: Pal 58%, Sam 67%\n**Sam mogs Pal** by 9, by a made-up formula"), s.text)
        self.assertNotIn("Jaw", s.text)                        # that's on the card
        pid = self.app.db.q("SELECT id FROM mog_posts")[0]["id"]
        self.assertEqual(s.under, (("again", pid), ("ask", pid)))

    async def test_which_buttons_there_are(self):
        page = M.Person("page-ann", "Ann", self.person(n=4, name="Ann").photos)
        await self.mog.versus(CHANNEL, self.person(), page)
        self.assertEqual([x[0] for x in self.sent[-1].under], ["again"])                # she isn't here to be voted on
        await self.mog.versus(CHANNEL, self.person(), M.Person("", "the right one", self.person(n=6, name="x").photos, True))
        self.assertEqual(self.sent[-1].under, ())                                        # the picture isn't kept, so there is no second round

    async def test_a_rematch_takes_other_photos_in_the_same_message(self):
        await self.mog.versus(CHANNEL, self.person(photos=1), self.person(STRANGER, "Sam", 2, photos=1))
        pid, before = self.app.db.q("SELECT id FROM mog_posts")[0]["id"], self.sent[0].files
        used = self.mog.used(pid)
        self.assertEqual([len(used["a"]), len(used["b"])], [1, 1])
        pal = self.person()
        pal.photos = [p for p in pal.photos if M.mark(p) not in used["a"]]
        await self.mog.again(pid, pal, self.person(STRANGER, "Sam", 2))
        self.assertEqual((len(self.sent), self.redone), (1, [self.sent[0].id]))
        self.assertNotEqual(self.sent[0].files[0], before[0])
        self.assertEqual(len(self.mog.used(pid)["a"]), 2)
        await self.talk.forget_face(FRIEND)
        with self.assertRaisesRegex(FaceProblem, "gone"):
            await self.mog.again(pid, pal, self.person(STRANGER, "Sam", 2))

    async def test_photos_that_were_shown_come_last(self):
        await self.talk.add_face(OWNER, [self.photo(f"p{i}.png", face(1, i / 10)) for i in range(7)], (FRIEND, "pal", "Pal"))
        first = [M.mark(p) for p in self.talk.mog_photos(FRIEND)]
        self.assertEqual(len(first), 5)
        self.assertFalse(set(first) & {M.mark(p) for p in self.talk.mog_photos(FRIEND, first)})
        every = [M.mark(self.talk.album.file(f"pal-face-{i}").read_bytes()) for i in range(1, 8)]
        self.assertEqual(len(self.talk.mog_photos(FRIEND, every)), 5)                    # none left: from the start

    async def test_the_real_drawing(self):
        from foxbot.clips import drawn
        from PIL import Image
        import io
        buf = io.BytesIO()
        Image.new("RGB", (480, 480), "navy").save(buf, "JPEG")
        photo = base64.b64encode(buf.getvalue()).decode()
        sides = {"a": {"name": "Sam 🍕", "photo": photo, "wins": True}, "b": {"name": "A name that goes on and on and on and on", "photo": photo}}
        try:
            small = Image.open(io.BytesIO(await drawn(sides, "card")))
        except RuntimeError as e:
            self.skipTest(f"no fonts: {e}") if "no font" in str(e) else self.fail(str(e))
        big = Image.open(io.BytesIO(await drawn({**sides, "rows": [{"what": "Chin", "a": 0.9, "b": 0.2, "best": "a"}], "end": "Sam mogs", "small": "by a formula"}, "card")))
        self.assertEqual(small.width, big.width)
        self.assertGreater(big.height, small.height)


class Voting(MogBed):
    def row(self, pid):
        return self.app.db.q("SELECT * FROM mog_posts WHERE id=?", (pid,))[0]

    def open(self):
        r = self.app.db.q("SELECT * FROM mog_posts WHERE closes>0")[0]
        return r["id"], {r["a"]: "a", r["b"]: "b"}

    async def test_a_vote_from_start_to_board_and_crown(self):
        await self.both(title="Best Smile!! <@123>", minutes=5)
        pid, side = self.open()
        self.assertEqual((len(self.sent[-1].files), self.sent[-1].under), (2, (("pick", pid, "a", self.mog.name(self.row(pid)["a"])), ("pick", pid, "b", self.mog.name(self.row(pid)["b"])))))
        self.assertIn("Who's the best smile!! 123?", self.sent[-1].text)
        with self.assertRaisesRegex(FaceProblem, "already"):
            await self.both()
        self.assertIn("in it", self.mog.pick(pid, "a", FRIEND))                  # not for oneself
        self.mog.pick(pid, side[STRANGER], "111111")
        self.assertIn("You picked Pal", self.mog.pick(pid, side[FRIEND], "111111"))         # changed their mind: counts once
        self.mog.pick(pid, side[FRIEND], "222222")
        self.mog.pick(pid, side[STRANGER], "333333")
        self.assertEqual(await self.mog.close_due(), 0)                         # not yet
        self.assertEqual(await self.close(), 1)
        self.assertEqual((self.gone, self.redone, len(self.sent)), ([], [self.sent[0].id], 1))              # in the same message
        self.assertIn("👑 **Pal** beats Sam, 2 to 1.", self.sent[0].text)
        self.assertIn("🥇 Pal, won 1 of 1\n🥈 Sam, won 0 of 1", self.sent[0].text)
        self.assertEqual((len(self.sent[0].files), self.sent[0].under), (2, (("next", "best smile!! 123"), ("board", "best smile!! 123"))))
        self.assertEqual(self.mog.titles("smi"), ["best smile!! 123"])
        self.assertEqual((self.mog.titles(), self.mog.titles("villain")), (["best smile!! 123"], []))
        self.assertEqual(self.app.db.q("SELECT * FROM mog_votes"), [])          # who voted for whom is gone
        self.assertEqual(self.mog.pick(pid, "a", "444444"), "That vote is over.")
        self.assertIn("👑 **Pal** is the best smile!! 123!", await self.mog.finish("best smile!! 123"))
        self.assertEqual(self.app.db.q("SELECT * FROM mog_scores"), [])

    async def test_no_votes_and_ties(self):
        await self.both()
        await self.close()
        self.assertIn("Nobody voted", self.sent[-1].text)
        await self.both()
        pid, _ = self.open()
        self.mog.pick(pid, "a", "111111")
        self.mog.pick(pid, "b", "222222")
        await self.close()
        self.assertIn("a tie", self.sent[-1].text)
        self.assertEqual({r["rating"] for r in self.app.db.q("SELECT rating FROM mog_scores")}, {M.START})

    async def test_unlearning_ends_a_vote_and_clears_the_board(self):
        await self.both()
        pid, side = self.open()
        self.mog.pick(pid, side[STRANGER], "111111")
        await self.close()
        self.assertIn("Sam", self.mog.board("hottest"))
        await self.both()
        n = len(self.sent)
        await self.talk.forget_face(STRANGER)
        self.assertNotIn("Sam", self.mog.board("hottest"))
        self.assertEqual((await self.close(), len(self.sent)), (0, n))

    async def test_a_post_that_a_restart_cut_off_doesnt_block_the_channel(self):
        self.app.db._insert("mog_posts", {"channel_id": CHANNEL, "message_id": "", "a": FRIEND, "b": STRANGER, "title": "x", "closes": time.time() - 5, "created": 1})
        await self.mog.close_due()
        await self.both()

    async def test_the_buttons_work_from_their_ids_alone(self):
        await self.both()
        pid, side = self.open()
        view = buttons((("pick", pid, "a", "Pal"), ("pick", pid, "b", "Sam")))
        ids = [c.item.custom_id for c in view.children]
        self.assertEqual(ids, [f"mog:{pid}:a", f"mog:{pid}:b"])
        said = []

        async def send(text, ephemeral=False):
            said.append((text, ephemeral))

        async def count(content):
            counted.append(content)
        counted = []
        inter = NS(user=NS(id=111111), client=NS(app=self.app), response=NS(send_message=send, edit_message=count), followup=NS(send=send), message=NS(content=self.sent[-1].text))
        m = Pick.__discord_ui_compiled_template__.fullmatch(ids[0])
        await (await Pick.from_custom_id(inter, NS(label="Pal"), m)).callback(inter)
        self.assertEqual((said[0][1], len(self.app.db.q("SELECT * FROM mog_votes"))), (True, 1))
        self.assertRegex(counted[0], r"1 vote so far, ends <t:\d+:R>")                  # everybody sees how many, and nobody for whom
        self.assertNotIn("Pal", counted[0])
        inter.message.content = counted[0]
        await (await Pick.from_custom_id(inter, NS(label="Sam"), Pick.__discord_ui_compiled_template__.fullmatch(ids[1]))).callback(inter)
        self.assertEqual((len(counted), len(self.app.db.q("SELECT * FROM mog_votes"))), (1, 1))          # changed their mind: still one
        self.assertEqual(NextTwo("best smile").item.custom_id, "mognext:best smile")
        self.assertLessEqual(len(NextTwo("x" * 40).item.custom_id), 100)

    def discord(self, who, gone=()):
        """An interaction in a server with these people in it, and what is said privately."""
        said, cfg = [], self.app.config.get()

        async def note(*a, **k):
            said.append((a, k))

        async def fetch(uid):
            if str(uid) in gone:
                raise discord.NotFound(NS(status=404, reason="x"), "gone")
            return self.member(str(uid))
        return said, NS(user=NS(id=int(who), name="o", display_name="O", bot=False), guild_id=int(cfg.guild_id), channel_id=int(CHANNEL), channel=None, guild=NS(fetch_member=fetch),
                        response=NS(defer=note, send_message=note), followup=NS(send=note))

    def member(self, uid, bot=False):
        u = mock.MagicMock(spec=discord.Member)
        u.id, u.bot, u.display_name = int(uid), bot, {FRIEND: "Pal", STRANGER: "Sam"}.get(uid, "Owen")
        data = b"\x89PNG\r\n\x1a\n" + uid.encode()
        self.shown[data] = {"faces": [face(int(uid[-1]) + 3)], "stats": PLAIN, "turn": 0.1, "photo": base64.b64encode(b"\xff\xd8\xff" + uid.encode()).decode()}

        async def read():
            return data
        u.display_avatar.replace = lambda **k: NS(read=read, url="")
        u.name = u.display_name
        return u

    async def test_anybody_in_the_server_whenever_they_feel_like_it(self):
        client = FoxClient(self.app)
        cmds = {c.name: c for c in next(c for c in client.tree.get_commands() if c.name == "mog").commands}
        self.assertEqual(set(cmds), {"versus", "vote", "board", "finish", "formula"})
        said, inter = self.discord(OWNER)
        pal, sam = self.member(FRIEND), self.member(STRANGER)
        await cmds["versus"].callback(inter, pal, sam)
        self.assertIn("**Pal** (left) vs **Sam** (right)", self.sent[-1].text)
        for bad in (self.member("700000000000000001", bot=True), NS(id=5, bot=False)):          # a bot, and somebody who isn't in the server
            await cmds["versus"].callback(inter, pal, bad)
            self.assertIn("in this server", said[-1][0][0])
        await cmds["versus"].callback(inter, pal)
        self.assertIn("I need two", said[-1][0][0])
        with self.assertRaisesRegex(FaceProblem, "say who is in the picture"):
            await client.mog_vote(inter, "hottest", left=[self.photo("x.png", face(1))])
        self.assertEqual(len(self.sent), 1)
        await cmds["vote"].callback(inter, "hottest", 10, pal, sam)
        self.assertEqual({r["a"] for r in self.app.db.q("SELECT a FROM mog_posts WHERE closes>0")} | {r["b"] for r in self.app.db.q("SELECT b FROM mog_posts WHERE closes>0")},
                         {FRIEND, STRANGER})
        await self.close()
        with mock.patch.object(self.talk, "mog_people", lambda: [OWNER, FRIEND, STRANGER]):     # nobody picked: two who are still in the server
            said, inter = self.discord(OWNER, gone=(OWNER,))
            await cmds["vote"].callback(inter, "hottest", 10)
            r = self.app.db.q("SELECT * FROM mog_posts WHERE closes>0")[0]
            self.assertEqual({r["a"], r["b"]}, {FRIEND, STRANGER})
            await self.close()
            await cmds["vote"].callback(inter, "hottest", 10, sam)                              # one picked: somebody against them
            r = self.app.db.q("SELECT * FROM mog_posts WHERE closes>0")[0]
            self.assertEqual({r["a"], r["b"]}, {FRIEND, STRANGER})
            await self.close()
        with mock.patch.object(self.talk, "mog_people", lambda: [FRIEND]):
            await cmds["vote"].callback(inter, "hottest", 10)
            self.assertIn("fewer than two", said[-1][0][0])

    async def test_people_with_a_page_who_arent_in_the_server(self):
        """People with a page who aren't in the server can be measured too."""
        client = FoxClient(self.app)
        cmds = {c.name: c for c in next(c for c in client.tree.get_commands() if c.name == "mog").commands}
        said, inter = self.discord(STRANGER)
        ann = self.three(4, "ann", mouth_to_nose=1.618)[0]
        await self.hear("that's Ann", OWNER, "owner", self.save("Ann", "Ann smiling"), says("ok"), attachments=(ann,))
        self.assertEqual([c.value for c in await cmds["versus"]._params["page1"].autocomplete(inter, "an")], ["ann"])
        await cmds["versus"].callback(inter, self.member(FRIEND), None, "", "@Ann")
        self.assertIn("**Pal** (left) vs **Ann** (right)", self.sent[-1].text)
        self.assertIn("1.44 vs 1.62, Ann", self.sent[-1].text)
        await cmds["versus"].callback(inter, None, None, "ann", "", None, self.three(6, "x")[0])             # against just a picture
        self.assertIn("**Ann** (left) vs **the right one** (right)", self.sent[-1].text)
        for args, why in (((None, None, "ann", "ann"), "two different people"), ((None, None, "ann", "nobody"), "I have no page for nobody"), ((None, None, "ann"), "I need two"),
                          ((self.member(FRIEND), self.member(STRANGER), "ann"), "Pick one for each side")):
            await cmds["versus"].callback(inter, *args)
            self.assertIn(why, said[-1][0][0])
        self.assertEqual(len(self.sent), 2)
        self.assertNotIn("page1", cmds["vote"]._params)                        # a vote is for who is in the server
        # Ann joins and has her face unlearned: what shows her goes, and her saved pictures aren't used any more
        await self.talk.forget_face("700000000000000009", username="ann")
        self.assertEqual(len(self.gone), 2)
        await cmds["versus"].callback(inter, self.member(FRIEND), None, "", "ann")
        self.assertIn("I have no picture of Ann", said[-1][0][0])

    async def test_the_buttons_under_a_comparison_and_the_right_click(self):
        from foxbot.discord_app import Round
        client = FoxClient(self.app)
        said, inter = self.discord(OWNER)
        inter.client = client
        inter.user = self.member(OWNER)
        mog = client.tree.get_command("Mog", type=discord.AppCommandType.user)
        await mog.callback(inter, self.member(FRIEND))                                  # against whoever clicked
        self.assertIn("**Owen** (left) vs **Pal** (right)", self.sent[-1].text)
        pid = self.app.db.q("SELECT id FROM mog_posts")[0]["id"]
        self.assertEqual([c.item.custom_id for c in buttons(self.sent[-1].under).children], [f"mogmore:again:{pid}", f"mogmore:ask:{pid}"])
        await Round("again", pid).callback(inter)
        self.assertEqual((len(self.sent), len(self.redone)), (1, 1))
        await Round("ask", pid).callback(inter)
        self.assertIn("Who's the hottest?", self.sent[-1].text)
        for _ in range(5):
            await Round("again", pid).callback(inter)
        self.assertEqual(said[-1][0][0], "Give it a minute.")
        self.setup(faces=False)
        n = len(self.redone)
        await Round("again", pid).callback(inter)
        self.assertEqual((said[-1][0][0], len(self.redone)), ("That's switched off right now.", n))

    async def test_a_result_whose_message_was_deleted_is_posted_anew(self):
        await self.both()
        with mock.patch.object(self.chat, "redo", mock.AsyncMock(side_effect=RuntimeError("unknown message")), create=True):
            await self.close()
        self.assertIn("Nobody voted", self.sent[-1].text)
        self.assertEqual(len(self.sent), 2)
        await self.both()                       # and the channel is free again

    async def test_the_next_two_button_asks_what_the_command_asks(self):
        client = FoxClient(self.app)

        async def press(guild=None):
            said, inter = self.discord(FRIEND)
            inter.client = client
            inter.guild_id = int(guild or inter.guild_id)
            await NextTwo("hottest").callback(inter)
            return said[-1][0][0] if said[-1][0] else ""
        with mock.patch.object(self.talk, "mog_people", lambda: [FRIEND, STRANGER]):
            self.setup(faces=False)
            self.assertIn("switched off", await press())
            self.setup(faces=True)
            await self.app.hub.set_paused(True, "test")
            await press()
            await self.app.hub.set_paused(False, "test")
            self.assertIn("can't do that here", await press("5"))
            self.assertEqual(self.sent, [])
            await press()
            self.assertEqual(len(self.sent), 1)

    async def test_paused_means_no_votes_and_no_results(self):
        await self.both()
        pid, _ = self.open()
        await self.app.hub.set_paused(True, "test")
        self.assertIn("paused", self.mog.pick(pid, "a", "111111"))
        self.assertEqual((await self.close(), len(self.sent)), (0, 1))
        await self.app.hub.set_paused(False, "test")
        self.assertEqual((await self.mog.close_due(), len(self.redone)), (1, 1))

    async def test_whats_the_owners_and_what_always_works(self):
        client = FoxClient(self.app)
        cmds = {c.name: c for c in next(c for c in client.tree.get_commands() if c.name == "mog").commands}
        said, inter = self.discord(FRIEND)
        for name, args in (("finish", ("hottest",)), ("formula", ("jaw 3",))):
            await cmds[name].callback(inter, *args)
            self.assertIn("Only the owner", said[-1][0][0])
        self.assertEqual(self.mog.formula(), M.FORMULA)
        said, owner = self.discord(OWNER)
        await cmds["formula"].callback(owner, "jaw 3")
        self.assertEqual(self.mog.formula(), {"jaw": 3.0})
        self.setup(faces=False)
        said, inter = self.discord(FRIEND)
        await cmds["versus"].callback(inter, self.member(FRIEND), self.member(STRANGER))
        self.assertIn("switched off", said[-1][0][0])


if __name__ == "__main__":
    unittest.main()
