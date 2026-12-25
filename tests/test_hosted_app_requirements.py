"""The hosted app installs one fixed set of packages (deploy/)."""

import importlib.util
import json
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

from policyengine_taxsim.core.taxsim_binaries import sha256_file

REPO = Path(__file__).parents[1]
CHOICES = REPO / "deploy" / "hosted-app.in"
LOCK = REPO / "deploy" / "hosted-app-requirements.txt"
BUNDLED = REPO / "resources" / "taxsimtest"
TAXSIM = "taxsimtest-linux.exe"
RECORD = json.loads((BUNDLED / "BUILD.json").read_text())["binaries"][TAXSIM]
BUILD, COMMIT = RECORD["build_stamp"], RECORD["commit"]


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
    checked = installed.add_local_file.return_value.add_local_file.return_value
    assert deployed is api.image is checked.run_commands.return_value


@pytest.fixture
def build(monkeypatch, tmp_path):
    """Runs the last image step as Modal would, on files laid out as in the image."""
    folder = tmp_path / "share" / "policyengine_taxsim" / "taxsimtest"
    folder.mkdir(parents=True)

    def run(named):
        if named is None:
            monkeypatch.delenv("TAXSIM_BUILD", raising=False)
        else:
            monkeypatch.setenv("TAXSIM_BUILD", named)
        _, modal = _load_api(monkeypatch)
        image = modal.Image.debian_slim.return_value.apt_install.return_value
        image = image.pip_install_from_requirements.return_value
        copied = {}
        for _ in range(2):
            local, remote = image.add_local_file.call_args.args
            assert image.add_local_file.call_args.kwargs == {"copy": True}
            copied[remote] = shutil.copy(local, tmp_path / Path(remote).name)
            image = image.add_local_file.return_value
        [command] = image.run_commands.call_args.args
        assert len(command.splitlines()) == 1  # it becomes one RUN line
        python, script, argument = shlex.split(command)
        assert python == "python"
        code = (
            "import runpy, sys; sys.path.insert(0, sys.argv.pop(1)); "
            "sys.prefix = sys.path[0]; sys.argv.pop(0); "
            "runpy.run_path(sys.argv[0], run_name='__main__')"
        )
        return subprocess.run(
            [sys.executable, "-c", code, str(tmp_path), copied[script], argument],
            capture_output=True,
            text=True,
        )

    run.folder = folder
    return run


def _install(folder, program=None, **changes):
    """Put a program and its BUILD.json where pip puts the package's."""
    if program is None:
        shutil.copy(BUNDLED / TAXSIM, folder)
    else:
        (folder / TAXSIM).write_bytes(program)
    record = {**RECORD, "sha256": sha256_file(folder / TAXSIM), **changes}
    (folder / "BUILD.json").write_text(json.dumps({"binaries": {TAXSIM: record}}))


def _assert_stopped(step, *parts):
    assert step.returncode == 1
    assert step.stderr.startswith("Stopped: ")
    assert "Traceback" not in step.stderr
    for part in parts:
        assert part in step.stderr


def test_the_image_builds_for_the_named_taxsim_program(build):
    _install(build.folder)
    step = build(COMMIT)
    assert (step.returncode, step.stderr) == (0, "")


@pytest.mark.parametrize(
    "named",
    [
        None,
        "",
        "not set",
        BUILD,
        "0" * 40,
        COMMIT[:12],
        COMMIT[:-1],
        COMMIT + "0",
        COMMIT.upper(),
        f" {COMMIT}",
        f"{COMMIT} ",
        f"{COMMIT}\n",
        f"'{COMMIT}'",
        f'"{COMMIT}"',
        RECORD["sha256"],
    ],
)
def test_the_image_build_stops_for_any_other_name(build, named):
    _install(build.folder)
    step = build(named)
    _assert_stopped(
        step,
        f"TAXSIM_BUILD is {ascii(named) if named else 'not set'}.",
        f"TAXSIM build {BUILD}, commit {COMMIT}.",
    )
    assert step.stderr.splitlines()[-1] == (
        f"TAXSIM_BUILD={COMMIT} modal deploy policyengine_taxsim/api.py"
    )


def test_a_second_program_with_the_same_build_name_needs_its_own_name(build):
    other = "b" * 40
    program = (BUNDLED / TAXSIM).read_bytes() + b"changed"
    _install(build.folder, program, commit=other)
    _assert_stopped(build(COMMIT), f"TAXSIM build {BUILD}, commit {other}.")
    assert build(other).returncode == 0

    # The same record next to a program that it doesn't describe.
    _install(build.folder, program, sha256=RECORD["sha256"])
    _assert_stopped(build(COMMIT), "isn't the program that the record")


@pytest.mark.parametrize("record", ["manifest.json", None])
def test_a_program_without_a_recorded_commit_is_named_by_its_sha256(build, record):
    program = build.folder / TAXSIM
    program.write_bytes(b'"cd2026110817"')
    sha256 = sha256_file(program)
    if record:
        entry = {"build": "cd2026110817", "sha256": sha256}
        (build.folder / record).write_text(json.dumps({TAXSIM: entry}))
    assert build(sha256).returncode == 0
    for named in (None, "cd2026110817", sha256[:12], COMMIT):
        _assert_stopped(build(named), f"build cd2026110817, SHA-256 {sha256}.")


@pytest.mark.parametrize(
    "program, message",
    [
        (None, "is missing or doesn't hold exactly one TAXSIM build name"),
        (b"no name", "is missing or doesn't hold exactly one TAXSIM build name"),
        (b'"cd20261203130"', "doesn't hold exactly one TAXSIM build name"),
        (b'"cd2026120313""cd2026110817"', "doesn't hold exactly one TAXSIM build name"),
        (b'"cdate-2025Aug23"', "TAXSIM build 2025Aug23, commit bbb"),
    ],
)
def test_a_missing_or_unusual_build_name_gets_a_clear_message(build, program, message):
    if program is not None:
        _install(build.folder, program, commit="b" * 40)
    _assert_stopped(build(COMMIT), message)


def test_the_guide_gives_the_deploy_command_for_the_pinned_version():
    guide = (REPO / "docs" / "security-and-deployment.md").read_text(encoding="utf-8")
    pinned = _versions()["policyengine-taxsim"]
    assert f"the pinned policyengine-taxsim {pinned}, whose TAXSIM build is" in guide
    assert re.search(
        r"^TAXSIM_BUILD=[0-9a-f]{40,64} modal deploy policyengine_taxsim/api\.py$",
        guide,
        re.MULTILINE,
    )
