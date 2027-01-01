import codecs
import hashlib
import logging
import numbers
import os
import sys
import tempfile

import click
import pandas as pd
from pathlib import Path
from io import StringIO

# Suppress benign Hugging Face Hub warnings (e.g., "unauthenticated requests"
# rate-limit notices) — downloads still succeed under the anonymous limit,
# and the message confuses TAXSIM users who don't have an HF account.
# huggingface_hub sets its logger's level once, when its logging module is
# first imported; policyengine-us imports it later, so import it here first.
try:
    import huggingface_hub.utils.logging  # noqa: F401
except ImportError:  # not installed, so nothing to quiet
    pass
logging.getLogger("huggingface_hub").setLevel(logging.ERROR)

try:
    from .runners.base_runner import DEFAULT_CHUNK_SIZE
    from .runners.taxsim_runner import TaxsimRunner
    from .comparison.comparator import TaxComparator, ComparisonConfig
    from .comparison.statistics import ComparisonStatistics
    from .core.yaml_generator import generate_pe_tests_yaml
    from .core.input_mapper import form_household_situation
    from .core.utils import get_calculation_state_code, convert_taxsim32_dependents
    from .core.io import read_input, write_output
    from .core.scorp import validate_scorp_treatment
    from .core import provenance as prov
    from .core.lazy import lazy_attributes
except ImportError:
    from policyengine_taxsim.runners.base_runner import DEFAULT_CHUNK_SIZE
    from policyengine_taxsim.runners.taxsim_runner import TaxsimRunner
    from policyengine_taxsim.comparison.comparator import (
        TaxComparator,
        ComparisonConfig,
    )
    from policyengine_taxsim.comparison.statistics import ComparisonStatistics
    from policyengine_taxsim.core.yaml_generator import generate_pe_tests_yaml
    from policyengine_taxsim.core.input_mapper import form_household_situation
    from policyengine_taxsim.core.utils import (
        get_calculation_state_code,
        convert_taxsim32_dependents,
    )
    from policyengine_taxsim.core.io import read_input, write_output
    from policyengine_taxsim.core.scorp import validate_scorp_treatment
    from policyengine_taxsim.core import provenance as prov
    from policyengine_taxsim.core.lazy import lazy_attributes


# PolicyEngineRunner and StitchedRunner import policyengine-us, which takes
# tens of seconds, so this module loads them on first access or in
# _import_runners. --help and --version don't load them, and neither does a
# command that finds an error before it reads its input.
# A test that fakes a runner patches it on this module, as
# policyengine_taxsim.cli.StitchedRunner; the first access keeps whatever the
# defining module holds at that moment.
_RUNNERS = {
    "PolicyEngineRunner": "policyengine_taxsim.runners.policyengine_runner",
    "StitchedRunner": "policyengine_taxsim.runners.stitched_runner",
}
__getattr__, __dir__ = lazy_attributes(globals(), _RUNNERS)


def _import_runners():
    """Bind the runners as globals of this module, which the commands read
    by bare name. Each command calls this right before it reads its input, so
    only the checks it makes before that point run without the runners.
    compare checks --provenance against its results file later: that file is
    named after the tax year, which can come from the input.

    taxsim and sample-data call this too, though they don't use the runners:
    importing policyengine-us also changes process-wide state, such as
    installing a filter that ignores every warning
    (policyengine_us/model_api.py), and command runs keep that state. A
    runner already bound, such as a test's fake, is kept."""
    global PolicyEngineRunner, StitchedRunner
    namespace = globals()
    if "PolicyEngineRunner" not in namespace:
        PolicyEngineRunner = __getattr__("PolicyEngineRunner")
    if "StitchedRunner" not in namespace:
        StitchedRunner = __getattr__("StitchedRunner")


def _scorp_option(fn):
    return click.option(
        "--scorp-treatment",
        type=click.Choice(["passive", "active"]),
        default=None,
        help=(
            "S-corp NIIT classification in PolicyEngine (default: passive). "
            "Does not change TAXSIM or QBI eligibility."
        ),
    )(fn)


def _chunk_size_option(fn):
    return click.option(
        "--chunk-size",
        type=click.IntRange(min=1),
        default=None,
        help=(
            "Records per PolicyEngine simulation (default "
            f"{DEFAULT_CHUNK_SIZE:,}). Smaller chunks typically "
            "use less memory and more CPU time per record."
        ),
    )(fn)


def _resolve_scorp_treatment(value):
    ctx = click.get_current_context()
    return (
        value
        or (ctx.parent.params.get("scorp_treatment") if ctx.parent else None)
        or validate_scorp_treatment(None)
    )


def _assume_w2_wages_option(fn):
    return click.option(
        "--assume-w2-wages",
        is_flag=True,
        default=False,
        help=(
            "Assume large W-2 wages for QBID so the section 199A W-2 wage "
            "limit never binds (TAXSIM has no wage limit; default: off)"
        ),
    )(fn)


def _resolve_assume_w2_wages(value):
    ctx = click.get_current_context()
    return bool(
        value or (ctx.parent.params.get("assume_w2_wages") if ctx.parent else False)
    )


def _resolve_chunk_size(value):
    # A subcommand's own --chunk-size wins; otherwise it takes the one given
    # before the subcommand (`policyengine-taxsim --chunk-size N policyengine`).
    ctx = click.get_current_context()
    if value is None and ctx.parent:
        return ctx.parent.params.get("chunk_size")
    return value


def _print_versions(ctx, param, value):
    if not value or ctx.resilient_parsing:
        return
    click.echo(prov.format_version_report(prov.collect_versions()))
    ctx.exit()


def _check_provenance_path(ctx, param, value):
    # Fail before a long run, not after it, when the sidecar can't be written.
    if value is None or ctx.resilient_parsing:  # not set, or shell completion
        return value
    if not value.strip():
        raise click.BadParameter("give a file path for the provenance JSON")
    try:
        directory = Path(value).resolve().parent
    except (OSError, RuntimeError) as e:  # e.g. a symlink loop
        raise click.BadParameter(f"cannot resolve {value}: {e}")
    _refuse_replacing_non_record(value)
    try:
        directory.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryFile(dir=directory):
            pass
    except OSError as e:
        raise click.BadParameter(f"cannot write to {directory}: {e.strerror or e}")
    return value


def _provenance_option(fn):
    return click.option(
        "--provenance",
        type=click.Path(dir_okay=False, writable=True),
        default=None,
        callback=_check_provenance_path,
        help=(
            "Also write a JSON file recording the policyengine-taxsim, "
            "policyengine-us and policyengine-core versions, the TAXSIM "
            "binary build, the options and SHA-256 hashes of the input and "
            "output. The TAXSIM output itself is unchanged."
        ),
    )(fn)


def _resolve_provenance(value):
    ctx = click.get_current_context()
    return value or (ctx.parent.params.get("provenance") if ctx.parent else None)


def _same_file(a, b):
    """Whether two paths name one file, through symlinks, hard links or a
    case-insensitive filesystem when both exist."""
    try:
        if os.path.exists(a) and os.path.exists(b):
            return os.path.samefile(a, b)
    except OSError:
        pass
    return os.path.normcase(os.path.realpath(a)) == os.path.normcase(
        os.path.realpath(b)
    )


def _stream_is_file(stream, path):
    """Whether a standard stream reads from or writes to ``path``."""
    try:
        return os.path.samestat(os.fstat(stream.fileno()), os.stat(path))
    except (AttributeError, OSError, ValueError):  # no file behind it
        return False


def _refuse_replacing_non_record(provenance):
    """The sidecar may replace only an earlier provenance record. Anything
    else at that path (data, an executable, a file a redirect is filling,
    a device) is the run's or the user's, and is never overwritten."""
    if os.path.lexists(provenance) and not prov.is_provenance_record(provenance):
        raise click.BadParameter(
            f"{provenance} exists and is not a provenance record; "
            "choose another path or remove it",
            param_hint="'--provenance'",
        )


def _refuse_data_file_as_sidecar(provenance, *paths):
    """The sidecar must never replace the run's input or output."""
    for path in paths:
        if path is not None and _same_file(provenance, path):
            raise click.BadParameter(
                f"is the run's input or output file ({path})",
                param_hint="'--provenance'",
            )


def _refuse_unhashable_output(output, param_hint="'--output'"):
    """The record holds the hash of the output file, read back once the run
    has written it. A pipe or device can't be read back, so refuse one before
    the run. macOS opens /dev/fd paths (and /dev/stdout, a link to one) with
    the descriptor's own access, write-only for a redirect, so refuse those
    even when a regular file is behind them."""
    if os.path.exists(output) and (
        not os.path.isfile(output) or os.path.realpath(output).startswith("/dev/fd/")
    ):
        raise click.BadParameter(
            f"{output} is not a regular file, so --provenance can't read it "
            "back to hash it; write to a file, or leave out --provenance",
            param_hint=param_hint,
        )


def _record_provenance(
    path, input_info, output_info, engines, taxsim_path=None, data_files=()
):
    """Write the provenance sidecar for the current command's run, unless
    ``path`` turns out to be one of ``data_files``, the files the run wrote
    or read (e.g. a case-only alias of an output that did not exist before
    the run, or a --logs YAML file)."""
    _refuse_data_file_as_sidecar(path, *data_files)
    _refuse_replacing_non_record(path)
    ctx = click.get_current_context()
    options = {k: v for k, v in ctx.params.items() if k != "provenance"}
    # Record the values the run used: a subcommand takes these from the main
    # command when they are given before it.
    for name, resolve in {
        "assume_w2_wages": _resolve_assume_w2_wages,
        "chunk_size": _resolve_chunk_size,
        "scorp_treatment": _resolve_scorp_treatment,
    }.items():
        if name in options:
            options[name] = resolve(options[name])
    record = prov.build_provenance(
        ctx.command_path, options, input_info, output_info, engines, taxsim_path
    )
    prov.write_provenance(path, record)
    click.echo(f"Provenance saved to {path}", err=True)


def _file_info(path, sha256, records):
    return {"path": str(Path(path).absolute()), "sha256": sha256, "records": records}


def _read_input_file(path, provenance):
    """Read the input file, and describe it for the record if there is one.
    With --provenance the file is read once, and those bytes are both hashed
    and parsed: a pipe can't be read twice, and a file can change."""
    if not provenance:
        return read_input(path), None
    data = Path(path).read_bytes()
    df = read_input(path, data)
    return df, _file_info(path, prov.sha256_bytes(data), len(df))


def _read_stdin():
    """Return stdin as text, plus the raw bytes the provenance hash covers."""
    stream = getattr(sys.stdin, "buffer", None)
    if stream is None:
        text = sys.stdin.read()
        return text, text.encode("utf-8")
    raw = stream.read()
    text = raw.decode(sys.stdin.encoding or "utf-8", sys.stdin.errors or "strict")
    return text, raw


class _HashingStdout:
    """Stand-in for sys.stdout that passes every write through and hashes
    the bytes the real stream writes for it: Python's text stdout turns "\n"
    into the platform line separator and encodes with its own encoding."""

    def __init__(self, stream):
        self.stream = stream
        self._digest = hashlib.sha256()
        # Incremental, like the stream's own encoder: a BOM-writing encoding
        # (utf-8-sig, utf-16) writes one BOM, not one per write.
        self._encoder = codecs.getincrementalencoder(stream.encoding or "utf-8")(
            stream.errors or "strict"
        )

    def write(self, text):
        self._digest.update(self._encoder.encode(text.replace("\n", os.linesep)))
        return self.stream.write(text)

    def writelines(self, lines):
        for line in lines:
            self.write(line)

    def hexdigest(self):
        return self._digest.hexdigest()

    def __getattr__(self, name):
        return getattr(self.stream, name)


def _frame_records(df: pd.DataFrame):
    """Yield row dicts from column values so float columns never round integer IDs."""
    columns = tuple(df.columns)
    for values in df.itertuples(index=False, name=None):
        yield dict(zip(columns, values))


def _stitched_source_rows(runner, results_df):
    """Line up input rows with their results and resolve expanded states."""
    try:
        from .core.utils import normalize_idtl
    except ImportError:
        from policyengine_taxsim.core.utils import normalize_idtl

    rows = runner.input_df.iloc[runner.result_source_positions]
    if "state" in rows:
        # Numbers, with 0 for a blank cell, as the runner sends them.
        rows = rows.assign(state=normalize_idtl(rows["state"]))
        expanded = rows["state"].isin([-1, "-1"]).to_numpy()
        if expanded.any():
            rows = rows.copy()
            rows.loc[expanded, "state"] = results_df.loc[expanded, "state"].to_numpy()
    return rows


def _id_key(value):
    """Return a hashable exact lookup key for a taxsimid, or None if missing."""
    if pd.isna(value):
        return None
    if isinstance(value, bool):
        return (bool, value)
    if isinstance(value, numbers.Integral):
        return ("num", int(value))
    if isinstance(value, numbers.Real):
        return ("num", float(value))
    return (type(value), value)


def _pair_input_and_result_rows(input_df: pd.DataFrame, results_df: pd.DataFrame):
    """Pair input rows with matching result rows, preserving exact taxsimid values.

    Uses positional pairing when both frames have equal length and either lack
    ``taxsimid``, have duplicate IDs (panels / expanded ``state=-1``), or are
    already in matching ID order. Otherwise matches by exact ``taxsimid`` so
    direct callers passing reordered or extra-row result frames still align.
    """
    in_records = list(_frame_records(input_df))
    res_records = list(_frame_records(results_df))

    if "taxsimid" not in input_df.columns or "taxsimid" not in results_df.columns:
        return [
            (in_row, pos, res_row)
            for pos, (in_row, res_row) in enumerate(
                zip(in_records, res_records, strict=True)
            )
        ]

    in_keys = [_id_key(row["taxsimid"]) for row in in_records]
    res_keys = [_id_key(row["taxsimid"]) for row in res_records]
    in_nonnull = [k for k in in_keys if k is not None]
    res_nonnull = [k for k in res_keys if k is not None]
    has_dups = len(in_nonnull) != len(set(in_nonnull)) or len(res_nonnull) != len(
        set(res_nonnull)
    )
    if len(in_records) == len(res_records) and (has_dups or in_keys == res_keys):
        return [
            (in_row, pos, res_row)
            for pos, (in_row, res_row) in enumerate(
                zip(in_records, res_records, strict=True)
            )
        ]

    by_id = {}
    for pos, (key, res_row) in enumerate(zip(res_keys, res_records, strict=True)):
        if key is not None:
            by_id[key] = (pos, res_row)

    paired = []
    for key, in_row in zip(in_keys, in_records, strict=True):
        if key is not None and key in by_id:
            res_pos, res_row = by_id[key]
            paired.append((in_row, res_pos, res_row))
    return paired


def _generate_yaml_files(
    input_df: pd.DataFrame, results_df: pd.DataFrame, scorp_treatment=None
) -> set:
    """Generate YAML tests for matched input and result rows. Returns the
    names of the files written."""
    from policyengine_taxsim.core.scorp import classify_scorp

    filenames = set()
    rows = _pair_input_and_result_rows(input_df, results_df)
    for position, (taxsim_data, _, result_row) in enumerate(rows, start=1):
        try:
            year = int(float(taxsim_data["year"]))
            state = get_calculation_state_code(taxsim_data["state"])

            for key, value in taxsim_data.items():
                if isinstance(value, float) and value.is_integer():
                    taxsim_data[key] = int(value)

            taxsim_data = convert_taxsim32_dependents(taxsim_data)
            household = classify_scorp(
                form_household_situation(year, state, taxsim_data), scorp_treatment
            )
            outputs = [
                {"variable": "income_tax", "value": float(result_row.get("fiitax", 0))},
                {
                    "variable": "state_income_tax",
                    "value": float(result_row.get("siitax", 0)),
                },
            ]

            taxsim_id = int(taxsim_data.get("taxsimid", position))
            stem = f"taxsim_record_{taxsim_id}_{year}"
            yaml_filename = f"{stem}.yaml"
            if yaml_filename in filenames:
                yaml_filename = f"{stem}_{position}.yaml"
            generate_pe_tests_yaml(household, outputs, yaml_filename, logs=True)
            filenames.add(yaml_filename)

        except Exception as e:
            click.echo(
                f"Warning: Could not generate YAML for record {position}: {e}",
                err=True,
            )

    return filenames


def _emit_results(input_df, results_df, out_stream):
    """Write labelled idtl=5 results first, then a single CSV block.

    ``out_stream`` is a text stream such as sys.stdout, which turns each
    "\\n" into the platform line separator itself, so lines end in "\\n"
    here. pandas' default line terminator, os.linesep, would end each CSV
    line in "\\r\\r\\n" on Windows."""
    try:
        from .core.text_formatter import format_row
        from .core.utils import normalize_idtl
    except ImportError:
        from policyengine_taxsim.core.text_formatter import format_row
        from policyengine_taxsim.core.utils import normalize_idtl

    if "idtl" in input_df:
        input_df = input_df.assign(idtl=normalize_idtl(input_df["idtl"]))
    if "idtl" not in input_df or not input_df["idtl"].eq(5).any():
        results_df.to_csv(out_stream, index=False, lineterminator="\n")
        return

    csv_positions = []
    for in_row, res_pos, result_row in _pair_input_and_result_rows(
        input_df, results_df
    ):
        if in_row["idtl"] == 5:
            out_stream.write(format_row(in_row, result_row) + "\n")
        else:
            csv_positions.append(res_pos)

    if csv_positions:
        results_df.iloc[csv_positions].to_csv(
            out_stream, index=False, lineterminator="\n"
        )


@click.group(invoke_without_command=True)
@click.option(
    "--version",
    is_flag=True,
    expose_value=False,
    is_eager=True,
    callback=_print_versions,
    help=(
        "Show the policyengine-taxsim, policyengine-us and policyengine-core "
        "versions and the bundled TAXSIM binary's build, then exit."
    ),
)
@click.option("--logs", is_flag=True, help="Generate PE YAML Tests Logs")
@click.option(
    "--disable-salt", is_flag=True, default=False, help="Set SALT Deduction to 0"
)
@_assume_w2_wages_option
@click.option("--sample", type=int, help="Sample N records from input")
@_scorp_option
@_chunk_size_option
@_provenance_option
@click.pass_context
def cli(
    ctx,
    logs,
    disable_salt,
    assume_w2_wages,
    sample,
    scorp_treatment,
    chunk_size,
    provenance,
):
    """PolicyEngine-TAXSIM: drop-in replacement for TAXSIM-35.

    Reads CSV from stdin and writes results to stdout, just like taxsim35:

        policyengine-taxsim < input.csv > output.csv

    Or use subcommands for additional features (compare, taxsim, sample-data).
    """
    if ctx.invoked_subcommand is not None:
        subcommand = ctx.command.get_command(ctx, ctx.invoked_subcommand)
        if provenance and "provenance" not in {p.name for p in subcommand.params}:
            raise click.UsageError(
                f"--provenance does not apply to {ctx.invoked_subcommand}"
            )
        # Store options for potential use by subcommands
        ctx.ensure_object(dict)
        ctx.obj["logs"] = logs
        ctx.obj["disable_salt"] = disable_salt
        ctx.obj["assume_w2_wages"] = assume_w2_wages
        ctx.obj["sample"] = sample
        return

    # Default behavior: read stdin, write stdout (like taxsim35)
    if sys.stdin.isatty():
        click.echo(ctx.get_help())
        return

    if provenance and any(
        _stream_is_file(stream, provenance)
        for stream in (sys.stdin, sys.stdout, sys.stderr)
    ):
        raise click.BadParameter(
            "is the file stdin, stdout or stderr is redirected to",
            param_hint="'--provenance'",
        )

    _import_runners()
    hashing_stdout = None
    try:
        if provenance:
            text, raw_input = _read_stdin()
            df = pd.read_csv(StringIO(text))
            # Hash every byte the run writes to stdout, whatever writes it.
            hashing_stdout = sys.stdout = _HashingStdout(sys.stdout)
        else:
            df = pd.read_csv(sys.stdin)
        df.columns = [c.strip() for c in df.columns]
        input_records = len(df)

        # Apply sampling if requested
        if sample and sample < len(df):
            click.echo(
                f"Sampling {sample} records from {len(df)} total records",
                err=True,
            )
            df = df.sample(n=sample, random_state=42)

        # Use StitchedRunner: routes to PE (2021+) or TAXSIM (pre-2021)
        scorp_treatment = _resolve_scorp_treatment(scorp_treatment)
        runner = StitchedRunner(
            df,
            logs=logs,
            disable_salt=disable_salt,
            assume_w2_wages=assume_w2_wages,
            scorp_treatment=scorp_treatment,
            chunk_size=chunk_size,
        )
        results_df = runner.run(show_progress=True)

        source_rows = _stitched_source_rows(runner, results_df)
        # Generate YAML files if requested
        yaml_files = set()
        if logs:
            click.echo("Generating PolicyEngine YAML test files...", err=True)
            yaml_files = _generate_yaml_files(
                source_rows, results_df, _resolve_scorp_treatment(scorp_treatment)
            )
            click.echo(f"Generated {len(yaml_files)} YAML test files", err=True)

        _emit_results(source_rows, results_df, sys.stdout)

        if provenance:
            sys.stdout.flush()
            _record_provenance(
                provenance,
                {
                    "path": "<stdin>",
                    "sha256": prov.sha256_bytes(raw_input),
                    "records": input_records,
                },
                {
                    "path": "<stdout>",
                    "sha256": hashing_stdout.hexdigest(),
                    "records": len(results_df),
                },
                runner.engine_counts(),
                data_files=yaml_files,
            )

    except Exception as e:
        click.echo(f"Error processing input: {str(e)}", err=True)
        raise
    finally:
        if hashing_stdout is not None:
            sys.stdout = hashing_stdout.stream


@cli.command()
@click.argument("input_file", type=click.Path(exists=True))
@click.option(
    "--output",
    "-o",
    type=click.Path(),
    default="output.txt",
    help="Output file path",
)
@click.option("--logs", is_flag=True, help="Generate PE YAML Tests Logs")
@click.option(
    "--disable-salt", is_flag=True, default=False, help="Set SALT Deduction to 0"
)
@_assume_w2_wages_option
@click.option("--sample", type=int, help="Sample N records from input")
@_scorp_option
@_chunk_size_option
@_provenance_option
def policyengine(
    input_file,
    output,
    logs,
    disable_salt,
    assume_w2_wages,
    sample,
    scorp_treatment,
    chunk_size,
    provenance,
):
    """
    Process TAXSIM input file and generate PolicyEngine-compatible output.

    This is the file-based interface. For stdin/stdout like taxsim35, omit the
    subcommand: policyengine-taxsim < input.csv > output.csv
    """
    provenance = _resolve_provenance(provenance)
    if provenance:
        _refuse_data_file_as_sidecar(provenance, input_file, output)
        _refuse_unhashable_output(output)
    _import_runners()
    try:
        # Read input file
        df, input_info = _read_input_file(input_file, provenance)

        # Apply sampling if requested
        if sample and sample < len(df):
            click.echo(f"Sampling {sample} records from {len(df)} total records")
            df = df.sample(n=sample, random_state=42)

        # Use StitchedRunner: routes to PE (2021+) or TAXSIM (pre-2021)
        runner = StitchedRunner(
            df,
            logs=logs,
            disable_salt=disable_salt,
            assume_w2_wages=_resolve_assume_w2_wages(assume_w2_wages),
            scorp_treatment=_resolve_scorp_treatment(scorp_treatment),
            chunk_size=_resolve_chunk_size(chunk_size),
        )
        results_df = runner.run(show_progress=True)

        yaml_files = set()
        if logs:
            click.echo("Generating PolicyEngine YAML test files...", err=True)
            source_rows = _stitched_source_rows(runner, results_df)
            yaml_files = _generate_yaml_files(
                source_rows, results_df, _resolve_scorp_treatment(scorp_treatment)
            )
            click.echo(f"Generated {len(yaml_files)} YAML test files", err=True)

        # Save results to output file
        write_output(results_df, output)
        click.echo(f"Results saved to {output}", err=True)

        if provenance:
            _record_provenance(
                provenance,
                input_info,
                _file_info(output, prov.sha256_file(output), len(results_df)),
                runner.engine_counts(),
                data_files=(input_file, output, *yaml_files),
            )

    except Exception as e:
        click.echo(f"Error processing input: {str(e)}", err=True)
        raise


@cli.command()
@click.argument("input_file", type=click.Path(exists=True))
@click.option("--output", "-o", default="taxsim_output.csv", help="Output file path")
@click.option("--sample", type=int, help="Sample N records from input")
@click.option(
    "--taxsim-path",
    type=click.Path(exists=True, readable=False),
    help="Custom path to TAXSIM executable",
)
@_provenance_option
def taxsim(input_file, output, sample, taxsim_path, provenance):
    """The standalone taxsim command writes parsed binary results without stitched normalization."""
    provenance = _resolve_provenance(provenance)
    if provenance:
        _refuse_data_file_as_sidecar(provenance, input_file, output)
        _refuse_unhashable_output(output)
    _import_runners()
    try:
        # Load and optionally sample data
        df, input_info = _read_input_file(input_file, provenance)

        if sample and sample < len(df):
            click.echo(f"Sampling {sample} records from {len(df)} total records")
            df = df.sample(n=sample, random_state=42)

        # Run TAXSIM
        runner = TaxsimRunner(df, taxsim_path=taxsim_path)
        results = runner.run()

        # Save results
        write_output(results, output)
        click.echo(f"TAXSIM results saved to: {output}")

        if provenance:
            _record_provenance(
                provenance,
                input_info,
                _file_info(output, prov.sha256_file(output), len(results)),
                {"policyengine": 0, "taxsim": len(results)},
                taxsim_path=runner.taxsim_path,
                data_files=(input_file, output, runner.taxsim_path),
            )

    except click.ClickException:
        raise
    except Exception as e:
        click.echo(f"Error: {str(e)}", err=True)
        raise click.Abort()


@cli.command()
@click.argument("input_file", type=click.Path(exists=True))
@click.option("--sample", type=int, help="Sample N records from input")
@click.option(
    "--output-dir",
    default="comparison_output",
    help="Directory to save comparison results",
)
@click.option("--year", type=int, help="Tax year for output file naming")
@click.option(
    "--disable-salt",
    is_flag=True,
    default=False,
    help="Disable SALT deduction in PolicyEngine",
)
@click.option("--logs", is_flag=True, help="Generate PolicyEngine YAML logs")
@_assume_w2_wages_option
@click.option(
    "--rel-tolerance",
    type=float,
    default=0.0,
    help=(
        "Income-scaled match tolerance as a fraction of |AGI| (e.g. 0.001 = "
        "0.1%). A record matches if the tax difference is within "
        "max($15, rel-tolerance * |AGI|), avoiding false mismatches on "
        "extreme-magnitude records (e.g. large S-corp income/losses). "
        "Default 0 uses the flat $15 absolute tolerance."
    ),
)
@click.option(
    "--net-of-rebates",
    is_flag=True,
    default=False,
    help=(
        "Score state tax net of one-time rebates: compare siitax + srebate "
        "on both sides. Removes the timing-convention difference between "
        "TAXSIM (rebates in the payout year) and PolicyEngine (rebates in "
        "the liability year) without changing either engine. Federal "
        "comparison is unaffected."
    ),
)
@click.option(
    "--taxsim-opt30",
    is_flag=True,
    default=False,
    help=(
        "Run the TAXSIM binary in its PSL-conformance test mode by setting "
        "global option 30=1 (which sets opt 27/88/91: rebates booked in the "
        "eligible year like PolicyEngine, no smoothing, no federal-state "
        "iteration, plus per-state concessions such as the MI heating "
        "credit). This is the mode NBER uses when testing PolicyEngine "
        "records; without it the binary runs in default production mode. "
        "See https://taxsim.nber.org/taxsimtest/options.html"
    ),
)
@_scorp_option
@_chunk_size_option
@_provenance_option
def compare(
    input_file,
    sample,
    output_dir,
    year,
    disable_salt,
    logs,
    assume_w2_wages,
    rel_tolerance,
    net_of_rebates,
    taxsim_opt30,
    scorp_treatment,
    chunk_size,
    provenance,
):
    """Compare PolicyEngine and TAXSIM results"""
    provenance = _resolve_provenance(provenance)
    if provenance:
        _refuse_data_file_as_sidecar(provenance, input_file)
    _import_runners()
    try:
        # Load and optionally sample data
        df, input_info = _read_input_file(input_file, provenance)

        # Override year column if specified
        if year is not None and "year" in df.columns:
            original_year = df["year"].iloc[0] if len(df) > 0 else "unknown"
            df["year"] = year
            click.echo(
                f"Overriding year from {original_year} to {year} for all records"
            )
        elif year is None and "year" in df.columns:
            # Use year from the data
            year = int(float(df["year"].iloc[0])) if len(df) > 0 else 2021
            click.echo(f"Using year {year} from input data")
        elif year is None:
            # Default year if no year column exists
            year = 2021
            df["year"] = year
            click.echo(f"No year specified or found in data, defaulting to {year}")

        # The consolidated results file is named after the year.
        consolidated = Path(output_dir) / f"comparison_results_{year}.csv"
        if provenance:
            _refuse_data_file_as_sidecar(provenance, consolidated)
            _refuse_unhashable_output(consolidated, param_hint="'--output-dir'")

        if sample and sample < len(df):
            click.echo(f"Sampling {sample} records from {len(df)} total records")
            df = df.sample(n=sample, random_state=42)

        click.echo(f"Processing {len(df)} records for comparison")

        # Run PolicyEngine
        click.echo("Running PolicyEngine...")
        pe_runner = PolicyEngineRunner(
            df,
            logs=logs,
            disable_salt=disable_salt,
            assume_w2_wages=_resolve_assume_w2_wages(assume_w2_wages),
            scorp_treatment=_resolve_scorp_treatment(scorp_treatment),
            chunk_size=_resolve_chunk_size(chunk_size),
        )
        pe_results = pe_runner.run()

        # Use the runner's input_df which has taxsimid (auto-assigned if needed)
        df_with_ids = pe_runner.input_df

        # Generate YAML files if requested
        yaml_files = set()
        if logs:
            click.echo("Generating PolicyEngine YAML test files...")
            yaml_files = _generate_yaml_files(
                df_with_ids, pe_results, _resolve_scorp_treatment(scorp_treatment)
            )
            click.echo(f"Generated {len(yaml_files)} YAML test files")

        # Run TAXSIM with original input (not PE-modified df which adds
        # defaults like sage=40 for single filers that TAXSIM rejects).
        # Sync taxsimid from PE runner in case it was auto-assigned.
        click.echo("Running TAXSIM...")
        taxsim_input = df.copy()
        taxsim_input["taxsimid"] = df_with_ids["taxsimid"].values
        if taxsim_opt30:
            # TAXSIM options are global: setting opt(30)=1 on the records
            # switches the whole run into PSL-conformance mode. Only add the
            # columns when the input doesn't already carry option columns.
            if "opt1" not in taxsim_input.columns:
                taxsim_input["opt1"] = 30
                taxsim_input["opt1v"] = 1
            click.echo("Running TAXSIM with opt(30)=1 (PSL-conformance test mode)")
        taxsim_runner = TaxsimRunner(taxsim_input)
        taxsim_results = taxsim_runner.run()

        # Compare results
        click.echo("Comparing results...")
        config = ComparisonConfig(
            federal_tolerance=15.0,
            state_tolerance=15.0,
            relative_tolerance=rel_tolerance,
            net_of_rebates=net_of_rebates,
        )
        if rel_tolerance > 0:
            click.echo(
                f"Using income-scaled tolerance: max($15, {rel_tolerance:.3%} of |AGI|)"
            )
        if net_of_rebates:
            click.echo(
                "Scoring state tax net of one-time rebates (siitax + srebate "
                "on both sides)"
            )

        comparator = TaxComparator(taxsim_results, pe_results, config)
        comparison_results = comparator.compare()

        # Generate statistics
        stats = ComparisonStatistics(comparison_results, df_with_ids)
        stats.print_summary()

        # Save outputs
        output_path = Path(output_dir)
        output_path.mkdir(exist_ok=True)

        # Save consolidated results (includes all matches and mismatches)
        comparison_results.save_consolidated_results(output_path, df_with_ids, year)

        click.echo(f"\nComparison results saved to: {output_path}")

        if provenance:
            # The file has two rows (TAXSIM and PolicyEngine) for each record
            # both engines computed. TAXSIM skips records after 2025.
            _record_provenance(
                provenance,
                input_info,
                _file_info(
                    consolidated,
                    prov.sha256_file(consolidated),
                    2 * comparison_results.total_records,
                ),
                {"policyengine": len(pe_results), "taxsim": len(taxsim_results)},
                taxsim_path=taxsim_runner.taxsim_path,
                data_files=(
                    input_file,
                    consolidated,
                    taxsim_runner.taxsim_path,
                    *yaml_files,
                ),
            )

    except click.ClickException:
        raise
    except Exception as e:
        click.echo(f"Error: {str(e)}", err=True)
        raise click.Abort()


@cli.command()
@click.argument("input_file", type=click.Path(exists=True))
@click.option("--sample", type=int, help="Sample N records and save to new file")
@click.option(
    "--output",
    "-o",
    help="Output file for sampled data (auto-generated if not specified)",
)
def sample_data(input_file, sample, output):
    """Sample records from a large dataset"""
    _import_runners()
    try:
        df = read_input(input_file)

        if not sample:
            click.echo(
                f"File contains {len(df)} records. Use --sample N to extract N records."
            )
            return

        if sample >= len(df):
            click.echo(f"Sample size ({sample}) is larger than file size ({len(df)})")
            return

        # Sample data
        sampled_df = df.sample(n=sample, random_state=42)

        # Generate output filename if not provided
        if not output:
            input_path = Path(input_file)
            output = (
                input_path.parent
                / f"{input_path.stem}_sample_{sample}{input_path.suffix}"
            )

        # Save sampled data
        write_output(sampled_df, output)
        click.echo(f"Sampled {sample} records from {len(df)} total records")
        click.echo(f"Sampled data saved to: {output}")

    except Exception as e:
        click.echo(f"Error: {str(e)}", err=True)
        raise click.Abort()


def to_csv_str(results):
    if len(results) == 0 or results is None:
        return ""

    df = pd.DataFrame(results)
    content = df.to_csv(index=False, float_format="%.1f", lineterminator="\n")
    cleaned_df = pd.read_csv(StringIO(content))
    return cleaned_df.to_csv(index=False, lineterminator="\n")


if __name__ == "__main__":
    cli()
