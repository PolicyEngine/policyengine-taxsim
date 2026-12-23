import logging
import numbers

import click
import pandas as pd
from pathlib import Path
from io import StringIO

# Suppress benign Hugging Face Hub warnings (e.g., "unauthenticated requests"
# rate-limit notices) — downloads still succeed under the anonymous limit,
# and the message confuses TAXSIM users who don't have an HF account.
logging.getLogger("huggingface_hub").setLevel(logging.ERROR)

try:
    from .runners.policyengine_runner import PolicyEngineRunner
    from .runners.taxsim_runner import TaxsimRunner
    from .runners.stitched_runner import StitchedRunner
    from .comparison.comparator import TaxComparator, ComparisonConfig
    from .comparison.statistics import ComparisonStatistics
    from .core.yaml_generator import generate_pe_tests_yaml
    from .core.input_mapper import form_household_situation
    from .core.utils import get_calculation_state_code, convert_taxsim32_dependents
    from .core.io import read_input, write_output
    from .core.scorp import validate_scorp_treatment
except ImportError:
    from policyengine_taxsim.runners.policyengine_runner import PolicyEngineRunner
    from policyengine_taxsim.runners.taxsim_runner import TaxsimRunner
    from policyengine_taxsim.runners.stitched_runner import StitchedRunner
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
            f"{PolicyEngineRunner.CHUNK_SIZE:,}). Smaller chunks typically "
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


def _frame_records(df: pd.DataFrame):
    """Yield row dicts from column values so float columns never round integer IDs."""
    columns = tuple(df.columns)
    for values in df.itertuples(index=False, name=None):
        yield dict(zip(columns, values))


def _stitched_source_rows(runner, results_df):
    """Line up input rows with their results and resolve expanded states."""
    rows = runner.input_df.iloc[runner.result_source_positions]
    if "state" in rows:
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
) -> int:
    """Generate YAML tests for matched input and result rows."""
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

    return len(filenames)


def _emit_results(input_df, results_df, out_stream):
    """Write labelled idtl=5 results first, then a single CSV block.

    ``out_stream`` is a text stream such as sys.stdout, which turns each
    "\\n" into the platform line separator itself, so lines end in "\\n"
    here. pandas' default line terminator, os.linesep, would end each CSV
    line in "\\r\\r\\n" on Windows."""
    try:
        from .core.text_formatter import format_row
    except ImportError:
        from policyengine_taxsim.core.text_formatter import format_row

    if "idtl" not in input_df or not input_df["idtl"].eq(5).any():
        results_df.to_csv(out_stream, index=False, lineterminator="\n")
        return

    csv_positions = []
    for in_row, res_pos, result_row in _pair_input_and_result_rows(
        input_df, results_df
    ):
        idtl_val = in_row.get("idtl", 0)
        if not pd.isna(idtl_val) and int(float(idtl_val)) == 5:
            out_stream.write(format_row(in_row, result_row) + "\n")
        else:
            csv_positions.append(res_pos)

    if csv_positions:
        results_df.iloc[csv_positions].to_csv(
            out_stream, index=False, lineterminator="\n"
        )


@click.group(invoke_without_command=True)
@click.option("--logs", is_flag=True, help="Generate PE YAML Tests Logs")
@click.option(
    "--disable-salt", is_flag=True, default=False, help="Set SALT Deduction to 0"
)
@_assume_w2_wages_option
@click.option("--sample", type=int, help="Sample N records from input")
@_scorp_option
@_chunk_size_option
@click.pass_context
def cli(ctx, logs, disable_salt, assume_w2_wages, sample, scorp_treatment, chunk_size):
    """PolicyEngine-TAXSIM: drop-in replacement for TAXSIM-35.

    Reads CSV from stdin and writes results to stdout, just like taxsim35:

        policyengine-taxsim < input.csv > output.csv

    Or use subcommands for additional features (compare, taxsim, sample-data).
    """
    if ctx.invoked_subcommand is not None:
        # Store options for potential use by subcommands
        ctx.ensure_object(dict)
        ctx.obj["logs"] = logs
        ctx.obj["disable_salt"] = disable_salt
        ctx.obj["assume_w2_wages"] = assume_w2_wages
        ctx.obj["sample"] = sample
        return

    # Default behavior: read stdin, write stdout (like taxsim35)
    import sys

    if sys.stdin.isatty():
        click.echo(ctx.get_help())
        return

    try:
        df = pd.read_csv(sys.stdin)
        df.columns = [c.strip() for c in df.columns]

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
        if logs:
            click.echo("Generating PolicyEngine YAML test files...", err=True)
            generated = _generate_yaml_files(
                source_rows, results_df, _resolve_scorp_treatment(scorp_treatment)
            )
            click.echo(f"Generated {generated} YAML test files", err=True)

        _emit_results(source_rows, results_df, sys.stdout)

    except Exception as e:
        click.echo(f"Error processing input: {str(e)}", err=True)
        raise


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
def policyengine(
    input_file,
    output,
    logs,
    disable_salt,
    assume_w2_wages,
    sample,
    scorp_treatment,
    chunk_size,
):
    """
    Process TAXSIM input file and generate PolicyEngine-compatible output.

    This is the file-based interface. For stdin/stdout like taxsim35, omit the
    subcommand: policyengine-taxsim < input.csv > output.csv
    """
    try:
        # Read input file
        df = read_input(input_file)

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

        if logs:
            click.echo("Generating PolicyEngine YAML test files...", err=True)
            source_rows = _stitched_source_rows(runner, results_df)
            generated = _generate_yaml_files(
                source_rows, results_df, _resolve_scorp_treatment(scorp_treatment)
            )
            click.echo(f"Generated {generated} YAML test files", err=True)

        # Save results to output file
        write_output(results_df, output)
        click.echo(f"Results saved to {output}", err=True)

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
def taxsim(input_file, output, sample, taxsim_path):
    """The standalone taxsim command writes parsed binary results without stitched normalization."""
    try:
        # Load and optionally sample data
        df = read_input(input_file)

        if sample and sample < len(df):
            click.echo(f"Sampling {sample} records from {len(df)} total records")
            df = df.sample(n=sample, random_state=42)

        # Run TAXSIM
        runner = TaxsimRunner(df, taxsim_path=taxsim_path)
        results = runner.run()

        # Save results
        write_output(results, output)
        click.echo(f"TAXSIM results saved to: {output}")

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
):
    """Compare PolicyEngine and TAXSIM results"""
    try:
        # Load and optionally sample data
        df = read_input(input_file)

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
        if logs:
            click.echo("Generating PolicyEngine YAML test files...")
            generated = _generate_yaml_files(
                df_with_ids, pe_results, _resolve_scorp_treatment(scorp_treatment)
            )
            click.echo(f"Generated {generated} YAML test files")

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
