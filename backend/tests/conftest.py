"""
Suite-wide pytest options.

`--require-db` is the strict mode for the complete validation run. The integration tests normally SKIP when
DATABASE_URL_TEST is unset, so a plain `pytest` can look green while 598 database-dependent tests never ran. With
`--require-db`:

  * pytest refuses to start unless DATABASE_URL_TEST is set and points at a local database
    (localhost, 127.0.0.1 or ::1), because the integration tests write;
  * the run FAILS (exit code 1) if any test was skipped for any reason.

Unit tests stay independent: `pytest tests/unit` needs neither the flag nor a database.
See scripts/full_suite.sh for the one-command form.
"""
from __future__ import annotations

import os
from urllib.parse import urlparse

import pytest

_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}

# No network from tests: the partial-clone source fallback is off unless a test turns it on (tests/.../test_partial_clone.py).
os.environ.setdefault("PATCHPROOF_SOURCE_FETCH", "off")


def pytest_addoption(parser):
    parser.addoption(
        "--require-db", action="store_true", default=False,
        help="strict full-suite mode: need a local DATABASE_URL_TEST and fail if any test is skipped")


def pytest_configure(config):
    if not config.getoption("--require-db"):
        return
    url = os.getenv("DATABASE_URL_TEST")
    if not url:
        raise pytest.UsageError("--require-db: DATABASE_URL_TEST is not set (see tests/integration/conftest.py)")
    host = (urlparse(url).hostname or "").lower()
    if host not in _LOCAL_HOSTS:
        raise pytest.UsageError(
            f"--require-db: DATABASE_URL_TEST host {host!r} is not local; the integration tests write, "
            "so only localhost, 127.0.0.1 or ::1 are accepted")


def pytest_sessionfinish(session, exitstatus):
    config = session.config
    if not config.getoption("--require-db"):
        return
    reporter = config.pluginmanager.get_plugin("terminalreporter")
    skipped = len(reporter.stats.get("skipped", [])) if reporter else 0
    if skipped:
        if reporter:
            reporter.write_line(f"--require-db: {skipped} test(s) were skipped; a strict run must skip none", red=True)
        session.exitstatus = 1
