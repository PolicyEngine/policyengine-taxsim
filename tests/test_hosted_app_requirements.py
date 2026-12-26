"""The hosted app installs one fixed set of packages (deploy/)."""

import hashlib
import importlib.util
import json
import re
import runpy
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

# The pinned policyengine-taxsim, the build name of its Linux TAXSIM program, and
# the TAXSIM_BUILD that deploys it. Written down here so that a change to the pin
# or to the guide alone fails a test.
PINNED = (
    "3.8.3",
    "cd2026120313",
    "9465d26410e1adc4cb0aebf2d70de0ee8c435fa3",
)

# A made-up program built from source, and its entry in BUILD.json. The bundled
# program can also come from NBER, which has no commit and no such entry.
BUILD, COMMIT = "cd2026010203", "a1b2c3d4e5" * 4
PROGRAM = f'\x7fELF"{BUILD}\0'.encode()
RECORD = {
    "source": "policyengine-taxsim-local",
    "repo": "PolicyEngine/taxsim",
    "tag": None,
    "commit": COMMIT,
    "build_stamp": BUILD,
    "sha256": hashlib.sha256(PROGRAM).hexdigest(),
    "size_bytes": len(PROGRAM),
    "format": "ELF",
}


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


def _install(folder, program=PROGRAM, **changes):
    """Put a program and its BUILD.json where pip puts the package's."""
    (folder / TAXSIM).write_bytes(program)
    checksum = {"sha256": sha256_file(folder / TAXSIM), "size_bytes": len(program)}
    entry = {**RECORD, **checksum, **changes}
    record = {"schema_version": 1, "binaries": {TAXSIM: entry}}
    (folder / "BUILD.json").write_text(json.dumps(record))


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


def test_the_image_builds_for_the_bundled_program(build):
    """By its commit if BUILD.json lists it, otherwise by its SHA-256."""
    for name in (TAXSIM, "BUILD.json", "manifest.json"):
        if (BUNDLED / name).exists():
            shutil.copy(BUNDLED / name, build.folder)
    recorded = {}
    if (BUNDLED / "BUILD.json").exists():
        recorded = json.loads((BUNDLED / "BUILD.json").read_text())["binaries"]
    sha256 = sha256_file(BUNDLED / TAXSIM)
    value = recorded[TAXSIM]["commit"] if TAXSIM in recorded else sha256
    step = build(value)
    assert (step.returncode, step.stderr) == (0, "")
    _assert_stopped(build(None), f"TAXSIM_BUILD={value} modal deploy")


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
        PINNED[2],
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
    program = PROGRAM + b"changed"
    _install(build.folder, program, commit=other)
    _assert_stopped(build(COMMIT), f"TAXSIM build {BUILD}, commit {other}.")
    assert build(other).returncode == 0

    # The same record next to a program that it doesn't describe.
    _install(build.folder, program, sha256=RECORD["sha256"])
    _assert_stopped(build(COMMIT), "isn't the program that the record")


@pytest.mark.parametrize("record", ["manifest.json", None])
@pytest.mark.parametrize("literal", ["cd2026110817", "cdate-2025Aug23"])
def test_a_program_without_a_recorded_commit_is_named_by_its_sha256(
    build, literal, record
):
    program, name = build.folder / TAXSIM, literal.removeprefix("cdate-")
    program.write_bytes(f'"{literal}"'.encode())
    sha256 = sha256_file(program)
    if record:
        entry = {"build": name, "sha256": sha256}
        (build.folder / record).write_text(json.dumps({TAXSIM: entry}))
    assert build(sha256).returncode == 0
    for named in (None, name, sha256[:12], sha256[:40], "0" * 64, COMMIT):
        _assert_stopped(build(named), f"build {name}, SHA-256 {sha256}.")


@pytest.mark.parametrize(
    "program, message",
    [
        (None, "is missing or doesn't hold exactly one TAXSIM build name"),
        (b"no name", "is missing or doesn't hold exactly one TAXSIM build name"),
        (b'"cd20260102030"', "doesn't hold exactly one TAXSIM build name"),
        (b'"cd2026010203""cd2026110817"', "doesn't hold exactly one TAXSIM build name"),
    ],
)
def test_a_missing_or_unusual_build_name_stops_every_value(build, program, message):
    if program is not None:
        _install(build.folder, program)
    for named in (COMMIT, hashlib.sha256(program or b"").hexdigest()):
        _assert_stopped(build(named), message)


@pytest.mark.parametrize(
    "changes, message",
    [
        ({"commit": "main"}, "bad or missing commit"),
        ({"commit": COMMIT[:12]}, "bad or missing commit"),
        ({"commit": COMMIT.upper()}, "bad or missing commit"),
        ({"commit": COMMIT + "\n"}, "bad or missing commit"),
        ({"commit": None}, "bad or missing commit"),
        ({"commit": int("1" * 40)}, "bad or missing commit"),
        ({"build_stamp": "main"}, "bad or missing build_stamp"),
        ({"build_stamp": None}, "bad or missing build_stamp"),
        ({"build_stamp": "cd2026100100"}, "isn't the program that the record"),
        ({"sha256": "0" * 64}, "isn't the program that the record"),
        ({"size_bytes": 1}, "size_bytes does not match"),
    ],
)
def test_a_build_record_has_to_be_valid_and_the_programs_own(build, changes, message):
    _install(build.folder, **changes)
    for named in (str(changes.get("commit")), COMMIT, RECORD["sha256"]):
        step = build(named)
        _assert_stopped(step, message, TAXSIM)
        assert len(step.stderr.splitlines()) == 1


def test_the_two_records_cannot_both_list_the_program(build):
    """Whatever the second entry says: here, NBER's 3.3.4 program or this one."""
    _install(build.folder)
    nber = "3f3322be969f787c47790bdf481e2528c6315496ea1a1564ae5dbbf1c9efe5b4"
    for entry in (
        {"build": "cd2026110817", "sha256": nber, "size_bytes": 2217760},
        {"build": BUILD, "sha256": RECORD["sha256"], "size_bytes": len(PROGRAM)},
    ):
        (build.folder / "manifest.json").write_text(json.dumps({TAXSIM: entry}))
        for named in (COMMIT, RECORD["sha256"], entry["sha256"]):
            step = build(named)
            _assert_stopped(
                step, "BUILD.json contradicts", "also listed in manifest.json"
            )
            assert len(step.stderr.splitlines()) == 1


def test_the_build_record_has_to_match_the_other_programs_too(build):
    """An entry for another platform is checked if that program is there."""
    _install(build.folder)
    data = json.loads((build.folder / "BUILD.json").read_text())
    other = "taxsimtest-osx.exe"
    data["binaries"][other] = {**RECORD, "format": "Mach-O"}
    (build.folder / "BUILD.json").write_text(json.dumps(data))
    assert build(COMMIT).returncode == 0
    (build.folder / other).write_bytes(b"changed")
    step = build(COMMIT)
    _assert_stopped(step, "BUILD.json contradicts", other, "sha256 does not match")
    assert len(step.stderr.splitlines()) == 1


@pytest.mark.parametrize(
    "changes",
    [{"sha256": "0" * 64}, {"build": "cd2026110117"}, {"build": None}],
)
def test_an_nber_record_has_to_be_the_programs_own(build, changes):
    (build.folder / TAXSIM).write_bytes(PROGRAM)
    entry = {"build": BUILD, "sha256": RECORD["sha256"], **changes}
    (build.folder / "manifest.json").write_text(json.dumps({TAXSIM: entry}))
    for named in (RECORD["sha256"], entry["sha256"]):
        step = build(named)
        _assert_stopped(step, "isn't the program that the record")
        assert len(step.stderr.splitlines()) == 1


@pytest.mark.parametrize("name", ["BUILD.json", "manifest.json"])
@pytest.mark.parametrize(
    "text",
    [b"", b"{", b"\xff", b"null", b"[]", b'"text"', b'{"binaries": []}']
    + [b'{"schema_version": 1, "binaries": {"%s": []}}' % TAXSIM.encode()]
    + [b'{"%s": %s}' % (TAXSIM.encode(), entry) for entry in (b"null", b'"text"')],
)
def test_a_malformed_record_file_gets_one_clear_line(build, name, text):
    (build.folder / TAXSIM).write_bytes(PROGRAM)
    (build.folder / name).write_bytes(text)
    for named in (None, COMMIT, RECORD["sha256"]):
        step = build(named)
        _assert_stopped(step, f"{name} is malformed: ", "Check the policyengine-taxsim")
        assert len(step.stderr.splitlines()) == 1


def _nested(levels):
    return b"[" * levels + b"]" * levels


@pytest.mark.parametrize("name", ["BUILD.json", "manifest.json"])
def test_a_deeply_nested_record_file_gets_one_clear_line(build, name):
    # Python 3.11, which the image uses, stops reading at about 1,000 levels;
    # later versions go deeper.
    (build.folder / TAXSIM).write_bytes(PROGRAM)
    (build.folder / name).write_bytes(_nested(200_000))
    for named in (None, COMMIT, RECORD["sha256"]):
        step = build(named)
        _assert_stopped(step, f"{name} is malformed: ", "a JSON array")
        assert "Check the policyengine-taxsim" in step.stderr
        assert len(step.stderr.splitlines()) == 1


@pytest.mark.parametrize("name", ["BUILD.json", "manifest.json"])
def test_no_depth_of_nesting_gives_a_traceback(monkeypatch, tmp_path, name):
    """Reading a record can work at one point of the script and fail at the
    next, which is a few calls deeper, or when a message quotes the value."""
    monkeypatch.syspath_prepend(REPO / "policyengine_taxsim" / "core")
    problem = runpy.run_path(str(REPO / "deploy" / "check_taxsim_build.py"))["problem"]
    _install(tmp_path)
    if name == "BUILD.json":
        text = b'{"schema_version": %s, "binaries": {}}'
    else:
        text = b'{"taxsimtest-osx.exe": {"note": %s}}'
    for levels in range(1, sys.getrecursionlimit() + 10):
        (tmp_path / name).write_bytes(text % _nested(levels))
        reason = problem(tmp_path / TAXSIM, ascii(COMMIT))
        if name == "BUILD.json" or reason:
            assert re.search(r"(BUILD|manifest)\.json is malformed: ", reason)
            assert len(reason.splitlines()) == 1


def test_the_guide_gives_the_deploy_command_for_the_pinned_version():
    guide = (REPO / "docs" / "security-and-deployment.md").read_text(encoding="utf-8")
    version, build_name, value = PINNED
    assert str(_versions()["policyengine-taxsim"]) == version
    assert re.findall(
        r"the pinned policyengine-taxsim (\S+), whose TAXSIM build is `(\S+)`", guide
    ) == [(version, build_name)]
    assert re.findall(r"^TAXSIM_BUILD=.*", guide, re.MULTILINE) == [
        f"TAXSIM_BUILD={value} modal deploy policyengine_taxsim/api.py"
    ]
