"""The hosted app installs one fixed set of packages (deploy/)."""

import importlib.util
import re
import sys
from pathlib import Path
from unittest.mock import MagicMock

from packaging.requirements import Requirement
from packaging.version import Version

REPO = Path(__file__).parents[1]
CHOICES = REPO / "deploy" / "hosted-app.in"
LOCK = REPO / "deploy" / "hosted-app-requirements.txt"


def _entries():
    """Each requirement of the list with the lines that continue it."""
    text = re.sub(r"^\s*#.*\n", "", LOCK.read_text(), flags=re.M)
    return [entry.split() for entry in text.replace("\\\n", " ").splitlines() if entry]


def _versions():
    return {pin.split("==")[0]: Version(pin.split("==")[1]) for pin, *_ in _entries()}


def test_every_package_has_one_exact_version_and_a_hash():
    for pin, *hashes in _entries():
        assert re.fullmatch(r"[a-z0-9._-]+==[0-9][0-9A-Za-z.+!-]*", pin), pin
        assert hashes, pin
        assert all(re.fullmatch(r"--hash=sha256:[0-9a-f]{64}", h) for h in hashes), pin
    assert len(_versions()) == len(_entries()) > 50


def test_the_list_meets_every_choice_and_has_what_the_app_imports():
    versions = _versions()
    lines = [line.split("#")[0].strip() for line in CHOICES.read_text().splitlines()]
    choices = {r.name: r for r in map(Requirement, filter(None, lines))}
    for name, choice in choices.items():
        assert versions[name] in choice.specifier, name
    for name in ("policyengine-taxsim", "policyengine-us"):
        assert str(choices[name].specifier).startswith("=="), name
    assert {"certifi", "fastapi", "pandas", "resend"} <= set(versions)


def test_the_deployed_image_installs_from_that_file_only(monkeypatch):
    modal = MagicMock()
    monkeypatch.setitem(sys.modules, "modal", modal)
    spec = importlib.util.spec_from_file_location(
        "api_under_test", REPO / "policyengine_taxsim" / "api.py"
    )
    api = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(api)

    base = modal.Image.debian_slim.return_value.apt_install.return_value
    base.pip_install_from_requirements.assert_called_once_with(
        str(LOCK), extra_options="--require-hashes --only-binary :all:"
    )
    installs = [call[0] for call in modal.mock_calls if "install" in call[0]]
    assert len(installs) == 2  # apt_install and the one above
    deployed = modal.App.return_value.cls.call_args.kwargs["image"]
    assert deployed is api.image is base.pip_install_from_requirements.return_value
