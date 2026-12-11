"""A card of the bot's own under a link that Discord shows none for (foxbot/links.py, discord_app.py). Nothing here asks a real site."""
import asyncio
import json
from types import SimpleNamespace as NS
from unittest import mock

import discord

from foxbot import links
from foxbot.discord_app import DiscordChat

from helpers import OWNER
from test_chat import ChatBed, says

VIDEO = "https://www.youtube.com/watch?v=dQw4w9WgXcQ&list=PL-n4&index=11"


class Cards(ChatBed):
    """Links Discord shows no card for get one of the bot's own."""
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.asked, self.answer = [], {"title": "the arr  arr arr", "author_name": "Somebody", "thumbnail_url": "https://i.ytimg.com/vi/x/hqdefault.jpg"}

        async def get(url, params):
            self.asked.append((url, params["url"]))
            return json.dumps(self.answer).encode()
        self.get = get
        self.edits, self.embeds, self.sent = [], [], []

        async def edit(**k):
            self.edits.append(k)

        async def fetch(mid):
            return NS(embeds=self.embeds, edit=edit)

        async def send(text, **k):
            self.sent.append((text, k))
            return NS(id=5, channel=channel)
        channel = NS(send=send, fetch_message=fetch)
        self.discord = DiscordChat(NS(get_channel=lambda i: channel, app=self.app))
        for p in (mock.patch.object(DiscordChat, "CARD_S", 0), mock.patch.object(links, "_get", get), mock.patch.object(links.Links.cards, "__defaults__", (get,))):
            p.start()
            self.addCleanup(p.stop)

    async def post(self, text, **k):
        self.edits.clear()
        await self.discord.reply("1", "2", text, **{"embed": True, **k})
        while self.app.hub._tasks:
            await asyncio.sleep(0.01)
        return [e for k in self.edits for e in k["embeds"]]

    async def test_a_video_gets_a_card_only_if_discord_made_none(self):
        (card,) = await self.post(f"here\n{VIDEO}")
        self.assertEqual((card.title, card.url, card.author.name, card.image.url), ("the arr arr arr", VIDEO, "Somebody", "https://i.ytimg.com/vi/x/hqdefault.jpg"))
        self.assertEqual(self.asked, [("https://www.youtube.com/oembed", "https://www.youtube.com/watch?v=dQw4w9WgXcQ")])
        self.assertEqual(self.app.chat.answering, 0)
        self.embeds = [object()]
        self.assertEqual(await self.post(VIDEO), [])
        self.embeds = []
        self.assertEqual((await self.post("no link"), await self.post(VIDEO, embed=False)), ([], []))

    async def test_other_links_are_never_opened_but_have_the_name_the_group_gave_them(self):
        await self.hear("save it", OWNER, "owner", says("", ("save_link", {"url": "https://blog.example.com/a", "title": "The banana incident", "what": "x", "people": "", "tags": ""})), says("ok"))
        (card,) = await self.post("https://blog.example.com/a")
        self.assertEqual((card.title, card.author.name, card.image.url), ("The banana incident", None, None))
        for url in ("http://127.0.0.1:8787/admin", "http://169.254.169.254/latest", "https://youtube.com.evil.example/watch?v=1", "https://nobody.example/x"):
            self.assertEqual(await self.post(url), [], url)
        self.assertEqual(self.asked, [])

    async def test_what_a_site_says_is_only_text_and_a_picture(self):
        self.answer = {"title": "x" * 900, "author_name": "y" * 900, "thumbnail_url": "http://10.0.0.1/a.png"}
        (card,) = await self.post(VIDEO)
        self.assertEqual((len(card.title), len(card.author.name), card.image.url), (250, 250, None))
        self.answer = ["no"]
        with self.assertLogs("foxbot", "WARNING"):
            self.assertEqual(await self.post(VIDEO), [])

    async def test_a_message_that_is_gone_is_fine(self):
        async def gone(mid):
            raise discord.NotFound(NS(status=404, reason=""), "gone")
        self.discord.client.get_channel(1).fetch_message = gone
        self.assertEqual(await self.post(VIDEO), [])
