"""Cache Lean diagnostics, never verdicts. The usual error and axiom checks still run."""

import hashlib
import json
import re
from pathlib import Path

CACHE = Path("data/lean-cache.json")
_THEOREM = re.compile(r"^theorem (\w+) ", re.MULTILINE)


def _environment(project: Path) -> str | None:
    try:
        toolchain = (project / "lean-toolchain").read_text().strip()
        packages = json.loads((project / "lake-manifest.json").read_text())["packages"]
        rev = next(p["rev"] for p in packages if p["name"] == "mathlib")
        if toolchain and rev:
            return f"{toolchain}\n{rev}\n"
    except (OSError, ValueError, KeyError, TypeError, StopIteration):
        pass
    return None


def _read() -> dict:
    try:
        data = json.loads(CACHE.read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


class Check:
    """Blank out cache hits without moving any lines in the remaining declarations."""

    def __init__(self, source: str, project: Path):
        self.source = source
        self.hits = []
        self.pending = []
        environment = _environment(project)
        matches = list(_THEOREM.finditer(source))
        if not environment or not matches or "plausible" in source:
            return

        entries = _read()
        lines = source.splitlines(keepends=True)
        header = source[: matches[0].start()]  # includes the heartbeat budget
        for index, match in enumerate(matches):
            end = matches[index + 1].start() if index + 1 < len(matches) else len(source)
            body = source[match.start() : end].rstrip()
            first = source.count("\n", 0, match.start()) + 1
            last = first + body.count("\n")
            # A chain can only be reused with the exact same preceding proofs.
            dependent = bool(
                re.search(
                    r"\b(step_\d+|conclusion)\b",
                    body[match.end() - match.start() :].split("#print axioms")[0],
                )
            )
            text = source[:end] if dependent else header + body
            key = hashlib.sha256((environment + text).encode()).hexdigest()
            if key not in entries:
                if dependent:
                    # Lean needs the earlier declarations to check this proof.
                    self.hits.clear()
                    lines = source.splitlines(keepends=True)
                self.pending.append((key, first, last))
                continue
            try:
                for severity, offset, message in entries[key]:
                    self.hits.append((severity, first + offset, message))
            except (TypeError, ValueError):
                self.hits.clear()
                self.pending.clear()
                return
            lines[first - 1 : last] = ["\n"] * (last - first + 1)
        self.source = "".join(lines) if self.pending else ""

    def save(self, messages) -> None:
        if not self.pending:
            return
        if any(
            m.line <= 1 or "heartbeat" in m.text.lower() or "timed out" in m.text.lower()
            for m in messages
        ):
            return
        entries = _read()
        for key, first, last in self.pending:
            entries[key] = [
                [m.severity, m.line - first, m.text] for m in messages if first <= m.line <= last
            ]
        try:
            CACHE.parent.mkdir(parents=True, exist_ok=True)
            temp = CACHE.with_suffix(".tmp")
            temp.write_text(json.dumps(entries))
            temp.replace(CACHE)
        except OSError:
            pass  # A read-only cache must never prevent verification.
