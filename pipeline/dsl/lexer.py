"""Tokenizer for the kinetic typography DSL (v0.2).

Line-oriented: newlines are significant (they end statements) except
inside parentheses and square brackets, where they are ignored.

Tokens:
  IDENT    [A-Za-z_][A-Za-z0-9_-]*  (keywords are idents, matched by the parser)
  NUMBER   a number with an optional unit: s, ms, px, deg, %  (sign included)
  STRING   "..." or '...' with \\, \", \', \n, \t escapes
  REGEX    /.../ with \\ escapes and [...] classes honoured
  COLOR    #rgb or #rrggbb
  NEWLINE  end of a line (statement terminator)
  EOF
  symbols  { } ( ) [ ] , : . .. @ -> = >= <= == != > <

A '#' starts a comment, except when it starts a color (#rgb / #rrggbb).
"""

import re
from dataclasses import dataclass
from fractions import Fraction

from .errors import DSLError

UNITS = ("ms", "px", "deg", "s", "%")

_HEX_COLOR = re.compile(r"#[0-9a-fA-F]{6}(?![0-9a-fA-F])|#[0-9a-fA-F]{3}(?![0-9a-fA-F])")
_NUMBER = re.compile(r"[+-]?[0-9]+(?:\.[0-9]+)?")
_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_-]*")
_UNIT = re.compile(r"(ms|px|deg|s|%)")


@dataclass
class Token:
    """One lexical token: type, value, optional unit, source position.

    For NUMBER tokens written as a fraction, `fraction` keeps the exact
    rational while `value` stays the float (see field comment).
    """
    type: str          # IDENT, NUMBER, STRING, REGEX, COLOR, NEWLINE, EOF, or a literal symbol
    value: object
    unit: str | None = None   # for NUMBER: 's' | 'ms' | 'px' | 'deg' | '%' | None
    line: int = 0
    col: int = 0
    # for NUMBER: the exact rational when the literal was written as a
    # fraction (1/2 -> Fraction(1, 2)); None otherwise. value stays the
    # float, so every existing consumer is untouched.
    fraction: object = None

    def is_kw(self, word):
        """True when this token is the given keyword (case-insensitive)."""
        return self.type == "IDENT" and str(self.value).lower() == word

    def describe(self):
        """Human-readable token description for error messages
        ('end of file', 'string "..."', 'number 3s', ...).
        """
        if self.type == "EOF":
            return "end of file"
        if self.type == "NEWLINE":
            return "end of line"
        if self.type == "STRING":
            return f'string "{self.value}"'
        if self.type == "NUMBER":
            return f"number {self.value}{self.unit or ''}"
        return repr(self.value)


def _scan_string(src, i, line, col, filename):
    quote = src[i]
    j = i + 1
    out = []
    while j < len(src):
        ch = src[j]
        if ch == "\\" and j + 1 < len(src):
            nxt = src[j + 1]
            mapping = {"n": "\n", "t": "\t", "r": "\r", "\\": "\\",
                       '"': '"', "'": "'", "/": "/"}
            out.append(mapping.get(nxt, nxt))
            j += 2
            continue
        if ch == quote:
            return "".join(out), j + 1
        if ch == "\n":
            raise DSLError("unterminated string", filename, line, col)
        out.append(ch)
        j += 1
    raise DSLError("unterminated string", filename, line, col)


def _scan_regex(src, i, line, col, filename):
    # src[i] == '/'; scan to the closing '/', honouring \/ and [...] classes.
    j = i + 1
    out = []
    in_class = False
    while j < len(src):
        ch = src[j]
        if ch == "\\" and j + 1 < len(src):
            out.append(ch)
            out.append(src[j + 1])
            j += 2
            continue
        if ch == "[":
            in_class = True
        elif ch == "]":
            in_class = False
        elif ch == "/" and not in_class:
            return "".join(out), j + 1
        elif ch == "\n":
            raise DSLError("unterminated regex", filename, line, col)
        out.append(ch)
        j += 1
    raise DSLError("unterminated regex", filename, line, col)


def tokenize(source, filename="<string>"):
    """Tokenize DSL source into a Token list ending in EOF.

    Newlines are significant (block structure) except inside ()/[],
    where they are suppressed. Raises DSLError with position on an
    unrecognised character or unterminated string.
    """
    tokens = []
    i = 0
    line = 1
    col = 1
    n = len(source)
    paren_depth = 0  # ( and [ suppress newlines; { does not (blocks need them)

    def emit(type_, value, unit=None, tline=None, tcol=None):
        tokens.append(Token(type_, value, unit,
                            line if tline is None else tline,
                            col if tcol is None else tcol))

    while i < n:
        ch = source[i]

        if ch in " \t\r":
            i += 1
            col += 1
            continue

        if ch == "\n":
            if paren_depth == 0:
                emit("NEWLINE", "\n", tline=line, tcol=col)
            i += 1
            line += 1
            col = 1
            continue

        if ch == "#":
            m = _HEX_COLOR.match(source, i)
            if m:
                emit("COLOR", m.group(0).lower(), tline=line, tcol=col)
                col += len(m.group(0))
                i = m.end()
                continue
            # otherwise a comment: skip to end of line
            while i < n and source[i] != "\n":
                i += 1
                col += 1
            continue

        if ch in "\"'":
            text, j = _scan_string(source, i, line, col, filename)
            emit("STRING", text, tline=line, tcol=col)
            col += j - i
            i = j
            continue

        if ch == "/":
            # a fraction literal (0.8.5): a bare number followed by
            # /digits — 1/2, -1/2, or with spaces, 1 / 2. a regex
            # never follows a bare number in this language (regexes
            # follow `replace` and the like), so a '/' after one,
            # followed by a digit, is a denominator, not a pattern.
            # the previous NUMBER token is rewritten in place: its
            # float value becomes the quotient and its exact rational
            # is kept on .fraction.
            if (tokens and tokens[-1].type == "NUMBER"
                    and tokens[-1].unit is None
                    and i + 1 < n and source[i + 1].isdigit()):
                prev = tokens[-1]
                j = i + 1
                while j < n and source[j].isdigit():
                    j += 1
                frac = Fraction(str(prev.value)) / int(source[i + 1:j])
                prev.value = float(frac)
                prev.fraction = frac
                col += j - i
                i = j
                continue
            pattern, j = _scan_regex(source, i, line, col, filename)
            emit("REGEX", pattern, tline=line, tcol=col)
            col += j - i
            i = j
            continue

        if ch.isdigit() or (ch in "+-" and i + 1 < n and source[i + 1].isdigit()):
            m = _NUMBER.match(source, i)
            text = m.group(0)
            j = m.end()
            unit = None
            um = _UNIT.match(source, j)
            if um:
                unit = um.group(0)
                j = um.end()
            emit("NUMBER", float(text), unit, tline=line, tcol=col)
            col += j - i
            i = j
            continue

        if ch.isalpha() or ch == "_":
            m = _IDENT.match(source, i)
            emit("IDENT", m.group(0), tline=line, tcol=col)
            col += len(m.group(0))
            i = m.end()
            continue

        two = source[i:i + 2]
        if two in ("->", "..", ">=", "<=", "==", "!="):
            emit(two, two, tline=line, tcol=col)
            i += 2
            col += 2
            continue

        if ch in "{}()[],:@=><":
            if ch in "([":
                paren_depth += 1
            elif ch in ")]":
                paren_depth = max(0, paren_depth - 1)
            emit(ch, ch, tline=line, tcol=col)
            i += 1
            col += 1
            continue

        if ch == ".":
            emit(".", ".", tline=line, tcol=col)
            i += 1
            col += 1
            continue

        raise DSLError(f"unexpected character {ch!r}", filename, line, col)

    tokens.append(Token("EOF", None, line=line, col=col))
    return tokens
