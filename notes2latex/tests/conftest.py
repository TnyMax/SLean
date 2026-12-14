"""Shared fixtures. ``fake_lean`` stands in for a real Lean + Mathlib install."""

import os
import stat
import sys
import textwrap
from pathlib import Path

import pytest

# A stand-in for `lake env lean --json FILE`. It reads FILE and, for every
# `#print axioms NAME`, prints the message real Lean would print:
#   - NAME listed in FAKE_LEAN_PROVED  -> only the standard axioms (proof succeeded)
#   - otherwise                        -> sorryAx (proof failed, Lean used sorry)
# A theorem whose header contains a word from FAKE_LEAN_BAD gets an error on its header
# line, like a statement Lean can't elaborate. FAKE_LEAN_COUNTEREXAMPLE="NAME|x := 1"
# (";"-separated) makes theorem NAME fail the way `plausible` does when it finds values.
# FAKE_LEAN_NO_MATHLIB fails the import, and FAKE_LEAN_SLEEP makes it hang.
FAKE_LAKE = textwrap.dedent(
    """\
    #!{python}
    import json, os, re, sys, time
    time.sleep(float(os.environ.get("FAKE_LEAN_SLEEP", "0")))
    path = sys.argv[-1]
    if os.environ.get("FAKE_LEAN_NO_MATHLIB"):
        print(json.dumps({{"severity": "error", "pos": {{"line": 1, "column": 0}},
                          "data": "unknown module prefix 'Mathlib'"}}))
        sys.exit(1)
    proved = set(filter(None, os.environ.get("FAKE_LEAN_PROVED", "").split(",")))
    bad = [w for w in os.environ.get("FAKE_LEAN_BAD", "").split(",") if w]
    found = dict(e.split("|", 1) for e in os.environ.get("FAKE_LEAN_COUNTEREXAMPLE", "").split(";") if e)
    def emit(severity, line, data):
        print(json.dumps({{"severity": severity, "pos": {{"line": line, "column": 0}},
                          "fileName": path, "data": data}}, ensure_ascii=False))
    lines = open(path, encoding="utf-8").read().splitlines()
    for number, text in enumerate(lines, start=1):
        if text.startswith("theorem") and any(w in text for w in bad):
            emit("error", number, "type mismatch (fake)")
        for name, values in found.items():
            if text.startswith(f"theorem {{name}} "):
                emit("error", number + 2, f"===================\\nFound a counter-example!\\n{{values}}\\n(0 shrinks)")
        match = re.match(r"#print axioms (\\S+)", text)
        if match:
            name = match.group(1)
            axioms = "propext, Classical.choice, Quot.sound" if name in proved else "propext, sorryAx"
            emit("information", number, f"'{{name}}' depends on axioms: [{{axioms}}]")
    """
)


@pytest.fixture
def fake_lean(tmp_path, monkeypatch) -> Path:
    """Install a fake `lake` under a fake ELAN_HOME and return a Lake project folder."""
    elan_bin = tmp_path / "elan" / "bin"
    elan_bin.mkdir(parents=True)
    lake = elan_bin / "lake"
    lake.write_text(FAKE_LAKE.format(python=sys.executable), encoding="utf-8")
    lake.chmod(lake.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("ELAN_HOME", str(tmp_path / "elan"))
    monkeypatch.setenv("PATH", os.environ.get("PATH", ""))

    project = tmp_path / "lean_verifier"
    project.mkdir()
    (project / "lakefile.toml").write_text('name = "lean_verifier"\n', encoding="utf-8")
    return project
