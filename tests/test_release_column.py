"""Release-labelled TAXSIM output and binary verification."""

import re
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pandas as pd
import pytest

from policyengine_taxsim.runners.remote_taxsim_runner import RemoteTaxsimRunner
from policyengine_taxsim.runners.stitched_runner import StitchedRunner
from policyengine_taxsim.runners.taxsim_runner import TaxsimRunner, _build_stamp_date
from scripts import update_taxsim_binaries as update


def mixed_output(stamp, trailing=""):
    return (
        "taxsimid,year,state,fiitax,siitax,fica,frate,srate,ficar,tfica,"
        f"v10,v11,v12,{stamp}{trailing}\n"
        f"1,2024,5,100,20,30,10,5,7.65,15,50000,100,50,0{trailing}\n"
        f"2,2024,5,200,40,60,10,5,7.65,30,0{trailing}\n"
    )


@pytest.mark.parametrize(
    "stamp, trailing",
    [
        ("taxsim_75_0_0", ""),
        ('"taxsim_75_0_0$params ratmul=1  "', ""),
        ('"taxsim_75_0_0&params ratmul=1"', ""),
        ("taxsim_75_0_0_rc_1", ""),
        ("taxsim_75_0_0", ","),
    ],
)
def test_mixed_idtl_release(tmp_path, stamp, trailing):
    runner = TaxsimRunner.__new__(TaxsimRunner)
    old = tmp_path / "build.csv"
    new = tmp_path / "release.csv"
    old.write_text(mixed_output("cd2026120313", trailing))
    new.write_text(mixed_output(stamp, trailing))
    expected = runner._parse_taxsim_output(str(old))
    result = runner._parse_taxsim_output(str(new))
    column = stamp.strip('"').strip()
    assert result.loc[1, ["v10", "v11", "v12"]].isna().all()
    assert result[column].tolist() == [0, 0]
    assert runner.binary_build_date == re.split("[$&]", column)[0]
    pd.testing.assert_frame_equal(
        result, expected.rename(columns={"cd2026120313": column})
    )


def test_remote_release():
    runner = RemoteTaxsimRunner.__new__(RemoteTaxsimRunner)
    result = runner._parse_response(mixed_output("taxsim_75_0_0"))
    assert result.loc[1, ["v10", "v11", "v12"]].isna().all()
    assert result["taxsim_75_0_0"].tolist() == [0, 0]


@pytest.mark.parametrize("stamp", ["taxsim_75_0_0", "cd2026120313$params ratmul=1"])
@patch("policyengine_taxsim.runners.taxsim_runner.TaxsimRunner")
def test_stitched_release(mock_runner, stamp):
    inputs = pd.DataFrame(
        {"taxsimid": [1], "year": [2020], "state": [5], "mstat": [1], "pwages": [50000]}
    )
    mock_runner.return_value.run.return_value = pd.DataFrame(
        {"taxsimid": [1], "fiitax": [100], stamp: [0]}
    )
    result = StitchedRunner(inputs).run(show_progress=False)
    assert result["fiitax"].dtype == "float64"
    assert pd.api.types.is_integer_dtype(result[stamp])


@pytest.mark.parametrize(
    "name",
    [
        "taxsim_75_0",
        "taxsim_075_0_0",
        "taxsimid",
        "taxsim_75_0_0x",
        "taxsim_75_0_0_rcA",
        "taxsim_75_0_0_",
        "taxsim_75_0_0__1",
        "taxsim_75_0_0_rc_",
        "taxsim_75_0_0.1",
        "taxsim_75_0_0-rc.1",
        "taxsim_75_0_0 extra",
    ],
)
def test_invalid_release(name):
    assert _build_stamp_date(name) is None


def linux_executable(folder):
    path = folder / "taxsimtest-linux.exe"
    header = bytearray(64)
    header[:5] = b"\x7fELF\x02"
    header[18] = 0x3E
    path.write_bytes(header + b'\x00"cd2026120313\x00')
    return path


@pytest.mark.parametrize(
    "printed, release, build, mismatch",
    [
        ("taxsim_75_0_0", "75.0.0", "2026120313", None),
        ("taxsim_75_0_0_rc_1", "75.0.0-rc.1", "2026120313", None),
        ("taxsim_75_0_0", "75.0.1", "2026120313", ("taxsim_75_0_0", "75.0.1")),
        ("taxsim_75_0_0", "none", "2026120313", ("taxsim_75_0_0", "none")),
        ("taxsim_75_0_0", "75.0.0", "2026120314", ("2026120314", "cd2026120313")),
        # The printed name fits the report, but no release has such a number.
        ("taxsim_none", "none", "2026120313", ("none",)),
        ("taxsim_075_0_0", "075.0.0", "2026120313", ("075.0.0",)),
        ("taxsim_75_0_0_rc_1", "75.0.0-rc_1", "2026120313", ("75.0.0-rc_1",)),
        ("taxsim_75_0_0_rc_", "75.0.0-rc.", "2026120313", ("75.0.0-rc.",)),
        ("taxsim_75_0_0_RC_1", "75.0.0-RC.1", "2026120313", ("75.0.0-RC.1",)),
        ("taxsim_75_0_0", "75.0.0 extra", "2026120313", ("release ''",)),
        ("taxsim_75_0_0", "75.0.0", "2026120313 extra", ("build None",)),
        ("taxsim_75_0_0$x", "75.0.0", "2026120313", ("taxsim_75_0_0$x",)),
    ],
)
def test_release_probe(tmp_path, monkeypatch, printed, release, build, mismatch):
    path = linux_executable(tmp_path)
    monkeypatch.setattr(update, "smoke_run", lambda executable: printed)

    def version(executable, text):
        assert (executable, text) == (path, "version\n")
        return (
            f" TAXSIM: Version of  {build}\n"
            f" TAXSIM: Release: {release}\n"
            " TAXSIM: Commit: abc123\n"
        ), ""

    monkeypatch.setattr(update, "probe", version)
    if mismatch:
        with pytest.raises(update.UpdateError) as exc:
            update.check_executable(path.name, path, True, False)
        for value in mismatch:
            assert value in str(exc.value)
    else:
        assert (
            update.check_executable(path.name, path, True, False)[2] == "cd2026120313"
        )


def test_a_build_without_a_release_needs_no_version_probe(tmp_path, monkeypatch):
    path = linux_executable(tmp_path)
    monkeypatch.setattr(update, "smoke_run", lambda executable: "cd2026120313")

    def fail(executable, text):
        raise AssertionError("the version probe ran")

    monkeypatch.setattr(update, "probe", fail)
    assert update.check_executable(path.name, path, True, False)[2] == "cd2026120313"


def answer(monkeypatch, stdout, stderr=b"", code=0):
    """Make subprocess.run return these bytes, as a command would print them."""

    def result(cmd, **kwargs):
        assert not {"text", "encoding", "errors"} & kwargs.keys()
        if code and kwargs["check"]:
            raise subprocess.CalledProcessError(code, cmd, stdout, stderr)
        return subprocess.CompletedProcess(cmd, code, stdout, stderr)

    monkeypatch.setattr(update.subprocess, "run", result)


@pytest.fixture
def executable(tmp_path):
    path = tmp_path / "taxsim"
    path.write_bytes(b"")
    return path


def test_a_probe_runs_in_its_own_folder_with_a_time_limit(executable, monkeypatch):
    calls = []

    def result(cmd, **kwargs):
        assert cmd == [str(executable)]
        assert kwargs["capture_output"] and kwargs["timeout"] == 120
        assert list(Path(kwargs["cwd"]).iterdir()) == []
        calls.append((kwargs["cwd"], kwargs["input"]))
        results = b'taxsimid,year,"cd2026120313"\r\n1.,2021,0\r\n'
        return subprocess.CompletedProcess(cmd, 0, results, b"note \xff")

    monkeypatch.setattr(update.subprocess, "run", result)
    output, errors = update.probe(executable, "version\n")
    assert output == 'taxsimid,year,"cd2026120313"\n1.,2021,0\n'
    assert errors == "note \ufffd"
    assert update.smoke_run(executable) == "cd2026120313"
    assert [text for _, text in calls] == [b"version\n", update.PROBE_INPUT.encode()]
    assert not any(Path(folder).exists() for folder, _ in calls)


@pytest.mark.parametrize(
    "last, name",
    [
        ('"cd2026120313"', "cd2026120313"),
        ('"taxsim_75_0_0  "', "taxsim_75_0_0"),
        (' "cd2026120313"', "cd2026120313"),
        ('\t"cd2026120313" ', "cd2026120313"),
        ("cd2026120313", "cd2026120313"),
        ('"taxsim_75_0_0$params a=1, b=2"', "taxsim_75_0_0$params a=1, b=2"),
        ('"a""b","cd2026120313"', "cd2026120313"),
    ],
)
def test_smoke_run_reads_the_last_column(executable, monkeypatch, last, name):
    answer(monkeypatch, f"taxsimid,year,{last}\r\n1.,2021,0\r\n".encode())
    assert update.smoke_run(executable) == name


@pytest.mark.parametrize(
    "last",
    [
        '"taxsim_75_0_0',
        'taxsim_75_0_0"',
        '"taxsim_75_0_0"x',
        ' "v12,taxsim_75_0_0',
        'v12",taxsim_75_0_0',
    ],
)
def test_smoke_run_refuses_a_misplaced_quote(executable, monkeypatch, last):
    answer(monkeypatch, f"taxsimid,year,{last}\n1.,2021,0\n".encode())
    with pytest.raises(update.UpdateError, match="unreadable results"):
        update.smoke_run(executable)


@pytest.mark.parametrize("row", ['1.,"2021,0', '1.,"2021"x,0', '1.,"2021" ,0'])
def test_smoke_run_refuses_a_row_the_runner_cannot_read(executable, monkeypatch, row):
    text = f'taxsimid,year,"cd2026120313"\n{row}\n'
    with pytest.raises(ValueError):
        TaxsimRunner.__new__(TaxsimRunner)._taxsim_csv_records(text)
    answer(monkeypatch, text.encode())
    with pytest.raises(update.UpdateError, match="unreadable results"):
        update.smoke_run(executable)


def test_smoke_run_reads_a_quoted_id(executable, monkeypatch):
    answer(monkeypatch, b'taxsimid,year,"cd2026120313"\n"1.",2021,0\n')
    assert update.smoke_run(executable) == "cd2026120313"


@pytest.mark.parametrize("stdout", [b"", b"taxsimid,year\n", b"taxsimid,year\n2,x\n"])
def test_smoke_run_refuses_missing_results(executable, monkeypatch, stdout):
    answer(monkeypatch, stdout, stderr=b"STOP input error")
    with pytest.raises(
        update.UpdateError, match="STOP input error|unexpected probe output"
    ):
        update.smoke_run(executable)


def test_a_probe_refuses_unreadable_output(executable, monkeypatch):
    answer(monkeypatch, b"taxsimid,year\n1.,2021\xff\n")
    with pytest.raises(update.UpdateError, match="unreadable output"):
        update.smoke_run(executable)


def test_a_failed_probe_shows_what_it_printed(executable, monkeypatch):
    # An error exit counts even after readable results.
    answer(monkeypatch, b"taxsimid,year\n1.,2021\xff\n", stderr=b"bad\xfe", code=2)
    with pytest.raises(update.UpdateError, match="exit 2") as caught:
        update.smoke_run(executable)
    assert "2021\ufffd" in str(caught.value) and "bad\ufffd" in str(caught.value)
    answer(monkeypatch, b"taxsimid,year\n1.,2021\n", code=2)
    with pytest.raises(update.UpdateError, match="exit 2"):
        update.smoke_run(executable)


def test_run_reads_windows_line_endings(monkeypatch):
    answer(monkeypatch, b"one\r\ntwo\r\n")
    assert update.run(["git", "--version"]) == "one\ntwo\n"


def test_run_refuses_unreadable_output_but_shows_unreadable_errors(monkeypatch):
    answer(monkeypatch, b"tag-\xff\n")
    with pytest.raises(update.UpdateError, match="unreadable"):
        update.run(["git", "describe"])
    answer(monkeypatch, b"", stderr=b"fatal \xff", code=128)
    with pytest.raises(update.CommandError, match="fatal \ufffd"):
        update.run(["git", "describe"])


@pytest.mark.parametrize(
    "error",
    [
        subprocess.TimeoutExpired("taxsim", 120),
        PermissionError("denied"),
        BlockingIOError("busy"),
    ],
)
def test_an_executable_that_fails_to_run_gives_an_update_error(
    executable, monkeypatch, error
):
    def fail(cmd, **kwargs):
        raise error

    monkeypatch.setattr(update.subprocess, "run", fail)
    with pytest.raises(update.UpdateError):
        update.probe(executable, "version\n")


def test_a_probe_without_a_work_folder_gives_an_update_error(executable, monkeypatch):
    def fail():
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(update.tempfile, "TemporaryDirectory", fail)
    with pytest.raises(update.UpdateError, match="No space left"):
        update.probe(executable, "version\n")


def test_a_command_that_fails_to_start_is_not_a_command_error(monkeypatch):
    def fail(cmd, **kwargs):
        raise PermissionError("denied")

    monkeypatch.setattr(update.subprocess, "run", fail)
    # Only a command that ran can say that a commit has no tag.
    with pytest.raises(update.UpdateError) as caught:
        update.run(["git", "describe"])
    assert not isinstance(caught.value, update.CommandError)


@pytest.mark.parametrize(
    "error, expected",
    [
        (update.CommandError("no tag"), "archive reached"),
        (update.UpdateError("git did not finish"), "git did not finish"),
    ],
)
def test_only_a_missing_tag_makes_a_local_build_untagged(
    tmp_path, monkeypatch, error, expected
):
    (tmp_path / "tools").mkdir()
    (tmp_path / "tools" / "build.sh").touch()
    monkeypatch.setattr(update, "HOST_PLATFORM", "linux")

    def run(cmd, **kwargs):
        if "describe" in cmd:
            raise error
        return "abc123\n"

    def archive(cmd, **kwargs):
        raise update.UpdateError("archive reached")

    monkeypatch.setattr(update, "run", run)
    monkeypatch.setattr(update.subprocess, "run", archive)
    args = SimpleNamespace(source=tmp_path, ref="HEAD")
    with pytest.raises(update.UpdateError, match=expected):
        update.build_local(args, [update.PLATFORM_FILES["linux"]], tmp_path)
