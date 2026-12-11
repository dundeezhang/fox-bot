"""The admin page's sign-in flow."""
import asyncio
import json
import re
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from aiohttp.test_utils import TestClient, TestServer

from foxbot import totp
from foxbot.admin import COOKIE, make_web_app
from foxbot.app import App

from helpers import FRIEND, OWNER, FakeChat, base_cfg, test_env
from bed import THREAD, Bed



class Admin(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        asyncio.get_running_loop().slow_callback_duration = 5
        self.tmp = Path(tempfile.mkdtemp())
        self.app = App(test_env(self.tmp / "s"), FakeChat())
        self.app.config.update(base_cfg())
        self.client = TestClient(TestServer(make_web_app(self.app)))
        await self.client.start_server()
        self.mails = []
        p = mock.patch("foxbot.mail.send", side_effect=lambda env, to, subj, body: self.mails.append((to, body)))
        p.start()
        self.addCleanup(p.stop)
        self.https = {"X-Forwarded-Proto": "https", "X-Forwarded-For": "203.0.113.5"}

    async def asyncTearDown(self):
        await self.client.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    # The test server is plain HTTP behind a pretend proxy, so the client won't replay Secure cookies itself;
    # carry the session cookie by hand and keep the raw Set-Cookie header to check its flags.
    cookie = None
    set_cookie = ""

    def _headers(self):
        return {**self.https, **({"Cookie": f"{COOKIE}={self.cookie}"} if self.cookie else {})}

    def _keep(self, r):
        sc = r.headers.get("Set-Cookie", "")
        if sc.startswith(COOKIE + "="):
            self.set_cookie = sc
            v = sc.split(";", 1)[0].split("=", 1)[1].strip('"')
            self.cookie = v or None
        return r

    async def post(self, path, data, **kw):
        return self._keep(await self.client.post(path, data=data, headers=self._headers(), allow_redirects=False, **kw))

    async def get(self, path):
        return self._keep(await self.client.get(path, headers=self._headers(), allow_redirects=False))

    def code(self):
        return totp.code_at(self.app.env.totp_secret, int(time.time() // 30))

    async def sign_in(self):
        await self.post("/login", {"email": "Owner@Example.com"})
        token = re.search(r"/auth\?t=(\S+)", self.mails[-1][1]).group(1)
        r = await self.post("/auth", {"t": token})
        self.assertEqual(r.status, 303)
        page = await (await self.get("/2fa")).text()
        csrf = re.search(r'name="csrf" value="([^"]+)"', page).group(1)
        r = await self.post("/2fa", {"csrf": csrf, "code": self.code()})
        self.assertEqual(r.status, 303, await r.text())
        return token

    async def test_plain_http_refused(self):
        r = await self.client.get("/login")
        self.assertEqual(r.status, 400)
        # a forwarded-proto header from an untrusted peer doesn't count either
        self.app.env = self.app.env.__class__(**{**self.app.env.__dict__, "trusted_proxies": ("10.9.9.9",)})
        r = await self.client.get("/login", headers={"X-Forwarded-Proto": "https"})
        self.assertEqual(r.status, 400)

    async def test_full_sign_in_and_settings(self):
        r = await self.get("/")
        self.assertEqual(r.headers["Location"], "/login")
        token = await self.sign_in()
        for flag in ("Secure", "HttpOnly", "SameSite=Strict", "Path=/"):
            self.assertIn(flag, self.set_cookie)
        self.assertNotIn("Domain", self.set_cookie)
        page = await (await self.get("/")).text()
        self.assertIn("Kill switch", page)
        self.assertIn("default-src 'none'", (await self.get("/")).headers["Content-Security-Policy"])
        csrf = re.search(r'name="csrf" value="([^"]+)"', page).group(1)

        epoch = re.search(r'name="page" value="([^"]+)"', page).group(1)
        form = {"csrf": csrf, "page": epoch, "work_model": "claude-sonnet-5-5", "timezone": "Europe/Berlin",
                "all_channels": "every channel it can see", "open_channel_ids": "300000000000000077", "chat": "on", "chat_model": "claude-haiku-5-5", "chat_everyone": "everybody in the channels", "chat_history": "20",
                "chat_daily_usd": "2.5", "work_daily_usd": "15", "knowledge_repo": "me/friends",
                "guild_id": base_cfg().guild_id, "channel_ids": base_cfg().channel_ids[0],
                "owner_ids": OWNER, "allow_ids": f"{FRIEND}\n100000000000000009", "allow_usernames": "@Pal"}
        r = await self.post("/settings", form)
        self.assertEqual(r.status, 303, await r.text())
        cfg = self.app.config.get()
        self.assertEqual((cfg.work_model, cfg.timezone, cfg.allow_usernames), ("claude-sonnet-5-5", "Europe/Berlin", ["pal"]))
        self.assertEqual(cfg.work_daily_usd, 15)
        self.assertEqual((cfg.all_channels, cfg.open_channel_ids), (True, ["300000000000000077"]))
        self.assertEqual((cfg.chat, cfg.chat_model, cfg.chat_everyone, cfg.chat_history, cfg.chat_daily_usd, cfg.knowledge_repo),
                         (True, "claude-haiku-5-5", True, 20, 2.5, "me/friends"))
        for bad in ({"chat_model": "gpt"}, {"chat_history": "999"}, {"knowledge_repo": "not a repo"}, {"timezone": "Mars/Base"}, {"chat_daily_usd": "x"}):
            self.assertEqual((await self.post("/settings", {**form, **bad})).status, 400, bad)
        # missing CSRF token: refused
        r = await self.post("/settings", {**form, "csrf": "nope", "chat_model": "claude-opus-5-5"})
        self.assertEqual(r.status, 403)
        # invalid value: refused, config unchanged
        r = await self.post("/settings", {**form, "owner_ids": "not-an-id"})
        self.assertEqual(r.status, 400)
        self.assertEqual((self.app.config.get().owner_ids, self.app.config.get().chat_model), ([OWNER], "claude-haiku-5-5"))
        # kill switch
        r = await self.post("/pause", {"csrf": csrf, "paused": "1"})
        self.assertTrue(self.app.config.get().paused)
        # the magic link can't be used twice
        self.cookie = None
        r = await self.post("/auth", {"t": token})
        self.assertEqual(r.status, 400)

    async def test_wrong_email_sends_nothing_same_answer(self):
        r1 = await (await self.post("/login", {"email": "attacker@example.com"})).text()
        self.assertEqual(self.mails, [])
        r2 = await (await self.post("/login", {"email": "owner@example.com"})).text()
        self.assertEqual(len(self.mails), 1)
        self.assertEqual(r1, r2)

    async def test_get_does_not_consume_link_and_expired_link_fails(self):
        await self.post("/login", {"email": "owner@example.com"})
        token = re.search(r"/auth\?t=(\S+)", self.mails[-1][1]).group(1)
        await self.get(f"/auth?t={token}")        # e.g. a mail scanner fetching the link
        self.app.db.x("UPDATE magic_links SET expires=?", (time.time() - 1,))
        r = await self.post("/auth", {"t": token})
        self.assertEqual(r.status, 400)

    async def test_totp_lockout_and_replay(self):
        await self.post("/login", {"email": "owner@example.com"})
        token = re.search(r"/auth\?t=(\S+)", self.mails[-1][1]).group(1)
        await self.post("/auth", {"t": token})
        csrf = re.search(r'name="csrf" value="([^"]+)"', await (await self.get("/2fa")).text()).group(1)
        for i in range(5):
            r = await self.post("/2fa", {"csrf": csrf, "code": "000000"})
        self.assertEqual(r.status, 429)
        r = await self.post("/2fa", {"csrf": csrf, "code": self.code()})   # session is gone after lockout
        self.assertEqual(r.status, 303)
        self.assertEqual(r.headers["Location"], "/login")
        # a code that was already used can't sign in again
        await self.sign_in()
        self.cookie = None
        self.mails.clear()
        await self.post("/login", {"email": "owner@example.com"})
        token = re.search(r"/auth\?t=(\S+)", self.mails[-1][1]).group(1)
        await self.post("/auth", {"t": token})
        csrf = re.search(r'name="csrf" value="([^"]+)"', await (await self.get("/2fa")).text()).group(1)
        r = await self.post("/2fa", {"csrf": csrf, "code": self.code()})
        self.assertEqual(r.status, 401)

    async def test_link_rate_limit(self):
        for _ in range(5):
            await self.post("/login", {"email": "owner@example.com"})
        r = await self.post("/login", {"email": "owner@example.com"})
        self.assertEqual(r.status, 429)
        self.assertEqual(len(self.mails), 5)


if __name__ == "__main__":
    unittest.main()
