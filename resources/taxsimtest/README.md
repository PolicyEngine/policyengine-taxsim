# Bundled TAXSIM (`taxsimtest`) binaries

These are the `taxsimtest` binaries, bundled per platform and used by
`TaxsimRunner` (and CI) instead of downloading at run time. Each binary comes
from one of two sources, and each source has its own provenance record:

| Source | Record | How to update |
| --- | --- | --- |
| NBER downloads (`taxsim.nber.org`), Dan Feenberg's builds | `manifest.json` | `scripts/update_taxsim_binaries.py nber` |
| Builds of the [PolicyEngine/taxsim](https://github.com/PolicyEngine/taxsim) Fortran source | `BUILD.json` | `scripts/update_taxsim_binaries.py release TAG` (or `run`, `local`) |

A binary is listed in exactly one of the two files, and the script moves its
entry when the source changes. `tests/test_taxsim_binaries.py` checks that
each record matches its file. All three binaries come from NBER today;
PolicyEngine/taxsim is private, so its builds are not bundled yet.

## Pinned builds (verified November 9, 2026)

| Platform | Build stamp | NBER download |
| --- | --- | --- |
| macOS | `cd2026110817` | https://taxsim.nber.org/out2psl/osx |
| Linux | `cd2026110817` | https://taxsim.nber.org/out2psl/linux |
| Windows | `cd2026081318` | https://taxsim.nber.org/taxsimtest/taxsimtest.exe |

`manifest.json` records the source URLs, build stamps, download date, sizes,
and SHA-256 checksums. The Linux `cd2026110817` build gives the same output
in three runs of all 15,000 records of the PolicyEngine CPS comparison sample.
The macOS build gives the same output in two runs and matches Linux on every
record except five Colorado 2021 records, where macOS under Rosetta on one
test Mac differs from run to run (Linux gives the correct result every time).
This build prints `d1`/`d2` debug lines before Georgia 2024 records;
`TaxsimRunner` skips them. Windows stays at the August
build: NBER's October 8 Windows build (`cd2026100817`) returned different
values from the macOS and Linux builds of the same stamp (for example an
Indiana 2024 `v39` of 63.20 where they returned 0.00), so a Windows stamp is
not a promise of parity. Tests that pin bundled-binary output key their
known differences on the build (`tests/taxsim_known_regressions.py`).

In July 2026, stale Linux/Windows binaries caused the opt(30) regression in
#1089. Compare all platforms when updating, and record upstream differences.

## Checking build dates

Every run reports the build: `TAXSIM completed successfully (binary build
2025Dec24)` — the binary stamps it into its output header (`cdate-...`).
To check a binary directly:

```bash
printf "taxsimid year state mstat page sage depx pwages idtl\n1 2021 47 2 45 45 0 60000 2\n" \
  | resources/taxsimtest/taxsimtest-osx.exe | head -1 | grep -oE 'cdate-[^"]*|cd[0-9]{10}'
# or, without running it:
strings resources/taxsimtest/taxsimtest-windows.exe | grep -oE 'cdate-[^"]*|cd[0-9]{10}'
```

## Updating from PolicyEngine/taxsim

PolicyEngine/taxsim holds the TAXSIM-35 Fortran source, split into one file
per state. Its CI (`.github/workflows/build.yml`) compiles it with gfortran
14 on Linux, macOS and Windows, uploads `taxsim-linux`, `taxsim-macos` and
`taxsim-windows.exe` as run artifacts, and attaches them to a GitHub Release
on a version tag. `scripts/update_taxsim_binaries.py` installs them under the
bundled names and writes `BUILD.json`:

```bash
python scripts/update_taxsim_binaries.py release TAG       # a GitHub release
python scripts/update_taxsim_binaries.py run RUN_ID        # a CI run's artifacts
python scripts/update_taxsim_binaries.py local --ref main  # compile here
python scripts/update_taxsim_binaries.py verify            # check the records
```

- `release` and `run` download with the `gh` CLI. Without `gh`, `release`
  uses the GitHub API with `GH_TOKEN` or `GITHUB_TOKEN`. While the repository
  is private, either needs an account or token with read access to it.
- `local` compiles only this machine's binary, from the committed tree at
  `--ref` of the checkout in `--source` (default `$TAXSIM_SRC` or
  `~/taxsim-src`), with the CI's flags for that platform (`$FC` or the first
  `gfortran` found). The checkout is not changed. On macOS it also links
  `libquadmath` statically (see below) and targets macOS 15.0 unless
  `MACOSX_DEPLOYMENT_TARGET` is set. `--run-source-tests` also runs the source
  repository's `tests/run.py` on the build.
- `--platforms linux,osx` limits the update; `--dry-run` checks without
  writing.

Before it replaces a binary, the script checks that:

1. The file is the right format for its name: ELF for Linux, Mach-O for
   macOS, PE for Windows (not an HTML error page).
2. It holds exactly one build stamp, and the stamp is not older than the
   bundled one (`--allow-older` overrides this).
3. A macOS binary loads no library outside the operating system. On
   2026-12-03 the CI's macOS artifact loaded
   `/opt/homebrew/opt/gcc@14/lib/gcc/14/libquadmath.0.dylib`, so it runs only
   on a Mac with that compiler installed; add `-static-libquadmath` to the
   macOS flags. Linux libraries are only reported: the Docker image provides
   the gfortran runtime.
4. The binary for this platform runs a probe record and prints the same
   stamp it holds.

`BUILD.json` records, for each binary: the repository, tag (or CI run and
branch), commit SHA, artifact name, compiler and flags when known, build
stamp, SHA-256, size, format, architecture, the libraries it loads and, for
macOS, the oldest macOS it runs on. A local build also records the machine.
`policyengine_taxsim.core.taxsim_binaries.describe_binary()` and
`binary_provenance()` read it, for example
`cd2026120313 (taxsimtest-osx.exe, PolicyEngine/taxsim v2026.12.03)`.

### Build stamps of source builds

A build of PolicyEngine/taxsim prints the stamp of the NBER `taxsim.f` it
was split from (`cd2026120313` as of 2026-12-03, from `src/cdates.for` and
`src/out.for`) as the last output-header column, as NBER's builds do, so
`TaxsimRunner` reports it the same way. Two differences matter:

- The stamp does not change when PolicyEngine/taxsim changes the source. Two
  builds with the same stamp can give different results. Use the commit in
  `BUILD.json` to tell them apart, and do not key test expectations on the
  stamp alone when a source build carries fixes.
- gfortran stores the stamp as `"cd2026120313` followed by a NUL byte, not
  with the closing quote that NBER's binaries have. A reader that requires
  `"cd...."` with both quotes finds no stamp in a source build.
  `taxsim_binaries.read_build_stamp()` and
  `tests/taxsim_known_regressions.py` accept both.

### What to check after an update

1. Run `python scripts/update_taxsim_binaries.py verify`.
2. Run `pytest tests/` on Linux, macOS and Windows (CI does all three).
   Update `CURRENT_BUILD` and the build-keyed expectations in
   `tests/taxsim_known_regressions.py`.
3. Run the VA 2021 opt(30) probe below on each platform.
4. Run the census comparison (`scripts/refresh_dashboard.py`) with the new
   Linux binary, and compare every record with the previous build. Explain each changed record by a source change or an upstream
   NBER change before you commit.
5. Compare the platforms with each other on the same records. Results must
   not depend on the platform: an unset variable once made Linux differ from
   macOS, and on 2026-12-03 PolicyEngine/taxsim's Linux `-O0` CI build of
   commit `bef18cf` differed by cents on two test records from an arm64
   macOS build of the same commit (CI run 47180756696).

## Updating from NBER

`python scripts/update_taxsim_binaries.py nber` downloads the URLs below,
checks each file as above, and updates `manifest.json`. The manual steps
follow.

Download the newest verified builds from the sources above. NBER’s
[installation page](https://taxsim.nber.org/taxsimtest/low-level-local.html)
also lists mirrors, which can lag the PolicyEngine comparison builds:

```bash
curl -sL https://taxsim.nber.org/out2psl/linux -o resources/taxsimtest/taxsimtest-linux.exe
curl -sL https://taxsim.nber.org/out2psl/osx -o resources/taxsimtest/taxsimtest-osx.exe
curl -sL https://taxsim.nber.org/taxsimtest/taxsimtest.exe -o resources/taxsimtest/taxsimtest-windows.exe
```

Sanity-check each download with `file` (ELF / Mach-O / PE32+) — the server
returns a small HTML 404 page for wrong paths. Note the NBER pages sometimes
lag: in July 2026 the osx download there was older than our bundled copy, so
compare `cdate` stamps before overwriting a newer binary.

Dan also publishes fresh builds at `taxsim.nber.org/out2psl/{osx,linux}` —
in August 2026 those were newer (cd2026081819) than the stata-page osx (a
2025 build). **Do not use `out2psl/windows`**: in August 2026 it served a
stale 32-bit PE32 build (cd2026062510), older than the canonical
`taxsimtest/taxsimtest.exe` (cd2026081318, PE32+). Whatever the source,
always compare build stamps across all three platforms before committing and refresh
`manifest.json`. Do not overwrite a newer binary with an older mirror.

Verify behavior before committing — the VA 2021 opt(30) record is the
canonical probe (expect `siitax=2068.05`, `srebate=500`; a stale binary gives
`siitax=2568.05`, `srebate=0`):

```bash
printf "taxsimid year state mstat page sage depx pwages idtl opt1 opt1v\n1 2021 47 2 45 45 0 60000 2 30 1\n" > /tmp/va21.txt
resources/taxsimtest/taxsimtest-osx.exe < /tmp/va21.txt                 # macOS
resources/taxsimtest/taxsim-docker-wrapper.sh < /tmp/va21.txt           # Linux, via Docker
```

To check a new Linux download before it replaces the bundled copy, point the
wrapper at it: `TAXSIM_LINUX_BINARY=~/Downloads/taxsimtest-linux.exe
resources/taxsimtest/taxsim-docker-wrapper.sh < /tmp/va21.txt`.

`tests/test_taxsim_opt30.py` runs this record on every CI platform, so a
stale binary cannot land silently — but its failure message points here so
nobody chases phantom upstream changes again.

## Running the Linux binary through Docker

`taxsim-docker-wrapper.sh` runs `taxsimtest-linux.exe` in a container, which
is how to exercise the Linux build from a Mac (including Apple silicon, where
Docker emulates x86-64 via `--platform linux/amd64`). It reads TAXSIM input on
stdin and writes the output to stdout, from any working directory.

- **Image.** The Linux build is a dynamically linked gfortran executable that
  needs `libgfortran.so.5` and `libquadmath.so.0`. Plain `ubuntu:24.04` and
  `debian:stable-slim` lack them and fail with `error while loading shared
  libraries: libgfortran.so.5` (exit 127). The wrapper instead uses
  `taxsimtest-linux.Dockerfile` (ubuntu:24.04 plus `libgfortran5` and
  `libquadmath0`). It builds that image on first use, tagged
  `policyengine-taxsim-linux:<hash of the Dockerfile>`, and reuses it after,
  so editing the Dockerfile triggers a rebuild.
- **Binary.** The wrapper bind-mounts the `taxsimtest-linux.exe` next to it
  (or `$TAXSIM_LINUX_BINARY`) at run time, so a refreshed binary never needs
  an image rebuild.
- **Keep files under `$HOME`.** On macOS, Docker runs in a VM and can
  bind-mount only the directories that VM shares with the host. colima
  shares just `$HOME` by default. To share another directory, list it
  under `mounts:` in `~/.colima/default/colima.yaml` together with
  `- location: ~` (a non-empty list replaces the default `$HOME` share
  rather than adding to it), then run `colima restart`. A file outside the
  shared directories, such as one under `/private/tmp` (where macOS's
  `/tmp` points), silently mounts as an empty directory. A raw `docker run`
  then fails with `exec: "/taxsim": is a directory` (exit 126); the wrapper
  detects this and says so. Likewise,
  under colima `-v /tmp:/t` mounts the VM's own `/tmp`, not the Mac's. So
  keep the checkout, and any `TAXSIM_LINUX_BINARY`, under the repo or
  `$HOME`, and pipe inputs on stdin rather than mounting them.
