"""Line endings of what the stdin drop-in command writes to stdout.

CPython's stdout is a text stream that turns each "\\n" it is given into
the platform line separator (on Windows it is opened with newline=None,
so "\\n" becomes "\\r\\n"; elsewhere with newline="\\n"). The command must
therefore hand it "\\n"-terminated text. pandas' ``to_csv`` defaults its
line terminator to ``os.linesep``, so on Windows each CSV line ended in
"\\r\\r\\n" after stdout translated the "\\n" again.

Invariants, for CSV, idtl=5 text and mixed output:

- Every line written ends in exactly one ``os.linesep``.
- Differential: the bytes written on Windows equal the bytes written
  elsewhere with each "\\n" replaced by "\\r\\n".
- The CSV parses back to the same frame as the results' own CSV.

The emulated tests run everywhere; the console-script test checks the real
stdout, and CI runs it on windows-latest.
"""

import importlib
import io
import os
import shutil
import subprocess

import pandas as pd
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

# The package re-exports the ``cli`` group, which shadows the module name.
CLI_MODULE = importlib.import_module("policyengine_taxsim.cli")

POSIX = "\n"
WINDOWS = "\r\n"


def _write(input_df, results_df, separator):
    """Bytes ``_emit_results`` writes to stdout on a platform whose line
    separator is ``separator``: os.linesep is ``separator`` and the stream
    translates each "\\n" to it, as CPython's stdout does."""
    buffer = io.BytesIO()
    stream = io.TextIOWrapper(buffer, encoding="utf-8", newline=separator)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(os, "linesep", separator)
        CLI_MODULE._emit_results(input_df, results_df, stream)
        stream.flush()
    return buffer.getvalue()


def _assert_one_separator_per_line(written, separator):
    lines = written.split(separator.encode())
    assert lines[-1] == b"", f"does not end in {separator!r}: {written!r}"
    assert not any(b"\r" in line or b"\n" in line for line in lines), (
        f"a line ends in something other than {separator!r}: {written!r}"
    )


def _frames(records):
    """TAXSIM-format input and results frames for ``(idtl, pwages, fiitax)``
    records."""
    input_df = pd.DataFrame(
        [
            {
                "taxsimid": i,
                "year": 2024,
                "state": 5,
                "mstat": 1,
                "page": 40,
                "pwages": pwages,
                "idtl": idtl,
            }
            for i, (idtl, pwages, _) in enumerate(records, start=1)
        ]
    )
    results_df = pd.DataFrame(
        [
            {
                "taxsimid": i,
                "year": 2024,
                "state": 5,
                "fiitax": fiitax,
                "siitax": fiitax / 4,
                "v10": float(pwages),
            }
            for i, (_, pwages, fiitax) in enumerate(records, start=1)
        ]
    )
    return input_df, results_df


def test_csv_on_windows_ends_each_line_in_one_crlf():
    input_df, results_df = _frames([(2, 50_000, 4342.0)])
    assert _write(input_df, results_df, WINDOWS) == (
        b"taxsimid,year,state,fiitax,siitax,v10\r\n1,2024,5,4342.0,1085.5,50000.0\r\n"
    )


def test_csv_elsewhere_ends_each_line_in_lf():
    input_df, results_df = _frames([(2, 50_000, 4342.0)])
    assert _write(input_df, results_df, POSIX) == (
        b"taxsimid,year,state,fiitax,siitax,v10\n1,2024,5,4342.0,1085.5,50000.0\n"
    )


@pytest.mark.parametrize("separator", [POSIX, WINDOWS], ids=["posix", "windows"])
def test_mixed_idtl_output_has_one_separator_per_line(separator):
    input_df, results_df = _frames([(5, 50_000, 4342.0), (2, 60_000, 5900.0)])
    written = _write(input_df, results_df, separator)
    _assert_one_separator_per_line(written, separator)
    assert b"Input Data:" in written
    assert b"taxsimid,year,state,fiitax" in written


records = st.lists(
    st.tuples(
        st.sampled_from([0, 2, 5]),  # idtl
        st.integers(min_value=0, max_value=10**7),  # pwages
        st.floats(min_value=-1e7, max_value=1e7, allow_nan=False),  # fiitax
    ),
    min_size=1,
    max_size=6,
)


@settings(max_examples=60, deadline=None)
@given(records=records)
def test_windows_output_is_posix_output_with_crlf(records):
    input_df, results_df = _frames(records)
    posix = _write(input_df, results_df, POSIX)
    windows = _write(input_df, results_df, WINDOWS)

    _assert_one_separator_per_line(posix, POSIX)
    _assert_one_separator_per_line(windows, WINDOWS)
    assert windows == posix.replace(b"\n", b"\r\n")

    if not any(idtl == 5 for idtl, _, _ in records):
        expected = pd.read_csv(io.StringIO(results_df.to_csv(index=False)))
        pd.testing.assert_frame_equal(pd.read_csv(io.BytesIO(windows)), expected)


HEADER = b"taxsimid,year,state,mstat,page,sage,depx,pwages,idtl\n"
# Pre-2021 records run only the TAXSIM binary, so the CLI returns quickly.
PRE_2021_RECORD = b"1,2019,5,1,40,0,0,50000,%d\n"


def _results_block(stdout):
    """stdout after the TAXSIM progress lines that can precede the results."""
    marker = stdout.find(b"TAXSIM completed successfully")
    if marker < 0:
        return stdout
    return stdout[stdout.index(b"\n", marker) + 1 :]


@pytest.mark.parametrize("idtl", [2, 5], ids=["csv", "idtl5-text"])
def test_console_script_lines_end_in_one_line_separator(idtl):
    cli = shutil.which("policyengine-taxsim")
    assert cli is not None, "policyengine-taxsim console script not installed"

    process = subprocess.run(
        [cli],
        input=HEADER + PRE_2021_RECORD % idtl,
        capture_output=True,
        timeout=600,
    )

    assert process.returncode == 0, process.stderr.decode(errors="replace")
    stdout = process.stdout
    block = _results_block(stdout)
    separator = os.linesep.encode()
    lines = block.split(separator)
    assert b"\r\r\n" not in block, f"os.linesep={os.linesep!r} stdout={stdout!r}"
    assert lines[-1] == b"", f"output does not end in os.linesep: {stdout!r}"
    assert not any(b"\r" in line or b"\n" in line for line in lines), (
        f"a line ends in something other than os.linesep={os.linesep!r}: {stdout!r}"
    )
    if idtl == 2:
        result = pd.read_csv(io.BytesIO(block))
        assert result["taxsimid"].tolist() == [1]
        assert result["year"].tolist() == [2019]
    else:
        assert b"Input Data:" in block
