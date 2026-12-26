# Security and deployment notes

For IT and security reviewers deciding whether policyengine-taxsim can run on their systems. It covers what the package installs and runs, what touches the network and what does not, which files it writes, and how to install it on a machine without internet access.

See [How this was checked](#how-this-was-checked) for the scope and dates of the network tests.

Contents:

- [Summary](#summary)
- [Network use](#network-use)
- [Files and processes](#files-and-processes)
- [Bundled TAXSIM-35 executables](#bundled-taxsim-35-executables)
- [Python versions](#python-versions)
- [Dependencies](#dependencies)
- [Installing without internet access](#installing-without-internet-access)
- [Updates and patching](#updates-and-patching)

## Summary

- **A local run makes no network connections.** The command line, Python and R compute your results on your machine by default. The CI test checks the `policyengine` subcommand.
- **The hosted web runner is different.** The upload page at policyengine.org/us/taxsim/run sends your CSV to PolicyEngine's server. Do not use it for confidential data.
- **Installing needs the network** (PyPI, or your internal mirror), unless you install from downloaded files as described below.
- **It runs a bundled executable** for tax years before 2021. TAXSIM-35 runs on x86-64 Linux and Windows and on Apple silicon Macs.
- **It writes your input records to temporary files** while it runs. **On Windows, the files for PolicyEngine records stay behind after a normal run**, so clear the temporary directory yourself. On Linux and macOS a normal run deletes its files, but deletion is not guaranteed. See [Files and processes](#files-and-processes).
- **It installs 74 dependencies on Linux.** The [full list](#dependencies) includes versions and licenses. `policyengine-us` and `policyengine-core` declare the GNU Affero General Public License v3. `policyengine-taxsim` uses the MIT license.
- **Use Python 3.11 through 3.14.** The emulator requires at least 3.11 and policyengine-us 2.247.2 requires a version below 3.15.

## Network use

### A local run: nothing

A standard run means any of the following, installed from PyPI or a mirror:

- `policyengine-taxsim < input.csv > output.csv`
- the `policyengine`, `taxsim`, `compare` and `sample-data` subcommands
- `PolicyEngineRunner` or `StitchedRunner` from Python
- `policyengine_calculate_taxes()` from the R package, once installed

None of these opens a network connection, sends data anywhere, or downloads data, tax rules or executables. The statements below about code inside policyengine-us, policyengine-core and spm-calculator come from reading the October 2026 versions (see [How this was checked](#how-this-was-checked)). Specifically:

- **Tax rules** are Python and YAML files inside the policyengine-us package, read from disk.
- **No survey data is downloaded.** PolicyEngine US downloads its default dataset (from Hugging Face) only when a simulation is created without a dataset (`policyengine_us/system.py`, `Microsimulation.__init__`). The emulator always passes its own dataset built from your input file, so that download never happens.
- **The TAXSIM-35 executables** ship inside the package; nothing is fetched for years before 2021. None contains a function that opens an internet connection or looks up a host name. The Linux file does contain other socket functions from the C library (see [Bundled TAXSIM-35 executables](#bundled-taxsim-35-executables)).
- **Supplemental Poverty Measure data** that policyengine-us 2.x loads comes from a file bundled in the spm-calculator package. The spm-calculator functions that download Consumer Expenditure Survey files are research tools that a tax calculation does not call.
- **No update checks, telemetry or license checks** are made.

Several installed packages can make network requests (requests, urllib3, httpx2, huggingface-hub, census), because policyengine-core and spm-calculator use them for other tasks. A run imports some of them but makes no requests. On import, urllib3 opens a socket bound to the loopback address `::1` to test for IPv6 support; it sends nothing and is closed at once.

### What does use the network

| What | When | Where it connects | What it sends |
|---|---|---|---|
| Installing with pip or uv | Install and upgrade | PyPI (or your configured mirror); GitHub for `git+https://` installs | Package requests |
| R package setup, `setup_policyengine()` | Run once by you, or automatically by the first `policyengine_calculate_taxes()` when no environment exists | PyPI (or your configured mirror), to install the policyengine-taxsim release that matches the R package; also downloads Miniconda through reticulate when no compatible Python is installed. With `wheel_dir`, nothing: it installs from that folder (`--no-index --find-links`) and stops instead of downloading Miniconda | Package requests |
| `StitchedRunner(..., use_remote_taxsim=True)` or `RemoteTaxsimRunner` | Only when Python code asks for it; no command-line flag sets it | NBER, `https://taxsim.nber.org/taxsim35/redirect.cgi` | `StitchedRunner`: records before 2021. `RemoteTaxsimRunner` used directly: every record. Both send all TAXSIM input columns except `pbusinc`, `sbusinc`, `pprofinc` and `sprofinc`, which they leave out without a warning, so tax on that income is missing ([#1592](https://github.com/PolicyEngine/policyengine-taxsim/issues/1592)) |
| Local API server, `uvicorn policyengine_taxsim.api:local_app` | Only if you start it; needs the `api` extra and the `modal` package | NBER for records before 2021; Mailchimp and Resend if its email endpoint is used | As above, plus the email address and the results |
| Web runner at policyengine.org/us/taxsim/run | When you upload a file in a browser | PolicyEngine's API on Modal (`policyengine--policyengine-taxsim-taxsimapi-serve.modal.run`) | The whole uploaded CSV |
| Web runner, "email results" option | When you ask for results by email | The same API, which sends results through Resend and, if "Keep me updated" is checked (it is by default), adds the address to PolicyEngine's Mailchimp list | The CSV, the email address, and the results as an attachment |
| `resources/taxsimtest/taxsim-docker-wrapper.sh` | Developer tool, not used by the package | Docker Hub (`ubuntu:24.04`) and Ubuntu's package mirrors, on its first build | Image and package requests |

The hosted service's code (`policyengine_taxsim/api.py`) writes nothing to permanent storage. It runs the same engines, so your records do go to temporary files in its container while it computes. The code tries to delete them when each chunk or batch ends, as described under [Files and processes](#files-and-processes). What Modal, the hosting platform, logs is outside this repository.

The hosted service installs `policyengine-taxsim`, `policyengine-us` and everything they need from `deploy/hosted-app-requirements.txt`, which gives each package's version and SHA-256 hashes. A new release of a package reaches the web runner only after that file changes and the service is deployed again.

`policyengine-taxsim` brings its own TAXSIM program, so whoever deploys the service names that program in `TAXSIM_BUILD`. For the pinned policyengine-taxsim 3.8.3, whose TAXSIM build is `cd2026120313`, this is the whole command in bash or zsh, run from the repository's root:

```bash
TAXSIM_BUILD=9465d26410e1adc4cb0aebf2d70de0ee8c435fa3 modal deploy policyengine_taxsim/api.py
```

The value is the [PolicyEngine/taxsim](https://github.com/PolicyEngine/taxsim) commit that the program was built from, because different programs can carry the same build name. When the pin changes, find the new value before you deploy. These commands put the pinned package in a temporary folder and print its records:

```bash
folder=$(mktemp -d)
uv pip install --python 3.11 --no-deps --target "$folder" "$(grep -o '^policyengine-taxsim==[^ ]*' deploy/hosted-app-requirements.txt)"
cat "$folder"/share/policyengine_taxsim/taxsimtest/*.json
```

Take `commit` under `taxsimtest-linux.exe`, the program that the service runs. A package that bundles NBER's own program records no commit; take `sha256` there instead. If the value differs from the one above, the service would run a different TAXSIM: compare its results with the running service's before you deploy. Then put the new version, build name and value in this section and in `tests/test_hosted_app_requirements.py`, and deploy with the new value.

If `TAXSIM_BUILD` is missing or isn't exactly that value, the deploy stops, prints the build name and the value that it found, and leaves the running service as it is. It also stops if the program doesn't hold exactly one build name, if `BUILD.json` or `manifest.json` is malformed, if the program's record describes another program, or if `BUILD.json` doesn't match the bundled programs or lists one that `manifest.json` lists too. `modal serve` needs `TAXSIM_BUILD` too. `modal app rollback`, which Modal offers on its Team and Enterprise plans, doesn't need this step.

### How this was checked

The full set of checks ran once, on versions older than the ones this guide describes. Later checks repeated part of it.

**On 2026-10-09**, on macOS, with policyengine-taxsim 3.1.1 (commit 4371b0d), its TAXSIM-35 build `cd2026081819`, and policyengine-us 2.38.0 (Python 3.11) and 1.783.0 (Python 3.10):

1. **Code review** of every network call in policyengine-taxsim, and of the download paths in policyengine-us, policyengine-core and spm-calculator listed above.
2. **Recording every network call.** A Python audit hook logged socket, DNS and HTTP events during a command-line run of records from 2019 (computed by TAXSIM-35) and 2023 to 2025 (PolicyEngine), with empty download caches. It recorded no connection, DNS lookup or HTTP request; the only socket event was urllib3's loopback test.
3. **Blocking the network.** The same run under macOS's `sandbox-exec` with all inbound and outbound network access denied completed and produced the same output.
4. **Inspecting the executables'** imported libraries and symbols. The package has replaced those executables since.
5. **Installing offline.** The install step of the [offline installation](#installing-without-internet-access) was carried out on macOS with Python 3.11 inside the same no-network sandbox, using uv's equivalents of the pip commands (`uv pip install --no-index --find-links ... --require-hashes`), and the check command printed the expected result. The `pip download` commands themselves were not run. Their `--platform` flags were checked by computing the tags pip accepts with the `packaging` library: in each of the five October snapshots, every package had a file with a listed hash that those flags accept.

**On 2026-12-24**, with TAXSIM-35 build `cd2026120313` and, except where noted, the code of policyengine-taxsim 3.6.4 plus the changes in [#1590](https://github.com/PolicyEngine/policyengine-taxsim/pull/1590), which were released as 3.7.0 that day:

- **Audit hook.** `tests/test_no_network.py` passed on Linux with Python 3.11.18 and policyengine-us 2.247.2. The hook saw no outbound connection, DNS lookup or HTTP request. The temporary directory was empty after the run.
- **Blocking the network, on Linux.** CI's `r-package-install` job computed a 2019 record (TAXSIM-35) and a 2023 record (PolicyEngine) through the R package in a network namespace with no network access. It used Python 3.11, the released policyengine-taxsim 3.6.4 and policyengine-us 2.247.2. The same job passed later that day with the released policyengine-taxsim 3.7.0 and policyengine-us 2.273.0.
- **Code review of policyengine-taxsim only.** Its network calls are in `api.py` and `runners/remote_taxsim_runner.py`, which the table above covers.
- **Inspecting the executables** the emulator runs. [Bundled TAXSIM-35 executables](#bundled-taxsim-35-executables) gives the results.
- **Installing offline** on Linux with the released policyengine-taxsim 3.6.4, as described under [Installing without internet access](#installing-without-internet-access).

**Not repeated since October:** the review of policyengine-us, policyengine-core and spm-calculator, and steps 2 and 3 for the stdin command.

CI runs `tests/test_no_network.py` on Linux, macOS and Windows with Python 3.11. It runs the `policyengine` subcommand on four records, including a 2019 return and a return without a state. The test covers `idtl` 0 and 2. The audit hook blocks outbound Python connections, DNS lookups and HTTP requests. The following cases fall outside the test.

- Other paths: the stdin command, `compare`, `--logs`, `idtl` 5, the R package, and states and inputs outside those four records. Steps 2 and 3 above covered the stdin command, on the October versions only.
- Connections to the loopback address, which stay on the machine and are allowed.
- Anything Python's audit hooks cannot see: the TAXSIM-35 executable, a separate process (its symbols were inspected instead), and compiled extensions that open sockets without Python's `socket` module.

To check an installation yourself, run your own input with your firewall blocking the Python process, as in step 3; the [worked example](input-guide.md#worked-example-from-a-survey-file-to-taxes) is a suitable input.

## Files and processes

What a run writes:

| What | Where | When | Removed |
|---|---|---|---|
| Your input records, as PolicyEngine variables, in an HDF5 file | Python's temporary directory (`TMPDIR` on macOS and Linux, `TEMP` on Windows) | Each PolicyEngine chunk (up to 10,000 records by default) | On Linux and macOS, deletion is attempted when the chunk finishes. **On Windows the file stays** |
| TAXSIM-35 input CSV and output | The same temporary directory | Each local TAXSIM-35 batch | Deletion is attempted when TAXSIM-35 finishes |
| Results | The output file you name, stdout or the comparison file | Every calculation | No |
| JSON run record | The path you give to `--provenance` | Only with that option | No |
| Temporary copy of the JSON record | `.provenance-<random>.tmp` beside the target file | While writing the record | Replaces the target on success. The command tries to delete it on failure. |
| PolicyEngine test files (YAML) holding each record's inputs | The working directory | Only with `--logs` | No |

With [`--provenance PATH`](../README.md#recording-versions), the stdin command and the `policyengine`, `taxsim` and `compare` subcommands record the command, options, Python version, TAXSIM build and hash, and every installed package and version. The JSON includes input and output SHA-256 hashes and row counts, plus the number of rows each engine returned.

Protect both copies. Absolute file paths and package sources can reveal a user name. The hashes let someone check whether a file matches your input or output. Review the record before sharing it. The command creates any missing parent directories and checks access with an empty temporary file before it runs. It replaces only an earlier provenance record.

Treat the temporary directory as holding your data.

**On Windows, a run with records from 2021 on leaves files behind.** The emulator tries to delete each chunk's HDF5 file while it still holds it open, Windows refuses, and the emulator ignores the failure. In the Windows CI job on 2026-12-24 (policyengine-taxsim 3.6.4, policyengine-us 2.247.2), a normal run with two PolicyEngine chunks left two `.h5` files in the temporary directory. The job did the same later that day with policyengine-taxsim 3.7.0 and policyengine-us 2.273.0. Delete them after each run.

On every system, the emulator tries to delete its temporary files when each chunk or batch ends, including after an error, but deletion is not guaranteed:

- A failed deletion is ignored without a message (`TaxsimMicrosimDataset.cleanup`, `TaxsimRunner.run`).
- If writing the TAXSIM-35 input file fails partway, for example on a full disk, the partial file is left behind.
- A process killed outright, for example by `kill -9` or a power loss, leaves whatever it had written.

`tests/test_no_network.py` gives its run a private temporary directory and checks that nothing is left in it after a normal run. On Linux and macOS a leftover file fails the test; on Windows the test reports the leftover files as an expected failure. If your input is confidential, point `TMPDIR` or `TEMP` at an approved location before running, and clear it afterward.

Processes started:

- **TAXSIM-35** runs directly with temporary files as stdin and stdout. Only a custom Windows batch wrapper needs `cmd.exe`. The `taxsim` and `compare` subcommands also run TAXSIM-35 for years from 2021 through 2025.
- **`uname -p`**, once, from Python's standard `platform` module during import (seen on macOS).

On macOS and Linux, the emulator leaves executable files alone. If it cannot execute the automatically selected file and the owner execute bit is missing, it tries to add that bit. It never changes permissions on a path you supply.

## Bundled TAXSIM-35 executables

The package installs TAXSIM-35 in `share/policyengine_taxsim/` inside the Python environment. The emulator runs the `taxsimtest` build for your platform. Only repository tests use the older `taxsim35` builds.

<!-- BEGIN GENERATED: taxsim-binaries -->
| File | Format | Build stamp | Bytes | SHA-256 | Run by the emulator |
|---|---|---|---|---|---|
| `resources/taxsim35/taxsim-latest-windows.exe` | Windows PE, 32-bit x86 | Not found | 2,317,791 | `85325403b2b6b40bebb2b7680b5dbceb29a9b1019dabf7f0596bb99e429b1e47` | No (tests only) |
| `resources/taxsim35/taxsim35-osx.exe` | macOS Mach-O, x86-64 | cdate-2025Aug23 | 1,661,800 | `0c879416a3bb96f9903cd21aab84108402fd760c4bf280f68aad331f7b57ff1e` | No (tests only) |
| `resources/taxsim35/taxsim35-unix.exe` | Linux ELF, x86-64 | Not found | 4,545,432 | `c83d6a214e49f0206f69eb675502968ffe1109dff4420f5ec4b8d85f7386055d` | No (tests only) |
| `resources/taxsimtest/taxsimtest-linux.exe` | Linux ELF, x86-64 | cd2026120313 | 3,047,784 | `7e9b52f0f43d4f53ee706bfa3c293551591582503b3dec5e002ca85d5380b44d` | Yes, on Linux |
| `resources/taxsimtest/taxsimtest-osx.exe` | macOS Mach-O, arm64 | cd2026120313 | 2,017,984 | `c79c258ea36aa6c4aba99f4318e4dd908c7bf0f3ba56f7e7bb658a12060fe985` | Yes, on macOS |
| `resources/taxsimtest/taxsimtest-windows.exe` | Windows PE, x86-64 | cd2026120313 | 2,451,464 | `070179cd3519b18ccbf2a7b89cbb2dabb193cba0abde5703fe2871b4a9b10d6d` | Yes, on Windows |

- `resources/taxsim35/taxsim35-unix.exe` needs no shared libraries (statically linked).
- `resources/taxsimtest/taxsimtest-linux.exe` needs no shared libraries (statically linked).
<!-- END GENERATED: taxsim-binaries -->

- **Source.** The three runtime binaries come from the `v2026.12.08` release of `PolicyEngine/taxsim`. `resources/taxsimtest/BUILD.json` lists their source commit and hashes.
- **Signatures.** The macOS executable has an ad hoc signature. The Windows file has no Authenticode certificate. Check the SHA-256 values above with `shasum -a 256 <file>` on macOS and Linux or `Get-FileHash <file>` in PowerShell.
- **Platforms.** The macOS build requires Apple silicon and macOS 11 or later. Linux and Windows require x86-64.
- **Linux requirements.** The executable links statically. It needs no separate GNU Fortran runtime.
- **Libraries.** The macOS build links to `libSystem`. The Windows build imports `KERNEL32.dll` and Windows C runtime libraries. Neither imports a socket, DNS or HTTP function.
- **Network functions in the Linux build.** A statically linked file has no imports to list, so its symbols and disassembly were read on 2026-12-24 (SHA-256 beginning `7e9b52f0`). It contains `socket`, `bind`, `sendto` and `recvmsg` from the C library, but no `connect`, `getaddrinfo` or `gethostbyname`. The only code that refers to those four functions is C library code that lists the machine's own network interfaces or handles resolver settings, and no TAXSIM code was found that calls it. This was a reading of the file, not a trace of a run. `nm taxsimtest-linux.exe` lists the symbols.

## Python versions

<!-- BEGIN GENERATED: python-versions -->
- `pyproject.toml` requires Python `>=3.11`.
- CI runs the test suite on `ubuntu-latest`, `macos-latest`, `windows-latest` with Python 3.11.
- As of 2026-12-24T01:08:29Z, the latest policyengine-us (2.247.2) requires Python `<3.15,>=3.11`. Which policyengine-us each Python version installs:

| Python | policyengine-us | policyengine-core |
|---|---|---|
| 3.11 | 2.247.2 | 3.49.49 |
| 3.12 | 2.247.2 | 3.49.49 |
| 3.13 | 2.247.2 | 3.49.49 |
| 3.14 | 2.247.2 | 3.49.49 |
<!-- END GENERATED: python-versions -->

What this means in practice:

- Python 3.10 and earlier cannot install policyengine-taxsim 3.7.0.
- You can install a newer Python alongside the system Python and give the emulator its own environment.
- CI tests Python 3.11. Python 3.12 through 3.14 resolve the same packages with newer versions of contourpy, networkx and NumPy.

## Dependencies

### Direct

What `pyproject.toml` requires:

<!-- BEGIN GENERATED: direct-dependencies -->
| Requirement | Installed |
|---|---|
| `policyengine-us>=2.247.2` | Always |
| `pandas` | Always |
| `PyYAML` | Always |
| `click` | Always |
| `matplotlib` | Always |
| `numpy` | Always |
| `tqdm` | Always |
| `fastapi>=0.100.0` | Only with `policyengine-taxsim[api]` |
| `uvicorn>=0.20.0` | Only with `policyengine-taxsim[api]` |
| `resend>=2.0.0` | Only with `policyengine-taxsim[api]` |
<!-- END GENERATED: direct-dependencies -->

### Everything installed

The [snapshot](dependencies/) lists all 74 dependencies for Linux x86-64 on each supported Python version. The table shows which packages require them and the licenses they declare on PyPI.

<!-- BEGIN GENERATED: dependency-tree -->
| Package | 3.11 | 3.12 | 3.13 | 3.14 | Required by | License |
|---|---|---|---|---|---|---|
| anyio | 4.16.0 | 4.16.0 | 4.16.0 | 4.16.0 | httpx2 | MIT |
| asttokens | 3.0.2 | 3.0.2 | 3.0.2 | 3.0.2 | stack-data | Apache 2.0 |
| blosc2 | 4.18.0 | 4.18.0 | 4.18.0 | 4.18.0 | tables | BSD-3-Clause |
| census | 0.8.27 | 0.8.27 | 0.8.27 | 0.8.27 | spm-calculator | BSD |
| certifi | 2026.11.20 | 2026.11.20 | 2026.11.20 | 2026.11.20 | requests | MPL-2.0 |
| charset-normalizer | 3.5.3 | 3.5.3 | 3.5.3 | 3.5.3 | requests | MIT |
| click | 8.5.1 | 8.5.1 | 8.5.1 | 8.5.1 | huggingface-hub, policyengine-taxsim | BSD-3-Clause |
| contourpy | 1.3.3 | 1.4.0 | 1.4.0 | 1.4.0 | matplotlib | BSD License |
| cycler | 0.12.1 | 0.12.1 | 0.12.1 | 0.12.1 | matplotlib | BSD License |
| decorator | 5.3.2 | 5.3.2 | 5.3.2 | 5.3.2 | ipython | BSD-2-Clause |
| et-xmlfile | 2.0.0 | 2.0.0 | 2.0.0 | 2.0.0 | openpyxl | MIT |
| executing | 2.3.0 | 2.3.0 | 2.3.0 | 2.3.0 | stack-data | MIT |
| filelock | 4.7.0 | 4.7.0 | 4.7.0 | 4.7.0 | huggingface-hub | MIT |
| fonttools | 4.69.1 | 4.69.1 | 4.69.1 | 4.69.1 | matplotlib | MIT |
| fsspec | 2026.9.0 | 2026.9.0 | 2026.9.0 | 2026.9.0 | huggingface-hub | BSD-3-Clause |
| h11 | 0.16.0 | 0.16.0 | 0.16.0 | 0.16.0 | httpcore2 | MIT |
| h5py | 3.16.0 | 3.16.0 | 3.16.0 | 3.16.0 | policyengine-core | BSD-3-Clause |
| hf-xet | 1.8.2 | 1.8.2 | 1.8.2 | 1.8.2 | huggingface-hub | Apache-2.0 |
| httpcore2 | 2.18.2 | 2.18.2 | 2.18.2 | 2.18.2 | httpx2 | BSD-3-Clause |
| httpx2 | 2.18.2 | 2.18.2 | 2.18.2 | 2.18.2 | huggingface-hub | BSD-3-Clause |
| huggingface-hub | 2.8.0 | 2.8.0 | 2.8.0 | 2.8.0 | policyengine-core | Apache-2.0 |
| idna | 3.22 | 3.22 | 3.22 | 3.22 | anyio, httpx2, requests | BSD-3-Clause |
| iniconfig | 2.3.1 | 2.3.1 | 2.3.1 | 2.3.1 | pytest | MIT |
| ipython | 8.39.0 | 8.39.0 | 8.39.0 | 8.39.0 | policyengine-core, pyvis | BSD-3-Clause |
| jedi | 0.20.2 | 0.20.2 | 0.20.2 | 0.20.2 | ipython | MIT |
| jellyfish | 1.3.0 | 1.3.0 | 1.3.0 | 1.3.0 | us | MIT License |
| jinja2 | 3.1.6 | 3.1.6 | 3.1.6 | 3.1.6 | pyvis | BSD License |
| jsonpickle | 4.1.4 | 4.1.4 | 4.1.4 | 4.1.4 | pyvis | BSD-3-Clause |
| kiwisolver | 1.5.1 | 1.5.1 | 1.5.1 | 1.5.1 | matplotlib | BSD License |
| markupsafe | 3.0.4 | 3.0.4 | 3.0.4 | 3.0.4 | jinja2 | BSD-3-Clause |
| matplotlib | 3.11.2 | 3.11.2 | 3.11.2 | 3.11.2 | policyengine-taxsim | Python Software Foundation License |
| matplotlib-inline | 0.2.2 | 0.2.2 | 0.2.2 | 0.2.2 | ipython | BSD-3-Clause |
| microdf-python | 1.5.12 | 1.5.12 | 1.5.12 | 1.5.12 | policyengine-core, policyengine-us | MIT |
| msgpack | 1.2.4 | 1.2.4 | 1.2.4 | 1.2.4 | blosc2 | Apache-2.0 |
| ndindex | 1.10.1 | 1.10.1 | 1.10.1 | 1.10.1 | blosc2 | MIT |
| networkx | 3.6.1 | 3.7 | 3.7 | 3.7 | pyvis | BSD-3-Clause |
| numexpr | 2.14.2 | 2.14.2 | 2.14.2 | 2.14.2 | policyengine-core, tables | MIT |
| numpy | 2.4.6 | 2.5.5 | 2.5.5 | 2.5.5 | blosc2, contourpy, h5py, matplotlib, microdf-python, numexpr, pandas, policyengine-core, policyengine-taxsim, spm-calculator, tables | BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0 |
| openpyxl | 3.1.5 | 3.1.5 | 3.1.5 | 3.1.5 | spm-calculator | MIT |
| packaging | 26.4 | 26.4 | 26.4 | 26.4 | huggingface-hub, matplotlib, plotly, pytest, tables | Apache-2.0 OR BSD-2-Clause |
| pandas | 3.1.2 | 3.1.2 | 3.1.2 | 3.1.2 | microdf-python, policyengine-core, policyengine-taxsim, policyengine-us, spm-calculator | BSD-3-Clause |
| parso | 0.8.8 | 0.8.8 | 0.8.8 | 0.8.8 | jedi | MIT |
| pexpect | 4.9.0 | 4.9.0 | 4.9.0 | 4.9.0 | ipython | ISC license |
| pillow | 13.0.0 | 13.0.0 | 13.0.0 | 13.0.0 | matplotlib | MIT-CMU |
| plotly | 5.24.1 | 5.24.1 | 5.24.1 | 5.24.1 | policyengine-core | MIT |
| pluggy | 1.7.0 | 1.7.0 | 1.7.0 | 1.7.0 | pytest | MIT |
| policyengine-core | 3.49.49 | 3.49.49 | 3.49.49 | 3.49.49 | policyengine-us | GNU Affero General Public License v3 |
| policyengine-us | 2.247.2 | 2.247.2 | 2.247.2 | 2.247.2 | policyengine-taxsim | GNU Affero General Public License v3 |
| prompt-toolkit | 3.0.53 | 3.0.53 | 3.0.53 | 3.0.53 | ipython | BSD License |
| psutil | 6.1.1 | 6.1.1 | 6.1.1 | 6.1.1 | policyengine-core | BSD-3-Clause |
| ptyprocess | 0.7.0 | 0.7.0 | 0.7.0 | 0.7.0 | pexpect | ISC License (ISCL) |
| pure-eval | 0.2.4 | 0.2.4 | 0.2.4 | 0.2.4 | stack-data | MIT |
| py-cpuinfo | 9.0.0 | 9.0.0 | 9.0.0 | 9.0.0 | tables | MIT |
| pygments | 2.21.1 | 2.21.1 | 2.21.1 | 2.21.1 | ipython, pytest | BSD-2-Clause |
| pyparsing | 3.3.4 | 3.3.4 | 3.3.4 | 3.3.4 | matplotlib | MIT |
| pytest | 9.2.0 | 9.2.0 | 9.2.0 | 9.2.0 | policyengine-core | MIT |
| python-dateutil | 4.0.0 | 4.0.0 | 4.0.0 | 4.0.0 | matplotlib, pandas, policyengine-core | BSD-3-Clause |
| pyvis | 0.3.2 | 0.3.2 | 0.3.2 | 0.3.2 | policyengine-core | BSD |
| pyyaml | 6.0.5 | 6.0.5 | 6.0.5 | 6.0.5 | huggingface-hub, policyengine-core, policyengine-taxsim | MIT |
| requests | 2.34.2 | 2.34.2 | 2.34.2 | 2.34.2 | census, policyengine-core, spm-calculator | Apache-2.0 |
| sortedcontainers | 2.4.0 | 2.4.0 | 2.4.0 | 2.4.0 | policyengine-core | Apache 2.0 |
| spm-calculator | 1.1.0 | 1.1.0 | 1.1.0 | 1.1.0 | policyengine-us | MIT |
| stack-data | 0.6.3 | 0.6.3 | 0.6.3 | 0.6.3 | ipython | MIT |
| tables | 3.11.1 | 3.11.1 | 3.11.1 | 3.11.1 | policyengine-us | BSD 3-Clause License |
| tenacity | 9.2.1 | 9.2.1 | 9.2.1 | 9.2.1 | plotly | Apache-2.0 |
| threadpoolctl | 3.8.0 | 3.8.0 | 3.8.0 | 3.8.0 | blosc2 | BSD-3-Clause |
| tqdm | 4.70.2 | 4.70.2 | 4.70.2 | 4.70.2 | huggingface-hub, policyengine-taxsim, policyengine-us | MPL-2.0 AND MIT |
| traitlets | 5.16.1 | 5.16.1 | 5.16.1 | 5.16.1 | ipython, matplotlib-inline | BSD License |
| truststore | 0.10.5 | 0.10.5 | 0.10.5 | 0.10.5 | httpcore2, httpx2 | MIT |
| typing-extensions | 4.16.0 | 4.16.0 | 4.16.0 | 4.16.0 | anyio, httpx2, huggingface-hub, ipython | PSF-2.0 |
| tzdata | 2026.6 | 2026.6 | 2026.6 | 2026.6 | python-dateutil | Apache-2.0 |
| urllib3 | 2.8.1 | 2.8.1 | 2.8.1 | 2.8.1 | requests | MIT |
| us | 4.0.0 | 4.0.0 | 4.0.0 | 4.0.0 | spm-calculator | BSD-style (full text in metadata) |
| wcwidth | 0.9.6 | 0.9.6 | 0.9.6 | 0.9.6 | prompt-toolkit | MIT License |

Packages, not counting policyengine-taxsim itself: 74 on Python 3.11, 74 on Python 3.12, 74 on Python 3.13, 74 on Python 3.14.

Packages that differ from Linux on other platforms:

- Windows (x86-64): on Python 3.11 to 3.14, adds colorama; leaves out pexpect, ptyprocess.
- macOS (Apple silicon): none.
<!-- END GENERATED: dependency-tree -->

Most dependencies come through policyengine-core and policyengine-us. They include pytest and IPython for development, plotly and pyvis for charts, huggingface-hub for downloads and census, openpyxl and us for survey work. The emulator also requires matplotlib directly.

### The snapshot

Each `docs/dependencies/requirements-py3.X.txt` pins the packages and lists SHA-256 hashes. The `snapshot.json` file records platform differences and licenses. To refresh the snapshot, substitute a new UTC cutoff in this command.

<!-- BEGIN GENERATED: snapshot-command -->
```bash
python scripts/generate_docs_reference.py --refresh-dependencies 2026-12-24T01:08:29Z
```

The committed snapshot was resolved with uv 0.13.9 (x86_64-unknown-linux-gnu) for `x86_64-manylinux_2_28` and packages published before 2026-12-24T01:08:29Z.
<!-- END GENERATED: snapshot-command -->

To reproduce an installation, use the pinned files and their hashes. To resolve for another platform, change `--python-platform` in the `uv pip compile` command at the top of the requirements file. For example, use `x86_64-pc-windows-msvc` for 64-bit Windows.

## Installing without internet access

On a machine with internet access, download every file the installation needs. This example targets a Linux x86-64 server with Python 3.11, the platform the snapshot is resolved for:

```bash
pip download --dest wheels --only-binary=:all: \
    --platform manylinux_2_28_x86_64 --platform manylinux2014_x86_64 \
    --python-version 3.11 \
    --require-hashes -r docs/dependencies/requirements-py3.11.txt
pip download --dest wheels --only-binary=:all: --no-deps \
    --platform manylinux_2_28_x86_64 --platform manylinux2014_x86_64 \
    --python-version 3.11 \
    policyengine-taxsim==3.7.0
```

Both `--platform` flags are needed. pip does not treat `manylinux_2_28` as covering older tags, and many packages' Linux files carry only the `manylinux2014` tag (which pip also takes to cover `manylinux2010` and `manylinux1`). For another Python version, change `--python-version` and the requirements file. On Windows and macOS a few packages differ (see the list under the dependency table), so first resolve the snapshot for that platform: run the `uv pip compile` command at the top of the requirements file with a different `--python-platform`, then download with that platform's tag (`win_amd64` for 64-bit Windows). If the connected machine has the same operating system and Python version as the target, leave out `--platform` and `--python-version`.

Copy `wheels/` and the requirements file to the target machine, then install from them with no network access:

```bash
python3.11 -m venv taxsim-env
taxsim-env/bin/pip install --no-index --find-links wheels \
    --require-hashes -r requirements-py3.11.txt
taxsim-env/bin/pip install --no-index --find-links wheels --no-deps \
    policyengine-taxsim==3.7.0
```

`--require-hashes` makes pip refuse any file whose SHA-256 differs from the snapshot. To install into an internal package repository instead, upload the contents of `wheels/` and install `policyengine-taxsim==3.7.0` from it as usual.

These download and install commands passed on Linux x86-64 with Python 3.11 on 2026-12-24 with `policyengine-taxsim==3.6.4`. They have not been repeated with 3.7.0, which requires the same dependencies. With policyengine-us 2.247.2, the command below gives `fiitax` 4358 and `siitax` 2255.

```bash
printf 'taxsimid,year,state,mstat,page,pwages\n1,2023,33,1,30,52000\n' | taxsim-env/bin/policyengine-taxsim
```

By default, the R package requests the policyengine-taxsim release that matches it. `setup_policyengine(wheel_dir = "wheels")` installs offline with `--no-index --find-links`. It does not verify the requirements file’s hashes. If you have several Python installations, pass the matching interpreter as `python`.

## Updates and patching

- The package never updates itself. Upgrades happen only when you run pip.
- Both packages release frequently. Review and save the versions you use in production. See [Versions and pinning](design.md#versions-and-pinning).
- To scan a snapshot for published vulnerabilities, run `pip-audit` against it (it queries the PyPI and OSV vulnerability databases):

  ```bash
  uvx pip-audit --disable-pip --require-hashes -r docs/dependencies/requirements-py3.11.txt
  ```

  The 2026-10-09 audit covered the October snapshots only. Run the command again for the current files.
- Report security problems through [GitHub](https://github.com/PolicyEngine/policyengine-taxsim/issues) or to hello@policyengine.org.
