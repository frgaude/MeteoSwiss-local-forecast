import os
import sys

import pytest
import requests

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "notebooks"))


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """Tests never reach the real services: each one that needs an HTTP
    answer patches `requests.get` itself."""
    def refuse(*a, **k):
        raise AssertionError(f"unexpected network call: {a} {k}")
    monkeypatch.setattr(requests, "get", refuse)
