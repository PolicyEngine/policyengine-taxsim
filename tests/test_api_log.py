"""The app's log must not contain a user's email address."""

import importlib.util
import json
import logging
import sys
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

ADDRESS = "made.up@example.com"
API = Path(__file__).parents[1] / "policyengine_taxsim" / "api.py"


@pytest.fixture
def api(monkeypatch):
    # The test environment has neither modal nor fastapi.
    for name in ("modal", "fastapi", "fastapi.middleware.cors", "fastapi.responses"):
        monkeypatch.setitem(sys.modules, name, MagicMock())
    monkeypatch.setitem(sys.modules, "pydantic", SimpleNamespace(BaseModel=object))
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


def test_failed_email_job_logs_only_the_kind_of_error(api, monkeypatch, caplog):
    def refuse(*args, **kwargs):
        raise ValueError(f"Cannot send to {ADDRESS}")

    monkeypatch.setattr(api, "_validate_csv", lambda csv: (None, []))
    monkeypatch.setattr(
        api, "_run_taxsim", lambda *a, **k: {"csv": "", "rows_processed": 1}
    )
    monkeypatch.setattr(api, "_send_results_email", refuse)
    routes = [call.args[0] for call in api.local_app.post.return_value.call_args_list]
    email_route = next(r for r in routes if r.__name__ == "run_and_email")
    request = SimpleNamespace(
        csv="year\n2024",
        email=ADDRESS,
        filename="input.csv",
        disable_salt=False,
        assume_w2_wages=False,
        scorp_treatment=None,
        idtl=None,
        subscribe=False,
    )
    jobs = MagicMock()
    email_route(request, jobs)
    job = jobs.add_task.call_args.args[0]

    with caplog.at_level(logging.DEBUG):
        job()

    assert "ValueError" in caplog.text
    assert "made.up" not in caplog.text
