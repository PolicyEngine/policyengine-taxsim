#!/usr/bin/env python3
"""Update the bundled TAXSIM executables in resources/taxsimtest.

Sources:

  release TAG   Download the executables attached to a PolicyEngine/taxsim
                GitHub release (built by that repository's CI).
  run RUN_ID    Download the executables a PolicyEngine/taxsim CI run
                uploaded as artifacts (for builds without a release tag).
  local         Compile the PolicyEngine/taxsim source at a git ref with
                gfortran, for this machine's platform only.
  nber          Download NBER's executables (the process before
                PolicyEngine/taxsim existed).
  verify        Check BUILD.json and manifest.json against the files.

Each executable is checked before it replaces a bundled one: the file must be
the right format for its platform (ELF, Mach-O or PE), it must hold a build
stamp, and when it can run here it must compute a probe record and print the
same stamp or a release name verified against its version report.
Provenance goes to BUILD.json (PolicyEngine/taxsim builds) or
manifest.json (NBER downloads); an executable is listed in only one of them.

While PolicyEngine/taxsim is private, `release` and `run` need GitHub access
to it: an authenticated `gh` CLI, or a token in GH_TOKEN or GITHUB_TOKEN.

Examples:

  python scripts/update_taxsim_binaries.py release v2026.12.03
  python scripts/update_taxsim_binaries.py run 47201472322 --platforms osx,windows
  python scripts/update_taxsim_binaries.py local --source ~/taxsim-src --ref main
  python scripts/update_taxsim_binaries.py nber --platforms osx,linux
  python scripts/update_taxsim_binaries.py verify
"""

import argparse
import csv
import datetime
import importlib.util
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DEST = ROOT / "resources" / "taxsimtest"


def _load_binaries_module():
    # Load by path: importing the policyengine_taxsim package imports pandas
    # and click, which this script does not need.
    path = ROOT / "policyengine_taxsim" / "core" / "taxsim_binaries.py"
    spec = importlib.util.spec_from_file_location("_taxsim_binaries", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


tb = _load_binaries_module()

PLATFORM_FILES = {
    "linux": "taxsimtest-linux.exe",
    "osx": "taxsimtest-osx.exe",
    "windows": "taxsimtest-windows.exe",
}
HOST_PLATFORM = {"Linux": "linux", "Darwin": "osx", "Windows": "windows"}.get(
    platform.system()
)

NBER_URLS = {
    "taxsimtest-linux.exe": "https://taxsim.nber.org/out2psl/linux",
    "taxsimtest-osx.exe": "https://taxsim.nber.org/out2psl/osx",
    # Not out2psl/windows: in August 2026 it served a stale 32-bit build.
    "taxsimtest-windows.exe": "https://taxsim.nber.org/taxsimtest/taxsimtest.exe",
}

# Compiler flags of PolicyEngine/taxsim's CI (.github/workflows/build.yml),
# used when that file cannot be read at the ref being built.
DEFAULT_FFLAGS = {
    "linux": "-O0 -w -static",
    "osx": "-O0 -w -static-libgfortran -static-libgcc -static-libquadmath",
    "windows": "-O0 -w -static",
}

# A single filer in Virginia, 2021, with $60,000 of wages, full output.
PROBE_INPUT = (
    "taxsimid year state mstat page sage depx pwages idtl\n"
    "1 2021 47 2 45 45 0 60000 2\n"
)


class UpdateError(Exception):
    pass


class CommandError(UpdateError):
    """A command ran and exited with an error."""


def log(message):
    print(message, file=sys.stderr)


def output_text(command, data):
    """Decode a command's output; raise UpdateError if it isn't UTF-8."""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as error:
        raise UpdateError(f"{command} printed unreadable output: {error}") from error
    return text.replace("\r\n", "\n")


def run(cmd, **kwargs):
    """Run a command and return its stdout; raise UpdateError on failure."""
    try:
        result = subprocess.run(cmd, check=True, capture_output=True, **kwargs)
    except FileNotFoundError as error:
        raise UpdateError(f"{cmd[0]} not found") from error
    except OSError as error:
        raise UpdateError(f"{cmd[0]} does not run here: {error}") from error
    except subprocess.CalledProcessError as error:
        message = (error.stderr or error.stdout).decode("utf-8", "replace")
        raise CommandError(f"{' '.join(map(str, cmd))} failed:\n{message}") from error
    return output_text(cmd[0], result.stdout)


def today():
    return datetime.date.today().isoformat()


# --- checks -----------------------------------------------------------------


def probe(executable, text):
    """Run an executable on this input and return its stdout and stderr; raise
    UpdateError if it doesn't run, exits with an error or prints unreadable
    results."""
    try:
        with tempfile.TemporaryDirectory() as work:  # TAXSIM writes fort.* files
            result = subprocess.run(
                [str(executable)],
                check=False,
                input=text.encode(),
                capture_output=True,
                cwd=work,
                timeout=120,
            )
    except OSError as error:
        raise UpdateError(f"{executable} does not run here: {error}") from error
    except subprocess.TimeoutExpired as error:
        raise UpdateError(f"{executable} did not finish: {error}") from error
    if result.returncode != 0:
        printed = result.stdout[-2000:] + result.stderr[-2000:]
        raise UpdateError(
            f"{executable} failed the probe {text[:40]!r} "
            f"(exit {result.returncode}):\n{printed.decode('utf-8', 'replace')}"
        )
    errors = result.stderr.decode("utf-8", "replace")
    return output_text(executable, result.stdout), errors


def header_fields(line):
    """Split a header: as in TaxsimRunner, spaces and tabs may surround a quoted
    name. A quote that doesn't enclose a whole name is an error."""
    quoted = r'"(?:[^"]|"")*"'
    line = re.sub(rf"(^|,)[ \t]*({quoted})[ \t]*(?=,|$)", r"\1\2", line)
    if '"' in re.sub(rf"(^|,){quoted}(?=,|$)", r"\1", line):
        raise csv.Error(f"misplaced quote in {line[-80:]!r}")
    return [field.strip() for field in next(csv.reader([line], strict=True))]


def smoke_run(executable):
    """Run the probe record and return the last column's name."""
    # Release assets and CI artifacts download without the executable bit.
    executable = Path(executable)
    executable.chmod(executable.stat().st_mode | 0o111)
    output, errors = probe(executable, PROBE_INPUT)
    lines = [line for line in output.splitlines() if "," in line]
    if len(lines) < 2:
        raise UpdateError(
            f"{executable} gave no results:\n{output[-2000:]}{errors[-2000:]}"
        )
    try:
        header = header_fields(lines[0])
        row = next(csv.reader([lines[1]], strict=True))
    except csv.Error as error:
        raise UpdateError(f"{executable}: unreadable results: {error}") from error
    if not row[0].strip().startswith("1"):
        raise UpdateError(f"{executable}: unexpected probe output {lines[1]!r}")
    return header[-1]


def _check_release(path, printed, stamp):
    """Verify the printed release and embedded build against the version probe."""
    report, _ = probe(path, "version\n")
    build_line = re.search(r"(?m)^[ \t]*TAXSIM: Version of[ \t]+(\S+)[ \t\r]*$", report)
    release_line = re.search(r"(?m)^[ \t]*TAXSIM: Release:[ \t]+(\S+)[ \t\r]*$", report)
    build = build_line.group(1) if build_line else None
    release = release_line.group(1) if release_line else ""
    number = r"(?:0|[1-9][0-9]*)"
    if not re.fullmatch(
        rf"{number}\.{number}\.{number}(?:-[a-z0-9]+(?:[.-][a-z0-9]+)*)?", release
    ) or printed != "taxsim_" + re.sub(r"[.-]", "_", release):
        raise UpdateError(f"{path} prints {printed!r} but reports release {release!r}")
    if not re.fullmatch(r"[0-9]{10}", build or "") or stamp != f"cd{build}":
        raise UpdateError(f"{path} reports build {build!r} but holds {stamp!r}")


def check_executable(name, path, run_it, allow_shared_libs):
    """Check a staged executable; return (format, arch, build stamp, needs)."""
    expected = tb.BUNDLED_BINARIES[name][1]
    fmt, arch = tb.executable_format(path)
    if fmt != expected:
        raise UpdateError(
            f"{path} is {fmt or 'not an executable'}, expected {expected} for {name}"
        )
    stamp = tb.read_build_stamp(path)
    if stamp is None:
        raise UpdateError(f"{path} holds no single TAXSIM build stamp")
    needs = tb.runtime_requirements(path)
    if needs.get("libraries"):
        message = (
            f"{name} loads libraries the operating system does not provide: "
            f"{', '.join(needs['libraries'])}"
        )
        # A Mach-O that loads a Homebrew gfortran runtime runs only on Macs
        # with that compiler installed. The Linux Docker image provides the
        # gfortran runtime (taxsimtest-linux.Dockerfile).
        if fmt == "Mach-O" and not allow_shared_libs:
            raise UpdateError(
                message + ". Link it statically (gfortran -static-libgfortran "
                "-static-libgcc -static-libquadmath) or pass --allow-shared-libs."
            )
        log(f"  WARNING: {message}")
    if needs.get("min_macos"):
        log(f"  {name}: runs on macOS {needs['min_macos']} and later")
    if run_it:
        printed = smoke_run(path)
        if printed.startswith("taxsim_"):
            _check_release(path, printed, stamp)
        elif printed != stamp:
            raise UpdateError(
                f"{path} prints build {printed!r} but holds {stamp!r}; "
                "the emulator would report the wrong build"
            )
        log(f"  {name}: probe record ran, build {stamp}")
    else:
        log(f"  {name}: build {stamp} ({fmt} {arch}); not run on this platform")
    return fmt, arch, stamp, needs


def runs_here(name):
    return HOST_PLATFORM is not None and PLATFORM_FILES[HOST_PLATFORM] == name


def check_not_older(name, dest, stamp, allow_older):
    current = dest / name
    old = tb.read_build_stamp(current) if current.exists() else None
    both_dated = old and old.startswith("cd") and stamp.startswith("cd")
    if both_dated and stamp < old and not allow_older:
        raise UpdateError(
            f"{name}: new build {stamp} is older than the bundled {old}. "
            "Pass --allow-older to replace it anyway."
        )


# --- records ----------------------------------------------------------------


def _read_json(path):
    return json.loads(path.read_text()) if path.exists() else None


def _write_json(path, data):
    path.write_text(json.dumps(data, indent=2) + "\n")


def record(dest, name, entry, nber):
    """Record `entry` for `name` in one provenance file and drop it from the other."""
    build_path = dest / tb.BUILD_INFO_FILE
    manifest_path = dest / tb.NBER_MANIFEST_FILE
    build = _read_json(build_path) or {
        "schema_version": tb.BUILD_INFO_SCHEMA_VERSION,
        "binaries": {},
    }
    manifest = _read_json(manifest_path) or {}
    if nber:
        manifest[name] = entry
        build["binaries"].pop(name, None)
    else:
        build["binaries"][name] = entry
        manifest.pop(name, None)
    build["binaries"] = dict(sorted(build["binaries"].items()))
    if build["binaries"]:
        _write_json(build_path, build)
    elif build_path.exists():
        build_path.unlink()
    if manifest:
        _write_json(manifest_path, manifest)
    elif manifest_path.exists():
        manifest_path.unlink()


def install(staged, entries, dest, args, nber=False):
    """Check every staged executable, then copy them into `dest` and record them."""
    dest.mkdir(parents=True, exist_ok=True)
    checked = {}
    for name, path in staged.items():
        fmt, arch, stamp, needs = check_executable(
            name,
            path,
            run_it=runs_here(name) and not args.no_run,
            allow_shared_libs=args.allow_shared_libs,
        )
        check_not_older(name, dest, stamp, args.allow_older)
        checked[name] = (fmt, arch, stamp, needs)
    if args.dry_run:
        log("Dry run: nothing written.")
        return
    for name, path in staged.items():
        fmt, arch, stamp, needs = checked[name]
        target = dest / name
        shutil.copyfile(path, target)
        target.chmod(0o755)
        entry = entries[name]
        if nber:
            entry.update(build=stamp, sha256=tb.sha256_file(target))
            entry["size_bytes"] = target.stat().st_size
        else:
            entry.update(
                build_stamp=stamp,
                sha256=tb.sha256_file(target),
                size_bytes=target.stat().st_size,
                format=fmt,
                arch=arch,
                runtime_libraries=needs.get("libraries"),
            )
            if needs.get("min_macos"):
                entry["min_macos"] = needs["min_macos"]
        record(dest, name, entry, nber)
        log(f"Wrote {target} ({stamp})")
    if not nber:
        errors = tb.validate_build_info(tb.load_build_info(dest), dest)
        if errors:
            raise UpdateError("BUILD.json is invalid:\n" + "\n".join(errors))


# --- GitHub -----------------------------------------------------------------


def have_gh():
    return shutil.which("gh") is not None


def github_token():
    return os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")


class _DropAuthOnRedirect(urllib.request.HTTPRedirectHandler):
    # Release assets redirect to a signed storage URL that rejects a second
    # credential, so send the token only to api.github.com.
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None and urllib.request.urlparse(newurl).hostname != (
            urllib.request.urlparse(req.full_url).hostname
        ):
            new.remove_header("Authorization")
        return new


def api_get(url, accept="application/vnd.github+json"):
    headers = {"Accept": accept, "User-Agent": "policyengine-taxsim-updater"}
    token = github_token()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    opener = urllib.request.build_opener(_DropAuthOnRedirect)
    with opener.open(urllib.request.Request(url, headers=headers)) as response:
        return response.read()


def build_info_for(directory, asset):
    """Compiler details a CI job wrote next to its executable, if any."""
    info = _read_json(directory / f"{asset}.json") or {}
    return {key: info.get(key) for key in ("compiler", "fflags")}


def fetch_release(args, names, work):
    repo, tag = args.repo, args.tag
    assets = {name: tb.BUNDLED_BINARIES[name][0] for name in names}
    if have_gh():
        commit = run(["gh", "api", f"repos/{repo}/commits/{tag}", "--jq", ".sha"])
        patterns = [p for a in assets.values() for p in ("--pattern", a)]
        optional = [p for a in assets.values() for p in ("--pattern", f"{a}.json")]
        run(
            ["gh", "release", "download", tag, "--repo", repo, "--dir", str(work)]
            + patterns
            + optional
        )
    else:
        if not github_token():
            log("No gh CLI and no GH_TOKEN/GITHUB_TOKEN: works only if public.")
        api = f"https://api.github.com/repos/{repo}"
        commit = json.loads(api_get(f"{api}/commits/{tag}"))["sha"]
        release = json.loads(api_get(f"{api}/releases/tags/{tag}"))
        by_name = {asset["name"]: asset["url"] for asset in release["assets"]}
        for asset in list(assets.values()) + [f"{a}.json" for a in assets.values()]:
            if asset in by_name:
                data = api_get(by_name[asset], accept="application/octet-stream")
                (work / asset).write_bytes(data)
    staged, entries = {}, {}
    for name, asset in assets.items():
        if not (work / asset).exists():
            raise UpdateError(f"release {tag} of {repo} has no asset {asset}")
        staged[name] = work / asset
        entries[name] = {
            "source": tb.SOURCE_RELEASE,
            "repo": repo,
            "tag": tag,
            "commit": commit.strip(),
            "asset": asset,
            **build_info_for(work, asset),
            "fetched_on": today(),
        }
    return staged, entries


def fetch_run(args, names, work):
    repo = args.repo
    if not have_gh():
        raise UpdateError("`run` needs the gh CLI")
    view = json.loads(
        run(
            [
                "gh",
                "run",
                "view",
                str(args.run_id),
                "--repo",
                repo,
                "--json",
                "headSha,headBranch,conclusion,workflowName",
            ]
        )
    )
    if view["conclusion"] != "success" and not args.allow_failed_run:
        raise UpdateError(
            f"run {args.run_id} concluded {view['conclusion']!r}; "
            "pass --allow-failed-run to use its artifacts anyway"
        )
    staged, entries = {}, {}
    for name in names:
        asset = tb.BUNDLED_BINARIES[name][0]
        run(
            [
                "gh",
                "run",
                "download",
                str(args.run_id),
                "--repo",
                repo,
                "--name",
                asset,
                "--dir",
                str(work / asset),
            ]
        )
        staged[name] = work / asset / asset
        entries[name] = {
            "source": tb.SOURCE_RUN,
            "repo": repo,
            "tag": None,
            "commit": view["headSha"],
            "run_id": int(args.run_id),
            "branch": view["headBranch"],
            "asset": asset,
            **build_info_for(work / asset, asset),
            "fetched_on": today(),
        }
    return staged, entries


# --- local build ------------------------------------------------------------


def find_compiler(requested):
    candidates = [requested] if requested else []
    candidates += [os.environ.get("FC")] if os.environ.get("FC") else []
    candidates += ["gfortran", "gfortran-15", "gfortran-14", "gfortran-13"]
    for candidate in candidates:
        found = shutil.which(candidate)
        if found:
            return found
    raise UpdateError("no gfortran found; pass --fc or set FC")


def ci_fflags(source_dir, asset):
    """The flags PolicyEngine/taxsim's CI compiles `asset` with, if readable."""
    workflow = source_dir / ".github" / "workflows" / "build.yml"
    if not workflow.exists():
        return None
    match = re.search(
        rf"name:\s*{re.escape(asset)}\s*\n\s*flags:\s*(.+)", workflow.read_text()
    )
    return match.group(1).strip() if match else None


def build_local(args, names, work):
    if HOST_PLATFORM is None:
        raise UpdateError(f"unsupported platform {platform.system()}")
    name = PLATFORM_FILES[HOST_PLATFORM]
    if names != [name]:
        raise UpdateError(
            f"`local` builds only this platform's executable ({name}); "
            "use `release` or `run` for the others"
        )
    source = Path(args.source).expanduser()
    if not (source / "tools" / "build.sh").exists():
        raise UpdateError(f"{source} is not a PolicyEngine/taxsim checkout")
    commit = run(["git", "-C", str(source), "rev-parse", f"{args.ref}^{{commit}}"])
    commit = commit.strip()
    try:
        tag = run(
            ["git", "-C", str(source), "describe", "--tags", "--exact-match", commit]
        ).strip()
    except CommandError:  # The commit has no tag.
        tag = None
    # Build from the committed tree, never from uncommitted edits, and leave
    # the checkout untouched.
    tree = work / "src"
    tree.mkdir()
    archive = subprocess.run(
        ["git", "-C", str(source), "archive", "--format=tar", commit],
        check=True,
        capture_output=True,
    ).stdout
    archive_path = work / "src.tar"
    archive_path.write_bytes(archive)
    with tarfile.open(archive_path) as tar:
        try:
            tar.extractall(tree, filter="data")
        except TypeError:  # Python before 3.11.4 has no extraction filters
            tar.extractall(tree)
    asset = tb.BUNDLED_BINARIES[name][0]
    compiler = find_compiler(args.fc)
    fflags = args.fflags or ci_fflags(tree, asset) or DEFAULT_FFLAGS[HOST_PLATFORM]
    if HOST_PLATFORM == "osx" and not args.fflags and "quadmath" not in fflags:
        # -static-libgfortran still loads Homebrew's libquadmath dylib;
        # linking it statically changes no computed value.
        fflags += " -static-libquadmath"
    env = dict(os.environ, FC=compiler, FFLAGS=fflags)
    if HOST_PLATFORM == "osx":
        # Homebrew gfortran on macOS 27 links only with an explicit target.
        env.setdefault("MACOSX_DEPLOYMENT_TARGET", "15.0")
    output = tree / "build" / asset
    log(f"Building {commit[:12]} with {compiler} {fflags}")
    run(["sh", "tools/build.sh", str(output)], cwd=tree, env=env)
    if args.run_source_tests:
        run([sys.executable, "tests/run.py", str(output)], cwd=tree)
        log("  PolicyEngine/taxsim tests/run.py passed")
    version = run([compiler, "--version"]).splitlines()[0].strip()
    entry = {
        "source": tb.SOURCE_LOCAL,
        "repo": args.repo,
        "tag": tag,
        "commit": commit,
        "asset": asset,
        "compiler": version,
        "fflags": fflags,
        "built_on": f"{platform.system()} {platform.release()} {platform.machine()}",
        "built_at": today(),
    }
    if HOST_PLATFORM == "osx":
        entry["macosx_deployment_target"] = env["MACOSX_DEPLOYMENT_TARGET"]
    return {name: output}, {name: entry}


# --- NBER -------------------------------------------------------------------


def fetch_nber(args, names, work):
    staged, entries = {}, {}
    for name in names:
        url = NBER_URLS[name]
        request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(request) as response:
            (work / name).write_bytes(response.read())
            last_modified = response.headers.get("Last-Modified")
        staged[name] = work / name
        entries[name] = {
            "url": url,
            "downloaded_on": today(),
            "last_modified": last_modified,
        }
    return staged, entries


# --- verify -----------------------------------------------------------------


def verify(dest):
    errors = []
    build = tb.load_build_info(dest)
    if build is not None:
        errors += tb.validate_build_info(build, dest)
    manifest = _read_json(dest / tb.NBER_MANIFEST_FILE) or {}
    for name in PLATFORM_FILES.values():
        path = dest / name
        if not path.exists():
            continue
        listed = name in manifest or name in ((build or {}).get("binaries") or {})
        if not listed:
            errors.append(f"{name} is in neither BUILD.json nor manifest.json")
        if name in manifest and manifest[name].get("sha256") != tb.sha256_file(path):
            errors.append(f"manifest.json sha256 of {name} does not match the file")
        print(tb.describe_binary(path))
    for error in errors:
        log(f"ERROR: {error}")
    return 1 if errors else 0


# --- main -------------------------------------------------------------------


def parse_args(argv):
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--dest", type=Path, default=DEFAULT_DEST)
    common.add_argument(
        "--platforms",
        default=None,
        help="comma-separated subset of linux,osx,windows "
        "(default: all; `local`: this platform)",
    )
    common.add_argument("--dry-run", action="store_true", help="check, do not write")
    common.add_argument(
        "--no-run", action="store_true", help="do not run the probe record"
    )
    common.add_argument(
        "--allow-older",
        action="store_true",
        help="replace a bundled executable with an older build stamp",
    )
    common.add_argument(
        "--allow-shared-libs",
        action="store_true",
        help="accept a macOS executable that loads a non-system library",
    )
    common.add_argument("--repo", default=tb.SOURCE_REPO)
    sub = parser.add_subparsers(dest="mode", required=True)
    release = sub.add_parser("release", parents=[common], help="a GitHub release")
    release.add_argument("tag")
    run_parser = sub.add_parser("run", parents=[common], help="a CI run's artifacts")
    run_parser.add_argument("run_id", type=int)
    run_parser.add_argument("--allow-failed-run", action="store_true")
    local = sub.add_parser("local", parents=[common], help="compile with gfortran")
    local.add_argument(
        "--source",
        default=os.environ.get("TAXSIM_SRC", "~/taxsim-src"),
        help="PolicyEngine/taxsim checkout (default: $TAXSIM_SRC or ~/taxsim-src)",
    )
    local.add_argument("--ref", default="HEAD", help="git ref to build")
    local.add_argument("--fc", help="Fortran compiler (default: $FC or gfortran)")
    local.add_argument("--fflags", help="default: the flags of the source's CI")
    local.add_argument(
        "--run-source-tests",
        action="store_true",
        help="also run the source repository's tests/run.py on the build",
    )
    sub.add_parser("nber", parents=[common], help="NBER's downloads")
    sub.add_parser("verify", parents=[common], help="check the records")
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    dest = args.dest.resolve()
    if args.mode == "verify":
        return verify(dest)
    if args.platforms:
        platforms = [p.strip() for p in args.platforms.split(",")]
    elif args.mode == "local":
        platforms = [HOST_PLATFORM]
    else:
        platforms = list(PLATFORM_FILES)
    unknown = set(platforms) - set(PLATFORM_FILES)
    if unknown:
        log(f"Unknown platforms: {sorted(unknown)}")
        return 2
    names = [PLATFORM_FILES[p] for p in platforms]
    fetchers = {
        "release": fetch_release,
        "run": fetch_run,
        "local": build_local,
        "nber": fetch_nber,
    }
    try:
        with tempfile.TemporaryDirectory() as work:
            staged, entries = fetchers[args.mode](args, names, Path(work))
            install(staged, entries, dest, args, nber=args.mode == "nber")
    except UpdateError as error:
        log(f"ERROR: {error}")
        return 1
    if not args.dry_run:
        log(
            "Next: run pytest tests/ on every platform, update the build-keyed "
            "expectations in tests/taxsim_known_regressions.py, and compare a "
            "census run against the previous build (resources/taxsimtest/README.md)."
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
