Fix `policyengine-taxsim taxsim --taxsim-path`, which passed a string to a runner
that expected a `Path`. The runner now makes explicit paths absolute at
construction, accepts bare executable names in the current directory, and
preserves permissions on caller-supplied executables.
