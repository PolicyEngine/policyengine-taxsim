Fix `policyengine-taxsim taxsim --taxsim-path`, which passed a string to a runner
that expected a `Path`. The runner now makes explicit paths absolute at
construction, accepts bare executable names in the current directory, and
preserves permissions on caller-supplied executables.
Automatic discovery prefers the installed or checkout bundle over
`resources/taxsimtest/` in the working directory. POSIX scripts passed as strings
or `Path` objects now run directly and need a shebang. Windows batch wrappers
use the Windows system copy of `cmd.exe` even if `SystemRoot` is missing or
relative. Execution errors name the selected path and include the exit code or
signal and stderr when available. POSIX execute checks use effective credentials
where supported.
