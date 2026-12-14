"""Fidelity guard: reject a LaTeX "fix" that changed the student's mathematics.

The compile→fix loop asks an LLM to repair LaTeX syntax. We can't trust an LLM to
leave the maths alone (it may "helpfully" restore a dropped minus sign), so we check
its output with plain code: we reduce the page before and after the fix to a
*math fingerprint* and require the two to be identical.

The fingerprint keeps what carries meaning: letters, digits, operators, brackets and
maths commands such as \\frac or \\le. It throws away what is only syntax: whitespace,
grouping braces, $ and \\( \\) delimiters, \\begin/\\end, line breaks, spacing and
sizing commands, and comments. Closing a brace or an environment leaves the
fingerprint unchanged; turning -3 into 3, x^2 into x^3 or \\le into \\ge does not.
"""

import re

from agent.utils.steps import RESTATED_MARKER_RE, count_step_markers

_COMMENT_RE = re.compile(r"(?<!\\)%.*$", re.MULTILINE)
_LINE_BREAK_RE = re.compile(r"\\\\(\[[^\]]*\])?")  # \\ and \\[4pt]
_ENVIRONMENT_RE = re.compile(r"\\(?:begin|end)\{[^}]*\}")
_DELIMITER_RE = re.compile(r"\\[()\[\],;:!]")  # \( \) \[ \] and spacing like \,
_TOKEN_RE = re.compile(r"\\[A-Za-z]+|\\[{}|]|[^\s{}$&\\~]")

# Commands that change only how something looks, never what it means.
_LAYOUT_COMMANDS = frozenset(
    {
        "left", "right", "big", "Big", "bigg", "Bigg", "displaystyle", "textstyle",
        "quad", "qquad", "text", "textrm", "mathrm", "label", "nonumber", "notag",
        "noindent", "newline",
    }
)  # fmt: skip

# Different spellings of the same symbol.
_SYNONYMS = {"leq": "le", "geq": "ge", "neq": "ne", "dfrac": "frac", "tfrac": "frac"}

_UNCERTAIN_FLAG = "[UNCERTAIN"


def math_fingerprint(latex: str) -> list[str]:
    """Reduce LaTeX to the list of tokens that carry mathematical meaning."""
    text = _COMMENT_RE.sub("", latex)
    text = _LINE_BREAK_RE.sub(" ", text)
    text = _ENVIRONMENT_RE.sub(" ", text)
    text = _DELIMITER_RE.sub(" ", text)

    tokens: list[str] = []
    for token in _TOKEN_RE.findall(text):
        if token[0] == "\\" and token[1:].isalpha():
            name = _SYNONYMS.get(token[1:], token[1:])
            if name in _LAYOUT_COMMANDS:
                continue
            token = "\\" + name
        tokens.append(token)
    return tokens


def fix_is_faithful(before: str, after: str) -> bool:
    """True if *after* differs from *before* only in LaTeX syntax.

    Also requires that no ``% STEP`` or ``% RESTATED`` marker and no ``% [UNCERTAIN: ...]``
    flag was lost or added, because the confirmation screen depends on them.
    """
    return (
        math_fingerprint(before) == math_fingerprint(after)
        and count_step_markers(before) == count_step_markers(after)
        and len(RESTATED_MARKER_RE.findall(before)) == len(RESTATED_MARKER_RE.findall(after))
        and before.count(_UNCERTAIN_FLAG) == after.count(_UNCERTAIN_FLAG)
    )
