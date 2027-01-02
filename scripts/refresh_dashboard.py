"""Reproducible dashboard refresh with streaming I/O and isolated model workers.

The coordinator never imports PolicyEngine. Each worker handles one batch and
exits after atomically saving its result, releasing all model caches to the OS.
"""

import argparse
from collections import Counter
import csv
import gzip
import hashlib
import importlib.metadata
import io
import itertools
import json
import math
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone

ROOT = Path(__file__).resolve().parents[1]
# TAXSIM inputs for 111,347 eCPS tax units (Alabama's CPS-income half was
# dropped in d317b05); the tax year is set per run.
SOURCE = ROOT / "cps_households.csv"
EXPECTED_RECORDS = 111347
STATES = "AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY".split()
# TAXSIM options for every run: option 30 books one-time rebates in the year
# whose liability sets them (as PolicyEngine does) and aligns other conventions
# with PolicyEngine. Agreed with Dan Feenberg in #716 and #1068; the census audit
# uses the same options.
TAXSIM_OPTIONS = {"opt1": 30, "opt1v": 1}
# Option 30 also sets TAXSIM's state-tax iteration count to 1 (extnd(91)=1 in
# taxsim.for), so TAXSIM deducts no state income tax on the federal or state
# return. PolicyEngine drops the same term with disable_salt, as the census
# audit does (#160).
DISABLE_SALT = True
INPUT_COLUMNS = (
    "taxsimid year state mstat page sage depx pwages psemp swages ssemp dividends intrec stcg ltcg otherprop nonprop pensions gssi pui sui transfers rentpaid proptax otheritem childcare mortgage scorp idtl "
    + " ".join(f"age{i}" for i in range(1, 12))
).split()


def digest(path):
    h = hashlib.sha256()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def atomic_json(path, value):
    path = Path(path)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(value, indent=2) + "\n")
    tmp.replace(path)


def number(value):
    value = float(value or 0)
    if not math.isfinite(value):
        raise ValueError("Non-finite comparison value")
    return value


def check_source(path):
    """Validate the TAXSIM inputs before any model runs; return the row count.

    TAXSIM reads state 0 as "no state tax" and stops at other invalid codes.
    Every eCPS household has a state, so reject state 0, any other code that
    is not an integer from 1 to 51, and any state without households.
    """
    counts = Counter()
    invalid = {}
    with path.open(newline="") as stream:
        reader = csv.DictReader(stream)
        if reader.fieldnames != INPUT_COLUMNS:
            raise ValueError("Source columns differ from the TAXSIM input columns")
        for row in reader:
            try:
                state = float(row["state"])
            except ValueError:
                state = math.nan
            if state.is_integer() and 1 <= state <= len(STATES):
                counts[int(state)] += 1
            else:
                invalid.setdefault(row["state"], row["taxsimid"])
    if invalid:
        examples = ", ".join(
            f"{code!r} (taxsimid {id})" for code, id in invalid.items()
        )
        raise ValueError(f"Source has invalid TAXSIM state codes: {examples}")
    missing = [code for i, code in enumerate(STATES, 1) if not counts[i]]
    if missing:
        raise ValueError(f"Source has no households in {' '.join(missing)}")
    return sum(counts.values())


def match_flags(taxsim, pe):
    # Same gross-income proxy and strict relative threshold as dataLoader.js.
    gross = sum(
        number(taxsim.get(k))
        for k in (
            "pwages",
            "swages",
            "psemp",
            "ssemp",
            "intrec",
            "dividends",
            "otherprop",
            "nonprop",
            "pensions",
            "pui",
            "sui",
        )
    )
    gross += (
        max(number(taxsim.get("stcg")), 0)
        + max(number(taxsim.get("ltcg")), 0)
        + 0.85 * number(taxsim.get("gssi"))
    )
    fed = abs(number(pe["fiitax"]) - number(taxsim["fiitax"]))
    state = abs(number(pe["siitax"]) - number(taxsim["siitax"]))
    net = abs(
        number(pe["siitax"])
        + number(pe["srebate"])
        - number(taxsim["siitax"])
        - number(taxsim["srebate"])
    )
    return [
        fed <= 15,
        state <= 15,
        fed < 0.01 * gross if gross > 0 else fed <= 15,
        state < 0.01 * gross if gross > 0 else state <= 15,
        net < 0.01 * gross if gross > 0 else net <= 15,
    ]


def taxsim_results(data):
    """Run this platform's bundled TAXSIM on a batch.

    Returns the results, the build stamp and the executable's path."""
    sys.path.insert(0, str(ROOT))
    from policyengine_taxsim.runners import TaxsimRunner

    class LoggedTaxsimRunner(TaxsimRunner):
        def _execute_taxsim(self, input_file, output_file):
            result = super()._execute_taxsim(input_file, output_file)
            if result.stderr:
                print("TAXSIM stderr:", result.stderr, flush=True)
            return result

    runner = LoggedTaxsimRunner(data.assign(**TAXSIM_OPTIONS))
    ts = runner.run(show_progress=False)
    check_taxsim_ids(ts, data)
    return ts, getattr(runner, "binary_build_date", None), Path(runner.taxsim_path)


def precomputed_taxsim(path, data):
    """The batch's rows from TAXSIM outputs written by --taxsim-only."""
    import pandas as pd

    ts = pd.read_csv(path)
    ts = ts[ts.taxsimid.isin(set(data.taxsimid))].reset_index(drop=True)
    check_taxsim_ids(ts, data)
    return ts


def check_taxsim_ids(ts, data):
    expected_ids = set(data.taxsimid)
    if ts.taxsimid.duplicated().any() or set(ts.taxsimid) != expected_ids:
        missing = expected_ids - set(ts.taxsimid)
        print(
            "TAXSIM returned",
            len(ts),
            "rows; extra IDs",
            list(set(ts.taxsimid) - expected_ids)[:10],
            flush=True,
        )
        print(
            "Missing input records:",
            data[data.taxsimid.isin(missing)].head(5).to_json(orient="records"),
            flush=True,
        )
        raise ValueError("TAXSIM lost or duplicated household IDs")


def worker(input_path, output_path, scorp_treatment="passive", taxsim_outputs=None):
    sys.path.insert(0, str(ROOT))
    import pandas as pd
    from policyengine_taxsim.runners import PolicyEngineRunner
    from policyengine_taxsim.core.utils import get_state_code

    data = pd.read_csv(input_path)
    ts = (
        precomputed_taxsim(taxsim_outputs, data)
        if taxsim_outputs
        else taxsim_results(data)[0]
    )
    expected_ids = set(data.taxsimid)
    pe_input = data.copy()
    # Request detailed PE output (including staxbc), without changing tax inputs.
    pe_input["idtl"] = 5
    pe = PolicyEngineRunner(
        pe_input,
        logs=False,
        assume_w2_wages=True,
        disable_salt=DISABLE_SALT,
        scorp_treatment=scorp_treatment,
    ).run(show_progress=False)
    for name, result in [("PolicyEngine", pe), ("TAXSIM", ts)]:
        if result.taxsimid.duplicated().any() or set(result.taxsimid) != expected_ids:
            raise ValueError(f"{name} lost or duplicated household IDs")
        if result[["fiitax", "siitax", "srebate"]].isna().any().any():
            raise ValueError(f"{name} missing required outputs")
    ts = ts.set_index("taxsimid").to_dict("index")
    pe = pe.set_index("taxsimid").to_dict("index")
    records = []
    for raw in data.to_dict("records"):
        key = raw["taxsimid"]
        rows = []
        for source, results in [("taxsim", ts), ("policyengine", pe)]:
            row = {
                **results[key],
                **raw,
                "source": source,
                "state_code": get_state_code(raw["state"]),
            }
            rows.append(row)
        flags = match_flags(*rows)
        for row in rows:
            row.update(
                federal_match=flags[0],
                state_match=flags[1],
                overall_match=flags[0] and flags[1],
            )
            records.append(row)
    pd.DataFrame(records).to_csv(output_path, index=False, compression="gzip")
    # Data and file handles are closed. Avoid expensive cyclic-GC teardown of
    # the model graph; process exit releases the entire worker address space.
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(0)


def run_bounded(
    input_path,
    output_path,
    max_memory_gb,
    min_disk_gb,
    scorp_treatment="passive",
    taxsim_outputs=None,
):
    import psutil

    started = time.monotonic()
    peak = 0
    cmd = [
        sys.executable,
        str(Path(__file__).resolve()),
        "--worker",
        str(input_path),
        str(output_path),
        "--scorp-treatment",
        scorp_treatment,
    ]
    if taxsim_outputs:
        cmd += ["--taxsim-outputs", str(taxsim_outputs)]
    child = subprocess.Popen(cmd, start_new_session=True)
    try:
        process = psutil.Process(child.pid)
        while child.poll() is None:
            try:
                rss = process.memory_info().rss + sum(
                    p.memory_info().rss
                    for p in process.children(recursive=True)
                    if p.is_running()
                )
            except psutil.NoSuchProcess:
                rss = 0
            peak = max(peak, rss)
            if rss > max_memory_gb * 1024**3:
                raise RuntimeError(
                    "Worker exceeded memory budget; reduce --batch-size and retry"
                )
            if shutil.disk_usage(input_path.parent).free < min_disk_gb * 1024**3:
                raise RuntimeError("Disk reserve reached; refusing to continue")
            if time.monotonic() - started > 900:
                raise RuntimeError("Worker exceeded 15-minute timeout")
            time.sleep(2)
        if child.returncode != 0:
            raise RuntimeError(f"Worker failed with exit {child.returncode}")
    finally:
        if child.poll() is None:
            import signal

            os.killpg(child.pid, signal.SIGKILL)
            child.wait()
    return {
        "peakRssMiB": round(peak / 1024**2),
        "seconds": round(time.monotonic() - started, 1),
    }


def summarize(parts, output_dir, year, metadata, sample_ids):
    output_dir.mkdir(parents=True, exist_ok=True)
    counts = [0] * 6
    by_state = {}
    fields = []
    for path in parts:
        with gzip.open(path, "rt", newline="") as stream:
            for field in csv.DictReader(stream).fieldnames:
                if field not in fields:
                    fields.append(field)
    full = output_dir / f"comparison_results_{year}.csv"
    site = output_dir / "site" / str(year)
    site.mkdir(parents=True, exist_ok=True)
    sampled_ids = set()
    seen = set()
    with full.open("w", newline="") as f, (site / full.name).open("w", newline="") as s:
        writers = [csv.DictWriter(stream, fields) for stream in (f, s)]
        for writer in writers:
            writer.writeheader()
        for part in parts:
            with gzip.open(part, "rt", newline="") as stream:
                reader = iter(csv.DictReader(stream))
                for taxsim in reader:
                    pe = next(reader)
                    key = str(int(float(taxsim["taxsimid"])))
                    if (
                        taxsim["source"] != "taxsim"
                        or pe["source"] != "policyengine"
                        or taxsim["taxsimid"] != pe["taxsimid"]
                        or key in seen
                    ):
                        raise ValueError("Invalid or duplicate household pair")
                    seen.add(key)
                    if taxsim["state_code"] not in STATES:
                        raise ValueError(f"Household {key} has no valid state code")
                    flags = match_flags(taxsim, pe)
                    state_counts = by_state.setdefault(taxsim["state_code"], [0] * 6)
                    for tally in (counts, state_counts):
                        tally[0] += 1
                        for i, flag in enumerate(flags, 1):
                            tally[i] += int(flag)
                    for row in (taxsim, pe):
                        writers[0].writerow(row)
                        if key in sample_ids:
                            writers[1].writerow(row)
                            sampled_ids.add(key)
    expected_sample_ids = sample_ids & seen if metadata.get("limit", 0) else sample_ids
    if sampled_ids != expected_sample_ids:
        raise ValueError("Incomplete drill-down sample")

    def percentages(tally):
        return [round(100 * n / tally[0], 1) for n in tally[1:]]

    summary = dict(
        zip(
            [
                "federalMatchPct",
                "stateMatchPct",
                "federalMatchPctRel",
                "stateMatchPctRel",
                "stateMatchPctRelNet",
            ],
            percentages(counts),
        )
    )
    summary.update(
        totalRecords=counts[0], metadata=metadata, sampleRecords=len(sampled_ids)
    )
    summary["stateBreakdown"] = []
    for state, tally in sorted(by_state.items(), key=lambda item: -item[1][0]):
        entry = dict(
            zip(
                [
                    "federalPct",
                    "statePct",
                    "federalPctRel",
                    "statePctRel",
                    "statePctRelNet",
                ],
                percentages(tally),
            )
        )
        entry.update(
            state=state,
            households=tally[0],
            federalMatches=tally[1],
            stateMatches=tally[2],
        )
        summary["stateBreakdown"].append(entry)
    atomic_json(site / f"summary_{year}.json", summary)
    atomic_json(
        output_dir / f"provenance_{year}.json",
        {**metadata, "records": counts[0], "outputSha256": digest(full)},
    )
    print(
        json.dumps({k: v for k, v in summary.items() if k != "stateBreakdown"}),
        flush=True,
    )
    return counts[0]


def source_rows(source, year, limit):
    """The year's TAXSIM input rows; with a limit, an even sample of every state."""
    with source.open(newline="") as stream:
        rows = (dict(row, year=year) for row in csv.DictReader(stream))
        if limit:
            # Cover every state in the smoke test.
            per_state = {}
            quota = math.ceil(limit / len(STATES))
            for row in rows:
                bucket = per_state.setdefault(row["state"], [])
                if len(bucket) < quota:
                    bucket.append(row)
            rows = iter(
                [
                    bucket[i]
                    for i in range(quota)
                    for bucket in per_state.values()
                    if i < len(bucket)
                ][:limit]
            )
        yield from rows


def find_taxsim_crashes(data):
    """The records of a batch on which TAXSIM stops (for example SIGFPE), by
    halving the batch until each failing part is a single record."""
    try:
        taxsim_results(data)
        return []
    except Exception as error:
        if len(data) == 1:
            return [(data.iloc[0].to_dict(), str(error).strip()[-400:])]
    half = len(data) // 2
    return find_taxsim_crashes(data.iloc[:half]) + find_taxsim_crashes(data.iloc[half:])


def agreed_taxsim_results(data, runs=4):
    """Run a batch that failed once up to `runs` more times. Return the results
    of the first two passing runs that give identical outputs, the number of
    passing runs and the number of failed reruns; the results are None when no
    two passing runs agree."""
    passes, failures = [], 0
    for _ in range(runs):
        try:
            result = taxsim_results(data)
        except Exception:
            failures += 1
            continue
        if any(earlier[0].equals(result[0]) for earlier in passes):
            return result, len(passes) + 1, failures
        passes.append(result)
    return None, len(passes), failures


def write_taxsim_outputs(source, output_dir, args, identity):
    """--taxsim-only: run only TAXSIM on the year's records, batch by batch as the
    refresh does, and write taxsim_<year>.csv.gz with a provenance JSON. The
    local refresh reads them with --taxsim-outputs, so TAXSIM runs where its
    build is trusted (the hosted Linux runner) and the model runs elsewhere."""
    import pandas as pd

    frames, builds, binary, crashes, flaky, retried = [], set(), None, [], [], []
    rows = source_rows(source, args.year, args.limit)
    while batch := list(itertools.islice(rows, args.batch_size)):
        # The same CSV round trip as the refresh's batch input, so blank ages
        # read as NaN exactly as the worker sees them.
        buffer = io.StringIO()
        writer = csv.DictWriter(buffer, INPUT_COLUMNS)
        writer.writeheader()
        writer.writerows(batch)
        buffer.seek(0)
        data = pd.read_csv(buffer)
        try:
            ts, build, binary = taxsim_results(data)
        except Exception as error:
            # TAXSIM's failures are not repeatable: a batch that fails once is
            # used only when two later runs pass with identical outputs, and it
            # is listed in the provenance. Otherwise keep going, so one run
            # names every record TAXSIM stops on.
            agreed, passes, failures = agreed_taxsim_results(data)
            entry = {
                "taxsimids": [int(data.taxsimid.min()), int(data.taxsimid.max())],
                "records": len(data),
                "error": str(error).strip()[-400:],
                "passingReruns": passes,
                "failedReruns": failures,
            }
            if agreed is None:
                found = find_taxsim_crashes(data)
                crashes += found
                if not found:
                    flaky.append(entry)
                print(
                    f"TAXSIM stopped on this batch: {len(found)} record(s) fail alone"
                    + ("" if found else "; no two passing reruns agreed"),
                    flush=True,
                )
                continue
            ts, build, binary = agreed
            retried.append(entry)
            print(
                f"TAXSIM stopped on this batch once; {passes} rerun(s) passed, "
                "two with identical outputs, so the batch is used",
                flush=True,
            )
        frames.append(ts)
        builds.add(build)
        print(f"TAXSIM: {args.year} {sum(map(len, frames))} households", flush=True)
    output_dir.mkdir(parents=True, exist_ok=True)
    if crashes or flaky:
        atomic_json(
            output_dir / f"taxsim_{args.year}_crashes.json",
            {
                **identity,
                "taxsimPlatform": platform.platform(),
                "batchesThatFailedOnce": flaky,
                "batchesUsedAfterRerun": retried,
                "records": [
                    {
                        "input": {
                            k: v.item() if hasattr(v, "item") else v
                            for k, v in row.items()
                            if v == v
                        },
                        "error": error,
                    }
                    for row, error in crashes
                ],
            },
        )
        raise SystemExit(
            f"TAXSIM stopped on {len(crashes)} record(s) and on {len(flaky)} batch(es) "
            f"with no two agreeing reruns; see taxsim_{args.year}_crashes.json"
        )
    expected = min(args.limit, EXPECTED_RECORDS) if args.limit else EXPECTED_RECORDS
    if sum(map(len, frames)) != expected:
        raise ValueError(
            f"Expected {expected} TAXSIM records, got {sum(map(len, frames))}"
        )
    if len(builds) != 1:
        raise ValueError(f"Batches report different TAXSIM builds: {builds}")
    table = output_dir / f"taxsim_{args.year}.csv.gz"
    pd.concat(frames, ignore_index=True).to_csv(table, index=False, compression="gzip")
    atomic_json(
        table.with_name(f"taxsim_{args.year}.json"),
        {
            **identity,
            "records": sum(map(len, frames)),
            "taxsimBuild": builds.pop(),
            "taxsimBinarySha256": digest(binary),
            "taxsimPlatform": platform.platform(),
            "batchesUsedAfterRerun": retried,
            "outputSha256": digest(table),
            "generatedAt": datetime.now(timezone.utc).isoformat(),
        },
    )


def taxsim_outputs_provenance(path, identity):
    """Check outputs from --taxsim-only against this run and return their provenance."""
    provenance = json.loads(
        path.with_name(path.name.replace(".csv.gz", ".json")).read_text()
    )
    for key in ("source", "sourceSha256", "year", "limit", "taxsimOptions"):
        if provenance.get(key) != identity[key]:
            raise ValueError(
                f"TAXSIM outputs {path.name} were made for {key}={provenance.get(key)!r}, "
                f"not {identity[key]!r}"
            )
    if provenance.get("outputSha256") != digest(path):
        raise ValueError(f"TAXSIM outputs {path.name} do not match their provenance")
    return provenance


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worker", nargs=2)
    parser.add_argument(
        "--scorp-treatment",
        choices=["default", "passive", "active"],
        default="default",
        help="default: passive",
    )
    parser.add_argument("--year", type=int, choices=range(2021, 2026))
    parser.add_argument("--work-dir", type=Path, default=Path("refresh-work"))
    parser.add_argument("--batch-size", type=int, default=5000)
    parser.add_argument(
        "--limit",
        type=int,
        default=0,
        help="Smoke test only; 0 processes the complete population",
    )
    parser.add_argument("--max-memory-gb", type=float, default=5)
    parser.add_argument("--min-disk-gb", type=float, default=4)
    parser.add_argument(
        "--taxsim-only",
        action="store_true",
        help="Run only TAXSIM and write taxsim_<year>.csv.gz for --taxsim-outputs",
    )
    parser.add_argument(
        "--taxsim-outputs",
        type=Path,
        help="Use TAXSIM outputs from --taxsim-only instead of running TAXSIM",
    )
    args = parser.parse_args()
    if args.scorp_treatment == "default":
        sys.path.insert(0, str(ROOT))
        from policyengine_taxsim.core.scorp import validate_scorp_treatment

        args.scorp_treatment = validate_scorp_treatment(None)
    if args.worker:
        worker(
            *args.worker,
            scorp_treatment=args.scorp_treatment,
            taxsim_outputs=args.taxsim_outputs,
        )
        return
    if args.taxsim_only and args.taxsim_outputs:
        parser.error("--taxsim-only and --taxsim-outputs exclude each other")
    if args.year is None or not 1 <= args.batch_size <= 10000 or args.limit < 0:
        parser.error("A year, batch size 1–10000, and nonnegative limit are required")
    work = args.work_dir
    work.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(work).free < args.min_disk_gb * 1024**3:
        raise RuntimeError("Insufficient free disk space")
    source = SOURCE
    if check_source(source) != EXPECTED_RECORDS:
        raise ValueError(f"Expected {EXPECTED_RECORDS} source households")
    identity = {
        "source": source.name,
        "sourceSha256": digest(source),
        "year": args.year,
        "emulatorCommit": subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True
        ).strip(),
        "requirementsSha256": digest(
            ROOT / "scripts/dashboard-refresh-requirements.txt"
        ),
        "scriptSha256": digest(__file__),
        "batchSize": args.batch_size,
        "limit": args.limit,
        "scorpTreatment": args.scorp_treatment,
        "taxsimOptions": TAXSIM_OPTIONS,
    }
    if args.taxsim_only:
        write_taxsim_outputs(source, work / "output", args, identity)
        return
    taxsim_provenance = None
    if args.taxsim_outputs:
        args.taxsim_outputs = args.taxsim_outputs.resolve()
        taxsim_provenance = taxsim_outputs_provenance(args.taxsim_outputs, identity)
        identity["taxsimOutputsSha256"] = taxsim_provenance["outputSha256"]
    manifest = work / "checkpoint.json"
    if manifest.exists() and json.loads(manifest.read_text()) != identity:
        raise RuntimeError(
            "Checkpoint configuration differs; use a fresh work directory"
        )
    atomic_json(manifest, identity)
    with (
        ROOT / f"dashboard/public/data/{args.year}/comparison_results_{args.year}.csv"
    ).open() as f:
        sample_ids = {str(int(float(row["taxsimid"]))) for row in csv.DictReader(f)}
    parts = []
    processed = 0
    peak = 0
    rows = source_rows(source, args.year, args.limit)
    while batch := list(itertools.islice(rows, args.batch_size)):
        part = work / f"part-{len(parts):04}.csv.gz"
        check = part.with_suffix(".json")
        if (
            not part.exists()
            or not check.exists()
            or digest(part) != json.loads(check.read_text())["sha256"]
        ):
            input_path = work / "batch-input.csv"
            with input_path.open("w", newline="") as f:
                writer = csv.DictWriter(f, INPUT_COLUMNS)
                writer.writeheader()
                writer.writerows(batch)
            temp = part.with_suffix(".tmp.gz")
            usage = run_bounded(
                input_path,
                temp,
                args.max_memory_gb,
                args.min_disk_gb,
                args.scorp_treatment,
                args.taxsim_outputs,
            )
            temp.replace(part)
            atomic_json(check, {"sha256": digest(part), "records": len(batch), **usage})
            input_path.unlink()
        usage = json.loads(check.read_text())
        peak = max(peak, usage["peakRssMiB"])
        processed += len(batch)
        parts.append(part)
        print(
            f"Checkpoint: {args.year} {processed} households, peak worker {peak} MiB",
            flush=True,
        )
    expected = min(args.limit, EXPECTED_RECORDS) if args.limit else EXPECTED_RECORDS
    if processed != expected:
        raise ValueError(f"Expected {expected} source households, got {processed}")
    metadata = {
        **identity,
        "generatedAt": datetime.now(timezone.utc).isoformat(),
        "policyengineUsVersion": importlib.metadata.version("policyengine-us"),
        "policyengineCoreVersion": importlib.metadata.version("policyengine-core"),
        "spmCalculatorVersion": importlib.metadata.version("spm-calculator"),
        "peakWorkerRssMiB": peak,
        "assumeW2Wages": True,
        "disableSalt": DISABLE_SALT,
        "policyengineOutputDetail": 5,
        "taxsimBinarySha256": digest(ROOT / "resources/taxsimtest/taxsimtest-linux.exe")
        if (ROOT / "resources/taxsimtest/taxsimtest-linux.exe").exists()
        else None,
    }
    if taxsim_provenance:
        # TAXSIM ran elsewhere: record its build, not this checkout's file.
        metadata["taxsimBinarySha256"] = taxsim_provenance["taxsimBinarySha256"]
        metadata["taxsimOutputs"] = {
            k: taxsim_provenance[k]
            for k in ("taxsimBuild", "taxsimPlatform", "outputSha256", "generatedAt")
        }
    actual = summarize(parts, work / "output", args.year, metadata, sample_ids)
    if actual != expected:
        raise ValueError("Output record count mismatch")


if __name__ == "__main__":
    main()
