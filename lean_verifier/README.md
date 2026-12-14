# Lean verification backend

Run `lake exe cache get` and then `lake build repl` once from this directory.
Rebuild after changing the Lean toolchain or updating dependencies. The pinned
REPL and Mathlib both target Lean 4.36.0.

Restart the app after the build. The first request imports Mathlib in each
worker as needed. Each file starts from that same clean import environment.
A timeout or a broken pipe retires that worker. The next request replaces it.

In the app's .env file, NOTES2LATEX_LEAN_BACKEND defaults to repl and can be
set to cli to run one Lean process per file. A missing REPL executable selects
CLI automatically. NOTES2LATEX_LEAN_WORKERS=1 is recommended on a 16 GB laptop
and is the automatic choice under 24 GiB. Additional workers each load a
separate copy of Mathlib.

To compare runs, check data/jobs/<id>/output/timings.json under notes2latex.
Count entries with mathlib_loaded set to true. A warm REPL request reuses the
import and records false. An import is counted on the request that starts it.
