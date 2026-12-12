# Reuse the retrieval fixtures: the GitHub App stub, the app-engine check, the workspace root and the real PR layer (`prw`).
from tests.integration.retrieval.conftest import _app_engine_is_the_test_database, workspace_root  # noqa: F401
from tests.integration.retrieval.test_pr_retrieval import prw  # noqa: F401
