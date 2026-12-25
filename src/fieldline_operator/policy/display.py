"""Text from outside, made safe to look at. What a person approves must be what the screen shows."""

import re
import unicodedata

# Letters and marks that show as nothing, although Unicode does not call them control characters.
_BLANK_LETTERS = frozenset("\u034f\u115f\u1160\u17b4\u17b5\u2800\u3164\uffa0")
_HIDDEN = frozenset(("Cc", "Cf", "Zl", "Zp", "Co", "Cn", "Cs"))
_WORD = re.compile(r"[^\W\d_]+")
_LONG_GAP = re.compile(r" {5,}")
_EMPTY_LINES = re.compile(r"\n(?: *\n){3,}")
MIXED = "[letters of two alphabets]"


def _is_hidden(ch: str) -> bool:
    if ch == " ":
        return False
    kind = unicodedata.category(ch)
    return kind in _HIDDEN or kind == "Zs" or ch in _BLANK_LETTERS


def hides_something(text: str) -> bool:
    """Characters that a reader cannot see, or that change what the reader sees around them."""
    return any(ch != "\n" and _is_hidden(ch) for ch in text)


def _alphabets(word: str) -> set[str]:
    names = (unicodedata.name(ch, "").split(" ")[0] for ch in word)
    return {n for n in names if n in ("LATIN", "CYRILLIC", "GREEK", "CHEROKEE")}


def mixes_alphabets(text: str) -> bool:
    return any(len(_alphabets(word)) > 1 for word in _WORD.findall(text))


def visible(text: str) -> str:
    """Hidden characters as codes, and large gaps as a note, so that nothing can be pushed away."""
    shown = "".join(f"\\u{ord(c):04x}" if c != "\n" and _is_hidden(c) else c for c in text)
    shown = _LONG_GAP.sub(lambda m: f" [{len(m.group())} blanks] ", shown)
    shown = _EMPTY_LINES.sub("\n[empty lines]\n", shown)
    return f"{shown} {MIXED}" if mixes_alphabets(shown) else shown


def quoted(text: str) -> list[str]:
    """Every line carries a mark, so that no line can pass for one of ours."""
    return [f"| {line}" for line in visible(text).split("\n")]
