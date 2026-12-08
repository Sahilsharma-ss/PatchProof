"""RepoAccess / SnapshotScope cannot be forged by ordinary means (no database needed)."""
import copy
import pickle
import unittest
import uuid

from app.retrieval import RepoAccess, RetrievalService, SnapshotScope
from app.retrieval import access as access_mod
from app.retrieval import scope as scope_mod


class TestDirectConstruction(unittest.TestCase):
    def test_repo_access_cannot_be_constructed(self):
        with self.assertRaises(TypeError):
            RepoAccess(_issuer=object(), user_id=None, repo_id=uuid.uuid4(), github_repo_id=1,
                       full_name="a/b", role="OWNER", kind="USER")
        with self.assertRaises(TypeError):
            RepoAccess(user_id=None)                                  # missing issuer

    def test_scope_cannot_be_constructed(self):
        with self.assertRaises(TypeError):
            SnapshotScope(_issuer=object(), access=None, snapshot=None)

    def test_object_new_forgery_is_rejected_by_the_service(self):
        forged = object.__new__(RepoAccess)
        with self.assertRaises(TypeError):
            forged.assert_issued()
        with self.assertRaises(TypeError):
            RetrievalService(db=None, access=forged)

    def test_object_new_scope_forgery_is_rejected(self):
        forged = object.__new__(SnapshotScope)
        with self.assertRaises(TypeError):
            forged.assert_issued_for(object())


class TestIssuedObjectsAreInert(unittest.TestCase):
    """Use the private issuer exactly as the real issuers do, to test the protections themselves."""

    def make(self):
        return RepoAccess(_issuer=access_mod._ISSUER, user_id=uuid.uuid4(), repo_id=uuid.uuid4(),
                          github_repo_id=7, full_name="o/r", role="MEMBER", kind="USER")

    def test_immutable(self):
        a = self.make()
        with self.assertRaises(AttributeError):
            a.repo_id = uuid.uuid4()
        with self.assertRaises(AttributeError):
            a.role = "OWNER"
        with self.assertRaises(AttributeError):
            del a.role
        with self.assertRaises(AttributeError):
            a.extra = 1                                              # no __dict__ either

    def test_not_copyable_or_picklable(self):
        a = self.make()
        for fn in (copy.copy, copy.deepcopy, pickle.dumps):
            with self.assertRaises(TypeError, msg=fn.__name__):
                fn(a)

    def test_dataclass_replace_does_not_work(self):
        import dataclasses
        with self.assertRaises(TypeError):
            dataclasses.replace(self.make(), role="OWNER")

    def test_repr_does_not_leak_ids_of_the_database(self):
        a = self.make()
        self.assertNotIn(str(a.repo_id), repr(a))


class TestScopeBinding(unittest.TestCase):
    def test_scope_seal_constant_is_private_to_the_module(self):
        self.assertTrue(hasattr(scope_mod, "_SEAL"))                  # documented limit: same-process code
        self.assertNotIn("_SEAL", __import__("app.retrieval", fromlist=["x"]).__all__)


if __name__ == "__main__":
    unittest.main()
