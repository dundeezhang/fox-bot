"""The env file, platform defaults, and local admin sign-in."""
import json
import os
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from aiohttp.test_utils import TestClient, TestServer

from foxbot import gitops, settings
from foxbot.__main__ import _write_env_value
from foxbot.admin import LOCAL_COOKIE, make_web_app
from foxbot.app import App
from foxbot.gitops import GitError
from foxbot.settings import Env, EnvFileError, RepoConfig, load_env_file
from foxbot.trees import Trees

from helpers import FRIEND, OWNER, FakeChat, base_cfg, git, make_origin, test_env

SECRETS = {"FOXBOT_GITHUB_TOKEN": "ghp_" + "g" * 36, "FOXBOT_DISCORD_TOKEN": "discord-secret-value-123",
           "FOXBOT_SESSION_SECRET": "s" * 40, "GH_TOKEN": "gho_" + "h" * 36, "GITHUB_TOKEN": "ghs_" + "x" * 36,
           "FOXBOT_SMTP_PASSWORD": "smtp-secret-123", "OPENAI_API_KEY": "sk-openai-xyz-1234567890"}


class EnvFile(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def write(self, text, mode=0o600):
        p = self.tmp / "foxbot.env"
        p.write_text(text)
        os.chmod(p, mode)
        return p

    def test_parses_without_a_shell(self):
        p = self.write("# comment\n\nA_B=1\nQUOTED=\"two words\"\nX=$(rm -rf /)\nEMPTY=\n")
        self.assertEqual(load_env_file(p), {"A_B": "1", "QUOTED": "two words", "X": "$(rm -rf /)", "EMPTY": ""})

    def test_refuses_readable_by_others_and_bad_lines(self):
        with self.assertRaises(EnvFileError):
            load_env_file(self.write("A=1\n", 0o640))
        with self.assertRaises(EnvFileError):
            load_env_file(self.write("export A=1\n"))
        with self.assertRaises(EnvFileError):
            load_env_file(self.tmp / "missing.env")

    def test_apply_sets_environ(self):
        p = self.write("FOXBOT_TEST_VALUE=hello\n")
        with mock.patch.dict(os.environ, {"FOXBOT_ENV_FILE": str(p)}):
            self.assertEqual(settings.apply_env_file(), p)
            self.assertEqual(os.environ["FOXBOT_TEST_VALUE"], "hello")

    def test_totp_write_keeps_mode_and_refuses_overwrite(self):
        p = self.write("FOXBOT_TOTP_SECRET=\nOTHER=1\n")
        self.assertTrue(_write_env_value(p, "FOXBOT_TOTP_SECRET", "ABC", force=False))
        self.assertFalse(_write_env_value(p, "FOXBOT_TOTP_SECRET", "DEF", force=False))
        self.assertEqual(load_env_file(p), {"FOXBOT_TOTP_SECRET": "ABC", "OTHER": "1"})
        self.assertEqual(stat.S_IMODE(p.stat().st_mode), 0o600)


class Defaults(unittest.TestCase):
    def test_mac_defaults(self):
        with mock.patch.object(settings, "IS_MAC", True), mock.patch.dict(os.environ, {}, clear=True):
            env = Env.from_environ(require_secrets=False)
        self.assertEqual(env.state_dir, Path.home() / "Library" / "Application Support" / "foxbot")
        self.assertEqual((env.admin_auth, env.service_manager, env.admin_bind), ("local", "launchd", "127.0.0.1"))
        with mock.patch.object(settings, "IS_MAC", True):
            self.assertEqual(env.problems(), [])
            self.assertTrue(replace(env, admin_bind="0.0.0.0").problems())
            self.assertTrue(replace(env, admin_bind="0.0.0.0", admin_auth="email",
                                    admin_url="https://x.example").problems())

    def test_linux_defaults(self):
        with mock.patch.object(settings, "IS_MAC", False), mock.patch.dict(os.environ, {}, clear=True):
            env = Env.from_environ(require_secrets=False)
            self.assertEqual((env.state_dir, env.admin_auth, env.service_manager),
                             (Path("/var/lib/foxbot"), "email", "systemd"))
            self.assertTrue(env.problems())                       # email sign-in needs an https URL
            self.assertEqual(replace(env, admin_url="https://foxbot.example", admin_bind="0.0.0.0").problems(), [])
            self.assertTrue(replace(env, admin_auth="local", admin_bind="0.0.0.0").problems())

class Restart(unittest.TestCase):
    def test_refuses_public_bind_for_local_sign_in(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        with self.assertRaises(SystemExit):
            App(replace(test_env(tmp / "s"), admin_auth="local", admin_bind="0.0.0.0"), FakeChat())


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class LocalAdmin(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.port = free_port()
        env = replace(test_env(self.tmp / "s"), admin_auth="local", admin_port=self.port, admin_url="",
                      admin_email="", dev_insecure_http=False)
        self.app = App(env, FakeChat())
        self.app.config.update(base_cfg())
        self.server = TestServer(make_web_app(self.app), host="127.0.0.1", port=self.port)
        self.client = TestClient(self.server)
        await self.client.start_server()
        self.host = {"Host": f"127.0.0.1:{self.port}"}

    async def asyncTearDown(self):
        await self.client.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def link_token(self):
        from foxbot.admin import make_local_link
        url = make_local_link(self.app.db, self.port)
        self.assertTrue(url.startswith(f"http://127.0.0.1:{self.port}/open?t="))
        return url.split("?t=", 1)[1]

    async def sign_in(self):
        r = await self.client.get(f"/open?t={self.link_token()}", headers=self.host, allow_redirects=False)
        self.assertEqual((r.status, r.headers["Location"]), (303, "/"))
        return r

    async def test_one_time_link_sign_in_without_a_code(self):
        r = await self.client.get("/", headers=self.host, allow_redirects=False)
        self.assertEqual(r.headers["Location"], "/login")
        r = await self.client.get("/login", headers=self.host, allow_redirects=False)
        self.assertIn("foxbotctl admin", await r.text())
        self.assertNotIn("Set-Cookie", r.headers)          # no session without a link
        token = self.link_token()
        r = await self.client.get(f"/open?t={token}", headers=self.host, allow_redirects=False)
        self.assertEqual((r.status, r.headers["Location"]), (303, "/"))
        sc = r.headers["Set-Cookie"]
        self.assertTrue(sc.startswith(LOCAL_COOKIE + "="))
        for flag in ("HttpOnly", "SameSite=Strict", "Path=/"):
            self.assertIn(flag, sc)
        self.assertNotIn("Secure", sc)      # plain http on loopback: a Secure cookie would never come back
        self.assertNotIn("Strict-Transport-Security", r.headers)
        self.assertEqual(r.headers["Referrer-Policy"], "same-origin")
        dash = await (await self.client.get("/", headers=self.host)).text()
        self.assertIn("Kill switch", dash)
        # the link works once
        self.client.session.cookie_jar.clear()
        r = await self.client.get(f"/open?t={token}", headers=self.host, allow_redirects=False)
        self.assertEqual(r.status, 400)
        # no email or code steps in local mode
        for method, path in (("POST", "/login"), ("GET", "/auth?t=x"), ("POST", "/auth"), ("GET", "/2fa"),
                             ("POST", "/2fa")):
            r = await self.client.request(method, path, headers=self.host, allow_redirects=False)
            self.assertEqual(r.status, 404, path)

    async def test_expired_or_made_up_link_refused(self):
        token = self.link_token()
        self.app.db.x("UPDATE magic_links SET expires=?", (time.time() - 1,))
        r = await self.client.get(f"/open?t={token}", headers=self.host, allow_redirects=False)
        self.assertEqual(r.status, 400)
        r = await self.client.get("/open?t=guess", headers=self.host, allow_redirects=False)
        self.assertEqual(r.status, 400)

    async def test_form_post_with_origin_null_works_and_needs_csrf(self):
        await self.sign_in()
        page = await (await self.client.get("/", headers=self.host)).text()
        csrf = page.split('name="csrf" value="')[1].split('"')[0]
        # browsers send Origin: null for same-origin form posts under a strict referrer policy (the 403 bug)
        r = await self.client.post("/pause", data={"csrf": csrf, "paused": "1"},
                                   headers={**self.host, "Origin": "null"}, allow_redirects=False)
        self.assertEqual(r.status, 303)
        self.assertTrue(self.app.config.get().paused)
        r = await self.client.post("/pause", data={"csrf": "wrong", "paused": "0"},
                                   headers={**self.host, "Origin": "null"}, allow_redirects=False)
        self.assertEqual(r.status, 403)
        r = await self.client.post("/pause", data={"csrf": csrf, "paused": "0"},
                                   headers={**self.host, "Origin": f"http://127.0.0.1:{self.port}"}, allow_redirects=False)
        self.assertEqual(r.status, 303)

    async def test_wrong_host_and_cross_origin_refused(self):
        r = await self.client.get("/login", headers={"Host": f"evil.example:{self.port}"}, allow_redirects=False)
        self.assertEqual(r.status, 403)            # DNS rebinding: a foreign name pointing at 127.0.0.1
        await self.sign_in()
        r = await self.client.post("/pause", data={"csrf": "x", "paused": "1"},
                                   headers={**self.host, "Origin": "https://evil.example"}, allow_redirects=False)
        self.assertEqual(r.status, 403)
        # forwarded headers are ignored: they can't make a request look like it came from elsewhere or over https
        r = await self.client.get("/login", headers={**self.host, "X-Forwarded-For": "8.8.8.8",
                                                     "X-Forwarded-Proto": "https"}, allow_redirects=False)
        self.assertEqual(r.status, 200)

    async def test_no_totp_needed_in_local_mode(self):
        with mock.patch.object(settings, "IS_MAC", True), mock.patch.dict(os.environ, {
                "FOXBOT_DISCORD_TOKEN": "d", "FOXBOT_GITHUB_TOKEN": "g", "FOXBOT_SESSION_SECRET": "s" * 40},
                clear=True):
            env = Env.from_environ()               # no FOXBOT_TOTP_SECRET: fine in local mode
        self.assertEqual((env.admin_auth, env.totp_secret), ("local", ""))
        with mock.patch.object(settings, "IS_MAC", False), mock.patch.dict(os.environ, {
                "FOXBOT_DISCORD_TOKEN": "d", "FOXBOT_GITHUB_TOKEN": "g", "FOXBOT_SESSION_SECRET": "s" * 40},
                clear=True), self.assertRaises(SystemExit):
            Env.from_environ()                     # the VM's email sign-in still needs it


