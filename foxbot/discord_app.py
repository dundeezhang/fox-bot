"""discord.py glue: gateway events in, posts out. All decisions are in ingress.py, chat.py and court.py."""
from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace as NS

import discord
from discord import app_commands

from .attachments import Attachment, Seen
from .faces import PHOTOS, FaceProblem
from .links import URL
from .mog import Person, said_formula
from .ingress import Incoming, decide, is_allowed, name_mentions, overheard

log = logging.getLogger("foxbot.discord")
NO_PINGS = discord.AllowedMentions.none()


class DiscordChat:
    """hub.Chat implementation."""

    def __init__(self, client: discord.Client):
        self.client = client

    async def _channel(self, cid: str):
        ch = self.client.get_channel(int(cid))
        return ch or await self.client.fetch_channel(int(cid))

    async def post(self, thread_id: str, text: str, files: tuple = (), embed: bool = False, ping: str = "", under: tuple = ()) -> str:
        """`files`: paths to attach. `embed`: let Discord show what a link in the text points to. `ping`: the one person a mention in the
        text may notify; everybody else's does nothing. `under`: the buttons of /mog (`buttons`)."""
        ch = await self._channel(thread_id)
        pings = discord.AllowedMentions(everyone=False, roles=False, replied_user=False, users=[discord.Object(id=int(ping))]) if ping else NO_PINGS
        msg = await ch.send(text, allowed_mentions=pings, suppress_embeds=not embed, files=[discord.File(f) for f in files], **({"view": buttons(under)} if under else {}))
        self._see_to_cards(msg, text, embed)
        return str(msg.id)

    CARD_S = 5                  # Discord usually has its own card in one or two

    def _see_to_cards(self, msg, text: str, embed: bool) -> None:
        if embed and URL.search(text):
            self.client.app.hub.spawn(self._cards(msg, text))

    async def _cards(self, msg, text: str) -> None:
        """Discord makes no card for some links: then the bot makes one."""
        app = self.client.app
        with app.chat.at_work():
            try:
                await asyncio.sleep(self.CARD_S)
                now = await msg.channel.fetch_message(msg.id)
                if now.embeds or not (cards := await app.chat.links.cards(text)):
                    return
                embeds = []
                for c in cards:
                    e = discord.Embed(title=app.privacy.redact(c["title"]), url=c["url"], color=0xE8743B)
                    if c["by"]:
                        e.set_author(name=app.privacy.redact(c["by"]))
                    if c["image"]:
                        e.set_image(url=c["image"])
                    embeds.append(e)
                await now.edit(embeds=embeds, allowed_mentions=NO_PINGS)
            except discord.NotFound:
                pass
            except Exception as e:
                log.warning("a card for a link: %s: %s", type(e).__name__, str(e)[:200])

    async def redo(self, channel_id: str, message_id: str, text: str, files: tuple | None = None, under: tuple = ()) -> None:
        """One of the bot's own (/mog) says something else now. `files`: instead of those it had; None leaves them."""
        await (await self._channel(channel_id)).get_partial_message(int(message_id)).edit(
            content=text, view=buttons(under) if under else None, allowed_mentions=NO_PINGS, **({} if files is None else {"attachments": [discord.File(f) for f in files]}))

    async def delete(self, channel_id: str, message_id: str) -> None:
        """One of the bot's own (/mog). Gone already is fine."""
        try:
            await (await self._channel(channel_id)).get_partial_message(int(message_id)).delete()
        except discord.NotFound:
            pass

    async def reply(self, channel_id: str, message_id: str, text: str, files: tuple = (), embed: bool = False) -> str:
        """In the channel, as a reply to that message (a plain message if it was deleted)."""
        ch = await self._channel(channel_id)
        ref = discord.MessageReference(message_id=int(message_id), channel_id=int(channel_id), fail_if_not_exists=False)
        msg = await ch.send(text, reference=ref, allowed_mentions=NO_PINGS, suppress_embeds=not embed, files=[discord.File(f) for f in files])
        self._see_to_cards(msg, text, embed)
        return str(msg.id)

    async def open_thread(self, channel_id: str, message_id: str, name: str) -> str:
        """A thread on that message. Discord gives it the message's id."""
        ch = await self._channel(channel_id)
        th = await ch.get_partial_message(int(message_id)).create_thread(name=name, auto_archive_duration=1440)
        return str(th.id)

    async def typing(self, channel_id: str) -> None:
        """"... is typing", for about ten seconds."""
        await (await self._channel(channel_id)).typing()

    async def recent(self, channel_id: str, before: str, n: int) -> list[Seen]:
        """The channel's last n messages before that one, oldest first. Only for LiveConfig.chat_history, which the owner turns on."""
        ch = await self._channel(channel_id)
        return [self._seen(m) async for m in ch.history(limit=n, before=discord.Object(id=int(before)))][::-1]

    async def message(self, channel_id: str, message_id: str) -> Seen | None:
        """One message as it is now, with working links to its files. None if it's gone."""
        try:
            return self._seen(await (await self._channel(channel_id)).fetch_message(int(message_id)))
        except discord.NotFound:
            return None

    def _seen(self, m: discord.Message) -> Seen:
        to = getattr(m.reference, "resolved", None) if m.reference else None
        to = to if isinstance(to, discord.Message) else None
        return Seen(str(m.id), str(m.author.id), m.author.name.lower(), m.author.display_name, m.clean_content, files_of(m),
                    self.client.user is not None and m.author.id == self.client.user.id, m.created_at.timestamp(), face(m.author), color(m.author),
                    m.author.bot, tuple(u.display_name for u in m.mentions),
                    {"who": to.author.display_name, "color": color(to.author), "text": to.clean_content[:300], "avatar": face(to.author)} if to else None)

    async def edit(self, channel_id: str, message_id: str, text: str) -> None:
        """One of the bot's own messages (the queen's progress note)."""
        await (await self._channel(channel_id)).get_partial_message(int(message_id)).edit(content=text, allowed_mentions=NO_PINGS)

    async def react(self, channel_id: str, message_id: str, emoji: str) -> None:
        ch = await self._channel(channel_id)
        try:
            await ch.get_partial_message(int(message_id)).add_reaction(emoji)
        except discord.HTTPException as e:
            log.warning("react failed: %s", e)

    async def rename(self, thread_id: str, name: str) -> None:
        """Discord allows two in ten minutes; discord.py waits out the rest by itself."""
        await (await self._channel(thread_id)).edit(name=name)


def face(u) -> str:
    if getattr(u, "display_avatar", None) is None:
        return ""
    return u.display_avatar.replace(size=128, static_format="png").url


def color(u) -> str:
    """The colour of somebody's name in this server; "" for the usual white."""
    return str(u.color) if getattr(u, "color", None) and u.color.value else ""


def files_of(message) -> tuple[Attachment, ...]:
    return tuple(Attachment(a.filename, a.url, int(a.size or 0), a.content_type or "", str(getattr(a, "id", "")))
                 for a in getattr(message, "attachments", None) or ())


def to_incoming(message: discord.Message, bot_user: discord.ClientUser) -> Incoming:
    ch = message.channel
    is_thread = isinstance(ch, discord.Thread)
    return Incoming(
        message_id=str(message.id), guild_id=str(message.guild.id) if message.guild else None,
        channel_id=str(ch.id), parent_channel_id=str(ch.parent_id) if is_thread else None, is_thread=is_thread,
        author_id=str(message.author.id), author_name=message.author.name.lower(), author_is_bot=message.author.bot,
        display_name=message.author.display_name, avatar=face(message.author),
        content=name_mentions(message.content, {str(u.id): u.name.lower() for u in message.mentions if u.id != bot_user.id}),
        mentions_bot=any(u.id == bot_user.id for u in message.mentions),
        attachments=files_of(message), reply_to=str(getattr(getattr(message, "reference", None), "message_id", None) or ""),
        mentioned=tuple((str(u.id), u.name.lower(), getattr(u, "display_name", "") or "") for u in message.mentions
                        if u.id != bot_user.id and not getattr(u, "bot", False)))


class Tree(app_commands.CommandTree):
    """Slash commands count as work, so a restart waits for them too."""

    async def _call(self, inter: discord.Interaction) -> None:
        if inter.type is discord.InteractionType.autocomplete:
            return await super()._call(inter)
        if self.client.app.hub.closing():
            await inter.response.send_message("I'm restarting right now. Try again in ten seconds.", ephemeral=True)
            return
        with self.client.app.chat.at_work():
            await super()._call(inter)


class Pick(discord.ui.DynamicItem[discord.ui.Button], template=r"mog:(?P<post>\d+):(?P<side>[ab])"):
    """A vote's button. What it's for is in its id, so it works after a restart too."""

    def __init__(self, post: int, side: str, label: str = ""):
        super().__init__(discord.ui.Button(label=label[:80] or side, style=discord.ButtonStyle.primary, custom_id=f"mog:{post}:{side}"))
        self.post, self.side = post, side

    @classmethod
    async def from_custom_id(cls, inter: discord.Interaction, item: discord.ui.Button, m):
        return cls(int(m["post"]), m["side"], item.label or "")

    async def callback(self, inter: discord.Interaction):
        mog = inter.client.app.chat.mog
        said = mog.pick(self.post, self.side, str(inter.user.id))
        if (text := mog.open_text(self.post)) and text != inter.message.content:            # one more vote: the count goes up for everybody
            await inter.response.edit_message(content=text)
            await inter.followup.send(said, ephemeral=True)
        else:
            await inter.response.send_message(said, ephemeral=True)


class NextTwo(discord.ui.DynamicItem[discord.ui.Button], template=r"mognext:(?P<title>.{1,40})"):
    def __init__(self, title: str):
        super().__init__(discord.ui.Button(label="Next two", style=discord.ButtonStyle.secondary, custom_id=f"mognext:{title}"))
        self.title = title

    @classmethod
    async def from_custom_id(cls, inter: discord.Interaction, item: discord.ui.Button, m):
        return cls(m["title"])

    async def callback(self, inter: discord.Interaction):
        with inter.client.app.chat.at_work():
            if await inter.client.ready(inter):         # what /mog vote asks for
                await inter.client.mogging(inter, inter.client.mog_vote(inter, self.title), "Here they come.")


class Board(discord.ui.DynamicItem[discord.ui.Button], template=r"mogboard:(?P<title>.{1,40})"):
    def __init__(self, title: str):
        super().__init__(discord.ui.Button(label="Full board", style=discord.ButtonStyle.secondary, custom_id=f"mogboard:{title}"))
        self.title = title

    @classmethod
    async def from_custom_id(cls, inter: discord.Interaction, item: discord.ui.Button, m):
        return cls(m["title"])

    async def callback(self, inter: discord.Interaction):
        await inter.response.send_message(inter.client.app.privacy.redact(inter.client.app.chat.mog.board(self.title))[:1900], ephemeral=True)


class Round(discord.ui.DynamicItem[discord.ui.Button], template=r"mogmore:(?P<what>again|ask):(?P<post>\d+)"):
    """Under /mog versus: the same two with other photos, or let the others decide."""

    def __init__(self, what: str, post: int):
        super().__init__(discord.ui.Button(label="Rematch" if what == "again" else "Let people vote", style=discord.ButtonStyle.secondary, custom_id=f"mogmore:{what}:{post}"))
        self.what, self.post = what, post

    @classmethod
    async def from_custom_id(cls, inter: discord.Interaction, item: discord.ui.Button, m):
        return cls(m["what"], int(m["post"]))

    async def callback(self, inter: discord.Interaction):
        with inter.client.app.chat.at_work():
            if await inter.client.ready(inter):
                await inter.client.mogging(inter, inter.client.mog_round(inter, self.what, self.post), "There you go." if self.what == "again" else "It's open.")


def buttons(under: tuple) -> discord.ui.View:
    """("pick", post, "a", name), ("next", title), ("board", title), ("again", post), ("ask", post). Everything a button needs is in its id, so all of them work after a
    restart."""
    view = discord.ui.View(timeout=None)
    for what, *x in under:
        view.add_item(Pick(*x) if what == "pick" else NextTwo(*x) if what == "next" else Board(*x) if what == "board" else Round(what, *x))
    return view


def picked_photos(sent) -> list[Attachment]:
    return list(files_of(NS(attachments=sent)))


class FaceForm(discord.ui.Modal):
    """/face learn and /face add in one form: all photos at once instead of one box each. `whose`: "" is asked for, a (key to show, member, page) is fixed."""

    def __init__(self, client, own: bool = False, member: discord.Member | None = None, page: str = "", more: bool = False, sent: list[Attachment] | None = None):
        super().__init__(title="Teach me your face" if own else "More photos" if more else "Teach me a face", timeout=900)
        self.client, self.own, self.more, self.sent, self.member, self.page = client, own, more, sent, member, page
        self.who = discord.ui.UserSelect(placeholder="Somebody in the server", required=False, min_values=0, max_values=1, default_values=[member] if member else [])
        self.named = discord.ui.TextInput(required=False, max_length=60, default=page or None, placeholder="Their name")
        self.photos = discord.ui.FileUpload(required=True, min_values=1 if more or not own else PHOTOS[0], max_values=PHOTOS[1])
        if not own and not more:
            self.add_item(discord.ui.Label(text="Who is it?", component=self.who))
            self.add_item(discord.ui.Label(text="Or somebody who isn't here but has a page", component=self.named))
        if sent is None:
            self.add_item(discord.ui.Label(text="Photos", description="Only of you, close and clear, 3 to 10. I don't keep them." if own else
                                           "Of them, close and clear: 3 to 10 the first time. The good ones are saved.", component=self.photos))

    async def on_submit(self, inter: discord.Interaction) -> None:
        with self.client.app.chat.at_work():
            await inter.response.defer(ephemeral=True, thinking=True)
            files, u = self.sent if self.sent is not None else picked_photos(self.photos.values), inter.user
            if self.own:
                await inter.followup.send(await self.client.app.chat.learn_face(str(u.id), u.name.lower(), u.display_name, files), ephemeral=True)
                return
            member, page = (self.member, self.page) if self.more else (next(iter(self.who.values), None), (self.named.value or "").strip())
            await self.client.teach(inter, files, member, page)

    async def on_error(self, inter: discord.Interaction, error: Exception) -> None:
        log.warning("/face: %s: %s", type(error).__name__, str(error)[:200])
        try:
            send = inter.followup.send if inter.response.is_done() else inter.response.send_message
            await send("That didn't work. Try again in a minute.", ephemeral=True)
        except discord.HTTPException:
            pass


class TaughtCard(discord.ui.LayoutView):
    """The private answer to /face add: what was used, what wasn't and why, and two buttons."""

    def __init__(self, client, t, files: list[Attachment], member: discord.Member | None, page: str):
        super().__init__(timeout=600)
        self.client, self.t, self.member, self.page = client, t, member, page
        good = [a for i, a in enumerate(files, 1) if i not in t.unused] if t.ok else []
        bad = [(i, a) for i, a in enumerate(files, 1) if i in t.unused]
        box = discord.ui.Container(accent_colour=discord.Colour.green() if t.ok else discord.Colour.red())
        box.add_item(discord.ui.TextDisplay(f"## {f'I know {t.called} now' if t.ok else 'That did not work'}\n{client.app.privacy.redact(t.said)}"[:3000]))
        for title, some in ((f"Used ({len(good)})", good), (f"Not used ({len(bad)}): " + "; ".join(f"photo {i}, {t.unused[i]}" for i, _ in bad), [a for _, a in bad])):
            some = [a for a in some if media_kind(a)]
            if good and title.startswith("Used") or bad and title.startswith("Not"):
                box.add_item(discord.ui.TextDisplay(f"**{title}**"[:900]))
            if some:
                box.add_item(discord.ui.MediaGallery(*[discord.MediaGalleryItem(a.url) for a in some[:10]]))
        if t.key:
            row = discord.ui.ActionRow()
            more = discord.ui.Button(label="Add more photos", style=discord.ButtonStyle.secondary)
            more.callback = self.more
            row.add_item(more)
            if t.ok:
                undo = discord.ui.Button(label="Undo", style=discord.ButtonStyle.danger)
                undo.callback = self.undo
                row.add_item(undo)
            box.add_item(row)
        self.add_item(box)

    async def more(self, inter: discord.Interaction) -> None:
        await inter.response.send_modal(FaceForm(self.client, member=self.member, page=self.page, more=True))

    async def undo(self, inter: discord.Interaction) -> None:
        with self.client.app.chat.at_work():
            await inter.response.defer()
            self.stop()
            said = await self.client.app.chat.undo_face(str(inter.user.id), self.t)
            done = discord.ui.LayoutView()
            done.add_item(discord.ui.Container(discord.ui.TextDisplay(self.client.app.privacy.redact(said))))
            await inter.edit_original_response(view=done)


def media_kind(a: Attachment) -> bool:
    return (a.content_type or "").startswith("image/")


class NamesOff(discord.ui.View):
    """Under the private answer to /face unlearn, once: the name off the photos that have it because of the face."""

    def __init__(self, chat, user_id: str):
        super().__init__(timeout=600)
        self.chat, self.user_id = chat, user_id

    @discord.ui.button(label="Take my name off those too", style=discord.ButtonStyle.secondary)
    async def off(self, inter: discord.Interaction, button: discord.ui.Button):
        with self.chat.at_work():
            await inter.response.edit_message(view=None)
            self.stop()
            await inter.followup.send(await self.chat.names_off(self.user_id), ephemeral=True)


class FoxClient(discord.Client):
    def __init__(self, app):
        intents = discord.Intents.none()
        intents.guilds = True
        intents.guild_messages = True
        # Message Content intent ON: follow-ups in the bot's own threads need no tag, and Discord
        # withholds untagged text without it. decide() drops every other untagged message before it's stored.
        intents.message_content = True
        super().__init__(intents=intents, allowed_mentions=NO_PINGS)
        self.app = app
        self.tree = Tree(self)
        self._register_commands()

    async def setup_hook(self) -> None:
        self.add_dynamic_items(Pick, NextTwo, Board, Round)
        cfg = self.app.config.get()
        if cfg.guild_id:
            g = discord.Object(id=int(cfg.guild_id))
            self.tree.copy_global_to(guild=g)
            try:
                await self.tree.sync(guild=g)
            except discord.HTTPException as e:   # e.g. invited without the applications.commands scope
                log.warning("couldn't register the /foxbot commands (%s); messages, reactions and the admin "
                            "page still work. Re-invite with scopes bot + applications.commands to get them.",
                            type(e).__name__)

    async def on_ready(self) -> None:
        log.info("logged in as %s", self.user)
        pass          # app.start() recovers; this fires again on every reconnect

    async def on_message(self, message: discord.Message) -> None:
        if self.user is None or message.author.id == self.user.id:
            return
        cfg = self.app.config.get()
        m = to_incoming(message, self.user)
        thread = self.app.db.thread(m.channel_id) if m.is_thread else None
        known, general = thread is not None, thread is not None and bool(thread["court"])
        d = decide(cfg, m, known, general)
        if not d.accept:
            if text := overheard(cfg, m, known):
                await self.app.chat.overheard(m.channel_id, m.message_id, text)
                return
            if d.reason not in ("bot author", "no mention", "other channel", "other server", "thread the bot didn't start"):
                self.app.db.audit("ignored", m.author_id, reason=d.reason, user=m.author_name, message=m.message_id)
            return
        # In the bot's own threads people talk with the queen about the work in it. Anywhere else the chat part answers; a thread is made
        # only for work.
        if general:
            await self.app.court.handle(m, m.channel_id, d.text or "(only what is attached)")
        elif not known and self.app.chat.on():
            await self.app.chat.handle(m, d)

    # ------------------------------------------------------------------ slash commands
    def _asks(self, inter: discord.Interaction, text: str, message_id: str) -> Incoming:
        """A slash command as the message it stands for."""
        ch, u = inter.channel, inter.user
        is_thread = isinstance(ch, discord.Thread)
        return Incoming(message_id, str(inter.guild_id) if inter.guild_id else None, str(inter.channel_id), str(ch.parent_id) if is_thread else None, is_thread,
                        str(u.id), u.name.lower(), u.bot, text, True, display_name=u.display_name, avatar=face(u))

    async def may_chat(self, inter: discord.Interaction) -> bool:
        row = self.app.db.thread(str(inter.channel_id))
        if decide(self.app.config.get(), self._asks(inter, "face", "0"), row is not None, row is not None and bool(row["court"])).accept:
            return True
        await inter.response.send_message("I can't do that here.", ephemeral=True)
        return False

    async def ready(self, inter: discord.Interaction) -> bool:
        """Everything but leaving needs the switch, and a place where the bot may talk."""
        if not await self.may_chat(inter):
            return False
        if not self.app.config.get().faces or self.app.hub.paused:
            await inter.response.send_message("That's switched off right now.", ephemeral=True)
            return False
        await inter.response.defer(ephemeral=True, thinking=True)
        return True

    async def teach(self, inter: discord.Interaction, files: list[Attachment], member, page: str) -> None:
        """/face add, after its form."""
        if member is not None and (member.bot or not isinstance(member, discord.Member)):
            await inter.followup.send("That's not a person in this server. If they have a page, write their name instead.", ephemeral=True)
            return
        who = (str(member.id), member.name.lower(), member.display_name) if member is not None else None
        t = await self.app.chat.add_face(str(inter.user.id), files, who, page, inter.user.name.lower())
        if not t.key:
            await inter.followup.send(t.said[:1900], ephemeral=True)
            return
        await inter.followup.send(view=TaughtCard(self, t, files, member, page), ephemeral=True)
        if t.ok and who and t.was is None:          # in the channel, so they know how to get out of it; once, not for every photo more
            try:
                await self.app.hub.send_channel(str(inter.channel_id), f"I know <@{who[0]}>'s face now, so I recognise them in photos here. Don't want that? /face unlearn")
            except Exception as e:
                log.warning("saying that a face was added: %s", type(e).__name__)

    async def owner_only(self, inter: discord.Interaction) -> bool:
        if str(inter.user.id) in self.app.config.get().owner_ids:
            return True
        await inter.response.send_message("Only the owner can do that.", ephemeral=True)
        return False

    async def mog_round(self, inter: discord.Interaction, what: str, post: int) -> None:
        """The buttons under /mog versus."""
        chat = self.app.chat
        row, used = chat.mog.shown_post(post), chat.mog.used(post)
        if not self.app.db.hit(f"mog-round:{post}", 60, 5):
            raise FaceProblem("Give it a minute.")
        two = []
        for side in ("a", "b"):
            if not row[side].isdigit():
                two.append(await chat.mog_page(row[side].removeprefix("page-"), [], used[side]))
                continue
            try:
                two.append(await inter.guild.fetch_member(int(row[side])))
            except discord.NotFound:
                raise FaceProblem("One of them isn't in this server any more.") from None
        if what == "ask":
            await self.mog_vote(inter, "hottest", one=two[0], other=two[1])
        else:
            await chat.mog.again(post, *[x if isinstance(x, Person) else await self.mogger(x, used=used[side]) for side, x in zip("ab", two)])

    async def mogger(self, u, given: list = [], used: list[str] = []) -> Person:
        """Somebody picked in /mog: only who is in this server and no bot."""
        if not isinstance(u, discord.Member) or u.bot:
            raise FaceProblem("Pick people who are in this server.")
        try:
            avatar = b"" if given else await u.display_avatar.replace(size=512, static_format="png").read()
        except discord.DiscordException:
            avatar = b""
        return await self.app.chat.mog_person(str(u.id), u.display_name, given, avatar, used)

    async def mog_vote(self, inter: discord.Interaction, title: str, minutes: int = 10, one=None, other=None, left: list = [], right: list = []) -> None:
        """Between people of this server, also when pictures are attached: nobody here can know who a stranger in a picture is, or how old."""
        if left and one is None or right and other is None:
            raise FaceProblem("For a vote, say who is in the picture. With just pictures, use /mog versus.")
        mog, channel, picked = self.app.chat.mog, str(inter.channel_id), [x for x in (one, other) if x is not None]
        mog.open_here(channel)
        here, pool = {str(u.id): u for u in picked}, [str(u.id) for u in picked] + self.app.chat.mog_people()
        if len(picked) < 2:
            while True:
                pair = mog.next_two(title, pool, str(picked[0].id) if picked else "")
                for i in pair:
                    if i not in here:
                        try:
                            here[i] = await inter.guild.fetch_member(int(i))
                        except discord.NotFound:            # they left the server
                            pool = [x for x in pool if x != i]
                if all(i in here for i in pair):
                    picked = [here[i] for i in pair]
                    break
        given = {x.id: p for x, p in ((one, left), (other, right)) if x is not None}
        await mog.vote(channel, title, *[await self.mogger(x, given.get(x.id, [])) for x in picked], minutes)

    async def mogging(self, inter: discord.Interaction, work, done: str = "") -> None:
        """Does it, and says privately how it went."""
        try:
            said = await work
        except FaceProblem as e:
            said = str(e)
        except Exception as e:
            log.warning("/mog: %s: %s", type(e).__name__, str(e)[:200])
            said = "That didn't work. Try again in a minute."
        await inter.followup.send((said or done)[:1900], ephemeral=True)

    def _register_commands(self) -> None:
        group = app_commands.Group(name="foxbot", description="Bot controls")

        @group.command(name="status", description="Running or paused, the chat, the queen's work")
        async def status(inter: discord.Interaction):
            if await self.owner_only(inter):
                await inter.response.send_message(self.app.status_text()[:1900], ephemeral=True)

        @group.command(name="stop", description="Kill switch: the chat stops answering and the queen stops at her next step")
        async def stop(inter: discord.Interaction):
            if await self.owner_only(inter):
                await self.app.hub.set_paused(True, f"discord:{inter.user.id}")
                await inter.response.send_message("Paused.", ephemeral=True)

        @group.command(name="start", description="Resume after a stop")
        async def start(inter: discord.Interaction):
            if await self.owner_only(inter):
                await inter.response.send_message("Running again.", ephemeral=True)
                await self.app.hub.set_paused(False, f"discord:{inter.user.id}")

        self.tree.add_command(group)

        @self.tree.command(name="work", description="Have something looked into, worked out or made. It gets its own thread")
        @app_commands.describe(what="What you need")
        async def work(inter: discord.Interaction, what: str):
            row = self.app.db.thread(str(inter.channel_id))
            general = row is not None and bool(row["court"])
            d = decide(self.app.config.get(), self._asks(inter, what, "0"), row is not None, general)
            if not d.accept or not self.app.chat.on():
                await inter.response.send_message("I can't do that here.", ephemeral=True)
                return
            await inter.response.send_message(f"🛠️ {inter.user.display_name}: {what[:1800]}", allowed_mentions=NO_PINGS)
            m = self._asks(inter, what, str((await inter.original_response()).id))
            await self.app.court.begin(m, " ".join(what.split())[:60], what) if not general else await self.app.court.handle(m, m.channel_id, what)

        @self.tree.command(name="clear", description="Fresh start in this channel: only what's on the pages, nothing from the talk before")
        async def clear(inter: discord.Interaction):
            cfg, row = self.app.config.get(), self.app.db.thread(str(inter.channel_id))
            no = "" if str(inter.guild_id) == cfg.guild_id and is_allowed(cfg, str(inter.user.id), inter.user.name) else "Only people on the list can do that."
            if no or not self.app.chat.on():
                await inter.response.send_message(no or "The chat is off.", ephemeral=True)
                return
            await inter.response.defer(thinking=True)           # reading the knowledge base can take longer than Discord waits
            who = str(inter.user.id)
            await inter.followup.send(self.app.court.clear(str(inter.channel_id)) if row is not None else await self.app.chat.clear(str(inter.channel_id), who))

        @self.tree.command(name="stop", description="Stop the work going on in this thread")
        async def stop_work(inter: discord.Interaction):
            owner = str(inter.user.id) in self.app.config.get().owner_ids
            await inter.response.send_message(await self.app.court.stop(str(inter.channel_id), str(inter.user.id), owner))

        faces = app_commands.Group(name="face", description="Who I recognise in photos")

        def photos(*ps) -> list:
            return list(files_of(NS(attachments=[p for p in ps if p is not None])))

        async def open_form(inter: discord.Interaction, **k) -> None:
            """The form has to be the first answer, so what would refuse it later is said here already."""
            if not await self.may_chat(inter):
                return
            if not self.app.config.get().faces:
                await inter.response.send_message("Recognising faces is switched off right now.", ephemeral=True)
                return
            await inter.response.send_modal(FaceForm(self, **k))

        @faces.command(name="learn", description="Learn my face, from 3 to 10 photos with only me in them. I don't keep the photos")
        async def learn(inter: discord.Interaction):            # whose face it is: whoever typed this
            await open_form(inter, own=True)

        async def pages(inter: discord.Interaction, typed: str) -> list[app_commands.Choice[str]]:
            if str(inter.user.id) not in self.app.config.get().owner_ids:
                return []
            return [app_commands.Choice(name=n, value=p) for n, p in self.app.chat.face_pages(typed)]

        @faces.command(name="add", description="Learn a friend's face: opens a form for who it is and 3 to 10 photos")
        @app_commands.describe(friend="Somebody in the server (or pick them in the form)", page="Or somebody who isn't, but has a page")
        @app_commands.autocomplete(page=pages)
        async def add(inter: discord.Interaction, friend: discord.Member | None = None, page: str = ""):
            if await self.owner_only(inter):
                await open_form(inter, member=friend, page=page)

        @self.tree.context_menu(name="Teach face")
        @app_commands.default_permissions(manage_guild=True)
        async def teach_person(inter: discord.Interaction, person: discord.Member):          # right-click on somebody, Apps
            if await self.owner_only(inter):
                await open_form(inter, member=person)

        @self.tree.context_menu(name="This is...")
        @app_commands.default_permissions(manage_guild=True)
        async def teach_message(inter: discord.Interaction, message: discord.Message):       # right-click on a message with photos, Apps
            if not await self.owner_only(inter):
                return
            sent = [a for a in files_of(message) if media_kind(a)][:PHOTOS[1]]
            if not sent:
                await inter.response.send_message("There are no photos in that message.", ephemeral=True)
                return
            await open_form(inter, sent=sent)

        @faces.command(name="unlearn", description="Unlearn my face: deletes what you know about it, and nobody else can add it again")
        @app_commands.describe(names_too="Also take my name off the saved photos where you put it by my face")
        async def unlearn(inter: discord.Interaction, names_too: bool = False):      # anywhere, always
            await inter.response.defer(ephemeral=True, thinking=True)
            uid = str(inter.user.id)
            said = await self.app.chat.forget_face(uid, names_too, username=inter.user.name.lower())
            more = {} if names_too or not self.app.chat.album.by_face(uid) else {"view": NamesOff(self.app.chat, uid)}
            await inter.followup.send(said, ephemeral=True, **more)

        @faces.command(name="remove", description="Delete somebody's face data, e.g. when the photos weren't of them")
        @app_commands.describe(person="Whose", page="Or somebody who isn't in the server, but has a page",
                               names_too="Also take the name off the saved photos where it was put by that face")
        @app_commands.autocomplete(page=pages)
        async def remove(inter: discord.Interaction, person: discord.User | None = None, page: str = "", names_too: bool = True):
            if await self.owner_only(inter):
                await inter.response.defer(ephemeral=True, thinking=True)
                key = str(person.id) if person is not None else self.app.chat.page_face(page, typed=True)[0]
                await inter.followup.send(await self.app.chat.forget_face(key, names_too, by=str(inter.user.id)) if key else "Pick somebody: a person, or a page from the list.",
                                          ephemeral=True)

        @faces.command(name="status", description="Do you know my face?")
        async def face_status(inter: discord.Interaction):
            await inter.response.send_message(self.app.chat.face_status(str(inter.user.id)), ephemeral=True)

        self.tree.add_command(faces)

        mog = app_commands.Group(name="mog", description="Who mogs whom, measured, and votes. Anybody in the server, whenever you like")
        chat = self.app.chat

        async def titles(inter: discord.Interaction, typed: str) -> list[app_commands.Choice[str]]:
            return [app_commands.Choice(name=t, value=t) for t in chat.mog.titles(typed)]

        async def with_page(inter: discord.Interaction, typed: str) -> list[app_commands.Choice[str]]:
            return [app_commands.Choice(name=n, value=p) for n, p in chat.face_pages(typed)]

        @mog.command(name="versus", description="Two faces measured against each other: people, pictures, or one of each")
        @app_commands.describe(one="Who. Without a picture I take their best of 5 random saved ones", other="Against whom", page1="Or the first one by their page, if they aren't in the server",
                               page2="Or the other one by their page", picture1="A picture of the first one, or of anybody", picture2="A picture of the other one, or of anybody")
        @app_commands.autocomplete(page1=with_page, page2=with_page)
        async def versus(inter: discord.Interaction, one: discord.User | None = None, other: discord.User | None = None, page1: str = "", page2: str = "",
                         picture1: discord.Attachment | None = None, picture2: discord.Attachment | None = None):
            async def side(who, page: str, picture, name: str) -> Person:
                if who is not None and page:
                    raise FaceProblem("Pick one for each side: somebody in the server, or a page.")
                if who is not None:
                    return await self.mogger(who, photos(picture))
                if page:
                    return await chat.mog_page(page, photos(picture))
                if picture is None:
                    raise FaceProblem("I need two: pick people or pages, attach pictures, or one of each.")
                return await chat.mog_picture(photos(picture), name)

            async def go() -> None:
                await chat.mog.versus(str(inter.channel_id), await side(one, page1, picture1, "left"), await side(other, page2, picture2, "right"))
            if await self.ready(inter):
                await self.mogging(inter, go(), "There you go.")

        @mog.command(name="vote", description="Two people, everybody taps one")
        @app_commands.describe(title="Who's the ...? hottest, best smile, most likely to be a villain", minutes="How long it's open (10 if you don't say)",
                               one="Who (empty: I pick two)", other="Against whom", picture1="A picture of the first one, if you want to choose it", picture2="... and of the other one")
        @app_commands.autocomplete(title=titles)
        async def vote(inter: discord.Interaction, title: str = "hottest", minutes: app_commands.Range[int, 1, 1440] = 10, one: discord.User | None = None,
                       other: discord.User | None = None, picture1: discord.Attachment | None = None, picture2: discord.Attachment | None = None):
            if await self.ready(inter):
                await self.mogging(inter, self.mog_vote(inter, title, minutes, one, other, photos(picture1), photos(picture2)), "It's open.")

        @mog.command(name="board", description="Who's ahead")
        @app_commands.autocomplete(title=titles)
        async def board(inter: discord.Interaction, title: str = "hottest"):
            if await self.ready(inter):
                await inter.followup.send(self.app.privacy.redact(chat.mog.board(title))[:1900], ephemeral=True)

        @mog.command(name="finish", description="Crown the winner of a title and wipe its board")
        @app_commands.autocomplete(title=titles)
        async def finish(inter: discord.Interaction, title: str = "hottest"):
            async def crown() -> None:
                await self.app.hub.send_channel(str(inter.channel_id), self.app.privacy.redact(await chat.mog.finish(title)))
            if await self.owner_only(inter) and await self.ready(inter):
                await self.mogging(inter, crown(), "Crowned.")

        @mog.command(name="formula", description="What counts in /mog versus. Changing it: owner only")
        @app_commands.describe(new="golden ratio, gigachad, or how much each ratio counts: thirds 3, eye spacing 1")
        async def formula(inter: discord.Interaction, new: str = ""):
            async def change() -> str:
                return chat.mog.set_formula(new)
            if new and not await self.owner_only(inter):
                return
            if await self.ready(inter):
                await self.mogging(inter, change()) if new else await inter.followup.send(f"It's made up: {said_formula(chat.mog.formula())}.", ephemeral=True)

        self.tree.add_command(mog)

        @self.tree.context_menu(name="Mog")
        async def mog_me(inter: discord.Interaction, person: discord.Member):        # right-click on somebody, Apps: against whoever clicked
            async def go() -> None:
                await chat.mog.versus(str(inter.channel_id), await self.mogger(inter.user), await self.mogger(person))
            if await self.ready(inter):
                await self.mogging(inter, go(), "There you go.")

        @self.tree.command(name="cost", description="What the bot has cost so far")
        async def cost(inter: discord.Interaction):         # for everybody: it was under every message before
            await inter.response.send_message(self.app.cost_text())
