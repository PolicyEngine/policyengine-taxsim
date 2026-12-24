"""The hosted app's log must not contain a user's email address."""

import importlib.util
import json
import logging
import sys
import urllib.request
from pathlib import Path
from unittest.mock import MagicMock

import pytest

ADDRESS = "made.up@example.com"
API = Path(__file__).parents[1] / "policyengine_taxsim" / "api.py"


@pytest.fixture
def api(monkeypatch):
    # modal is installed only where the app is deployed.
    monkeypatch.setitem(sys.modules, "modal", MagicMock())
    spec = importlib.util.spec_from_file_location("api_under_test", API)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_mailchimp_error_leaves_the_address_out(api, monkeypatch, caplog):
    answer = {"result": "error", "msg": f"{ADDRESS} is already subscribed."}
    response = MagicMock()
    response.read.return_value = f"cb({json.dumps(answer)})".encode()
    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: response)

    with caplog.at_level(logging.DEBUG):
        api._subscribe_to_mailchimp(ADDRESS)

    assert "Mailchimp refused a subscription." in caplog.text
    assert "made.up" not in caplog.text


def test_failed_email_job_logs_only_the_kind_of_error(api, caplog):
    with caplog.at_level(logging.DEBUG):
        api._log_email_job_failure(ValueError(f"Cannot send to {ADDRESS}"))

    assert "Background email job failed: ValueError" in caplog.text
    assert "made.up" not in caplog.text
