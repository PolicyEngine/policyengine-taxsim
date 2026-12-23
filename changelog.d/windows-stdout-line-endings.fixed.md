On Windows, the stdin command (`policyengine-taxsim < input.csv`) ended each CSV line it wrote to stdout in `\r\r\n`; lines now end in one `\r\n` on Windows and `\n` elsewhere.
