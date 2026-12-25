"""The hosted app installs one fixed set of packages (deploy/)."""

import importlib.util
import re
import sys
from pathlib import Path
from unittest.mock import MagicMock

REPO = Path(__file__).parents[1]
LOCK = REPO / "deploy" / "hosted-app-requirements.txt"
ENTRY = re.compile(
    r"^([a-z0-9._-]+)==(\S+)((?: \\\n    --hash=sha256:[0-9a-f]{64})+)$", re.M
)


def _pins():
    return {name: version for name, version, _ in ENTRY.findall(LOCK.read_text())}


def test_every_package_has_a_version_and_a_hash():
    lines = [
        line
        for line in LOCK.read_text().splitlines()
        if line and not line.startswith((" ", "#"))
    ]
    assert len(lines) == len(_pins()) > 50


def test_the_direct_choices_are_the_ones_installed():
    pins = _pins()
    wanted = re.findall(
        r"^([a-z0-9-]+)(?:\[[a-z]+\])?==(\S+)$",
        (REPO / "deploy" / "hosted-app.in").read_text(),
        re.M,
    )
    assert {"policyengine-taxsim", "policyengine-us"} <= {name for name, _ in wanted}
    assert {name: pins[name] for name, _ in wanted} == dict(wanted)


def test_the_app_installs_from_that_file_only(monkeypatch):
    modal = MagicMock()
    monkeypatch.setitem(sys.modules, "modal", modal)
    spec = importlib.util.spec_from_file_location(
        "api_under_test", REPO / "policyengine_taxsim" / "api.py"
    )
    spec.loader.exec_module(importlib.util.module_from_spec(spec))
    installs = [call for call in modal.mock_calls if "pip_install" in call[0]]
    assert len(installs) == 1
    (path,), options = installs[0].args, installs[0].kwargs
    assert Path(path) == LOCK
    assert "--require-hashes" in options["extra_options"]
