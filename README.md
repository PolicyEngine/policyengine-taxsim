# PolicyEngine-TAXSIM

A comprehensive TAXSIM emulator using the PolicyEngine US federal and state tax calculator, with advanced comparison tools and an interactive dashboard for analyzing tax calculation accuracy across different scenarios.

## Table of Contents
- [Overview](#overview)
- [Documentation](#documentation)
- [Future plans and maintenance](#future-plans-and-maintenance)
- [Quick Start](#quick-start)
- [Installation](#installation)
  - [From Source](#from-source)
  - [From GitHub](#from-github)
- [Usage](#usage)
  - [PolicyEngine Calculations](#policyengine-calculations)
  - [TAXSIM Calculations](#taxsim-calculations)
  - [Comparison Analysis](#comparison-analysis)
  - [Data Sampling](#data-sampling)
  - [Recording versions](#recording-versions)
- [Dashboard](#dashboard)
  - [Setup](#dashboard-setup)
  - [Features](#dashboard-features)
- [Input Variables](#input-variables)
  - [Demographics](#demographics)
  - [Income](#income)
  - [Expenses](#expenses)
  - [Output Types](#output-types)
- [State-Specific Features](#state-specific-features)
- [Output Variables](#output-variables)


## Overview

This project provides a high-fidelity emulator for TAXSIM-35, leveraging PolicyEngine's comprehensive US federal and state tax calculator. It enables researchers, analysts, and policymakers to run large-scale tax microsimulations with full compatibility to TAXSIM-35 input/output formats.

### Key Features

- **Year-stitching**: Automatic routing by tax year — 2021+ uses PolicyEngine, earlier years use TAXSIM35 — so a single command covers the 1960s through future scheduled changes
- **High-performance microsimulation**: Process thousands of households simultaneously using PolicyEngine's vectorized calculations
- **TAXSIM-35 compatibility**: Full compatibility with TAXSIM input CSV format and output variables
- **Advanced state handling**: Correctly handles state-specific tax conformity rules (e.g., states that adopt federal AGI vs federal taxable income)
- **Comprehensive comparison tools**: Side-by-side comparison of PolicyEngine vs TAXSIM results with detailed mismatch analysis
- **Interactive dashboard**: React-based dashboard for exploring results across years, states, and household characteristics
- **Flexible output options**: Standard, full, and text description output formats matching TAXSIM specifications
- **YAML test generation**: Generate PolicyEngine test cases for reproducibility and validation

## Documentation

- [Input guide](docs/input-guide.md): every input column with its valid values, how blanks and unexpected values are treated, and a worked example that takes a survey file to taxes in Python, Stata and R.
- [Design](docs/design.md): which engine computes each year, how inputs map to PolicyEngine variables, how outputs are assembled, versions and pinning, and known differences from TAXSIM.
- [Security and deployment notes](docs/security-and-deployment.md): what uses the network and what doesn't, the full dependency list, the bundled TAXSIM executables, Python versions, and installing without internet access.

The reference tables in these guides are generated from the code, and `tests/test_docs_reference.py` fails when they fall out of date.

## Future plans and maintenance

We will keep powering the TAXSIM emulator for as long as people need it. Its backend may move to [Axiom](https://axiom.org), our next-generation rules engine, which encodes rules from the law with tests. If it does, the emulator still runs through PolicyEngine's wrappers, and the surfaces below stay backwards compatible. Using PolicyEngine directly adds capabilities beyond the TAXSIM format: benefit programs, and tax calculations that use variables TAXSIM doesn't support.

Pipelines build on these surfaces, and CI pins each one with a contract test (`tests/test_public_contract.py`, `tests/test_cli_entry_point.py`):

- The `policyengine-taxsim` CLI: TAXSIM-format CSV in, TAXSIM-format CSV out
- The Python import path: `from policyengine_taxsim.runners import PolicyEngineRunner`
- `PolicyEngineRunner(df).run()`: accepts a TAXSIM-format `DataFrame` and returns a TAXSIM-format `DataFrame`

policyengine-taxsim is MIT-licensed open source. Its PolicyEngine calculations come from policyengine-us, which is updated as federal and state tax law changes.

## Quick Start

```bash
# Install (requires uv: https://docs.astral.sh/uv/getting-started/installation/)
uv pip install git+https://github.com/PolicyEngine/policyengine-taxsim.git

# Run a comparison analysis on sample data
policyengine-taxsim compare your_data.csv --sample 1000 --year 2021
```

## Installation

### From Source

1. Clone the repository:
   ```bash
   git clone https://github.com/PolicyEngine/policyengine-taxsim.git
   cd policyengine-taxsim
   ```
2. Create a virtual environment and install:
   ```bash
   uv venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
   uv pip install -e .
   ```

3. To update the project codebase (for existing project):
    ```bash
   git pull origin main
   ```

4. To update dependencies used by the project (for existing project):
   ```bash
   uv pip install -e . --upgrade
   ```

### From GitHub

```bash
uv pip install git+https://github.com/PolicyEngine/policyengine-taxsim.git
```

## Usage

The CLI provides several commands for different use cases. All commands are accessed through the main CLI interface:

```bash
policyengine-taxsim [COMMAND] [OPTIONS]
```

### PolicyEngine Calculations

Calculate taxes using PolicyEngine:

```bash
policyengine-taxsim policyengine your_input_file.csv
```

**Options:**
| Option | Description |
|--------|-------------|
| `--output`, `-o` | Specify the output file path (default: output.txt) |
| `--logs` | Generate PolicyEngine YAML Tests Logs |
| `--disable-salt` | Set State and Local Sales or Income Taxes used for the SALT deduction to 0 |
| `--assume-w2-wages` | Assume large W-2 wages so the QBI deduction's W-2 wage limit never binds (see [W-2 wages and the QBI deduction](#w-2-wages-and-the-qbi-deduction)) |
| `--sample N` | Sample N records from input for testing |
| `--chunk-size N` | Records per PolicyEngine simulation (default 10,000); see [Chunk size and memory](#chunk-size-and-memory) |
| `--provenance PATH` | Also write a JSON record of the versions and inputs behind this run (see [Recording versions](#recording-versions)) |

**Example:**
```bash
policyengine-taxsim policyengine input.csv --output results.csv --logs --sample 1000
```

### TAXSIM Calculations

Run native TAXSIM-35 calculations:

```bash
policyengine-taxsim taxsim your_input_file.csv
```

**Options:**
| Option | Description |
|--------|-------------|
| `--output`, `-o` | Output file path (default: taxsim_output.csv) |
| `--sample N` | Sample N records from input |
| `--taxsim-path` | Custom path to TAXSIM executable |
| `--provenance PATH` | Also write a JSON record of the versions and inputs behind this run |

On Linux and macOS, executable scripts passed to `--taxsim-path` must start
with a shebang such as `#!/bin/sh`.

**Example:**
```bash
policyengine-taxsim taxsim input.csv --output taxsim_results.csv
```

The package bundles a `taxsimtest` executable for Linux, macOS and Windows.
The current ones come from the
[PolicyEngine/taxsim](https://github.com/PolicyEngine/taxsim) release `v2026.12.08`,
which builds NBER's `cd2026120313` source with later fixes. The package can also
bundle NBER's own builds.
[`resources/taxsimtest/README.md`](resources/taxsimtest/README.md) describes
both sources, the `scripts/update_taxsim_binaries.py` update script, and the
checks to run after an update.

### Comparison Analysis

Run comprehensive side-by-side comparisons between PolicyEngine and TAXSIM:

```bash
policyengine-taxsim compare your_input_file.csv
```

**Options:**
| Option | Description |
|--------|-------------|
| `--output-dir` | Directory for comparison results (default: comparison_output) |
| `--year` | Override tax year for calculations |
| `--sample N` | Sample N records for comparison |
| `--disable-salt` | Disable SALT deduction in PolicyEngine |
| `--logs` | Generate PolicyEngine YAML test logs |
| `--assume-w2-wages` | Assume large W-2 wages so the QBI deduction's W-2 wage limit never binds |
| `--chunk-size N` | Records per PolicyEngine simulation (default 10,000) |
| `--provenance PATH` | Also write a JSON record of the versions and inputs behind this run |

The comparison uses a $15 tolerance for both federal and state tax comparisons, which accounts for reasonable rounding differences.

**Examples:**

Basic comparison:
```bash
policyengine-taxsim compare cps_households.csv --sample 1000
```

Year-specific analysis with detailed logging:
```bash
policyengine-taxsim compare input.csv --year 2023 --logs --sample 5000
```

**Output Files:**
- `comparison_results_YYYY.csv` - Consolidated results with both PolicyEngine and TAXSIM outputs for each household
- Console output with match statistics and summary

The consolidated output includes (by default):
- All input variables for each household
- Complete TAXSIM output variables
- Complete PolicyEngine output variables  
- Match/mismatch indicators for federal and state taxes
- State codes for easy filtering
- **All mismatches are automatically included** - no separate mismatch files needed

### Data Sampling

Extract a sample from large datasets:

```bash
policyengine-taxsim sample-data input.csv --sample 1000
```

**Options:**
| Option | Description |
|--------|-------------|
| `--sample N` | Number of records to sample |
| `--output`, `-o` | Output file (auto-generated if not specified) |

### Recording versions

Results depend on the policyengine-taxsim and policyengine-us versions and on
the build of the bundled TAXSIM binary, which computes tax years before 2021
in the stdin command and the `policyengine` subcommand, and every tax year
through 2025 in the `taxsim` and `compare` subcommands. To see which ones are
installed:

```bash
policyengine-taxsim --version
```

```
policyengine-taxsim: 3.6.3
policyengine-us:     2.247.2
policyengine-core:   3.49.46
TAXSIM binary:       cd2026120313 (taxsimtest-linux.exe)
Python:              3.11.18
```

To record them with a run, add `--provenance PATH` to the stdin command or to
the `policyengine`, `taxsim` or `compare` subcommands. The TAXSIM-format
output is unchanged. The JSON file records the versions above, the TAXSIM
binary's path and SHA-256, the options used, the SHA-256 and row count of the
input and output, the number of rows each engine returned, and the version of
every installed package. A record can give more than one output row: a `state`
of -1 gives a row per state, and `compare` writes a row per engine.

```bash
policyengine-taxsim --provenance run.json < input.csv > output.csv
policyengine-taxsim policyengine input.csv -o output.csv --provenance run.json
```

The JSON file also records absolute paths (of the input, output and TAXSIM
binary) and, for packages installed from a URL, git or a local folder, where
they came from. Login details (`user:password@`), query strings and fragments
are left out of those URLs, but folder paths stay and can show your user name.
Check the paths and sources before you share the file.

With `--provenance`, the `-o` file must be a regular file, not a pipe or a
device such as `/dev/stdout`, because it is read back to hash it. The same
goes for the results file that `compare` writes. The input can be a pipe, and
the stdin command can still write its output to one.

The JSON file is never written over anything but an earlier provenance file:
a path that already holds other data (the run's input or output, the TAXSIM
binary, a file a shell redirect is writing) is refused before the run starts.

PyPI does not keep every policyengine-us release, so record versions when
you run and keep the JSON file with your output.

## Dashboard

The project includes a comprehensive React-based interactive dashboard for visualizing and exploring tax calculation comparisons across multiple years and states.

### Dashboard Setup

1. **Navigate to the dashboard directory:**
   ```bash
   cd dashboard
   ```

2. **Install dependencies:**
   ```bash
   npm install
   ```

3. **Start the development server:**
   ```bash
   npm start
   ```

4. **Open your browser to [http://localhost:3000](http://localhost:3000)**

### Dashboard Features

- **Multi-Year Analysis**: Compare results across tax years 2021-2024 with year-over-year trends
- **State-by-State Breakdown**: Detailed analysis by all 50 US states plus DC
- **Interactive Filtering**: Advanced filtering by state, match status, and household characteristics
- **Variable-Level Comparisons**: Drill down to see differences in specific tax variables (v10, v32, etc.)
- **Match Rate Analytics**: Visualize federal vs state tax calculation accuracy rates
- **Household Explorer**: Expand individual households to examine all input and output variables
- **Mismatch Analysis**: Identify patterns in calculation differences
- **Export Capabilities**: Download filtered comparison data in CSV format
- **Smart Tolerance**: Uses $15 tolerance accounting for reasonable calculation differences
- **Real-Time Statistics**: Dynamic summary statistics that update with filtering
- **GitHub Integration**: Direct links to relevant issues and documentation

### Data Management

The dashboard loads comparison data from `public/data/YYYY/comparison_results_YYYY.csv` files. To update:

1. **Generate new comparison data:**
   ```bash
   policyengine-taxsim compare your_data.csv --year 2024
   ```

2. **Copy results to dashboard:**
   ```bash
   cp comparison_output/comparison_results_2024.csv dashboard/public/data/2024/
   ```

3. **Restart dashboard** to load new data

**Production Build:**
```bash
npm run build
```

The dashboard provides an intuitive interface for researchers and analysts to explore large-scale tax calculation comparisons without requiring technical expertise.

## Input Variables

The [input guide](docs/input-guide.md) is the complete reference, generated from the code. In brief, the emulator accepts CSV files with the following variables:

### Demographics

| Variable  | Description                    | Notes                                       |
|-----------|--------------------------------|---------------------------------------------|
| taxsimid  | Unique identifier              |                                             |
| year      | Tax year                       |                                             |
| state     | State code                     | TAXSIM SOI code: 1 (Alabama) to 51 (Wyoming); 0 for no state tax |
| statefip  | State FIPS code                | Alternative to `state`: 1 (Alabama) to 56 (Wyoming), converted to the SOI code. Give `state` or `statefip`, not both |
| mstat     | Marital status                 | 1 (single/head of household), 2 (joint), 6 (married filing separately) |
| page      | Primary taxpayer age           |                                             |
| sage      | Age of secondary taxpayer                     |                                             |
| depx      | Number of dependents           |                                             |
| age1      | First dependent's age          |                                             |
| age2      | Second dependent's age         |                                             |
| ageN      | Nth dependent's age            | Taxsim only allows up to 8 dependents       |

TAXSIM input has no student status, so the emulator treats every person as a
non-student (`is_full_time_student` is false). A dependent aged 19 to 23 is
therefore not a qualifying child through the student age test, and a spouse
aged 17 or younger gets no IRC 21(d)(2) deemed earned income for the child
and dependent care credit.

### Income

| Variable  | Description                                                  |
|-----------|--------------------------------------------------------------|
| pwages    | Primary taxpayer wages                                       |
| swages    | Wage and salary income of secondary taxpayer                                                 |
| intrec    | Taxable interest income                                      |
| dividends | Qualified dividend income                                    |
| ltcg      | Long-term capital gains                                      |
| stcg      | Short-term capital gains                                     |
| psemp     | Primary taxpayer self-employment income                      |
| ssemp     | Spouse self-employment income                                |
| gssi      | Social security retirement benefits                          |
| pensions  | Taxable private pension income                               |
| scorp     | Partnership/S-corp income                                    |
| pbusinc   | Primary taxpayer business income that qualifies for the QBID |


### Expenses

| Variable  | Description                    |
|-----------|--------------------------------|
| rentpaid  | Amount of rent paid            |
| mortgage  | Other itemized deductions not in `proptax`/`otheritem` (mortgage interest, charity, medical above the floor, etc.) |
| otheritem | Other itemized deductions (other state/local taxes, medical preference share, miscellaneous) |
| proptax   | Real Estate Taxes              |
| childcare | Childcare expenses             |

`mortgage` and `otheritem` are both summed into PolicyEngine's
`deductible_mortgage_interest`. The `taxsimtest` binary deducts both in full on
Schedule A (no AGI floor, outside the SALT cap) and adds neither back to AMT
income, even though the TAXSIM documentation describes `otheritem` as an AMT
preference. One known difference remains: in AR, DE, IA (2020–2022), KS, ME, MS,
NC and WI (2023+), `taxsimtest` leaves `otheritem` (but not `mortgage`) out of
the state itemized deduction, while the emulator treats the two alike.

### Output Types

Depending on the idtl input value it can generate output types as following:

| idtl | Description     |
|------|-----------------|
| 0    | Standard output |
| 2    | Full output     |
| 5    | Full text description output |

## Output Variables

The emulator produces all standard TAXSIM output variables:

### Basic Output (idtl = 0, 2, 5)
| Variable | Description |
|----------|-------------|
| taxsimid | Record identifier |
| year | Tax year |
| state | State code |
| fiitax | Federal income tax liability, including the net investment income tax; excludes the Additional Medicare Tax for PolicyEngine-computed rows (see below) |
| siitax | State income tax liability |
| fica | FICA taxes |

### Extended Output (idtl = 2, 5)
| Variable | Description |
|----------|-------------|
| v10 | Federal adjusted gross income |
| v11 | Unemployment compensation in AGI |
| v12 | Social Security benefits in AGI |
| v13 | Zero bracket amount/standard deduction |
| v14 | Personal exemptions |
| v17 | Itemized deductions |
| v18 | Federal taxable income |
| v19 | Federal income tax before credits |
| v22 | Child tax credit |
| v23 | Additional child tax credit (refundable portion) |
| v24 | Child and dependent care credit |
| v25 | Earned income tax credit |
| v26 | Alternative minimum tax income |
| v27 | Alternative minimum tax |
| v28 | Income tax before credits |
| v29 | FICA taxes |
| v32 | **State AGI** resolved in `policyengine-taxsim` with explicit per-state mappings |
| v34 | State standard deduction |
| v35 | State itemized deductions |
| v36 | State taxable income (resolved in `policyengine-taxsim` with explicit per-state mappings) |
| v37 | Property tax credit (resolved in `policyengine-taxsim` with explicit per-state mappings) |
| v38 | State child care credit (resolved in `policyengine-taxsim` with explicit per-state mappings) |
| v39 | State earned income credit (resolved in `policyengine-taxsim` with explicit per-state mappings) |
| v40 | Total state credits |
| qbid | Qualified business income deduction |
| niit | Net investment income tax |
| addmed | Additional Medicare Tax (Form 8959; idtl = 2 only) |
| cares | COVID-related recovery rebate credit |

### Chunk size and memory

The PolicyEngine emulator simulates records in chunks of 10,000. A worker's
peak memory grows with its chunk size, and smaller chunks typically cost more
CPU time per record. Unless you pass `--disable-salt`, the emulator simulates
a chunk that mixes state-0 records with others twice, so CPU time also depends
on the input's mix of records. `--chunk-size` sets the chunk size on the
command line, before or after the subcommand, and `chunk_size` sets it in
Python:

```sh
policyengine-taxsim policyengine input.csv --chunk-size 5000
policyengine-taxsim --chunk-size 5000 < input.csv > output.csv
```

Python: `PolicyEngineRunner(df, chunk_size=5000)`. The runners that
`sample()`, `filter_by_year()` and `filter_by_state()` build from it keep its
chunk size and other settings.

For very large inputs, split the records into batches and run each batch in
its own process. A runner keeps a copy of its whole input and every chunk's
output until it finishes.

### S-corp NIIT treatment

`--scorp-treatment passive|active` selects how the **PolicyEngine emulator**
classifies TAXSIM `scorp` income for net investment income tax (NIIT).
The default is `passive`, matching TAXSIM's documented convention. Select
`active` to retain the previous materially-participating-owner assumption.

```sh
policyengine-taxsim policyengine input.csv --scorp-treatment active
policyengine-taxsim compare input.csv --scorp-treatment passive --assume-w2-wages
policyengine-taxsim --scorp-treatment active < input.csv > output.csv
```

Python: `PolicyEngineRunner(df, scorp_treatment="active")` or
`generate_household(record, scorp_treatment="active")` followed by
`export_household`. API requests accept `"scorp_treatment": "active"` or
`"passive"` on run, streaming and email endpoints; omitting it uses the default
above.

This classifies income already included in AGI; it does not add income again,
change QBI eligibility, impose self-employment tax or implement section 469
passive-loss limitations. Signed losses are passed through; other loss rules
remain unchanged. The W-2 wage assumption is an independent QBI setting.
Python 3.10's older PE-US receives a compatibility reform for the NIIT input;
modern PE-US uses its existing passive-income input. On policyengine-us
releases before 2.10.1 (every Python 3.10 install, and 2.x releases such as
the dashboard's pinned 2.6.17), the same reform backports pe-us#9572's EITC
investment-income test, so a passive or rental loss cannot offset interest and
dividends (IRS Publication 596, Worksheet 1). YAML tests written with `--logs`
record this compatibility system's results, so on those releases they can
disagree with unmodified policyengine-us for NIIT and the EITC.

The switch does **not** change the TAXSIM comparator or pre-2021 TAXSIM fallback.
An active-mode comparison therefore deliberately compares different NIIT
assumptions. TAXSIM option 31 is not enabled automatically: it also changes
other business-income treatments.

Sources: [TAXSIM input definition](https://taxsim.nber.org/taxsimtest/),
[IRS QBI instructions](https://www.irs.gov/instructions/i8995), and
[discussion #1018](https://github.com/PolicyEngine/policyengine-taxsim/issues/1018).

### W-2 wages and the QBI deduction

TAXSIM computes the section 199A deduction with no W-2 wage or capital limit,
and documents `pbusinc` as active income "assuming sufficient wages paid or
capital to be eligible for the full deduction"
([TAXSIM input definition](https://taxsim.nber.org/taxsimtest/), item 26).
TAXSIM input has no W-2 wage column, so by default the emulator supplies no
W-2 wages. PolicyEngine then applies the section 199A(b)(2)(B) limit, which
is zero above the phase-in range: a single filer with $400,000 of `pbusinc`
in 2024 gets a QBI deduction of 0.

`--assume-w2-wages` supplies large W-2 wages so the limit never binds. It is
off by default and works on every command, including the stdin drop-in:

```sh
policyengine-taxsim --assume-w2-wages < input.csv > output.csv
policyengine-taxsim policyengine input.csv --assume-w2-wages
policyengine-taxsim compare input.csv --assume-w2-wages
```

Python: `PolicyEngineRunner(df, assume_w2_wages=True)`. API requests accept
`"assume_w2_wages": true`.

### Additional Medicare Tax and fiitax

For every record the emulator computes with PolicyEngine, `fiitax` includes
the net investment income tax but not the Additional Medicare Tax. That tax is
counted in `tfica` and `fica` and reported in `addmed`. This follows TAXSIM's
author on [taxsim #416](https://github.com/PolicyEngine/policyengine-taxsim/issues/416)
and [#1225](https://github.com/PolicyEngine/policyengine-taxsim/issues/1225).
On #1225 (2026-09-24) he called its inclusion in `fiitax` "an error that was
present in 2000-2023" and said he believed he had corrected it. The tax itself
applies from 2013. NBER's taxsimtest documentation ("Output Results") still
lists it in the `fiitax` definition.

The bundled macOS and Linux `taxsimtest` binaries (build cd2026110817, November
2026) have that correction: their `fiitax` excludes the tax in every year. The
bundled Windows binary (cd2026081318) and the August macOS/Linux build
(cd2026081819) still include it for 2013-2023, so their `fiitax` is higher than
the emulator's by `addmed` on any record that owes the tax.
