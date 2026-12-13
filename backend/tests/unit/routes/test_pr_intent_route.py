"""GET /pulls/{n}/intent with access, database and GitHub replaced by fakes: no database, no network."""
import unittest

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.retrieval.errors import NotFound
from app.retrieval.pr_metadata import PrMetadata, PrMetadataResult
from app.routes import pull_requests
from app.routes.retrieval import install_error_handlers


class TestIntentRoute(unittest.TestCase):
    def setUp(self):
        app = FastAPI()
        app.include_router(pull_requests.router)
        install_error_handlers(app)
        app.dependency_overrides[pull_requests.get_access] = lambda: "access"
        app.dependency_overrides[pull_requests.get_db] = lambda: "db"
        self.calls, self.layer = [], "a" * 40
        self.result = PrMetadataResult(metadata=PrMetadata(title="Add penalty", body="Why", author="dev", head_matches_layer=True))
        real_fetch, real_status = pull_requests.fetch_pr_metadata, pull_requests.get_overlay_status

        def fetch(db, access, n, layer_head_sha=None):
            self.calls.append((db, access, n, layer_head_sha))
            return self.result

        def status(db, access, n):
            if self.layer is None:
                raise NotFound("Pull request layer not found.")
            return type("S", (), {"head_sha": self.layer})()
        pull_requests.fetch_pr_metadata, pull_requests.get_overlay_status = fetch, status
        self.addCleanup(setattr, pull_requests, "fetch_pr_metadata", real_fetch)
        self.addCleanup(setattr, pull_requests, "get_overlay_status", real_status)
        self.client = TestClient(app)

    def test_returns_the_metadata_compared_with_the_layer_head(self):
        r = self.client.get("/api/repositories/1/pulls/7/intent")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["metadata"]["title"], "Add penalty")
        self.assertEqual(self.calls, [("db", "access", 7, "a" * 40)])

    def test_works_before_a_layer_exists(self):
        self.layer = None
        self.assertEqual(self.client.get("/api/repositories/1/pulls/7/intent").status_code, 200)
        self.assertEqual(self.calls[-1][3], None)                             # nothing to compare with

    def test_github_failure_is_a_200_with_an_error_code(self):
        self.result = PrMetadataResult(error="GITHUB_UNAVAILABLE")
        body = self.client.get("/api/repositories/1/pulls/7/intent").json()
        self.assertEqual((body["metadata"], body["error"]), (None, "GITHUB_UNAVAILABLE"))

    def test_bad_pr_number(self):
        self.assertEqual(self.client.get("/api/repositories/1/pulls/0/intent").status_code, 422)
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()
