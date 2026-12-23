"""Exercise explicit paths and bundled discovery with two pre-2021 records."""

import errno
import os
import platform
import shutil
import signal
import stat
import sys
from pathlib import Path

import pandas as pd
import pytest
from click.testing import CliRunner

from policyengine_taxsim.cli import cli
from policyengine_taxsim.runners import taxsim_runner
from policyengine_taxsim.runners.taxsim_runner import TaxsimExecutionError, TaxsimRunner

REPO_ROOT = Path(__file__).resolve().parent.parent
_EXE_NAMES = {
    "darwin": "taxsimtest-osx.exe",
    "linux": "taxsimtest-linux.exe",
    "windows": "taxsimtest-windows.exe",
}
EXE_NAME = _EXE_NAMES[platform.system().lower()]
BUNDLED = REPO_ROOT / "resources" / "taxsimtest" / EXE_NAME
requires_posix_modes = pytest.mark.skipif(
    sys.platform == "win32" or os.geteuid() == 0,
    reason="requires POSIX mode checks as a non-root user",
)

RECORDS = pd.DataFrame(
    {
        "taxsimid": [1, 2],
        "year": [2019, 2020],
        "state": [5, 33],
        "mstat": [1, 2],
        "page": [40, 45],
        "sage": [0, 43],
        "depx": [0, 2],
        "age1": [0, 4],
        "age2": [0, 9],
        "pwages": [50_000, 70_000],
        "swages": [0, 30_000],
    }
)
OUTPUTS = ["fiitax", "siitax", "fica"]

# Each way a caller can name the executable: (path as passed, the directory
# to run from so the relative spellings resolve to BUNDLED).
PATH_SPELLINGS = {
    "absolute-str": (str(BUNDLED), REPO_ROOT),
    "absolute-path": (BUNDLED, REPO_ROOT),
    "relative-with-directory": (
        str(Path("resources") / "taxsimtest" / EXE_NAME),
        REPO_ROOT,
    ),
    "bare-name": (EXE_NAME, BUNDLED.parent),
}


def _by_id(df):
    df = df.copy()
    df["taxsimid"] = df["taxsimid"].astype(float).astype(int)
    return df.set_index("taxsimid").sort_index()


@pytest.fixture(scope="module")
def default_results(tmp_path_factory):
    """Run the bundled binary through default discovery from outside the repo."""
    with pytest.MonkeyPatch.context() as mp:
        mp.chdir(tmp_path_factory.mktemp("taxsim-discovery"))
        results = _by_id(TaxsimRunner(RECORDS.copy()).run(show_progress=False))
    # Every record has wages, so each owes payroll tax: guards the equality
    # checks below against passing on an empty or all-zero run.
    assert list(results.index) == [1, 2]
    assert (results["fica"] > 0).all()
    return results


@pytest.mark.parametrize("spelling", PATH_SPELLINGS.values(), ids=list(PATH_SPELLINGS))
def test_runner_accepts_every_path_spelling(
    spelling, default_results, tmp_path, monkeypatch
):
    path, run_from = spelling
    monkeypatch.chdir(run_from)
    runner = TaxsimRunner(RECORDS.copy(), taxsim_path=path)

    assert isinstance(runner.taxsim_path, Path)
    assert runner.taxsim_path.is_absolute()
    assert runner.taxsim_path.resolve() == BUNDLED.resolve()

    # The path is fixed when the runner is built: moving elsewhere before
    # run() must not change which binary runs.
    monkeypatch.chdir(tmp_path)
    results = _by_id(runner.run(show_progress=False))

    pd.testing.assert_frame_equal(
        results[OUTPUTS], default_results[OUTPUTS], check_exact=True
    )


def test_runner_reports_missing_str_path(tmp_path):
    missing = str(tmp_path / "no-such-taxsim")
    with pytest.raises(FileNotFoundError, match="TAXSIM executable not found") as exc:
        TaxsimRunner(RECORDS.copy(), taxsim_path=missing)
    assert missing in str(exc.value)


@pytest.mark.parametrize(
    "spelling",
    [PATH_SPELLINGS["absolute-str"], PATH_SPELLINGS["bare-name"]],
    ids=["absolute", "bare-name"],
)
def test_cli_taxsim_path_option(spelling, default_results, tmp_path, monkeypatch):
    path, run_from = spelling
    input_file = tmp_path / "input.csv"
    output_file = tmp_path / "out.csv"
    RECORDS.to_csv(input_file, index=False)

    monkeypatch.chdir(run_from)
    result = CliRunner().invoke(
        cli,
        ["taxsim", str(input_file), "--taxsim-path", str(path), "-o", str(output_file)],
    )

    assert result.exit_code == 0, f"{result.output}\n{result.exception!r}"
    out = _by_id(pd.read_csv(output_file))
    assert list(out.index) == [1, 2]
    pd.testing.assert_frame_equal(
        out[OUTPUTS], default_results[OUTPUTS], check_exact=True
    )


@pytest.fixture
def literal_directory(tmp_path, monkeypatch):
    monkeypatch.setenv("TAXSIM_TEST_RELEASE", "expanded")
    directory = tmp_path / "$TAXSIM_TEST_RELEASE %TAXSIM_TEST_RELEASE% ! & files"
    directory.mkdir()
    return directory


def test_runner_keeps_literal_relative_path(
    literal_directory, default_results, tmp_path, monkeypatch
):
    relative = Path("bin") / EXE_NAME
    binary = literal_directory / relative
    binary.parent.mkdir()
    shutil.copy2(BUNDLED, binary)

    monkeypatch.chdir(literal_directory)
    runner = TaxsimRunner(RECORDS, taxsim_path=relative)
    assert runner.taxsim_path == Path.cwd() / relative
    monkeypatch.chdir(tmp_path)

    result = _by_id(runner.run(show_progress=False))
    pd.testing.assert_frame_equal(
        result[OUTPUTS], default_results[OUTPUTS], check_exact=True
    )


def test_cli_keeps_literal_absolute_path(literal_directory, default_results, tmp_path):
    binary = literal_directory / EXE_NAME
    shutil.copy2(BUNDLED, binary)
    input_file = tmp_path / "input.csv"
    output_file = tmp_path / "out.csv"
    RECORDS.to_csv(input_file, index=False)

    result = CliRunner().invoke(
        cli,
        [
            "taxsim",
            str(input_file),
            "--taxsim-path",
            str(binary),
            "-o",
            str(output_file),
        ],
    )

    assert result.exit_code == 0, f"{result.output}\n{result.exception!r}"
    out = _by_id(pd.read_csv(output_file))
    pd.testing.assert_frame_equal(
        out[OUTPUTS], default_results[OUTPUTS], check_exact=True
    )


@pytest.mark.skipif(sys.platform == "win32", reason="requires POSIX symlinks")
def test_runner_preserves_symlink_and_parent_component(tmp_path, monkeypatch):
    target = tmp_path / "target"
    child = target / "child"
    child.mkdir(parents=True)
    (tmp_path / "link").symlink_to(child, target_is_directory=True)
    shutil.copy2(BUNDLED, target / EXE_NAME)
    monkeypatch.chdir(tmp_path)

    relative = Path("link") / ".." / EXE_NAME
    runner = TaxsimRunner(RECORDS, taxsim_path=relative)
    assert runner.taxsim_path == Path.cwd() / relative


def test_runner_rejects_directory(tmp_path):
    directory = tmp_path / "taxsim-dir"
    directory.mkdir()
    with pytest.raises(IsADirectoryError, match="is a directory") as exc:
        TaxsimRunner(RECORDS, taxsim_path=directory)
    assert str(directory) in str(exc.value)


@pytest.mark.skipif(sys.platform == "win32", reason="requires POSIX named pipes")
def test_runner_rejects_named_pipe(tmp_path):
    pipe = tmp_path / "taxsim-pipe"
    os.mkfifo(pipe)

    with pytest.raises(ValueError, match="is not a regular file") as exc:
        TaxsimRunner(RECORDS, taxsim_path=pipe)

    assert str(pipe) in str(exc.value)


def _write_posix_taxsim(binary, mode):
    binary.write_text(
        "#!/bin/sh\n"
        "read -r header || exit 9\n"
        "printf 'taxsimid,fiitax,siitax,fica\\n1,100,20,30\\n'\n",
        encoding="ascii",
    )
    binary.chmod(mode)


@requires_posix_modes
def test_runner_rejects_non_executable_file_without_chmod(tmp_path):
    binary = tmp_path / "taxsim"
    _write_posix_taxsim(binary, 0o600)

    with pytest.raises(PermissionError, match="is not executable") as exc:
        TaxsimRunner(RECORDS, taxsim_path=binary)
    assert str(binary) in str(exc.value)
    assert stat.S_IMODE(binary.stat().st_mode) == 0o600


@pytest.mark.skipif(sys.platform == "win32", reason="requires POSIX execute access")
@pytest.mark.parametrize("supported", [True, False], ids=["supported", "unsupported"])
def test_runner_checks_effective_execute_access_when_supported(
    supported, tmp_path, monkeypatch
):
    binary = tmp_path / "taxsim"
    _write_posix_taxsim(binary, 0o700)

    def access(path, mode, *, effective_ids=False):
        assert path == binary
        assert mode == os.X_OK
        return effective_ids == supported

    monkeypatch.setattr(os, "access", access)
    monkeypatch.setattr(os, "supports_effective_ids", {access} if supported else set())

    assert TaxsimRunner(RECORDS, taxsim_path=binary).taxsim_path == binary


@pytest.mark.parametrize(
    ("kind", "diagnostic"),
    [
        ("directory", "TAXSIM path is a directory"),
        pytest.param(
            "non-executable",
            "TAXSIM file is not executable",
            marks=requires_posix_modes,
        ),
    ],
)
def test_cli_rejects_invalid_taxsim_path(kind, diagnostic, tmp_path):
    binary = tmp_path / "taxsim"
    if kind == "directory":
        binary.mkdir()
    else:
        _write_posix_taxsim(binary, 0o600)
    input_file = tmp_path / "input.csv"
    RECORDS.to_csv(input_file, index=False)

    result = CliRunner().invoke(
        cli, ["taxsim", str(input_file), "--taxsim-path", str(binary)]
    )

    assert result.exit_code == 1
    assert f"Error: {diagnostic}: {binary}\n" in result.output


@pytest.mark.skipif(sys.platform == "win32", reason="requires POSIX direct execution")
def test_runner_explains_exec_format_error(tmp_path):
    binary = tmp_path / "taxsim"
    binary.write_text("exit 0\n", encoding="ascii")
    binary.chmod(0o700)

    with pytest.raises(
        TaxsimExecutionError, match="POSIX wrappers need a shebang"
    ) as exc:
        TaxsimRunner(RECORDS, taxsim_path=binary).run(show_progress=False)

    assert str(binary) in str(exc.value)
    assert isinstance(exc.value.__cause__, OSError)
    assert exc.value.__cause__.errno == errno.ENOEXEC


def test_runner_names_selected_path_when_launch_error_omits_it(tmp_path, monkeypatch):
    binary = tmp_path / EXE_NAME
    shutil.copy2(BUNDLED, binary)
    error = OSError("could not start process")

    def fail_launch(*args, **kwargs):
        raise error

    monkeypatch.setattr(taxsim_runner.subprocess, "run", fail_launch)
    with pytest.raises(TaxsimExecutionError, match="could not start process") as exc:
        TaxsimRunner(RECORDS, taxsim_path=binary).run(show_progress=False)

    assert str(binary) in str(exc.value)
    assert exc.value.__cause__ is error


@pytest.mark.skipif(sys.platform == "win32", reason="requires POSIX shell scripts")
@pytest.mark.parametrize(
    ("script", "diagnostic"),
    [
        pytest.param("exit 23", "exit code 23", id="silent-exit"),
        pytest.param(
            "echo 'wrapper failed' >&2\nexit 23",
            "exit code 23)\nwrapper failed",
            id="stderr",
        ),
        pytest.param("kill -TERM $$", f"signal {signal.SIGTERM}", id="signal"),
    ],
)
def test_runner_reports_failed_process(script, diagnostic, tmp_path):
    binary = tmp_path / "taxsim"
    binary.write_text(f"#!/bin/sh\n{script}\n", encoding="ascii")
    binary.chmod(0o700)

    with pytest.raises(TaxsimExecutionError) as exc:
        TaxsimRunner(RECORDS, taxsim_path=binary).run(show_progress=False)

    assert str(binary) in str(exc.value)
    assert diagnostic in str(exc.value)


@requires_posix_modes
def test_cli_path_option_accepts_execute_only_file(tmp_path):
    binary = tmp_path / "taxsim"
    binary.touch()
    binary.chmod(0o100)
    option = next(
        param for param in cli.commands["taxsim"].params if param.name == "taxsim_path"
    )

    assert option.type.convert(str(binary), option, None) == str(binary)


@requires_posix_modes
def test_runner_keeps_private_executable_mode(tmp_path):
    directory = tmp_path / 'taxsim "quoted"\nfiles'
    directory.mkdir()
    binary = directory / "taxsim"
    _write_posix_taxsim(binary, 0o700)

    result = TaxsimRunner(RECORDS, taxsim_path=binary).run(show_progress=False)

    assert result[OUTPUTS].values.tolist() == [[100, 20, 30]]
    assert stat.S_IMODE(binary.stat().st_mode) == 0o700


@requires_posix_modes
def test_runner_repairs_only_missing_bundled_execute_access(tmp_path, monkeypatch):
    checkout = tmp_path / "checkout"
    module = checkout / "policyengine_taxsim" / "runners" / "taxsim_runner.py"
    module.parent.mkdir(parents=True)
    monkeypatch.setattr(taxsim_runner, "__file__", str(module))
    binary = checkout / "resources" / "taxsimtest" / EXE_NAME
    binary.parent.mkdir(parents=True)
    _write_posix_taxsim(binary, 0o644)
    monkeypatch.chdir(tmp_path)

    runner = TaxsimRunner(RECORDS)
    assert runner.taxsim_path == binary.resolve()
    assert stat.S_IMODE(binary.stat().st_mode) == 0o744

    def deny_chmod(*args, **kwargs):
        raise OSError("read-only install")

    with monkeypatch.context() as mp:
        mp.setattr(os, "chmod", deny_chmod)
        result = TaxsimRunner(RECORDS).run(show_progress=False)

    assert result[OUTPUTS].values.tolist() == [[100, 20, 30]]


@pytest.mark.skipif(sys.platform != "win32", reason="requires a Windows drive")
def test_runner_anchors_windows_drive_relative_path(
    default_results, tmp_path, monkeypatch
):
    if not tmp_path.drive.endswith(":"):
        pytest.skip("temporary directory has no drive letter")
    original = tmp_path / "original"
    original.mkdir()
    binary = original / EXE_NAME
    shutil.copy2(BUNDLED, binary)

    monkeypatch.chdir(original)
    runner = TaxsimRunner(RECORDS, taxsim_path=f"{binary.drive}{binary.name}")
    assert runner.taxsim_path == Path.cwd() / EXE_NAME
    assert runner.taxsim_path.is_absolute()
    monkeypatch.chdir(tmp_path)

    result = _by_id(runner.run(show_progress=False))
    pd.testing.assert_frame_equal(
        result[OUTPUTS], default_results[OUTPUTS], check_exact=True
    )


@pytest.mark.skipif(sys.platform != "win32", reason="requires Windows cmd.exe")
@pytest.mark.parametrize("system_root", ["inherited", "missing", "relative"])
def test_runner_keeps_literal_windows_batch_path(
    system_root, literal_directory, monkeypatch
):
    wrapper = literal_directory / "taxsim.cmd"
    wrapper.write_text(
        "@echo off\n"
        'if not exist "%SystemRoot%\\System32\\cmd.exe" exit /b 10\n'
        'set /p "header="\n'
        "if not defined header exit /b 9\n"
        "echo taxsimid,fiitax,siitax,fica\n"
        "echo 1,100,20,30\n"
        "exit /b 0\n",
        encoding="ascii",
    )
    if system_root == "missing":
        monkeypatch.delenv("SystemRoot", raising=False)
    elif system_root == "relative":
        monkeypatch.chdir(literal_directory)
        monkeypatch.setenv("SystemRoot", "relative")

    result = TaxsimRunner(RECORDS, taxsim_path=wrapper).run(show_progress=False)

    assert result[OUTPUTS].values.tolist() == [[100, 20, 30]]


@pytest.mark.skipif(sys.platform != "win32", reason="requires Windows batch setup")
def test_runner_names_wrapper_when_windows_directory_lookup_fails(
    tmp_path, monkeypatch
):
    wrapper = tmp_path / "taxsim.cmd"
    wrapper.touch()

    def fail_lookup(get_directory):
        raise OSError("directory lookup failed")

    monkeypatch.setattr(taxsim_runner, "_windows_directory", fail_lookup)
    with pytest.raises(TaxsimExecutionError, match="batch wrapper setup failed") as exc:
        TaxsimRunner(RECORDS, taxsim_path=wrapper).run(show_progress=False)

    assert str(wrapper) in str(exc.value)
    assert isinstance(exc.value.__cause__, OSError)


def test_empty_string_taxsim_path_uses_discovery(default_results):
    runner = TaxsimRunner(RECORDS, taxsim_path="")
    assert runner.taxsim_path.is_file()
    result = _by_id(runner.run(show_progress=False))
    pd.testing.assert_frame_equal(
        result[OUTPUTS], default_results[OUTPUTS], check_exact=True
    )


@requires_posix_modes
@pytest.mark.parametrize("slot_kind", ["directory", "external-symlink"])
def test_discovery_skips_invalid_checkout_slot(slot_kind, tmp_path, monkeypatch):
    checkout = tmp_path / "checkout"
    module = checkout / "policyengine_taxsim" / "runners" / "taxsim_runner.py"
    module.parent.mkdir(parents=True)
    monkeypatch.setattr(taxsim_runner, "__file__", str(module))
    checkout_slot = checkout / "resources" / "taxsimtest" / EXE_NAME
    checkout_slot.parent.mkdir(parents=True)

    external = tmp_path / "external_secret"
    if slot_kind == "directory":
        checkout_slot.mkdir()
    else:
        _write_posix_taxsim(external, 0o600)
        checkout_slot.symlink_to(external)

    prefix = tmp_path / "prefix"
    installed = prefix / "share" / "policyengine_taxsim" / "taxsimtest" / EXE_NAME
    installed.parent.mkdir(parents=True)
    _write_posix_taxsim(installed, 0o700)
    monkeypatch.setattr(sys, "prefix", str(prefix))
    monkeypatch.setattr(sys, "base_prefix", str(prefix))
    monkeypatch.chdir(tmp_path)

    runner = TaxsimRunner(RECORDS)
    assert runner.taxsim_path == installed
    if slot_kind == "external-symlink":
        assert stat.S_IMODE(external.stat().st_mode) == 0o600


@pytest.mark.skipif(sys.platform == "win32", reason="requires POSIX shell scripts")
def test_runner_preserves_exit_diagnostic_on_non_utf8_stderr(tmp_path):
    binary = tmp_path / "taxsim"
    binary.write_text("#!/bin/sh\nprintf '\\377\\n' >&2\nexit 23\n", encoding="ascii")
    binary.chmod(0o700)

    with pytest.raises(TaxsimExecutionError, match="exit code 23") as exc:
        TaxsimRunner(RECORDS, taxsim_path=binary).run(show_progress=False)

    assert str(binary) in str(exc.value)
    assert "\ufffd" in str(exc.value)
