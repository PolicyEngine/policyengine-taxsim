"""The hosted app installs one fixed set of packages (deploy/)."""

import importlib.util
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from packaging.requirements import Requirement
from packaging.version import Version

from policyengine_taxsim.core.taxsim_binaries import read_build_stamp

REPO = Path(__file__).parents[1]
CHOICES = REPO / "deploy" / "hosted-app.in"
LOCK = REPO / "deploy" / "hosted-app-requirements.txt"
TAXSIM = REPO / "resources" / "taxsimtest" / "taxsimtest-linux.exe"
BUILD = read_build_stamp(TAXSIM)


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


def _load_api(monkeypatch):
    """Import api.py with a stand-in for modal, which the tests don't install."""
    modal = MagicMock()
    monkeypatch.setitem(sys.modules, "modal", modal)
    spec = importlib.util.spec_from_file_location(
        "api_under_test", REPO / "policyengine_taxsim" / "api.py"
    )
    api = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(api)
    return api, modal


def test_the_deployed_image_installs_from_that_file_only(monkeypatch):
    api, modal = _load_api(monkeypatch)

    base = modal.Image.debian_slim.return_value.apt_install.return_value
    base.pip_install_from_requirements.assert_called_once_with(
        str(LOCK), extra_options="--require-hashes --only-binary :all:"
    )
    steps = [call[0].split(".")[-1] for call in modal.mock_calls]
    assert [step for step in steps if "install" in step] == [
        "apt_install",
        "pip_install_from_requirements",
    ]
    deployed = modal.App.return_value.cls.call_args.kwargs["image"]
    installed = base.pip_install_from_requirements.return_value
    assert deployed is api.image is installed.run_commands.return_value


@pytest.mark.parametrize("named", [BUILD, None, "", "cd2000010100", BUILD[:-1]])
def test_the_image_builds_only_for_the_named_taxsim_build(monkeypatch, tmp_path, named):
    if named is None:
        monkeypatch.delenv("TAXSIM_BUILD", raising=False)
    else:
        monkeypatch.setenv("TAXSIM_BUILD", named)
    api, modal = _load_api(monkeypatch)
    packages = modal.Image.debian_slim.return_value.apt_install.return_value
    packages = packages.pip_install_from_requirements.return_value
    [command] = packages.run_commands.call_args.args
    assert "\n" not in command  # it becomes one RUN line
    python, option, code, argument = shlex.split(command)
    assert (python, option) == ("python", "-c")

    # Run the step against a folder laid out as pip installs the package.
    folder = tmp_path / "share" / "policyengine_taxsim" / "taxsimtest"
    folder.mkdir(parents=True)
    shutil.copy(TAXSIM, folder)
    code = f"import sys; sys.prefix = {str(tmp_path)!r}; {code}"
    step = subprocess.run(
        [sys.executable, "-c", code, argument], capture_output=True, text=True
    )

    if named == BUILD:
        assert (step.returncode, step.stderr) == (0, "")
    else:
        assert step.returncode == 1
        assert f"this would run TAXSIM build {BUILD}" in step.stderr
        assert f"TAXSIM_BUILD is {named or 'not set'}." in step.stderr
        assert f"set TAXSIM_BUILD={BUILD} and run" in step.stderr
