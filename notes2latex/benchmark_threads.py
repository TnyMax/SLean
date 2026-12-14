"""From notes2latex run: python benchmark_threads.py path/to/verify.lean

Compare the default with two explicit thread counts on the same many-theorem file.
The warm-up checks the pinned toolchain and loads the file into the OS cache.
"""

import statistics
import subprocess
import sys
import time
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent / "lean_verifier"


def measure(source: Path, flags: list[str]) -> float:
    start = time.perf_counter()
    subprocess.run(
        ["lake", "env", "lean", *flags, str(source)],
        cwd=PROJECT,
        stdout=subprocess.DEVNULL,
        check=True,
    )
    return time.perf_counter() - start


def main(source: Path) -> None:
    version = subprocess.check_output(["lake", "env", "lean", "--version"], cwd=PROJECT, text=True)
    if "version 4.36.0" not in version:
        raise SystemExit(f"Expected Lean 4.36.0, got {version}")
    if source.read_text(encoding="utf-8").count("theorem ") < 2:
        raise SystemExit("Use a file with several successful theorem proofs")
    measure(source, [])
    samples = {"default": [], "1": [], "2": [], "4": []}
    for _ in range(3):
        for count, values in samples.items():
            flags = [] if count == "default" else ["-j", count]
            values.append(measure(source, flags))
    for count, values in samples.items():
        print(f"{count:>7} threads, median {statistics.median(values):.3f}s")


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve())
