"""Recognising faces (foxbot/faces.py, the chat's and the album's side of it). Nobody's photo is in here: the process that opens pictures is stood
in for, so a "photo" is a few bytes and its faces are made-up numbers. The real models run where they're installed (FOXBOT_FACE_MODELS)."""
import asyncio
import io
import json
import logging
import os
import stat
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

from foxbot import faces
from foxbot.attachments import Attachment, Seen as Message
from foxbot.discord_app import FoxClient
from foxbot.faces import Face, FaceProblem, Seen, match, unit
from foxbot.pictures import Album, Picture
from foxbot.settings import LiveConfig

from helpers import FRIEND, OWNER, STRANGER, git
from test_chat import CDN, ChatBed, says


def person(n, off=0.0, noise=100):
    """Somebody's face: person n, `off` away from how they usually look."""
    v = [0.0] * 128
    v[n], v[noise] = 1.0, off
    return unit(v)


def face(n, off=0.0, size=200, sure=0.95, noise=100):
    return {"numbers": list(person(n, off, noise)), "size": size, "sure": sure}


class Matching(unittest.TestCase):
    KNOWN = {"1": person(1), "2": person(2)}

    def look(self, *fs):
        return match(self.KNOWN, [Face(tuple(f["numbers"]), f["size"], f["sure"]) for f in fs])

    def test_a_clear_match_and_nothing_else(self):
        self.assertEqual(self.look(face(1, 0.3)), Seen(("1",), 1))
        self.assertEqual(self.look(face(3)), Seen((), 1))                       # nobody it knows
        self.assertEqual((self.look(face(1, 1.5)), self.look(face(1, 1.9))), (Seen(("1",), 1), Seen((), 1)))        # 0.55 is, 0.47 isn't
        self.assertEqual(self.look(face(1, 3.0)), Seen((), 1))                  # a little like them isn't enough
        self.assertEqual(self.look(face(1, size=20)), Seen((), 1))              # too small to tell
        self.assertEqual(self.look(face(1, sure=0.75)), Seen((), 1))            # perhaps not even a face
        self.assertEqual(self.look(face(2), face(1), face(3), face(1)), Seen(("2", "1"), 4))

    def test_between_two_people_it_says_nobody(self):
        v = [0.0] * 128
        v[1], v[2] = 1.0, 0.95
        self.assertEqual(self.look({"numbers": list(unit(v)), "size": 200, "sure": 0.95}), Seen((), 1))

    def test_what_isnt_a_faces_numbers_is_refused(self):
        for bad in ([0.0] * 128, [1.0] * 5, [float("nan")] * 128):
            with self.assertRaises(ValueError):
                unit(bad)


    def test_whose_picture_it_is(self):
        self.assertEqual([faces.alone(x) for x in ([], [80], [147, 20, 11], [338, 99], [100, 51], [100, 100])], [False, True, True, True, False, False])


class FaceBed(ChatBed):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.web, self.shown, self.looked = {}, {}, []

        async def get(url, limit):
            return self.web[url][:limit], len(self.web[url]) > limit

        async def run(data, *more):
            self.looked.append(data)
            got = self.shown[data]
            if isinstance(got, Exception):
                raise got
            if "--small" in more:               # the same photo, as the real process would make it smaller
                self.shown[small := data if data.startswith(b"\xff\xd8\xff") else b"\xff\xd8\xff" + data] = got
                return small
            return json.dumps(got).encode()
        for p in (mock.patch("foxbot.attachments.http_get", get), mock.patch.object(self.talk.faces, "_run", run)):
            p.start()
            self.addCleanup(p.stop)
        self.setup(faces=True, chat_everyone=True)

    def photo(self, name, *fs, size=0):
        data = b"\x89PNG\r\n\x1a\n" + name.encode()
        self.web[CDN + name], self.shown[data] = data, list(fs)
        return Attachment(name, CDN + name, size or len(data), "image/png", str(1000 + len(self.web)))

    async def learn(self, uid=FRIEND, name="pal", n=1):
        return await self.talk.learn_face(uid, name, name.title(), [self.photo(f"{name}{i}.png", face(n, 0.1 * i)) for i in range(3)])

    def save(self, people="", title="Pizza night"):
        return says("", ("save_picture", {"picture": "p1", "title": title, "what": "Friends eating pizza.", "tags": "photo", "people": people}))

    def album(self):
        return [x for x in git(self.origins / "me/friends.git", "ls-tree", "-r", "--name-only", "main").split() if x.startswith("images/") and x.endswith(".md")]

    def people_line(self, i=-1):
        """Of a picture from the talk; the photos from /face add are left out."""
        return next(x for x in self.page([a for a in self.album() if "-face-" not in a][i]).splitlines() if x.startswith("People:"))

    @property
    def dir(self):
        return self.app.env.state_dir / "state" / "faces"


class Learning(FaceBed):
    async def test_only_numbers_are_kept_in_a_file_nobody_else_opens(self):
        with self.assertLogs("foxbot", logging.INFO) as logs:
            logging.getLogger("foxbot").info("-")
            self.assertIn("Got it", await self.learn())
        f = self.dir / f"{FRIEND}.json"
        self.assertEqual((stat.S_IMODE(f.stat().st_mode), stat.S_IMODE(self.dir.stat().st_mode)), (0o600, 0o700))
        self.assertEqual((sorted(json.loads(f.read_text())), [x.name for x in self.dir.iterdir()]), (["kind", "numbers"], [f.name]))
        self.assertIn("I know your face", self.talk.face_status(FRIEND))
        self.assertIn("I don't know", self.talk.face_status(OWNER))
        # nothing of it anywhere else: not to the model, not in the memory repo, the album, the database or a log
        self.assertEqual((self.model.asked, self.album()), ([], []))
        number = f"{json.loads(f.read_text())['numbers'][1]}"
        self.assertNotIn(number, "\n".join(logs.output))
        for trace in ("pal0.png", "cdn.discordapp.com"):
            self.assertNotIn(trace, "\n".join(logs.output) + "\n".join(self.app.db._c.iterdump()))
        self.assertEqual([x for x in self.app.env.state_dir.rglob("*.png")], [])
        self.assertNotIn(number, "\n".join(self.app.db._c.iterdump()))
        self.assertNotIn(number, git(self.origins / "me/friends.git", "log", "-p", "--all"))

    async def test_photos_that_dont_show_one_clear_person_are_refused(self):
        a, b, c = (self.photo(f"{x}.png", face(1, i / 10)) for i, x in enumerate("abc"))
        for bad, why in (([a, b], "at least 3"), ([a, a, a], "different photos"), ([a, self.photo("two.png", face(1), face(2)), self.photo("two2.png", face(2), face(1))], "more than one face"),
                         ([a, self.photo("none.png"), self.photo("none2.png")], "no face"), ([a, self.photo("far.png", face(1, size=20)), self.photo("far2.png", face(1, size=21))], "too small"),
                         ([a, self.photo("other.png", face(5)), self.photo("other2.png", face(6))], "same person"), ([a, b, self.photo("huge.png", face(1), size=99 << 20)], "MB"),
                         ([a, b, self.photo("c5.png", face(5)), self.photo("d5.png", face(5, 0.1))], "same person"),         # two of each: who is meant?
                         ([a, b, Attachment("x.mp4", CDN + "x.mp4", 5, "video/mp4", "5")], "photos")):
            self.app.db.x("DELETE FROM rate")
            self.assertIn(why, await self.talk.learn_face(FRIEND, "pal", "Pal", bad))
        self.assertFalse(self.talk.faces.knows(FRIEND))
        self.app.db.x("DELETE FROM rate")
        self.assertIn("Got it", await self.talk.learn_face(FRIEND, "pal", "Pal", [a, b, c]))

    async def test_one_bad_photo_or_somebody_in_the_background_doesnt_spoil_it(self):
        """Adding a friend from three ordinary photos, one with a small face far behind, one blurry."""
        a, b = (self.photo(f"{x}.png", face(1, i / 10)) for i, x in enumerate("ab"))
        behind, broken = self.photo("behind.png", face(1, size=300), face(2, size=34)), self.photo("broken.png")
        self.shown[self.web[broken.url]] = RuntimeError("no picture")
        for third, why in ((behind, ""), (self.photo("blurry.png", face(1, sure=0.77)), "photo 3: the face is too small, blurry or turned away"), (broken, "photo 3: I couldn't open it"),
                           (self.photo("other.png", face(5)), "photo 3: it doesn't look like the same person")):
            self.app.db.x("DELETE FROM rate")
            self.talk.faces.forget(FRIEND)
            said = await self.talk.learn_face(FRIEND, "pal", "Pal", [a, b, third])
            self.assertIn("Got it", said)
            self.assertIn(f"(I didn't use {why}.)", said) if why else self.assertNotIn("didn't use", said)
            self.assertGreater(faces.alike(self.talk.faces.known()[FRIEND], person(1)), 0.95)        # only of them

    async def test_the_owner_may_type_any_of_their_names_and_a_refusal_is_noted(self):
        await self.hear("x", OWNER, "owner", says("", ("remember", {"about": "Ann", "fact": "bakes"})), says("", ("also_called", {"about": "Ann", "other": "annfromoslo"})), says("ok"))
        ok, said, *_ = await self.talk.add_face(OWNER, [self.photo(f"z{i}.png", face(4, i / 10)) for i in range(3)], page="@AnnFromOslo")
        self.assertTrue(ok, said)
        self.assertTrue(self.talk.faces.knows("page-ann"))
        self.assertFalse((await self.talk.add_face(OWNER, [], page="nobody"))[0])
        self.assertFalse((await self.talk.add_face(OWNER, [self.photo(f"n{i}.png") for i in range(3)], page="ann"))[0])
        whys = [json.loads(r["data"])["why"] for r in self.app.db.q("SELECT data FROM audit WHERE kind='face_refused' ORDER BY id")]
        self.assertEqual(whys[0], "no such page")
        self.assertIn("photo 1: no face I can find", whys[1])

    async def test_a_face_somebody_has_already_cant_be_learned_by_another(self):
        await self.learn(FRIEND, "pal", 1)
        said = await self.learn(STRANGER, "stranger", 1)
        self.assertIn("This can't be added. Ask the owner.", said)
        self.assertNotIn("pal", said.lower())
        self.assertFalse(self.talk.faces.knows(STRANGER))
        self.assertIn("Got it", await self.learn(FRIEND, "pal", 1))             # one's own again is fine
        self.assertIn("Got it", await self.learn(STRANGER, "stranger", 2))

    async def test_switched_off_nothing_is_learned_or_looked_at_but_forgetting_works(self):
        await self.learn()
        self.setup(faces=False)
        self.looked.clear()
        self.assertIn("switched off", await self.learn(OWNER, "owner", 2))
        await self.hear("pizza", FRIEND, "pal", self.save(), says("ok"), attachments=(self.photo("x.png", face(1)),))
        self.assertEqual((self.looked, self.people_line()), ([], "People: "))
        self.assertIn("deleted", await self.talk.forget_face(FRIEND))
        self.assertEqual(list(self.dir.iterdir()), [])

    async def test_it_is_off_until_the_owner_turns_it_on(self):
        self.assertFalse(LiveConfig().faces)

    async def test_forgetting_in_the_chat_is_only_ever_about_oneself(self):
        await self.learn(FRIEND, "pal", 1)
        await self.learn(STRANGER, "stranger", 2)
        await self.hear("forget pal's face", STRANGER, "stranger", says("", ("forget_face", {"names_too": False})), says("done"))
        self.assertTrue(self.talk.faces.knows(FRIEND))
        self.assertFalse(self.talk.faces.knows(STRANGER))

    async def test_the_command_knows_whose_face_it_is_from_discord(self):
        client = FoxClient(self.app)
        group = next(c for c in client.tree.get_commands() if c.name == "face")
        options = {c.name: [p.name for p in c.parameters] for c in group.commands}
        self.assertEqual(options, {"learn": [], "unlearn": ["names_too"], "status": [], "remove": ["person", "page", "names_too"], "add": ["friend", "page"]})
        sent, forms = [], []

        async def note(*a, **k):
            sent.append((a, k))

        async def form(f):
            forms.append(f)
        cfg = self.app.config.get()
        inter = NS(user=NS(id=int(FRIEND), name="Pal", display_name="Buddy", bot=False), guild_id=int(cfg.guild_id), channel_id=int(cfg.channel_ids[0]), channel=None,
                   response=NS(defer=note, send_message=note, send_modal=form), followup=NS(send=note))
        pics = [NS(filename=f"{i}.png", url=self.photo(f"{i}.png", face(1, i / 10)).url, size=9, content_type="image/png", id=i) for i in range(3)]
        await next(c for c in group.commands if c.name == "learn").callback(inter)
        self.assertEqual([x["label"] for x in forms[0].to_dict()["components"]], ["Photos"])           # nobody else can be named in it
        with mock.patch.object(type(forms[0].photos), "values", pics):
            await forms[0].on_submit(inter)
        self.assertIn("Got it", sent[-1][0][0])
        self.assertTrue(all(k.get("ephemeral") for _, k in sent))
        self.assertTrue(self.talk.faces.knows(FRIEND))
        inter.channel_id = inter.guild_id = 5                                   # another server
        await next(c for c in group.commands if c.name == "learn").callback(inter)
        self.assertIn("can't do that here", sent[-1][0][0])


class Adding(FaceBed):
    """The owner adds a friend."""
    def three(self, n, name="x"):
        return [self.photo(f"{name}{i}.png", face(n, 0.1 * i)) for i in range(3)]

    async def test_only_the_owner_adds_and_only_one_at_a_time(self):
        pal = (FRIEND, "pal", "Buddy")
        self.assertEqual((await self.talk.add_face(STRANGER, self.three(1), pal))[:2], (False, "Only the owner can do that."))
        self.assertFalse((await self.talk.add_face(OWNER, self.three(1), pal, "pal"))[0])
        self.assertFalse((await self.talk.add_face(OWNER, self.three(1)))[0])
        self.assertFalse(self.talk.faces.knows(FRIEND))
        ok, said, *_ = await self.talk.add_face(OWNER, self.three(1), pal)
        self.assertTrue(ok, said)
        self.assertTrue(self.talk.faces.knows(FRIEND))
        self.setup(faces=False)
        self.assertFalse((await self.talk.add_face(OWNER, self.three(2), (STRANGER, "stranger", "S")))[0])

    async def test_whoever_unlearned_themselves_stays_out_until_they_want_in_again(self):
        pal = (FRIEND, "pal", "Buddy")
        await self.talk.add_face(OWNER, self.three(1), pal)
        self.assertIn("Nobody can add it again except you", await self.talk.forget_face(FRIEND))
        ok, said, *_ = await self.talk.add_face(OWNER, self.three(1), pal)
        self.assertEqual((ok, self.talk.faces.knows(FRIEND)), (False, False))
        self.assertIn("only they can turn it back on", said)
        self.assertIn("Got it", await self.learn())
        # the owner taking one out is no wish of theirs
        await self.talk.forget_face(FRIEND, by=OWNER)
        self.assertTrue((await self.talk.add_face(OWNER, self.three(1), pal))[0])

    async def test_somebody_with_only_a_page(self):
        await self.talk.memory.remember("Ann", "is pal's cousin", "2026-12-11")
        self.assertEqual(self.talk.face_pages("an"), [("Ann", "ann")])
        self.assertFalse((await self.talk.add_face(OWNER, self.three(1), page="nobody"))[0])
        self.assertFalse((await self.talk.add_face(OWNER, self.three(1), page="../../config"))[0])
        self.assertTrue((await self.talk.add_face(OWNER, self.three(1), page="ann"))[0])
        self.assertEqual([x.name for x in self.dir.iterdir()], ["page-ann.json"])
        await self.hear("look", OWNER, "owner", self.save(), says("ok"), attachments=(self.photo("p.png", face(1)),))
        self.assertEqual(self.people_line(), "People: [Ann](../people/ann.md) (by face)")
        self.assertIn("came off 1 saved photo ", await self.talk.forget_face("page-ann", True, by=OWNER))
        self.assertEqual((list(self.dir.iterdir()), self.people_line()), ([], "People: "))

    async def test_a_page_that_turns_out_to_be_somebody_in_the_server(self):
        await self.talk.memory.remember("Ann", "plays on fridays", "2026-12-11")
        await self.talk.add_face(OWNER, self.three(1), page="ann")
        await self.talk.memory.know([(STRANGER, "stranger", "Annie")])
        await self.talk._write("same_person", {"one": "stranger", "other": "Ann"})
        self.assertEqual([x.name for x in self.dir.iterdir()], [f"{STRANGER}.json"])
        self.assertIn("I know your face", self.talk.face_status(STRANGER))
        self.assertIn("unlearned", await self.talk.forget_face(STRANGER))
        self.assertEqual(list(self.dir.iterdir()), [])

    async def test_a_page_that_got_its_discord_id_later_is_unlearned_and_learned_as_one(self):
        await self.talk.memory.remember("stranger", "is new", "2026-12-11")
        await self.talk.add_face(OWNER, self.three(1), page="stranger")
        await self.talk.memory.know([(STRANGER, "stranger", "S")])
        self.assertIn("I know your face", self.talk.face_status(STRANGER))
        self.assertIn("Got it", await self.learn(STRANGER, "stranger", 1))          # not "somebody has that face already"
        self.assertEqual([x.name for x in self.dir.iterdir()], [f"{STRANGER}.json"])
        self.talk.faces.move(STRANGER, "page-stranger")
        self.assertIn("unlearned", await self.talk.forget_face(STRANGER))
        self.assertEqual(list(self.dir.iterdir()), [])

    async def test_unlearning_holds_when_pages_are_put_together(self):
        await self.talk.memory.remember("Ann", "plays on fridays", "2026-12-11")
        await self.talk.add_face(OWNER, self.three(1), page="ann")
        await self.talk.memory.know([(STRANGER, "stranger", "Annie")])
        await self.talk.forget_face(STRANGER)                                   # two pages still, so page-ann stays for now
        self.assertTrue(self.talk.faces.knows("page-ann"))
        await self.talk._write("same_person", {"one": "stranger", "other": "Ann"})
        self.assertEqual(list(self.dir.iterdir()), [])
        await self.hear("look", OWNER, "owner", self.save(), says("ok"), attachments=(self.photo("p.png", face(1)),))
        self.assertEqual(self.people_line(), "People: ")

    async def test_unlearning_holds_when_the_page_gets_its_id_later(self):
        await self.talk.forget_face(STRANGER)
        await self.talk.memory.remember("stranger", "is new", "2026-12-11")
        self.assertTrue((await self.talk.add_face(OWNER, self.three(1), page="stranger"))[0])
        await self.talk.memory.know([(STRANGER, "stranger", "S")])              # they write for the first time
        await self.hear("look", OWNER, "owner", self.save(), says("ok"), attachments=(self.photo("p.png", face(1)),))
        self.assertEqual((self.people_line(), list(self.dir.iterdir())), ("People: ", []))

    async def test_every_way_in_asks_whether_they_unlearned(self):
        photos = [self.web[p.url] for p in self.three(1)]
        await self.talk.forget_face(FRIEND)
        with self.assertRaises(faces.Unlearned):
            await self.talk.faces.learn(FRIEND, photos)
        await self.talk.faces.learn("page-pal", photos)
        self.talk.faces.move("page-pal", FRIEND)
        self.assertEqual(list(self.dir.iterdir()), [])
        await self.talk.faces.learn(FRIEND, photos, own=True)
        self.assertTrue(self.talk.faces.knows(FRIEND))

    async def test_the_owner_hears_who_cant_unlearn_themselves(self):
        await self.talk.memory.remember("Ann", "is pal's cousin", "2026-12-11")
        _, said, *_ = await self.talk.add_face(OWNER, self.three(1), page="ann")
        for part in ("Ann can't unlearn it themselves", "/face remove does it", "somebody in the server"):
            self.assertIn(part, said)
        _, said, *_ = await self.talk.add_face(OWNER, self.three(2), (FRIEND, "pal", "Buddy"))
        self.assertNotIn("/face remove", said)

    def asks(self, who, sent, forms):
        async def note(*a, **k):
            sent.append((a, k))

        async def form(f):
            forms.append(f)
        cfg = self.app.config.get()
        return NS(user=NS(id=int(who), name="owner", display_name="O", bot=False), guild_id=int(cfg.guild_id), channel_id=int(cfg.channel_ids[0]), channel=None,
                  response=NS(defer=note, send_message=note, send_modal=form, is_done=lambda: True), followup=NS(send=note), edit_original_response=note)

    @staticmethod
    def somebody(spec, bot=False):
        u = mock.Mock(spec=spec)
        u.id, u.name, u.display_name, u.bot = int(FRIEND), "Pal", "Buddy", bot
        return u

    @staticmethod
    def words(card):
        return json.dumps(card.to_components(), ensure_ascii=False)

    async def fill(self, form, inter, files, who=None, page=""):
        pics = [NS(filename=a.filename, url=a.url, size=a.size, content_type=a.content_type, id=a.id) for a in files]
        with mock.patch.object(type(form.photos), "values", pics), mock.patch.object(type(form.who), "values", [who] if who else []), mock.patch.object(type(form.named), "value", page):
            await form.on_submit(inter)

    async def test_the_form_the_card_and_the_word_in_the_channel(self):
        import discord
        client = FoxClient(self.app)
        add = next(c for c in client.tree.get_commands() if c.name == "face").get_command("add")
        sent, forms = [], []
        stranger, owner = self.asks(STRANGER, sent, forms), self.asks(OWNER, sent, forms)
        with mock.patch.object(self.app.hub, "send_channel", mock.AsyncMock()) as said:
            await add.callback(stranger)
            self.assertIn("Only the owner", sent[-1][0][0])
            self.assertEqual(forms, [])
            await add.callback(owner)
            self.assertEqual([x["label"] for x in forms[0].to_dict()["components"]], ["Who is it?", "Or somebody who isn't here but has a page", "Photos"])
            await self.fill(forms[0], owner, self.three(1), self.somebody(discord.User))
            self.assertIn("not a person in this server", sent[-1][0][0])
            self.assertEqual((said.await_count, self.talk.faces.knows(FRIEND)), (0, False))
            await self.fill(forms[0], owner, [*self.three(1), self.photo("two.png", face(1), face(2))], self.somebody(discord.Member))
            card = sent[-1][1]["view"]
            for part in ("I know Buddy now", "pal-face-1, pal-face-2, pal-face-3", "Used (3)", "Not used (1): photo 4, more than one face", "Add more photos", "Undo"):
                self.assertIn(part, self.words(card))
            self.assertIn("/face unlearn", said.await_args.args[1])
            self.assertIn(f"<@{FRIEND}>", said.await_args.args[1])
            # one more photo is enough now, and it isn't announced again
            await card.more(owner)
            self.assertEqual([x["label"] for x in forms[-1].to_dict()["components"]], ["Photos"])
            await self.fill(forms[-1], owner, [self.photo("later.png", face(1, 0.3))])
            self.assertIn("pal-face-4", self.words(sent[-1][1]["view"]))
            self.assertEqual(said.await_count, 1)
            # undone: only that one goes
            before = self.talk.faces.before(FRIEND)
            await sent[-1][1]["view"].undo(owner)
            self.assertIn("I know Buddy as before", self.words(sent[-1][1]["view"]))
            self.assertNotEqual(self.talk.faces.before(FRIEND), before)
            self.assertEqual([a for a in self.album() if "-face-" in a], [f"images/pal-face-{i}.md" for i in (1, 2, 3)])
            await card.undo(owner)
            self.assertEqual((self.talk.faces.knows(FRIEND), self.album()), (False, []))
        self.assertTrue(all(k.get("ephemeral") for a, k in sent if a and isinstance(a[0], str)))

    async def test_the_right_click_shortcuts(self):
        import discord
        from foxbot.discord_app import FaceForm
        tree = FoxClient(self.app).tree
        menus = {c.name: c for t in (discord.AppCommandType.user, discord.AppCommandType.message) for c in tree.get_commands(type=t)}
        self.assertEqual(set(menus), {"Teach face", "This is...", "Mog"})
        sent, forms = [], []
        for name in ("Teach face", "This is..."):
            await menus[name].callback(self.asks(STRANGER, sent, forms), mock.Mock())
            self.assertIn("Only the owner", sent[-1][0][0])
        owner, files = self.asks(OWNER, sent, forms), self.three(1)
        await menus["This is..."].callback(owner, NS(attachments=[]))
        self.assertIn("no photos", sent[-1][0][0])
        await menus["This is..."].callback(owner, NS(attachments=[NS(filename=a.filename, url=a.url, size=a.size, content_type=a.content_type, id=a.id) for a in files]))
        self.assertIsInstance(forms[-1], FaceForm)
        self.assertNotIn("Photos", [x["label"] for x in forms[-1].to_dict()["components"]])               # they're in the message already
        await self.hear("x", OWNER, "owner", says("", ("remember", {"about": "Ann", "fact": "bakes"})), says("ok"))
        await self.fill(forms[-1], owner, [], page="Ann")
        self.assertTrue(self.talk.faces.knows("page-ann"))

    async def test_the_photos_are_saved_under_the_name_once_and_go_with_the_face(self):
        """The photos /face add used are saved in the album as <name>-face-N."""
        pal, photos = (FRIEND, "pal", "Buddy"), self.three(1)
        t = await self.talk.add_face(OWNER, photos, pal)
        self.assertEqual(t.saved, ["pal-face-1", "pal-face-2", "pal-face-3"])
        page = self.page("images/pal-face-1.md")
        self.assertIn("\nPeople: [pal](../people/pal.md)\nTags: photo, face\n", page)
        self.assertIn("- [pal face 1](../images/pal-face-1.md)\n", self.page("people/pal.md"))
        self.assertTrue(self.talk.album.file("pal-face-1").read_bytes().startswith(b"\xff\xd8\xff"))
        again = await self.talk.add_face(OWNER, [*photos, self.photo("new.png", face(1, 0.25))], pal)
        self.assertEqual((again.ok, again.saved), (True, ["pal-face-4"]))                          # the same ones aren't doubled
        self.assertEqual(len(self.talk.mog_photos(FRIEND)), 4)                                     # /mog has them to choose from
        self.assertIn("4 photos from /face add deleted", await self.talk.forget_face(FRIEND))
        self.assertEqual(self.album(), [])
        self.assertNotIn("face-1", self.page("people/pal.md"))

    async def test_photos_that_were_no_use_change_nothing_and_learning_oneself_saves_nothing(self):
        pal = (FRIEND, "pal", "Buddy")
        await self.talk.add_face(OWNER, self.three(1), pal)
        was = self.talk.faces.before(FRIEND)
        t = await self.talk.add_face(OWNER, [self.photo("cat.png")], pal)
        self.assertEqual((t.ok, t.unused, self.talk.faces.before(FRIEND)), (False, {1: "no face I can find"}, was))
        self.assertIn("as before", t.said)
        n = len(self.album())
        self.assertIn("Got it", await self.learn(STRANGER, "stranger", 2))
        self.assertEqual(len(self.album()), n)

    async def test_the_album_away_doesnt_cost_the_face_and_unlearning_wins(self):
        pal, files = (FRIEND, "pal", "Buddy"), self.three(1)
        await self.talk.memory.know([(FRIEND, "pal", "Buddy")])
        from foxbot.memory import MemoryProblem
        with mock.patch.object(self.talk.album.__class__, "save_face_photos", mock.AsyncMock(side_effect=MemoryProblem("away"))):
            t = await self.talk.add_face(OWNER, files, pal)
        self.assertEqual((t.ok, t.saved, self.talk.faces.knows(FRIEND)), (True, [], True))
        self.assertIn("couldn't save the photos", t.said)
        real = self.talk.album.__class__.save_face_photos

        async def slow(album, *a):
            out = await real(album, *a)
            await self.talk.forget_face(FRIEND)
            return out
        with mock.patch.object(self.talk.album.__class__, "save_face_photos", slow):
            t = await self.talk.add_face(OWNER, files, pal)
        self.assertEqual((t.ok, self.talk.faces.knows(FRIEND), self.album()), (False, False, []))


class LearningInTheTalk(FaceBed):
    """Learning faces from the chat. Photos that can't be used (more than one face, blurry) are sent back."""
    async def ask(self, text, who=OWNER, name="owner", whose="pal", pictures="p1, p2, p3, p4, p5", files=()):
        return await self.hear(text, who, name, says("", ("learn_face", {"who": whose, "pictures": pictures})), says("ok"), attachments=tuple(files))

    def five(self, n=1):
        return [self.photo("a.png", face(n)), self.photo("two.png", face(n), face(9)), self.photo("b.png", face(n, 0.2)), self.photo("blurry.png", face(n, sure=0.7)), self.photo("c.png", face(n, 0.3))]

    def result(self):                       # what the tool said; pictures it didn't save are asked about after that
        return [b["content"] for q in self.model.asked for b in q["messages"][-1]["content"] if b.get("type") == "tool_result"][-1]

    def sent(self):
        return [Path(f).read_bytes() for e in self.chat.extras for f in e.get("files", ())]

    async def test_the_owner_teaches_somebodys_and_gets_back_what_was_no_use(self):
        await self.talk.memory.know([(FRIEND, "pal", "Pal")])
        files = self.five()
        await self.ask("train on those faces, they're all pal", files=files)
        self.assertIn("You know pal's face now, from 3 of 5 photos.", self.result())
        self.assertIn("p2: more than one face; p4: the face is too small, blurry or turned away", self.result())
        self.assertIn("/face unlearn", self.result())
        self.assertTrue(self.talk.faces.knows(FRIEND))
        self.assertEqual(self.sent(), [self.web[files[1].url], self.web[files[3].url]])

    async def test_from_the_album_and_never_from_its_own_guesses(self):
        for i in range(4):
            await self.hear("pal", OWNER, "owner", self.save("pal", f"Pal number {'abcd'[i] * 3}"), says("ok"), attachments=(self.photo(f"{i}.png", face(1, i / 10)),))
        await self.ask("train on all of pal's", pictures="all")
        self.assertIn("from 4 of 4 photos", self.result())
        await self.post_by_face()
        self.looked.clear()
        await self.ask("again", pictures="all")
        self.assertIn("from 4 of 4 photos", self.result())                      # the one only the face tool named isn't one of them
        one, two, three = [a[7:-3] for a in self.album() if "pal-number" in a][:3]
        await self.ask("only these", pictures=f"{one}, {two}, {three}")
        self.assertIn("from 3 of 3 photos", self.result())

    async def post_by_face(self):
        await self.hear("look", OWNER, "owner", self.save("", "Who knows"), says("ok"), attachments=(self.photo("guess.png", face(1, 0.5)),))
        self.assertIn("(by face)", "".join(self.page(a) for a in self.album()))

    async def test_who_may(self):
        await self.talk.memory.know([(FRIEND, "pal", "Pal"), (STRANGER, "stranger", "Str")])
        await self.ask("train on these, it's stranger", FRIEND, "pal", "stranger", files=self.five(2))
        self.assertIn("only the owner can have somebody else's face learned", self.result())
        self.assertFalse(self.talk.faces.knows(STRANGER))
        for whose in ("me", "pal"):                                             # their own: yes, whatever it's called
            self.talk.faces.forget(FRIEND)
            await self.ask("learn my face", FRIEND, "pal", whose, files=self.five())
            self.assertTrue(self.talk.faces.knows(FRIEND))
            self.assertIn("You know their face now", self.result())
        # unlearned: the owner can't bring it back, they can
        await self.talk.forget_face(FRIEND)
        await self.ask("train on pal", files=self.five())
        self.assertIn("only they can turn it back on", self.result())
        self.assertFalse(self.talk.faces.knows(FRIEND))
        await self.ask("learn my face again", FRIEND, "pal", "me", files=self.five())
        self.assertTrue(self.talk.faces.knows(FRIEND))
        self.setup(faces=False)
        await self.ask("train", files=self.five())
        self.assertIn("switched off", self.result())

    async def test_a_face_under_a_page_without_a_discord_id_is_still_theirs(self):
        """The owner teaches it about somebody who never wrote to it; their own unlearning has to find that."""
        await self.hear("x", OWNER, "owner", says("", ("remember", {"about": "stranger", "fact": "bakes"})), says("ok"))
        await self.ask("train on stranger", whose="stranger", files=self.five(2))
        self.assertTrue(self.talk.faces.knows("page-stranger"))
        await self.hear("unlearn my face", STRANGER, "stranger", says("", ("forget_face", {"names_too": False})), says("done"))
        self.assertEqual(list(self.talk.faces.known()), [])
        self.assertIn("unlearned", self.result())
        await self.ask("train on stranger", whose="stranger", files=self.five(2))
        self.assertIn("only they can turn it back on", self.result())
        await self.ask("learn my face", STRANGER, "stranger", "me", files=self.five(2))
        self.assertEqual(list(self.talk.faces.known()), [STRANGER])

    async def test_when_it_cant_be_learned(self):
        await self.talk.memory.know([(FRIEND, "pal", "Pal")])
        bad = [self.photo("x1.png", face(1), face(2)), self.photo("x2.png"), self.photo("x3.png", face(1))]
        await self.ask("train on pal", pictures="p1, p2, p3", files=bad)
        self.assertIn("Nothing was learned", self.result())
        self.assertEqual(self.sent(), [self.web[bad[0].url], self.web[bad[1].url]])
        await self.ask("train on pal", pictures="p1, p1", files=bad)
        self.assertIn("it takes 3 different photos or more, and there are 1", self.result())
        await self.ask("train on nobody", whose="nobody", files=self.five())
        self.assertIn("there is no page for nobody", self.result())
        await self.ask("train on pal", pictures="p1, p2, p3, p4", files=[self.photo("q1.png", face(1)), self.photo("q2.png", face(1, 0.1)), self.photo("q3.png", face(5)), self.photo("q4.png", face(5, 0.1))])
        self.assertIn("don't look like the same person", self.result())
        self.assertFalse(self.talk.faces.knows(FRIEND))


class Naming(FaceBed):
    async def post(self, *fs, people="", who=OWNER, name="owner", title="Pizza night"):
        n = len(self.web)
        return await self.hear(f"look {people}", who, name, self.save(people, title), says("ok"), attachments=(self.photo(f"post{n}.png", *fs),))

    async def test_somebody_who_asked_for_it_is_named_and_linked(self):
        await self.learn()
        await self.post(face(1, 0.2))
        self.assertEqual(self.people_line(), "People: [pal](../people/pal.md) (by face)")
        name = self.album()[0]
        self.assertIn(f"## Pictures\n- [Pizza night](../{name})\n", self.page("people/pal.md"))
        self.assertIn("You recognised pal, so that's on its page too.", self.model.result()[0]["content"])

    async def test_older_photos_get_the_name_when_somebody_is_added(self):
        """When a face is learned, older photos in the album get the name too."""
        self.assertEqual(await self.talk.name_old_photos(), 0)                  # nobody enrolled
        await self.post(face(1), face(2), title="Lunch")
        await self.post(face(7), title="Nobody")
        await self.post(face(1), people="Ann", title="Said Ann")                # one face, and people said who: they win
        line = lambda word: next(x for a in self.album() if word in a for x in self.page(a).splitlines() if x.startswith("People:"))
        await self.learn()
        self.looked.clear()
        self.assertEqual((await self.talk.name_old_photos(), len(self.looked)), (1, 3))
        self.assertEqual((line("lunch"), line("nobody").strip(), line("said-ann")),
                         ("People: [pal](../people/pal.md) (by face)", "People:", "People: [Ann](../people/ann.md)"))
        lunch = next(a for a in self.album() if "lunch" in a)
        self.assertEqual(self.page("people/pal.md").count(f"- [Lunch](../{lunch})"), 1)
        self.assertEqual((await self.talk.name_old_photos(), len(self.looked)), (0, 3))         # once is enough
        await self.learn(STRANGER, "stranger", 2)                               # somebody else comes: their name joins
        self.assertEqual(await self.talk.name_old_photos(), 1)
        self.assertEqual(line("lunch"), "People: [pal](../people/pal.md) (by face), [stranger](../people/stranger.md) (by face)")
        # "that's not pal": it stays off, also when pal is learned again
        await self.hear("not pal", OWNER, "owner", says("", ("edit_memory", {"page": lunch, "old": "[pal](../people/pal.md) (by face), [stranger]", "new": "[stranger]"})), says("ok"))
        self.app.db.x("DELETE FROM rate")
        await self.learn()
        os.utime(self.dir / f"{FRIEND}.json", (1, 1))
        self.assertEqual(await self.talk.name_old_photos(), 0)
        self.assertEqual(line("lunch"), "People: [stranger](../people/stranger.md) (by face)")
        # taken out by the owner because of wrong photos, and added again: the names come back
        await self.talk.forget_face(STRANGER, True, by=OWNER)
        self.assertEqual(line("lunch").strip(), "People:")
        await self.learn(STRANGER, "stranger", 2)
        os.utime(self.dir / f"{STRANGER}.json", (2, 2))
        self.assertEqual(await self.talk.name_old_photos(), 1)
        self.assertEqual(line("lunch"), "People: [stranger](../people/stranger.md) (by face)")

    async def test_older_photos_and_the_switch_the_pause_forgetting_and_a_few_at_a_time(self):
        for i in range(3):
            await self.post(face(1), title=f"Photo {'abc'[i] * 3}")
        await self.learn()
        self.setup(faces=False)
        self.assertEqual(await self.talk.name_old_photos(), 0)
        self.setup(faces=True)
        with mock.patch.object(type(self.app.hub), "paused", True):
            self.assertEqual(await self.talk.name_old_photos(), 0)
        with mock.patch.object(self.talk, "OLD_PHOTOS", 2):
            self.assertEqual([await self.talk.name_old_photos() for _ in range(3)], [2, 1, 0])
        await self.talk.forget_face(FRIEND, True)
        self.assertEqual(await self.talk.name_old_photos(), 0)
        await self.learn()
        real = Album.add_faces

        async def meanwhile(album, found, still):                               # unlearned while the names are on their way
            put = await real(album, found, still)
            self.talk.faces.forget(FRIEND)
            return put
        with mock.patch.object(Album, "add_faces", meanwhile):
            self.assertEqual(await self.talk.name_old_photos(), 3)
        self.assertNotIn("by face", "".join(self.page(a) for a in self.album()))

    async def test_it_knows_who_is_in_a_photo_before_it_answers(self):
        """Who is in a photo is known before the model answers, so it never hedges about it."""
        await self.learn()
        await self.learn(STRANGER, "stranger", 2)
        n = len(self.looked)
        await self.post(face(1, 0.2))
        self.assertIn("with owner's message: You recognise pal.", self.model.prompt(0))
        self.assertEqual(len(self.looked), n + 1)                               # one look, for the answer and for the album
        self.model.asked.clear()
        await self.post({**face(2), "x": 900}, {**face(7), "x": 500}, {**face(1), "x": 100}, title="Three at lunch")
        self.assertIn("You recognise, from left to right: pal, (somebody you don't know), stranger.", self.model.prompt(0))
        self.model.asked.clear()
        await self.post(face(1), *[{**face(20 + i), "x": i} for i in range(9)], title="A crowd")
        self.assertIn("You recognise pal; the other 9 you don't know.", self.model.prompt(0))
        self.model.asked.clear()
        await self.post(face(7), title="Somebody new")
        self.assertIn("You recognise nobody in it.", self.model.prompt(0))
        self.model.asked.clear()
        await self.post(title="A sunset")                                       # no face, nothing to say
        self.assertNotIn("recognise", self.model.prompt(0))

    async def test_also_in_a_photo_they_reply_to_one_it_looks_up_and_one_in_the_album(self):
        await self.learn()
        self.setup(chat_history=10)
        self.chat.channel.append(Message("5", STRANGER, "stranger", "Str", "lunch", (self.photo("lunch.png", face(1)),)))
        await self.hear("who is this", OWNER, "owner", reply_to="5")
        self.assertIn("in the message they're replying to: You recognise pal.", self.model.prompt())
        await self.hear("who's in the lunch one", OWNER, "owner", says("", ("look_at", {"picture": "p1"})), says("pal"))
        self.assertIn("That's p1. You recognise pal.", self.model.result()[0]["content"][-1]["text"])
        await self.post(face(1))
        name = self.album()[0][7:-3]
        await self.hear("who was at pizza night", OWNER, "owner", says("", ("look_at", {"picture": name})), says("pal"))
        self.assertIn(f"That's {name}. You recognise pal.", self.model.result()[0]["content"][-1]["text"])

    async def test_a_name_only_the_face_gave_is_marked_as_that_and_nowhere_else(self):
        """The model knows the name now and writes it everywhere. /face unlearn has to find all of it."""
        await self.learn()
        save = says("", ("save_picture", {"picture": "p1", "title": "Pal with two boxes", "what": "That's Pal's new hat. It suits pal, but not a palace.", "tags": "photo", "people": "pal, Ann"}))
        await self.hear("who is this? Ann took it", OWNER, "owner", save, says("ok"), attachments=(self.photo("hat.png", face(1), face(9)),))
        page = self.page(self.album()[0])
        self.assertIn("# Somebody with two boxes\n", page)
        self.assertIn("What: That's somebody's new hat. It suits somebody, but not a palace.", page)
        self.assertEqual(self.people_line(), "People: [Ann](../people/ann.md), [pal](../people/pal.md) (by face)")
        await self.talk.forget_face(FRIEND, True)
        self.assertNotRegex(self.page(self.album()[0]), r"(?i)\bpal\b")

    async def test_unlearned_or_too_slow_means_no_name(self):
        await self.learn()
        p = Picture("p1", None, "", "", "", "", next(d for d, f in self.shown.items() if f))
        await self.talk._recognise(p)
        self.assertEqual(self.talk._names(p), " You recognise pal.")
        self.talk.faces.forget(FRIEND)
        self.assertEqual(self.talk._names(p), " You recognise nobody in it.")
        await self.learn()
        slow = asyncio.Event()
        with mock.patch.object(self.talk, "FACES_S", 0.05), mock.patch.object(self.talk.faces, "_run", lambda *a: slow.wait()), self.assertLogs("foxbot", logging.WARNING):
            await self.hear("who is this", OWNER, "owner", says("no idea", ("skip_picture", {"picture": "p1", "why": "test"})), says("no idea"), attachments=(self.photo("slow.png", face(1)),))
        self.assertNotIn("recognise", self.model.prompt())
        self.assertEqual(self.said()[-1][1], "no idea")

    async def test_a_title_that_starts_with_the_name_isnt_taken_for_the_person(self):
        await self.post(people="Zoe", title="Zoe smiling")
        self.assertEqual(self.people_line(), "People: [Zoe](../people/zoe.md)")

    async def test_an_unknown_face_leaves_no_trace(self):
        await self.learn()
        before = {p.name: p.read_bytes() for p in self.dir.iterdir()}
        with self.assertLogs("foxbot", logging.INFO) as logs:
            await self.post(face(7), face(8))
        self.assertEqual((self.people_line(), {p.name: p.read_bytes() for p in self.dir.iterdir()}), ("People: ", before))
        self.assertNotRegex(self.model.result()[0]["content"], "face|unknown")
        self.assertNotRegex("\n".join(logs.output), r"\b2 |unknown|numbers")

    async def test_nobody_enrolled_means_nothing_is_looked_at(self):
        await self.post(face(1))
        self.assertEqual((self.looked, len(self.album())), ([], 1))

    async def test_what_people_said_wins(self):
        await self.learn(FRIEND, "pal", 1)
        await self.learn(STRANGER, "stranger", 2)
        await self.post(face(1), people="Ann")                                  # one face, and they said it's Ann
        self.assertEqual(self.people_line(), "People: [Ann](../people/ann.md)")
        await self.post(face(1), face(2), people="pal", title="Two at lunch")   # said and seen: once, without the mark
        line = next(x for x in self.page([a for a in self.album() if "lunch" in a][0]).splitlines() if x.startswith("People:"))
        self.assertEqual(line, "People: [pal](../people/pal.md), [stranger](../people/stranger.md) (by face)")
        await self.post(face(1), face(2), people="Ann, Bob", title="The beach")
        line = next(x for x in self.page([a for a in self.album() if "beach" in a][0]).splitlines() if x.startswith("People:"))
        self.assertEqual(line, "People: [Ann](../people/ann.md), [Bob](../people/bob.md)")

    async def test_a_wrong_name_is_taken_off_on_both_pages(self):
        await self.learn()
        await self.post(face(1))
        page = self.album()[0]
        await self.hear("that's not me", FRIEND, "pal", says("", ("edit_memory", {"page": page, "old": "[pal](../people/pal.md) (by face)", "new": "[[Ann]]"})), says("ok"))
        self.assertEqual(self.people_line(), "People: [Ann](../people/ann.md)")
        self.assertNotIn(page, self.page("people/pal.md"))
        self.assertIn(f"- [Pizza night](../{page})", self.page("people/ann.md"))

    async def test_forgetting_can_take_the_names_off_too(self):
        await self.learn()
        await self.post(face(1))
        await self.post(face(1), people="pal", title="Said by a friend")
        self.assertIn("still on 1 saved photo ", await self.talk.forget_face(FRIEND))
        self.assertIn("(by face)", "".join(self.page(a) for a in self.album()))
        self.assertIn("came off 1 saved photo ", await self.talk.forget_face(FRIEND, True))
        pizza, friend = ([a for a in self.album() if x in a][0] for x in ("pizza", "friend"))
        self.assertIn("\nPeople: \n", self.page(pizza))
        self.assertIn("People: [pal](../people/pal.md)\n", self.page(friend))
        self.assertNotIn(pizza, self.page("people/pal.md"))
        self.assertIn(friend, self.page("people/pal.md"))

    async def test_forgetting_wins_over_a_picture_that_is_being_looked_at_or_saved(self):
        real, save = self.talk.faces._run, self.talk.memory.git.push_main
        for when in ("looking", "pushing"):
            self.app.db.x("DELETE FROM rate")
            self.assertIn("Got it", await self.learn())

            async def run(data, *more):
                out = await real(data, *more)
                if when == "looking":
                    await self.talk.forget_face(FRIEND)
                return out

            async def push(*a, **k):
                out = await save(*a, **k)
                if when == "pushing":
                    self.talk.faces.forget(FRIEND)
                return out
            with mock.patch.object(self.talk.faces, "_run", run), mock.patch.object(self.talk.memory.git, "push_main", push):
                await self.post(face(1), title=f"Forgotten while {when}")
            page = [a for a in self.album() if when in a][0]
            self.assertIn("\nPeople: \n", self.page(page))
            self.assertNotIn(page, self.page("people/pal.md"))

    async def test_forgetting_wins_over_learning(self):
        real = self.talk.faces._run

        async def run(data, *more):
            self.talk.faces.forget(FRIEND)
            return await real(data, *more)
        with mock.patch.object(self.talk.faces, "_run", run):
            self.assertIn("so I stopped", await self.learn())
        self.assertFalse(self.talk.faces.knows(FRIEND))

    async def test_a_look_that_was_running_doesnt_name_somebody_who_forgot(self):
        await self.learn()
        real = self.talk.faces._run

        async def slow(data, *more):
            await asyncio.sleep(0.2)
            return await real(data, *more)
        with mock.patch.object(self.talk.faces, "_run", slow):
            look = asyncio.ensure_future(self.talk.faces.who(self.web[self.photo("a.png", face(1)).url]))
            await asyncio.sleep(0.05)
            self.talk.faces.forget(FRIEND)
            self.assertEqual((await look).people, ())

    async def test_learned_again_meanwhile_is_another_turn(self):
        await self.learn()
        seen = await self.talk.faces.who(self.web[self.photo("a.png", face(1)).url])
        self.assertEqual(self.talk.faces.still(seen), (FRIEND,))
        self.talk.faces.forget(FRIEND)
        self.app.db.x("DELETE FROM rate")
        await self.learn()
        self.assertEqual(self.talk.faces.still(seen), ())

    async def test_the_page_is_found_by_discord_id_and_not_by_name(self):
        await self.learn(FRIEND, "pal", 1)
        await self.talk.memory.remember("Buddy", "is somebody else", "2026-12-11")
        await self.hear("look", FRIEND, "renamed", self.save(), says("ok"), attachments=(self.photo("me.png", face(1)),), display_name="Buddy")
        self.assertEqual(self.people_line(), "People: [pal](../people/pal.md) (by face)")

    async def test_only_the_owner_removes_somebody_elses(self):
        await self.learn()
        await self.post(face(1))
        group = next(c for c in FoxClient(self.app).tree.get_commands() if c.name == "face")
        command = next(c for c in group.commands if c.name == "remove")
        sent = []

        async def note(*a, **k):
            sent.append(a)
        for who, gone in ((STRANGER, False), (FRIEND, False), (OWNER, True)):
            await command.callback(NS(user=NS(id=int(who)), response=NS(defer=note, send_message=note), followup=NS(send=note)), NS(id=int(FRIEND)), "", True)
            self.assertEqual(self.talk.faces.knows(FRIEND), not gone)
        self.assertIn("came off 1 saved photo ", sent[-1][0])
        self.assertEqual(self.people_line(), "People: ")

    async def test_the_private_answer_to_forget_offers_the_names_once(self):
        await self.learn()
        await self.post(face(1))
        group = next(c for c in FoxClient(self.app).tree.get_commands() if c.name == "face")
        sent = []

        async def note(*a, **k):
            sent.append((a, k))
        inter = NS(user=NS(id=int(FRIEND), name="Pal"), response=NS(defer=note, edit_message=note), followup=NS(send=note))
        forget = next(c for c in group.commands if c.name == "unlearn")
        await forget.callback(inter)
        view = sent[-1][1]["view"]
        await view.children[0].callback(inter)
        self.assertIn("came off 1 saved photo ", sent[-1][0][0])
        await forget.callback(inter)
        self.assertNotIn("view", sent[-1][1])

    async def test_if_it_fails_or_hangs_the_picture_is_saved_all_the_same(self):
        await self.learn()
        for bad in (RuntimeError("exit -11: "), asyncio.TimeoutError(), ValueError("x")):
            f = self.photo(f"{type(bad).__name__}.png")
            self.shown[self.web[f.url]] = bad
            await self.hear("look", OWNER, "owner", self.save(title=f"About {type(bad).__name__}"), says("ok"), attachments=(f,))
        self.assertEqual([self.people_line(i) for i in range(3)], ["People: "] * 3)

    async def test_one_that_waited_for_the_album_gets_its_names_later(self):
        await self.learn()
        self.private = False
        f = self.photo("late.png", face(1))
        m, _ = await self.hear("look", OWNER, "owner", self.save(), says("ok"), attachments=(f,))
        self.private = True
        self.assertNotIn("numbers", json.dumps([dict(r) for r in self.app.db.q("SELECT * FROM picture_queue")]))
        self.chat.channel.append(Message(m.message_id, OWNER, "owner", "O", "look", (f,)))
        self.assertEqual(await self.talk.save_waiting(), 1)
        self.assertEqual(self.people_line(), "People: [pal](../people/pal.md) (by face)")


class Photos(unittest.TestCase):
    def test_a_phones_photo_is_turned_upright_and_made_small(self):
        from PIL import Image
        im = Image.new("RGB", (3000, 2000), "black")
        im.paste("white", (0, 0, 3000, 500))                    # the top of what is stored
        exif = Image.Exif()
        exif[0x0112] = 6                                        # "turn me a quarter to the right"
        buf = io.BytesIO()
        im.save(buf, "JPEG", exif=exif)
        out = faces.upright(buf.getvalue())
        self.assertLessEqual(max(out.size), faces.MAX_SIDE)
        self.assertGreater(out.height, out.width)
        self.assertGreater(out.getpixel((out.width - 5, out.height // 2))[0], 200)
        self.assertLess(out.getpixel((5, out.height // 2))[0], 50)

    def test_too_many_pixels_are_refused_before_decoding(self):
        from PIL import Image
        buf = io.BytesIO()
        Image.new("1", (12000, 12000)).save(buf, "PNG")
        with mock.patch.object(Image.Image, "convert", side_effect=AssertionError("decoded")), self.assertRaises(Exception) as e:
            faces.upright(buf.getvalue())
        self.assertNotIsInstance(e.exception, AssertionError)

    def test_the_bot_starts_without_opencv(self):
        import subprocess
        p = subprocess.run([sys.executable, "-c", "import sys; sys.modules['cv2'] = sys.modules['numpy'] = None; import foxbot.app, foxbot.discord_app, foxbot.doctor"],
                           cwd=faces.APP, capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)


class TheProcess(unittest.IsolatedAsyncioTestCase):
    """The real one, as far as it goes without the models."""
    async def asyncSetUp(self):
        import tempfile
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.models = self.tmp / "models"
        self.models.mkdir()
        self.f = faces.Faces(self.tmp / "var", self.models)

    async def test_a_photo_that_is_kept_is_smaller_upright_and_says_nothing_about_where_it_was_taken(self):
        from PIL import Image
        im, exif, buf = Image.new("RGB", (4000, 3000), "navy"), Image.Exif(), io.BytesIO()
        exif[0x0112] = 6
        exif.get_ifd(0x8825).update({1: "N", 2: (43.0, 28.0, 0.0), 3: "W", 4: (80.0, 32.0, 0.0)})
        exif[0x010F] = "PhoneMaker"
        im.save(buf, "JPEG", exif=exif)
        self.assertIn(b"PhoneMaker", buf.getvalue())
        out = await self.f.small(buf.getvalue())
        got = Image.open(io.BytesIO(out))
        self.assertEqual((got.format, got.size, dict(got.getexif())), ("JPEG", (1200, 1600), {}))
        self.assertNotIn(b"PhoneMaker", out)
        self.assertNotIn(b"Exif", out)

    async def test_without_the_models_it_says_so(self):
        with self.assertRaisesRegex(RuntimeError, "missing"):
            await self.f._run(b"", "--check")

    async def test_it_has_a_time_limit_and_is_gone_afterwards(self):
        started = []
        from foxbot.procs import spawn

        async def slow(*argv, **k):
            started.append(await spawn(sys.executable, "-c", "import time; time.sleep(60)", **k))
            return started[0]
        with mock.patch("foxbot.procs.spawn", slow), mock.patch.object(faces, "TIME_S", 0.3), mock.patch("foxbot.bwrap.problem", lambda p=None: ""), \
                self.assertRaises(asyncio.TimeoutError):
            await self.f._run(b"x")
        self.assertIsNotNone(started[0].returncode)

    async def test_on_linux_it_starts_without_network_environment_or_the_bots_folders(self):
        got = []

        async def spawn(*argv, **k):
            got.append((argv, k))
            raise OSError("enough seen")
        with mock.patch("foxbot.procs.spawn", spawn), mock.patch.object(sys, "platform", "linux"), mock.patch("foxbot.bwrap.problem", lambda p=None: ""):
            with self.assertRaises(OSError):
                await self.f._run(b"x")
        argv, k = got[0]
        self.assertIn("--unshare-net", argv)
        self.assertEqual(k["env"], {"PATH": "/usr/bin:/bin"})
        bound = [argv[i + 1] for i, x in enumerate(argv) if x in ("--bind", "--ro-bind")]
        self.assertIn(str(self.models), bound)
        inside = [b for b in bound if str(self.tmp / "var") in b]
        self.assertEqual([Path(b).parent for b in inside], [self.tmp / "var" / "tmp" / "sandbox"])          # only its own empty /tmp
        self.assertEqual(list((self.tmp / "var" / "tmp" / "sandbox").iterdir()), [])                        # gone afterwards
        with mock.patch.object(sys, "platform", "linux"), mock.patch("foxbot.bwrap.problem", lambda p=None: "no bubblewrap"), \
                self.assertRaisesRegex(RuntimeError, "no bubblewrap"):                                      # never without the sandbox
            await self.f._run(b"x")

    @unittest.skipUnless(os.environ.get("FOXBOT_FACE_MODELS"), "FOXBOT_FACE_MODELS isn't set")
    async def test_the_real_models(self):
        from PIL import Image
        f = faces.Faces(self.tmp / "var", Path(os.environ["FOXBOT_FACE_MODELS"]).resolve())
        self.assertEqual((await f._run(b"", "--check")).decode().strip(), "ok")
        for kind in ("PNG", "JPEG", "GIF", "WEBP"):
            buf = io.BytesIO()
            Image.new("RGB", (640, 480), "navy").save(buf, kind)
            self.assertEqual(await f.find(buf.getvalue()), [])
        with self.assertRaises(RuntimeError):
            await f.find(b"\x89PNG\r\n\x1a\nnot really")


if __name__ == "__main__":
    unittest.main()
