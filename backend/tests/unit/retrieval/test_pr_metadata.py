"""pr_metadata: parsing GitHub's JSON and fetching it, against a fake GitHub (httpx MockTransport). No network, no database."""
import unittest
import uuid

import httpx

from app.retrieval.pr_metadata import MAX_BODY_CHARS, MAX_COMMITS, fetch_pr_metadata, parse_metadata

HEAD = "a" * 40
PR_JSON = {"title": "Add penalty", "body": "Lets callers count gaps.\r\nDefault keeps behaviour.", "user": {"login": "dev"},
           "state": "open", "draft": False, "base": {"ref": "master"}, "head": {"ref": "test-pr", "sha": HEAD},
           "html_url": "https://github.com/o/r/pull/1", "commits": 1}
COMMITS_JSON = [{"sha": "71bd39c97a", "commit": {"message": "Add optional missing-edge distance\n\nDetails."}}]


class FakeAccess:
    def __init__(self):
        self.repo_id, self.github_repo_id, self.full_name = uuid.uuid4(), 991, "o/r"

    def assert_issued(self):
        pass


class FakeDb:
    def __init__(self, installation_id=55):
        self.installation_id = installation_id

    def scalar(self, _query):
        return self.installation_id


def github(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


class TestParseMetadata(unittest.TestCase):
    def test_fields_and_head_match(self):
        m = parse_metadata(PR_JSON, COMMITS_JSON, HEAD)
        self.assertEqual((m.title, m.author, m.base_ref, m.head_ref, m.draft), ("Add penalty", "dev", "master", "test-pr", False))
        self.assertEqual(m.body, "Lets callers count gaps.\nDefault keeps behaviour.")       # CRLF normalised
        self.assertEqual(m.commits[0].message, "Add optional missing-edge distance\n\nDetails.")
        self.assertTrue(m.head_matches_layer)
        self.assertFalse(parse_metadata(PR_JSON, [], "b" * 40).head_matches_layer)
        self.assertIsNone(parse_metadata(PR_JSON, [], None).head_matches_layer)

    def test_long_text_is_cut_and_says_so(self):
        m = parse_metadata({**PR_JSON, "body": "x" * (MAX_BODY_CHARS + 50), "commits": 40},
                           [{"sha": str(i), "commit": {"message": "m"}} for i in range(MAX_COMMITS + 5)], HEAD)
        self.assertTrue(m.body_truncated)
        self.assertEqual(len(m.body), MAX_BODY_CHARS)
        self.assertEqual((len(m.commits), m.commits_total), (MAX_COMMITS, 40))

    def test_no_description(self):
        self.assertEqual(parse_metadata({**PR_JSON, "body": None}, [], HEAD).body, "")


class TestFetchMetadata(unittest.TestCase):
    def test_reads_the_pull_request_and_its_commits_with_a_repo_scoped_token(self):
        seen, tokens = [], []

        def handler(req):
            seen.append((req.url.path, req.headers["Authorization"]))
            return httpx.Response(200, json=COMMITS_JSON if req.url.path.endswith("/commits") else PR_JSON)

        def token(installation_id, repo_id):
            tokens.append((installation_id, repo_id))
            return "t0k"
        r = fetch_pr_metadata(FakeDb(), FakeAccess(), 1, layer_head_sha=HEAD, token_factory=token, http=github(handler))
        self.assertIsNone(r.error)
        self.assertEqual(r.metadata.title, "Add penalty")
        self.assertEqual(tokens, [(55, 991)])                               # this installation, this repository only
        self.assertEqual(seen, [("/repos/o/r/pulls/1", "Bearer t0k"), ("/repos/o/r/pulls/1/commits", "Bearer t0k")])

    def test_unknown_pull_request(self):
        r = fetch_pr_metadata(FakeDb(), FakeAccess(), 9, token_factory=lambda *_: "t", http=github(lambda req: httpx.Response(404)))
        self.assertEqual((r.metadata, r.error), (None, "GITHUB_NOT_FOUND"))

    def test_github_down_does_not_raise(self):
        r = fetch_pr_metadata(FakeDb(), FakeAccess(), 1, token_factory=lambda *_: "t", http=github(lambda req: httpx.Response(502)))
        self.assertEqual(r.error, "GITHUB_UNAVAILABLE")

        def boom(req):
            raise httpx.ConnectTimeout("slow")
        self.assertEqual(fetch_pr_metadata(FakeDb(), FakeAccess(), 1, token_factory=lambda *_: "t", http=github(boom)).error,
                         "GITHUB_UNAVAILABLE")

    def test_token_failure_does_not_raise(self):
        def no_token(*_):
            raise httpx.HTTPStatusError("401", request=httpx.Request("POST", "https://x"), response=httpx.Response(401))
        r = fetch_pr_metadata(FakeDb(), FakeAccess(), 1, token_factory=no_token, http=github(lambda req: httpx.Response(200, json={})))
        self.assertEqual(r.error, "GITHUB_UNAVAILABLE")

    def test_no_installation(self):
        called = []
        r = fetch_pr_metadata(FakeDb(installation_id=None), FakeAccess(), 1, token_factory=lambda *a: called.append(a) or "t")
        self.assertEqual(r.error, "NO_INSTALLATION")
        self.assertEqual(called, [])


if __name__ == "__main__":
    unittest.main()
