"""
Installations are matched to the signed-in user by immutable account id and type, not by login (M1 closure, concern 2).
The second half drives the real `get_user_installation_repositories` against a mocked GitHub.
"""
import asyncio
import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import httpx
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from app.services.github_identity import is_users_installation, select_user_installations

ALICE = 1001


def installation(iid, account_id, login, type_="User", **extra):
    return {"id": iid, "account": {"id": account_id, "login": login, "type": type_}, **extra}


class TestMatching(unittest.TestCase):
    def test_a_users_own_installation_matches_by_id(self):
        self.assertTrue(is_users_installation(installation(1, ALICE, "alice"), ALICE))

    def test_a_recycled_login_does_not_match(self):
        """Alice renamed away; someone else now owns the login 'alice' and installed the app. Alice's id differs."""
        impostor = installation(7, 2002, "alice")
        self.assertFalse(is_users_installation(impostor, ALICE))
        self.assertTrue(is_users_installation(impostor, 2002))

    def test_a_renamed_account_still_matches_by_id(self):
        self.assertTrue(is_users_installation(installation(1, ALICE, "alice-new-name"), ALICE))

    def test_an_enterprise_or_organization_account_never_matches_even_with_an_equal_id(self):
        self.assertFalse(is_users_installation({"id": 3, "account": {"id": ALICE, "slug": "corp"}}, ALICE))   # Enterprise: no type
        self.assertFalse(is_users_installation(installation(4, ALICE, "corp", "Organization"), ALICE))
        self.assertFalse(is_users_installation(installation(5, ALICE, "corp", "Enterprise"), ALICE))

    def test_a_suspended_installation_grants_nothing(self):
        self.assertFalse(is_users_installation(installation(1, ALICE, "alice", suspended_at="2026-01-01T00:00:00Z"), ALICE))
        self.assertTrue(is_users_installation(installation(1, ALICE, "alice", suspended_at=None), ALICE))

    def test_malformed_payloads_and_ids_are_rejected_not_raised(self):
        for bad in ({}, {"account": None}, {"account": "alice"}, {"account": {"type": "User"}},
                    {"account": {"type": "User", "id": str(ALICE)}}, {"account": {"type": "User", "id": True}}):
            self.assertFalse(is_users_installation(bad, ALICE), bad)
        for bad_id in (str(ALICE), None, True, 1001.0):
            self.assertFalse(is_users_installation(installation(1, ALICE, "alice"), bad_id), bad_id)

    def test_selection_keeps_only_the_users_active_installations(self):
        found = select_user_installations([installation(1, ALICE, "alice"), installation(2, 9, "bob"),
                                           installation(3, ALICE, "alice", suspended_at="x"),
                                           installation(4, 7, "alice")], ALICE)
        self.assertEqual([i["id"] for i in found], [1])


def load_real_github_app(directory: str):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    key_path = Path(directory) / "test.pem"
    key_path.write_bytes(pem)
    spec = importlib.util.spec_from_file_location(
        "github_app_under_test", Path(__file__).resolve().parents[2] / "app/services/github_app.py")
    module = importlib.util.module_from_spec(spec)
    with mock.patch.dict(os.environ, {"GITHUB_APP_ID": "1", "GITHUB_PRIVATE_KEY_PATH": str(key_path)}):
        spec.loader.exec_module(module)
    return module


class TestRealFunctionAgainstMockedGitHub(unittest.TestCase):
    def run_with(self, handler, user_id=ALICE):
        with tempfile.TemporaryDirectory() as d:
            app = load_real_github_app(d)
            real_client = httpx.AsyncClient
            with mock.patch.object(app.httpx, "AsyncClient",
                                   lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw)):
                return asyncio.run(app.get_user_installation_repositories(user_id))

    @staticmethod
    def repo(i):
        return {"id": i, "name": f"r{i}", "full_name": f"alice/r{i}", "private": True, "html_url": f"https://github.com/alice/r{i}"}

    def test_only_the_users_installation_is_read_and_installations_are_paginated(self):
        seen = {"installation_pages": [], "token_for": [], "repos_for": []}
        filler = [installation(100 + i, 5000 + i, f"u{i}") for i in range(99)]           # page 1: 99 others + one more below
        page1 = filler + [installation(900, 2002, "alice")]                              # recycled login: must NOT match
        page2 = [installation(10, ALICE, "alice-renamed"), installation(11, 77, "corp", "Organization")]

        def handler(request: httpx.Request) -> httpx.Response:
            url = request.url
            if url.path == "/app/installations":
                page = int(url.params["page"])
                seen["installation_pages"].append(page)
                return httpx.Response(200, json=page1 if page == 1 else page2)
            if url.path.endswith("/access_tokens"):
                seen["token_for"].append(int(url.path.split("/")[3]))
                return httpx.Response(201, json={"token": "ghs_x"})
            if url.path == "/installation/repositories":
                seen["repos_for"].append(request.headers["authorization"])
                return httpx.Response(200, json={"repositories": [self.repo(1), self.repo(2)]})
            return httpx.Response(404)

        repos = self.run_with(handler)
        self.assertEqual(seen["installation_pages"], [1, 2])                # the second page was read
        self.assertEqual(seen["token_for"], [10])                           # tokens only for Alice's account id
        self.assertEqual([r["id"] for r in repos], [1, 2])
        self.assertTrue(all(r["installation_id"] == 10 for r in repos))
        self.assertEqual([r["owner_id"] for r in repos], [None, None])     # no owner record in the payload: not evidence

    def test_the_listing_reports_githubs_owner_id_only_when_it_is_an_integer(self):
        owners = [{"id": ALICE}, {"id": 9}, {"login": "alice"}, {"id": str(ALICE)}, {"id": True}]

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/app/installations":
                return httpx.Response(200, json=[installation(10, ALICE, "alice")])
            if request.url.path.endswith("/access_tokens"):
                return httpx.Response(201, json={"token": "ghs_x"})
            if request.url.path == "/installation/repositories":
                return httpx.Response(200, json={"repositories": [{**self.repo(i), "owner": o} for i, o in enumerate(owners)]})
            return httpx.Response(404)

        self.assertEqual([r["owner_id"] for r in self.run_with(handler)], [ALICE, 9, None, None, None])

    def test_a_user_without_an_installation_gets_nothing_and_no_token_is_minted(self):
        minted = []

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/app/installations":
                return httpx.Response(200, json=[installation(1, 2002, "alice")])    # same login, different person
            minted.append(request.url.path)
            return httpx.Response(500)

        self.assertEqual(self.run_with(handler), [])
        self.assertEqual(minted, [])


if __name__ == "__main__":
    unittest.main()
