# policyenginetaxsim

An R package for calculating US federal and state income taxes using [PolicyEngine](https://policyengine.org). It gives the same results as the `policyengine-taxsim` command line: tax years from 2021 on are computed by PolicyEngine US, and earlier years by TAXSIM-35 (see [Which engine computes each record](#which-engine-computes-each-record)).

## Requirements

- R 4.0+
- Python 3.11 through 3.14
- ~500MB disk space (for Python dependencies)
- Internet connection for the initial setup, or a folder of Python wheels (see [Setup without internet access](#setup-without-internet-access))

## Installation

```r
install.packages("devtools")
devtools::install_github("PolicyEngine/policyengine-taxsim",
                          subdir = "r-package/policyenginetaxsim")
```

## Setup (One-Time)

Run this once after installation. Takes 5-10 minutes.

```r
library(policyenginetaxsim)
setup_policyengine()
```

This creates a Python virtual environment and asks PyPI for the policyengine-taxsim version pinned in your copy of the R package. Just after a release, PyPI may not have it yet and setup stops. Try again later, or install the newest release with `setup_policyengine(force = TRUE, policyengine_taxsim_version = "latest")`. If you skip setup, the first `policyengine_calculate_taxes()` call runs it for you.

### Pinning versions

policyengine-us holds the tax rules. By default, pip selects the newest compatible version. You can pin both policyengine-taxsim and policyengine-us to keep their versions fixed. PyPI doesn't keep every release, so check that both versions are still there first: `force = TRUE` removes the environment you have.

```r
setup_policyengine(
  force = TRUE,
  policyengine_taxsim_version = "3.6.2",
  policyengine_us_version = "2.239.25"
)
```

`setup_policyengine()` prints the installed versions and the call to reinstall them. Restart R after you reinstall, because a session that has already loaded the Python packages keeps running the old ones. You can also check them with `policyengine_versions()`. If you have several Python interpreters, pass `python = "/path/to/python3.11"` to choose one.

Other dependencies, including policyengine-core, can still change and affect results. To fix every dependency version, save a complete folder of wheels with one version per package and reuse it with `wheel_dir`. This also preserves releases that PyPI may remove.

### Setup without internet access

`setup_policyengine()` can install from a folder of Python wheels instead of PyPI. On a machine with internet access and the same operating system, processor type and Python version as the target machine, download policyengine-taxsim and everything it depends on (add `==<version>` to choose a release other than the newest):

```bash
python -m pip download --only-binary=:all: --dest policyengine-wheels policyengine-taxsim
```

Copy the folder to the target machine and point the setup at it:

```r
setup_policyengine(wheel_dir = "path/to/policyengine-wheels")
```

The function then downloads nothing: pip runs with `--no-index --find-links`, and if no compatible Python is installed the function stops instead of downloading Miniconda. It installs the policyengine-taxsim version in the folder, so the folder also fixes every version: keep it with your results to reproduce them later. If the machine has more than one Python, pass the one the wheels were downloaded for as `python`.

## Usage

### Basic Example

```r
library(policyenginetaxsim)

# Single filer with $50,000 wages in California
my_data <- data.frame(
  year = 2023,
  state = "CA",
  mstat = 1,
  pwages = 50000
)

results <- policyengine_calculate_taxes(my_data)
print(results)
#>   taxsimid year state fiitax siitax tfica
#> 1        1 2023     5   4118   1157  3825
```

### Married Couple with Children

```r
family <- data.frame(
  year = 2023,
  state = "NY",
  mstat = 2,
  pwages = 80000,
  swages = 60000,
  depx = 2,
  age1 = 8,
  age2 = 5
)

results <- policyengine_calculate_taxes(family)
```

### Multiple Households

```r
households <- data.frame(
  year = 2023,
  state = c("CA", "TX", "NY"),
  mstat = 1,
  pwages = c(50000, 75000, 100000)
)

results <- policyengine_calculate_taxes(households)
print(results)
#>   taxsimid year state fiitax siitax  tfica
#> 1        1 2023     5   4118   1157   3825
#> 2        2 2023    44   8760      0   5738
#> 3        3 2023    33  14260   3865   7650
```

### From CSV File

```r
# Load data from CSV
my_data <- read.csv("tax_units.csv")

# Calculate taxes
results <- policyengine_calculate_taxes(my_data)

# Save results
write.csv(results, "tax_results.csv", row.names = FALSE)
```

### Detailed Output

```r
results <- policyengine_calculate_taxes(my_data, return_all_information = TRUE)
# Returns 30+ variables: AGI, deductions, credits, etc.
```

The function sets the TAXSIM `idtl` option itself (0, or 2 with `return_all_information = TRUE`) and ignores an `idtl` column in the data.

## Which engine computes each record

`policyengine_calculate_taxes()` sends each record to one of two engines by its tax year, as the `policyengine-taxsim` command line does:

| Tax year | Engine |
|---|---|
| 2021 and later | PolicyEngine US |
| Before 2021 | TAXSIM-35, the NBER program bundled with policyengine-taxsim, run on your machine |

The progress message says how many records each engine computed, and rows come back in the order of the input.

**This changed in version 0.2.0.** Earlier versions computed every year with PolicyEngine. If your data include years before 2021, those records are now computed by TAXSIM-35, so their results change. This project compares PolicyEngine with TAXSIM-35 only for 2021 and later. To compute every year with PolicyEngine as before:

```r
results <- policyengine_calculate_taxes(my_data, engine = "policyengine")
```

With records on both sides of 2021:

- The result has the columns of both engines. A cell is `NA` where the engine that computed the row does not produce that column.
- TAXSIM-35 adds a column named for its build, such as `cd2026081819`, filled only for the records it computed.
- TAXSIM-35 is an x86-64 program. On a Mac with Apple silicon it needs Rosetta 2.

## Input/Output Variables

This package uses the standard TAXSIM 35 input and output format. See the [TAXSIM 35 documentation](https://taxsim.nber.org/taxsim35/) for the full list of supported variables.

**Note:** State codes can be specified as numbers (1-51) or abbreviations ("CA", "NY", etc.).

## Compare with TAXSIM

Compare PolicyEngine results with the embedded TAXSIM executable:

```r
comparison <- compare_with_taxsim(my_data)
print(comparison)
#>   taxsimid year state fiitax_taxsim fiitax_pe fiitax_diff fiitax_match ...
#> 1        1 2023     5          4118      4118           0         TRUE ...

# Check match rates
mean(comparison$fiitax_match)  # Federal match rate
mean(comparison$siitax_match)  # State match rate

# Detailed summary
summary_comparison(comparison)
```

## Troubleshooting

```r
# Check if setup is complete
check_policyengine_setup()

# Reinstall if something went wrong, then restart R
setup_policyengine(force = TRUE)
```

## License

MIT
