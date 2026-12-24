# What setup_policyengine() installs and from where. These tests need no
# Python: pip and reticulate are replaced with recorders. test-install.R runs
# the real installations.

PIN <- .PE_TAXSIM_VERSION

# A folder holding wheels with the given file names.
local_wheel_dir <- function(files = "policyengine_taxsim-3.1.1-py3-none-any.whl",
                            env = parent.frame()) {
  dir <- withr::local_tempdir(.local_envir = env)
  file.create(file.path(dir, files))
  normalizePath(dir, winslash = "/")
}

test_that("the default is one released version from PyPI", {
  expect_match(PIN, "^[0-9]+\\.[0-9]+\\.[0-9]+$")
  expect_identical(.pip_requirements(), paste0("policyengine-taxsim==", PIN))
  expect_identical(
    .pip_install_args(.pip_requirements()),
    c("-m", "pip", "install", paste0("policyengine-taxsim==", PIN))
  )
})

test_that("both packages can be pinned", {
  expect_identical(
    .pip_requirements(policyengine_taxsim_version = "3.0.1",
                      policyengine_us_version = "2.25.2"),
    c("policyengine-taxsim==3.0.1", "policyengine-us==2.25.2")
  )
  expect_identical(
    .pip_requirements(policyengine_us_version = "2.25.2"),
    c(paste0("policyengine-taxsim==", PIN), "policyengine-us==2.25.2")
  )
})

test_that("a folder of wheels is the only source when given", {
  dir <- local_wheel_dir()
  # Without a version, the folder decides which policyengine-taxsim.
  expect_identical(.pip_requirements(wheel_dir = dir), "policyengine-taxsim")
  expect_identical(
    .pip_requirements(policyengine_taxsim_version = "3.1.1", wheel_dir = dir),
    "policyengine-taxsim==3.1.1"
  )
  expect_identical(
    .pip_install_args("policyengine-taxsim", dir),
    c("-m", "pip", "install", "--no-index", "--find-links", dir,
      "policyengine-taxsim")
  )
})

test_that("no combination of arguments upgrades or installs from GitHub", {
  dir <- local_wheel_dir()
  for (taxsim in list(NULL, "3.1.1", "2.33.0")) {
    for (us in list(NULL, "2.38.0", "1.783.0")) {
      for (wheel_dir in list(NULL, dir)) {
        requirements <- .pip_requirements(taxsim, us, wheel_dir)
        args <- .pip_install_args(requirements, wheel_dir)
        label <- paste(c(taxsim, us, wheel_dir), collapse = " ")

        expect_false(any(c("--upgrade", "-U") %in% args), label = label)
        expect_false(any(grepl("git\\+|github", args)), label = label)
        # Offline flags exactly when a folder is given, before the packages.
        expect_identical("--no-index" %in% args, !is.null(wheel_dir), label = label)
        expect_identical("--find-links" %in% args, !is.null(wheel_dir), label = label)
        expect_identical(utils::tail(args, length(requirements)), requirements)
        # policyengine-taxsim is always installed, at one version unless a
        # folder decides it; policyengine-us only when pinned.
        expect_match(requirements[1], "^policyengine-taxsim(==[0-9.]+)?$")
        expect_identical(
          grepl("==", requirements[1], fixed = TRUE),
          !is.null(taxsim) || is.null(wheel_dir),
          label = label
        )
        expect_identical(
          requirements[-1],
          if (is.null(us)) character(0) else paste0("policyengine-us==", us)
        )
      }
    }
  }
})

test_that("versions must be single version numbers", {
  bad <- list(
    "", ">=2.0", "==3.1.1", "3.1.1 ", "3.1.1 --index-url http://x",
    "git+https://github.com/PolicyEngine/policyengine-taxsim.git", "-r",
    NA_character_, 3.1, c("3.1.1", "3.1.2"), TRUE
  )
  expect_error(.pip_requirements(policyengine_us_version = "latest"),
               "must be one version number")
  for (version in bad) {
    expect_error(
      .pip_requirements(policyengine_taxsim_version = version),
      "`policyengine_taxsim_version` must be one version number"
    )
    expect_error(
      .pip_requirements(policyengine_us_version = version),
      "`policyengine_us_version` must be one version number"
    )
  }
  for (version in c("3.1.1", "2.38.0", "1.783.0", "10.0", "2.0.0rc1")) {
    expect_identical(.check_version(version, "x"), version)
  }
  expect_null(.check_version(NULL, "x"))
})

test_that("a folder of wheels is checked before anything is installed", {
  expect_null(.check_wheel_dir(NULL))
  expect_error(.check_wheel_dir(file.path(tempdir(), "no-such-folder")),
               "existing folder")
  for (bad in list(1, NA_character_, c("a", "b"))) {
    expect_error(.check_wheel_dir(bad), "existing folder")
  }

  empty <- local_wheel_dir(character(0))
  expect_error(.check_wheel_dir(empty), "has no policyengine-taxsim wheel")
  # Dependencies alone are not enough, nor is a source archive.
  others <- local_wheel_dir(c("policyengine_us-2.38.0-py3-none-any.whl",
                              "policyengine_taxsim-3.1.1.tar.gz"))
  expect_error(.check_wheel_dir(others), "has no policyengine-taxsim wheel")

  dir <- local_wheel_dir(c("policyengine_taxsim-3.1.1-py3-none-any.whl",
                           "policyengine_us-2.38.0-py3-none-any.whl"))
  expect_identical(.check_wheel_dir(dir), dir)
  expect_identical(.check_wheel_dir(dir, "3.1.1"), dir)
  # 3.1.1 is there; 3.1 and 3.1.10 are not.
  expect_error(.check_wheel_dir(dir, "3.1"), "has no policyengine-taxsim 3.1 wheel")
  expect_error(.check_wheel_dir(dir, "3.1.10"),
               "has no policyengine-taxsim 3.1.10 wheel")
})


# check_policyengine_setup() with reticulate faked ------------------------------

# Python loads StitchedRunner on first use, so an install where it can't load
# still imports. `runners` is what importing policyengine_taxsim.runners gives.
local_installed_runners <- function(runners, env = parent.frame()) {
  local_mocked_bindings(
    virtualenv_list = function() "policyengine-taxsim",
    use_virtualenv = function(...) NULL,
    import = function(module, ...) {
      if (module == "policyengine_taxsim.runners") runners else list()
    },
    .package = "reticulate",
    .env = env
  )
}

test_that("an install whose StitchedRunner can't load is not set up", {
  runners <- new.env()
  makeActiveBinding(
    "StitchedRunner", function() stop("cannot load StitchedRunner"), runners
  )
  local_installed_runners(runners)
  expect_message(ready <- check_policyengine_setup(), "cannot load StitchedRunner")
  expect_false(ready)
})

test_that("an install with or without a StitchedRunner is set up", {
  local_installed_runners(list(StitchedRunner = "runner"))
  expect_true(check_policyengine_setup(quiet = TRUE))
  # Too old to have one: .make_runner() says to update it.
  local_installed_runners(list(PolicyEngineRunner = "runner"))
  expect_true(check_policyengine_setup(quiet = TRUE))
})


# setup_policyengine() with pip and reticulate recorded -----------------------

pip_sources <- c("PIP_CONFIG_FILE", "PIP_FIND_LINKS", "PIP_INDEX_URL",
                 "PIP_EXTRA_INDEX_URL", "PIP_NO_INDEX")

# Replaces everything setup_policyengine() calls outside itself and returns
# the environment the calls are recorded in.
local_recorded_setup <- function(already_set_up = FALSE,
                                 starter = "/usr/bin/python3.12",
                                 existing = character(0),
                                 pip_status = 0L,
                                 trial_works = TRUE,
                                 env = parent.frame()) {
  calls <- new.env()
  calls$log <- character(0)
  calls$envs <- character(0)
  record <- function(what) calls$log <- c(calls$log, what)
  use_env <- function(step, envname) calls$envs[step] <- envname
  local_mocked_bindings(
    check_policyengine_setup = function(quiet = FALSE, envname = "policyengine-taxsim") {
      use_env("check", envname)
      already_set_up
    },
    policyengine_versions = function(envname = "policyengine-taxsim") {
      use_env("report", envname)
      list(policyengine_taxsim = "3.1.1", policyengine_us = "2.38.0",
           policyengine_core = "3.32.29")
    },
    .run_pip = function(python, args) {
      record("pip")
      calls$pip_python <- python
      calls$pip_args <- args
      calls$pip_env <- Sys.getenv(pip_sources, unset = NA_character_)
      pip_status
    },
    .env = env
  )
  local_mocked_bindings(
    virtualenv_starter = function(...) starter,
    install_miniconda = function(...) record("miniconda"),
    virtualenv_list = function() existing,
    virtualenv_remove = function(envname, ...) {
      use_env("remove", envname)
      record("remove")
    },
    virtualenv_create = function(envname, ...) {
      if (grepl("policyengine-trial-", envname, fixed = TRUE)) {
        record("trial")
        calls$trial <- list(envname = envname, ...)
        if (!trial_works) stop("no module named venv")
        dir.create(envname)
        return(invisible(envname))
      }
      use_env("create", envname)
      record("create")
      calls$create <- list(envname = envname, ...)
    },
    virtualenv_python = function(envname) {
      use_env("pip", envname)
      file.path("/envs", envname, "bin/python")
    },
    use_virtualenv = function(envname, ...) use_env("verify", envname),
    import = function(...) list(PolicyEngineRunner = function(...) NULL),
    .package = "reticulate",
    .env = env
  )
  calls
}

# A stand-in for Python's version probe, without creating an environment.
local_python <- function(version, status = 0L, env = parent.frame()) {
  skip_on_os("windows")
  python <- withr::local_tempfile(.local_envir = env)
  writeLines(c("#!/bin/sh", paste("echo", version), paste("exit", status)), python)
  Sys.chmod(python, "0755")
  python
}

test_that("setup installs the pinned release with one pip call", {
  calls <- local_recorded_setup()
  messages <- capture_messages(expect_true(setup_policyengine()))

  expect_identical(calls$log, c("create", "pip"))
  expect_identical(calls$pip_python, "/envs/policyengine-taxsim/bin/python")
  expect_identical(
    calls$pip_args,
    c("-m", "pip", "install", paste0("policyengine-taxsim==", PIN))
  )
  # The environment is created without reticulate's own installs from the
  # package index (pip, wheel, setuptools and numpy).
  expect_identical(
    calls$create,
    list(envname = "policyengine-taxsim", version = .PE_PYTHON_VERSION,
         packages = FALSE)
  )
  expect_match(messages, paste0("policyengine-taxsim==", PIN, " from PyPI"),
               fixed = TRUE, all = FALSE)
  # It reports the versions installed and the call that installs them again.
  expect_match(
    messages,
    paste0('setup_policyengine(force = TRUE, policyengine_taxsim_version = ',
           '"3.1.1", policyengine_us_version = "2.38.0")'),
    fixed = TRUE, all = FALSE
  )
})

test_that("every step uses the environment it was given", {
  calls <- local_recorded_setup(existing = "paper")
  # Without force, the check comes first; with it, the old environment goes.
  suppressMessages(setup_policyengine("paper"))
  messages <- capture_messages(setup_policyengine("paper", force = TRUE))
  steps <- c("check", "remove", "create", "pip", "verify", "report")
  expect_identical(calls$envs[steps], stats::setNames(rep("paper", length(steps)), steps))
  expect_identical(calls$pip_python, "/envs/paper/bin/python")
  expect_match(
    messages,
    paste0('setup_policyengine(envname = "paper", force = TRUE, ',
           'policyengine_taxsim_version = "3.1.1", ',
           'policyengine_us_version = "2.38.0")'),
    fixed = TRUE, all = FALSE
  )
  # Without force, an environment that exists is not created again.
  expect_identical(calls$log, c("pip", "remove", "create", "pip"))

  # The default environment is left alone when it is the one that exists.
  calls <- local_recorded_setup(existing = "policyengine-taxsim")
  suppressMessages(setup_policyengine("paper", force = TRUE))
  expect_identical(calls$log, c("create", "pip"))
  expect_identical(calls$create$envname, "paper")
})

test_that("the reinstall call names the Python it was given", {
  python <- local_python("3.11")
  calls <- local_recorded_setup()
  messages <- capture_messages(setup_policyengine("paper", python = python))
  expect_identical(calls$create$envname, "paper")
  call <- sub("(?s).*To install these versions again:\n  ", "",
              paste(messages, collapse = ""), perl = TRUE)
  call <- parse(text = strsplit(call, "\n", fixed = TRUE)[[1]][1])[[1]]
  expect_identical(call$python, .check_python(python))
  expect_identical(call$envname, "paper")
})

test_that("the reinstall call names the folder of wheels it came from", {
  dir <- local_wheel_dir()
  calls <- local_recorded_setup()
  messages <- capture_messages(setup_policyengine(wheel_dir = dir))
  expect_match(messages, paste0('policyengine_us_version = "2.38.0", wheel_dir = "', dir, '")'),
               fixed = TRUE, all = FALSE)
  # A first setup has nothing old loaded; a forced one may.
  expect_false(any(grepl("Restart R", messages, fixed = TRUE)))
  messages <- capture_messages(setup_policyengine(force = TRUE))
  expect_match(messages, "Restart R before you calculate taxes", fixed = TRUE, all = FALSE)
})

test_that("setup passes pins and a folder of wheels to pip", {
  dir <- local_wheel_dir(c("policyengine_taxsim-3.0.1-py3-none-any.whl"))
  calls <- local_recorded_setup()
  suppressMessages(setup_policyengine(
    policyengine_taxsim_version = "3.0.1", policyengine_us_version = "2.25.2",
    wheel_dir = dir
  ))
  expect_identical(
    calls$pip_args,
    c("-m", "pip", "install", "--no-index", "--find-links", dir,
      "policyengine-taxsim==3.0.1", "policyengine-us==2.25.2")
  )
})

test_that("wheel installs isolate pip sources and restore them even on failure", {
  withr::local_envvar(c(PIP_CONFIG_FILE = "pip.conf", PIP_FIND_LINKS = "elsewhere",
                        PIP_INDEX_URL = "index", PIP_EXTRA_INDEX_URL = "extra",
                        PIP_NO_INDEX = "0"))
  before <- Sys.getenv(pip_sources)
  calls <- local_recorded_setup(pip_status = 1L)
  expect_error(suppressMessages(setup_policyengine(wheel_dir = local_wheel_dir())),
               "Failed to install")
  expect_identical(calls$pip_env[["PIP_CONFIG_FILE"]],
                   if (.Platform$OS.type == "windows") "nul" else "/dev/null")
  expect_true(all(is.na(calls$pip_env[-1])))
  expect_identical(Sys.getenv(pip_sources), before)
  expect_error(suppressMessages(setup_policyengine()), "Failed to install")
  expect_identical(calls$pip_env, before)
})

test_that("with a folder of wheels, setup never downloads Miniconda", {
  dir <- local_wheel_dir()
  calls <- local_recorded_setup(starter = NULL)
  expect_error(
    suppressMessages(setup_policyengine(wheel_dir = dir)),
    "Miniconda is not downloaded when `wheel_dir` is given"
  )
  expect_identical(calls$log, character(0))

  # Without a folder, a machine with no compatible Python still gets Miniconda.
  calls <- local_recorded_setup(starter = NULL)
  suppressMessages(setup_policyengine())
  expect_identical(calls$log, c("miniconda", "create", "pip"))
})

test_that("a given Python builds the environment, with no search", {
  python <- local_python("3.11")
  calls <- local_recorded_setup(starter = NULL)
  suppressMessages(setup_policyengine(python = python))
  expect_identical(calls$log, c("create", "pip"))
  expect_identical(
    calls$create,
    list(envname = "policyengine-taxsim", python = .check_python(python),
         packages = FALSE)
  )
  expect_error(setup_policyengine(python = file.path(tempdir(), "no-python")),
               "`python` must be the path of a Python interpreter")
})

test_that("force checks that Python runs and is compatible before removal", {
  calls <- local_recorded_setup(existing = "policyengine-taxsim")
  plain <- withr::local_tempfile()
  file.create(plain)
  for (python in c(tempdir(), plain, local_python("3.11", 1L), local_python("invalid"),
                   local_python("3.10"), local_python("3.15"))) {
    expect_error(suppressMessages(setup_policyengine(force = TRUE, python = python)),
                 "`python`")
  }
  expect_identical(calls$log, character(0))
})

test_that("force keeps the environment when Python cannot build a new one", {
  python <- local_python("3.11")
  calls <- local_recorded_setup(existing = "policyengine-taxsim", trial_works = FALSE)
  expect_error(
    suppressMessages(setup_policyengine(force = TRUE, python = python)),
    "so the existing one was kept. Error: no module named venv"
  )
  expect_identical(calls$log, "trial")

  calls <- local_recorded_setup(existing = "policyengine-taxsim")
  suppressMessages(setup_policyengine(force = TRUE, python = python))
  expect_identical(calls$log, c("trial", "remove", "create", "pip"))
  expect_identical(calls$trial$python, calls$create$python)
  expect_false(dir.exists(calls$trial$envname))
})

test_that("force refuses a Python inside the environment it removes", {
  python <- .check_python(local_python("3.11"))
  calls <- local_recorded_setup(existing = "paper")
  # The environment is the folder two levels above its Python.
  local_mocked_bindings(
    virtualenv_python = function(envname) {
      file.path(dirname(dirname(python)), envname, "bin", "python")
    },
    .package = "reticulate"
  )
  env_name <- basename(dirname(python))
  refusal <- "inside the environment that force = TRUE removes"
  expect_error(.check_python_outside_env(python, env_name), refusal)

  # So is a link from outside, direct or through a second, relative link. A
  # link to a Python outside the environment is fine.
  links <- withr::local_tempdir(tmpdir = dirname(dirname(python)))
  file.symlink(python, file.path(links, "direct"))
  file.symlink("direct", file.path(links, "chained"))
  for (link in file.path(links, c("direct", "chained"))) {
    expect_error(.check_python_outside_env(link, env_name), refusal)
    expect_true(.check_python_outside_env(link, "another"))
  }
  # A folder whose name starts the same way is outside it.
  expect_true(.check_python_outside_env(
    python, substr(env_name, 1, nchar(env_name) - 1)
  ))
  suppressMessages(setup_policyengine("paper", force = TRUE, python = python))
  expect_identical(calls$log, c("trial", "remove", "create", "pip"))
})

test_that("setup stops before it removes the environment its Python is in", {
  python <- .check_python(local_python("3.11"))
  env_name <- basename(dirname(python))
  calls <- local_recorded_setup(existing = c("paper", env_name))
  local_mocked_bindings(
    virtualenv_python = function(envname) {
      file.path(dirname(dirname(python)), envname, "bin", "python")
    },
    .package = "reticulate"
  )
  expect_error(
    suppressMessages(setup_policyengine(env_name, force = TRUE, python = python)),
    "inside the environment that force = TRUE removes"
  )
  expect_identical(calls$log, character(0))
})

test_that("the environment is built from the absolute path to Python", {
  # reticulate cannot run a path that starts with ~ or is relative.
  python <- local_python("3.11")
  withr::local_dir(dirname(python))
  calls <- local_recorded_setup()
  suppressMessages(setup_policyengine(python = file.path(".", basename(python))))
  expect_identical(calls$create$python, .check_python(python))
})

test_that("a Python that reads the name it was run by is accepted", {
  # As mise's shims do: links named python to a program that isn't Python.
  dir <- withr::local_tempdir()
  tool <- file.path(dir, "tool")
  skip_on_os("windows")
  writeLines(c("#!/bin/sh", 'echo "a warning" >&2',
               'case "$0" in */python) echo 3.12;; *) exit 1;; esac'), tool)
  Sys.chmod(tool, "0755")
  file.symlink(tool, file.path(dir, "python"))
  expect_identical(.check_python(file.path(dir, "python")),
                   file.path(normalizePath(dir), "python"))
  expect_error(.check_python(tool), "must run and report a version")
})

test_that("bad arguments stop before an existing environment is removed", {
  calls <- local_recorded_setup(existing = "policyengine-taxsim")
  expect_error(
    setup_policyengine(force = TRUE, policyengine_us_version = "latest"),
    "must be one version number"
  )
  expect_error(
    setup_policyengine(force = TRUE, wheel_dir = local_wheel_dir(character(0))),
    "has no policyengine-taxsim wheel"
  )
  expect_identical(calls$log, character(0))

  # With good arguments, force replaces the environment.
  suppressMessages(setup_policyengine(force = TRUE))
  expect_identical(calls$log, c("remove", "create", "pip"))
})

test_that("an existing setup is left alone, and says so when pins were asked for", {
  calls <- local_recorded_setup(already_set_up = TRUE)
  expect_message(setup_policyengine(), "already set up. Use force = TRUE to reinstall")
  expect_message(
    setup_policyengine(policyengine_us_version = "2.25.2"),
    "nothing was installed. Use force = TRUE to reinstall with the versions"
  )
  expect_identical(calls$log, character(0))
})

test_that("a failed installation shows the command and what to check", {
  calls <- local_recorded_setup(pip_status = 1L)
  expect_error(
    suppressMessages(setup_policyengine(policyengine_us_version = "2.25.2")),
    paste0("python -m pip install policyengine-taxsim==", PIN,
           " policyengine-us==2.25.2"),
    fixed = TRUE
  )
  expect_error(suppressMessages(setup_policyengine()), "PyPI does not keep every release")
  expect_error(suppressMessages(setup_policyengine()), "wheel_dir")

  dir <- local_wheel_dir()
  expect_error(
    suppressMessages(setup_policyengine(wheel_dir = dir)),
    "The folder must hold wheels for policyengine-taxsim and every dependency"
  )
})

test_that("a failed default installation offers the newest release", {
  calls <- local_recorded_setup(pip_status = 1L)
  latest <- 'setup_policyengine(force = TRUE, policyengine_taxsim_version = "latest")'
  error <- expect_error(suppressMessages(setup_policyengine()), "may not be on PyPI yet")
  expect_match(conditionMessage(error), latest, fixed = TRUE)
  # The network is still the first thing to check, and nothing is retried.
  expect_match(conditionMessage(error), "This step needs access to PyPI")
  expect_identical(calls$log, c("create", "pip"))
  expect_error(suppressMessages(setup_policyengine(envname = "custom")),
               'setup_policyengine(envname = "custom", force = TRUE', fixed = TRUE)

  # Not when the caller chose the version or the source.
  for (args in list(list(policyengine_taxsim_version = PIN),
                    list(policyengine_taxsim_version = "latest"),
                    list(wheel_dir = local_wheel_dir()))) {
    error <- expect_error(suppressMessages(do.call(setup_policyengine, args)),
                          "Failed to install")
    expect_false(grepl("not be on PyPI yet", conditionMessage(error), fixed = TRUE))
  }

  calls <- local_recorded_setup()
  suppressMessages(setup_policyengine(force = TRUE, policyengine_taxsim_version = "latest"))
  expect_identical(calls$pip_args, c("-m", "pip", "install", "policyengine-taxsim"))
})
