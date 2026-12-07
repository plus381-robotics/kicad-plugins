"""Git never asks for a login itself (no Git Credential Manager or keychain
window), and a login GitHub no longer accepts doesn't stop new parts."""

import functools
import http.server
import subprocess
import threading
import unittest

from common import RepoCase, run_git
from plus381 import github, partsync


class Handler(http.server.SimpleHTTPRequestHandler):
    """Serves a bare repository (Git's "dumb" HTTP protocol). With
    rejected=True every request carrying a login gets 401 (a revoked login);
    with required=True every request without one gets 401."""
    rejected = required = False
    seen = None

    def do_GET(self):
        auth = self.headers.get("Authorization")
        self.seen.append(auth)
        if (auth and self.rejected) or (not auth and self.required):
            self.send_response(401)
            self.send_header("WWW-Authenticate", 'Basic realm="GitHub"')
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        super().do_GET()

    def log_message(self, *args):
        pass


class GitLogin(RepoCase):
    def setUp(self):
        super().setUp()
        origin = self.tmp / "origin.git"
        subprocess.run(["git", "-C", str(origin), "update-server-info"], check=True)
        Handler.seen = []
        Handler.rejected = Handler.required = False
        server = http.server.ThreadingHTTPServer(
            ("127.0.0.1", 0), functools.partial(Handler, directory=str(self.tmp)))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        web = f"http://127.0.0.1:{server.server_address[1]}"
        self.patch(partsync, "GITHUB_WEB", web)
        run_git(self.mine, "remote", "set-url", "origin", f"{web}/origin.git")
        self.cfg["repo_url"] = f"{web}/origin.git"
        partsync.save_config(dict(self.cfg, github_login="someone"))
        # A credential helper like Git Credential Manager: must never be asked.
        self.asked = self.tmp / "helper-was-asked"
        helper = self.tmp / "helper.sh"
        helper.write_text(f"#!/bin/sh\ntouch '{self.asked}'\n")
        helper.chmod(0o755)
        gitconfig = self.tmp / "gitconfig"
        gitconfig.write_text(f"[credential]\n\thelper = {helper}\n")
        self._setenv("GIT_CONFIG_GLOBAL", str(gitconfig))
        self.write(self.team, "New", "new\n")
        self.team_publishes()
        subprocess.run(["git", "-C", str(origin), "update-server-info"], check=True)

    def test_revoked_login_still_gets_new_parts(self):
        partsync.save_token("gho_revoked")
        Handler.rejected = True
        n, names = partsync.check_updates(self.cfg)
        self.assertEqual(names, ["New"])
        self.assertTrue(any(Handler.seen), "the saved login was tried first")
        self.assertFalse(self.asked.exists(), "Git asked its own credential helper")

    def test_no_login_window_when_github_wants_one(self):
        Handler.required = True
        r = partsync.git(self.cfg, "fetch", "--quiet", "origin", "main", check=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertFalse(self.asked.exists(), "Git asked its own credential helper")

    def test_login_reaches_github(self):
        partsync.save_token("gho_good")
        Handler.required = True
        self.assertEqual(partsync.check_updates(self.cfg)[1], ["New"])

    def test_login_reaches_github_with_git_older_than_2_31(self):
        partsync.save_token("gho_good")
        Handler.required = True
        self.patch(partsync, "_versions", {self.cfg["git"]: (2, 30)})
        self.assertEqual(partsync.check_updates(self.cfg)[1], ["New"])
        env = partsync._auth_env(self.cfg, (2, 30))
        self.assertEqual(list(env), ["GIT_CONFIG_PARAMETERS"])

    def test_other_servers_keep_their_own_login(self):
        """A library outside GitHub never gets the plugin's login, so Git's own may be used there."""
        env, opts = partsync.no_login_prompts({"repo_url": "https://git.example.com/x/parts.git"})
        self.assertEqual(opts, [])
        self.assertNotEqual(env.get("GCM_INTERACTIVE"), "never")


class RevokedLogin(RepoCase):
    def setUp(self):
        super().setUp()

        def api(method, path, token, data=None):
            e = github.GitHubError("GitHub GET: 401 Bad credentials")
            e.status = 401
            raise e
        self.patch(github, "api", api)
        self.patch(github, "_request", lambda *a, **k: (401, {}))

    def test_revoked_login_is_dropped_and_remembered(self):
        partsync.save_token("gho_revoked")
        partsync.save_config(dict(self.cfg, github_login="someone", publish_mode="direct"))
        self.assertEqual(github.check_login(self.cfg)[:3], (None, None, "revoked"))
        self.assertEqual(partsync.token_state()[1], "none")
        # The next question still says why.
        self.assertEqual(github.check_login(self.cfg)[2], "revoked")
        github.save_token(self.cfg, "someone", "gho_new")
        self.assertNotIn("login_problem", partsync.load_config())


class BlockedUpdate(RepoCase):
    def setUp(self):
        super().setUp()
        self.patch(partsync, "configure_kicad", lambda parts_dir: ([], "ok"))

    def test_message_names_the_files_in_the_way(self):
        self.write(self.team, "Base", "team\n")
        self.team_publishes()
        self.write(self.mine, "Base", "mine\n")
        st = partsync.run_sync(self.cfg, quiet=True, push=False)
        self.assertFalse(st["ok"])
        self.assertIn("Base.kicad_sym", st["message"])


if __name__ == "__main__":
    unittest.main()
