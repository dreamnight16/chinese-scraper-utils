"""Test isolation from the host's proxy configuration.

httpx parses NO_PROXY entries as URLs. A host that lists both `::1` and
`[::1]` (a form some tools emit) makes client construction fail with
`InvalidURL: Invalid port: ':1]'` before any test code runs. The suite is
offline, so pin the bypass list instead of letting the machine decide whether
tests can start.
"""

import pytest


@pytest.fixture(autouse=True)
def _sanitize_proxy_bypass(monkeypatch):
    for name in ("NO_PROXY", "no_proxy"):
        monkeypatch.setenv(name, "localhost,127.0.0.1,::1")
