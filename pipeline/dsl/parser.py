"""Recursive descent parser for the kinetic typography DSL (v0.1).

One grammar, two dialects: a file is either a ``strategy`` or a
``playbook``. The playbook dialect is the strategy dialect plus song
orchestration (``playbook`` / ``section`` / ``use``); inside a section
you can call a strategy by name or write prims and directives inline.

Statements are newline-terminated; blocks use ``{ ... }``.
"""

import re

from . import ast_nodes as ast
from .errors import DSLError
from .lexer import tokenize

ATTRIBUTES = {
    "position", "scale", "rotation", "opacity", "color",
    "blur", "tracking", "kerning", "skew", "content",
}
LAYOUTS = {"line", "center-stack", "structure", "pun"}
GRANULARITIES = {
    "word", "line", "char", "chars", "phrase", "block", "element", "section",
}
EASINGS = {
    "linear", "ease_out_quad", "ease_out_cubic",
    "ease_in_out_cubic", "ease_out_back",
}
NAMED_COLORS = {
    "white": "#ffffff", "black": "#000000", "gold": "#ffd166",
    "green": "#00ff66", "pink": "#ff00c8", "cyan": "#00e5d0",
}
NAMED_PALETTES = {"default", "neon", "oz", "aux"}
EVENTS = {"lands", "starts", "ends"}
PLACES = {"corner", "center", "top", "bottom", "left", "right"}
TARGET_STARTERS = {
    "word", "words", "line", "lines", "chars", "characters",
    "group", "spawned", "phrase", "block", "element", "section",
}
UNIT_KINDS = {"text", "svg", "formula"}


def parse_source(source, filename="<string>"):
    """Parse DSL text into a Strategy or Playbook AST node."""
    return Parser(tokenize(source, filename), filename).parse()


class Parser:
    def __init__(self, tokens, filename="<string>"):
        self.tokens = tokens
        self.pos = 0
        self.filename = filename

    # -- token stream -------------------------------------------------

    def peek(self, offset=0):
        i = min(self.pos + offset, len(self.tokens) - 1)
        return self.tokens[i]

    def next(self):
        tok = self.tokens[self.pos]
        if tok.type != "EOF":
            self.pos += 1
        return tok

    def error(self, message, tok=None):
        tok = tok or self.peek()
        raise DSLError(message, self.filename, tok.line, tok.col)

    def _kw(self, tok):
        if tok.type == "IDENT":
            return str(tok.value).lower()
        return None

    def _is_kw(self, tok, word):
        return self._kw(tok) == word

    def _accept(self, type_or_text):
        tok = self.peek()
        if tok.type == type_or_text or tok.value == type_or_text:
            return self.next()
        return None

    def _accept_kw(self, word):
        if self._is_kw(self.peek(), word):
            return self.next()
        return None

    def _expect(self, type_or_text):
        tok = self.peek()
        if tok.type == type_or_text or tok.value == type_or_text:
            return self.next()
        self.error(f"expected {type_or_text!r} but found {tok.describe()}", tok)

    def _expect_kw(self, word):
        tok = self.peek()
        if self._is_kw(tok, word):
            return self.next()
        self.error(f"expected {word!r} but found {tok.describe()}", tok)

    def _expect_ident(self):
        tok = self.peek()
        if tok.type == "IDENT":
            return self.next().value
        self.error(f"expected a name but found {tok.describe()}", tok)

    def _expect_string(self):
        tok = self.peek()
        if tok.type == "STRING":
            return self.next().value
        self.error(f"expected a quoted string but found {tok.describe()}", tok)

    def _expect_number(self):
        tok = self.peek()
        if tok.type == "NUMBER":
            return self.next()
        self.error(f"expected a number but found {tok.describe()}", tok)

    def _expect_name(self):
        tok = self.peek()
        if tok.type in ("IDENT", "STRING"):
            return self.next().value
        self.error(f"expected a name but found {tok.describe()}", tok)

    def _skip_newlines(self):
        while self.peek().type == "NEWLINE":
            self.next()

    def _expect_stmt_end(self):
        tok = self.peek()
        if tok.type == "NEWLINE":
            self.next()
            return
        if tok.type in ("}", "EOF"):
            return
        self.error(f"expected end of line but found {tok.describe()}", tok)

    # -- top level ----------------------------------------------------

    def parse(self):
        self._skip_newlines()
        tok = self.peek()
        if self._is_kw(tok, "strategy"):
            node = self._parse_strategy()
        elif self._is_kw(tok, "playbook"):
            node = self._parse_playbook()
        else:
            self.error(
                "a file must start with 'strategy \"name\" {' or "
                "'playbook \"name\" for song ... {'",
                tok,
            )
        self._skip_newlines()
        if self.peek().type != "EOF":
            self.error(
                f"unexpected trailing content: {self.peek().describe()}",
                self.peek(),
            )
        return node

    def _parse_strategy(self):
        self._expect_kw("strategy")
        name = self._expect_string()
        version = 1
        if self._is_kw(self.peek(), "version"):
            self.next()
            version = int(self._expect_number().value)
        self._expect("{")
        body = self._parse_body(allow_section=False, allow_use=False)
        self._expect("}")
        return ast.Strategy(
            name=name, version=version,
            layout=body.layout, default_target=body.default_target,
            palette=body.palette, groups=body.groups,
            moves=body.moves, directives=body.directives, links=body.links,
        )

    def _parse_playbook(self):
        self._expect_kw("playbook")
        name = self._expect_string()
        self._expect_kw("for")
        self._expect_kw("song")
        song_tok = self.peek()
        if song_tok.type in ("IDENT", "STRING"):
            song = self.next().value
        else:
            self.error(f"expected a song name but found {song_tok.describe()}", song_tok)
        self._expect("{")
        body = self._parse_body(allow_section=True, allow_use=True)
        self._expect("}")
        return ast.Playbook(
            name=name, song=song, groups=body.groups,
            sections=body.sections, uses=body.uses,
        )

    # -- bodies -------------------------------------------------------

    def _parse_body(self, allow_section, allow_use, allow_meta=True):
        body = ast.Body()
        while True:
            self._skip_newlines()
            tok = self.peek()
            if tok.type in ("}", "EOF"):
                return body
            word = self._kw(tok)
            if word == "layout":
                if not allow_meta:
                    self.error("layout belongs at the top of a strategy, not here", tok)
                if body.layout is not None:
                    self.error("layout is already set", tok)
                body.layout = self._parse_layout()
            elif word == "target":
                if not allow_meta:
                    self.error("target belongs at the top of a strategy, not here", tok)
                if body.default_target is not None:
                    self.error("target is already set", tok)
                body.default_target = self._parse_default_target()
            elif word == "palette":
                if not allow_meta:
                    self.error("palette belongs at the top of a strategy, not here", tok)
                if body.palette is not None:
                    self.error("palette is already set", tok)
                body.palette = self._parse_palette()
            elif word == "group":
                body.groups.append(self._parse_group())
            elif word == "on":
                self._parse_on_block(body)
            elif word == "when":
                body.links.append(self._parse_link())
            elif word == "create":
                body.directives.append(self._parse_create())
            elif word == "section" and allow_section:
                body.sections.append(self._parse_section())
            elif word == "section":
                self.error("sections belong in a playbook, not a strategy", tok)
            elif word == "use" and allow_use:
                body.uses.append(self._parse_use())
            elif word == "use":
                self.error("'use' belongs in a playbook, not a strategy", tok)
            elif word in ATTRIBUTES:
                body.moves.append(self._parse_prim())
            else:
                self.error(
                    f"unexpected {tok.describe()} -- expected a prim "
                    f"({', '.join(sorted(ATTRIBUTES))}), 'create', 'on', "
                    f"'when', 'group', 'layout', 'target' or 'palette'",
                    tok,
                )
            self._expect_stmt_end()

    def _parse_layout(self):
        self._expect_kw("layout")
        self._expect(":")
        name = self._expect_ident().lower()
        if name not in LAYOUTS:
            self.error(
                f"unknown layout {name!r} -- expected one of "
                f"{', '.join(sorted(LAYOUTS))}",
                self.peek(),
            )
        params = {}
        while self.peek().type == "IDENT":
            key = self.next().value.lower()
            val_tok = self.peek()
            if val_tok.type == "IDENT":
                params[key] = self.next().value
            elif val_tok.type == "NUMBER":
                params[key] = self.next().value
            elif val_tok.type == "STRING":
                params[key] = self.next().value
            else:
                self.error(
                    f"expected a value for layout parameter {key!r} "
                    f"but found {val_tok.describe()}",
                    val_tok,
                )
        return (name, params)

    def _parse_default_target(self):
        self._expect_kw("target")
        self._expect(":")
        gran = self._expect_ident().lower()
        if gran not in GRANULARITIES:
            self.error(
                f"unknown granularity {gran!r} -- expected one of "
                f"{', '.join(sorted(GRANULARITIES))}",
                self.peek(),
            )
        return "char" if gran == "chars" else gran

    def _parse_palette(self):
        self._expect_kw("palette")
        self._expect(":")
        items = []
        while True:
            tok = self.peek()
            if tok.type == "COLOR":
                items.append(self.next().value)
            elif tok.type == "IDENT":
                items.append(self.next().value)
            else:
                self.error(f"expected a color but found {tok.describe()}", tok)
            if not self._accept(","):
                break
        if len(items) == 1 and isinstance(items[0], str) and not items[0].startswith("#"):
            return {"name": items[0].lower()}
        colors = []
        for item in items:
            if isinstance(item, str) and item.startswith("#"):
                colors.append(item)
            elif isinstance(item, str) and item.lower() in NAMED_COLORS:
                colors.append(NAMED_COLORS[item.lower()])
            else:
                self.error(f"unknown color {item!r}", self.peek())
        return {"colors": colors}

    # -- targets and ranges ------------------------------------------

    def _parse_optional_index(self):
        if self._accept("["):
            n = int(self._expect_number().value)
            self._expect("]")
            return n
        if self.peek().type == "NUMBER":
            return int(self.next().value)
        return None

    def _parse_index(self):
        n = self._parse_optional_index()
        if n is None:
            self.error("expected an index, e.g. word[3]", self.peek())
        return n

    def _parse_bracket_or_bare_name(self):
        if self._accept("["):
            tok = self.peek()
            if tok.type in ("IDENT", "STRING"):
                name = self.next().value
            else:
                self.error(f"expected a name but found {tok.describe()}", tok)
            self._expect("]")
            return name
        return self._expect_name()

    def _parse_int_range(self):
        a = int(self._expect_number().value)
        self._expect("..")
        b = int(self._expect_number().value)
        if b < a:
            self.error(f"empty range {a}..{b} -- the end comes before the start")
        return (a, b)

    def parse_target(self):
        tok = self.peek()
        word = self._kw(tok)
        if word in ("chars", "characters"):
            self.next()
            rng = None
            if self.peek().type == "NUMBER":
                rng = self._parse_int_range()
            self._expect_kw("of")
            return ast.Target(kind="chars", of=self.parse_target(), range=rng)
        if word == "words":
            self.next()
            rng = None
            if self.peek().type == "NUMBER":
                rng = self._parse_int_range()
            self._expect_kw("of")
            return ast.Target(kind="words", of=self.parse_target(), range=rng)
        if word == "word":
            self.next()
            idx = self._parse_optional_index()
            line = None
            if self._accept_kw("of"):
                self._expect_kw("line")
                line = self._parse_index()
            return ast.Target(kind="word", index=idx, line=line)
        if word == "line":
            self.next()
            idx = self._parse_optional_index()
            if self._accept("."):
                self._expect_kw("word")
                widx = self._parse_optional_index()
                return ast.Target(kind="word", index=widx, line=idx)
            return ast.Target(kind="line", index=idx)
        if word == "lines":
            self.next()
            rng = self._parse_int_range()
            return ast.Target(kind="range", range=("lines", rng))
        if word == "group":
            self.next()
            return ast.Target(kind="group", name=self._parse_bracket_or_bare_name())
        if word == "spawned":
            self.next()
            return ast.Target(kind="spawned", name=self._parse_bracket_or_bare_name())
        if word in ("phrase", "block", "element", "section"):
            self.next()
            return ast.Target(kind=word, index=self._parse_optional_index())
        self.error(
            f"expected a target (word, line, chars, group, spawned, ...) "
            f"but found {tok.describe()}",
            tok,
        )

    def parse_lyric_range(self):
        word = self._kw(self.peek())
        if word == "lines":
            self.next()
            a, b = self._parse_int_range()
            return {"lines": [a, b]}
        if word == "line":
            self.next()
            n = self._parse_index()
            if self._is_kw(self.peek(), "words"):
                self.next()
                a, b = self._parse_int_range()
                return {"line": n, "words": [a, b]}
            return {"line": n}
        if word == "words":
            self.next()
            a, b = self._parse_int_range()
            self._expect_kw("of")
            self._expect_kw("line")
            n = self._parse_index()
            return {"line": n, "words": [a, b]}
        self.error(
            f"expected a lyric range (lines 1..4, line 9, line 9 words 2..5) "
            f"but found {self.peek().describe()}",
            self.peek(),
        )

    def _parse_time(self):
        tok = self._expect_number()
        if tok.unit in ("s", None):
            seconds = tok.value
        elif tok.unit == "ms":
            seconds = tok.value / 1000.0
        else:
            self.error(f"a time needs seconds (0s) or minutes:seconds (0:24), not {tok.unit}", tok)
        if self._accept(":"):
            minutes = seconds
            secs = self._expect_number().value
            return minutes * 60 + secs
        return seconds

    # -- prims ------------------------------------------------------

    def _parse_number_with_unit(self, expected_unit):
        tok = self._expect_number()
        if tok.unit is not None and tok.unit != expected_unit:
            self.error(
                f"expected a value in {expected_unit} but got "
                f"{tok.value}{tok.unit}",
                tok,
            )
        return ast.NumVal(value=tok.value, unit=expected_unit)

    def _parse_duration_number(self):
        tok = self._expect_number()
        if tok.unit == "s":
            return tok.value
        if tok.unit == "ms":
            return tok.value / 1000.0
        self.error(
            f"a duration needs a unit -- {tok.value}s or {tok.value}ms, "
            f"not a bare {tok.value}",
            tok,
        )

    def _parse_easing(self):
        tok = self.peek()
        if tok.type != "IDENT":
            self.error(f"expected an easing name but found {tok.describe()}", tok)
        name = self.next().value.lower().replace("-", "_")
        if name not in EASINGS:
            self.error(
                f"unknown easing {name!r} -- expected one of "
                f"{', '.join(sorted(EASINGS))} (hyphens work too: ease-out-back)",
                tok,
            )
        return name

    def _parse_offset(self):
        self._expect("(")
        x = self._parse_coord_number()
        self._expect(",")
        y = self._parse_coord_number()
        self._expect(")")
        return {"x": x, "y": y}

    def _parse_coord_number(self):
        """A coordinate: a number in px or %, defaulting to px."""
        tok = self._expect_number()
        if tok.unit is not None and tok.unit not in ("px", "%"):
            self.error(
                f"a coordinate needs px or %, not {tok.value}{tok.unit}",
                tok,
            )
        return ast.NumVal(value=tok.value, unit=tok.unit or "px")

    def _parse_color(self):
        tok = self.peek()
        if tok.type == "COLOR":
            return self.next().value
        if tok.type == "IDENT" and tok.value.lower() in NAMED_COLORS:
            return NAMED_COLORS[self.next().value.lower()]
        self.error(
            f"expected a color (#rrggbb or white, gold, green, pink, cyan, black) "
            f"but found {tok.describe()}",
            tok,
        )

    def _parse_range(self, expected_unit):
        frm = self._parse_number_with_unit(expected_unit)
        self._expect("->")
        to = self._parse_number_with_unit(expected_unit)
        return frm, to

    def _parse_value_spec(self, attr):
        if attr == "position":
            if self.peek().type == "(":
                self.next()
                x0 = self._parse_number_with_unit("px")
                self._expect(",")
                y0 = self._parse_number_with_unit("px")
                self._expect(")")
                self._expect("->")
                self._expect("(")
                x1 = self._parse_number_with_unit("px")
                self._expect(",")
                y1 = self._parse_number_with_unit("px")
                self._expect(")")
                return ast.PrimValue(
                    from_val={"x": x0, "y": y0}, to_val={"x": x1, "y": y1},
                    unit="px",
                )
            axes = {}
            while True:
                axis = self._kw(self.peek())
                if axis not in ("x", "y"):
                    self.error(
                        f"position needs x and/or y, e.g. 'x 0px -> 120px, "
                        f"y 180px -> 0px', but found {self.peek().describe()}",
                        self.peek(),
                    )
                self.next()
                frm, to = self._parse_range("px")
                axes[axis] = (frm, to)
                if (self.peek().type == ","
                        and self._kw(self.peek(1)) in ("x", "y")):
                    self.next()
                    continue
                break
            return ast.PrimValue(
                from_val={a: v[0] for a, v in axes.items()},
                to_val={a: v[1] for a, v in axes.items()},
                unit="px",
            )
        if attr == "scale":
            if self._kw(self.peek()) in ("x", "y"):
                axes = {}
                while True:
                    axis = self._kw(self.peek())
                    if axis not in ("x", "y"):
                        self.error(
                            f"scale needs x and/or y, but found {self.peek().describe()}",
                            self.peek(),
                        )
                    self.next()
                    frm, to = self._parse_range("ratio")
                    axes[axis] = (frm, to)
                    if (self.peek().type == ","
                            and self._kw(self.peek(1)) in ("x", "y")):
                        self.next()
                        continue
                    break
                return ast.PrimValue(
                    from_val={a: v[0] for a, v in axes.items()},
                    to_val={a: v[1] for a, v in axes.items()},
                    unit="ratio",
                )
            frm, to = self._parse_range("ratio")
            return ast.PrimValue(from_val=frm, to_val=to, unit="ratio")
        if attr == "rotation":
            pivot = None
            if self._is_kw(self.peek(), "pivot"):
                self.next()
                self._expect("(")
                px = self._parse_coord_number()
                self._expect(",")
                py = self._parse_coord_number()
                self._expect(")")
                pivot = {"x": px, "y": py}
                self._expect(",")
            frm, to = self._parse_range("deg")
            return ast.PrimValue(from_val=frm, to_val=to, unit="deg", pivot=pivot)
        if attr in ("opacity",):
            frm, to = self._parse_range("ratio")
            return ast.PrimValue(from_val=frm, to_val=to, unit="ratio")
        if attr in ("blur", "tracking"):
            frm, to = self._parse_range("px")
            return ast.PrimValue(from_val=frm, to_val=to, unit="px")
        if attr == "kerning":
            pair = None
            if self._is_kw(self.peek(), "pair"):
                self.next()
                pair = self._expect_string()
                self._expect(",")
            frm, to = self._parse_range("px")
            return ast.PrimValue(from_val=frm, to_val=to, unit="px", pair=pair)
        if attr == "skew":
            frm, to = self._parse_range("deg")
            return ast.PrimValue(from_val=frm, to_val=to, unit="deg")
        if attr == "color":
            frm = self._parse_color()
            self._expect("->")
            to = self._parse_color()
            return ast.PrimValue(from_val=frm, to_val=to, unit="color")
        if attr == "content":
            if self._is_kw(self.peek(), "replace"):
                self.next()
                find_tok = self.peek()
                if find_tok.type == "STRING":
                    find, kind = self.next().value, "string"
                elif find_tok.type == "REGEX":
                    find, kind = self.next().value, "regex"
                else:
                    self.error(
                        f"replace needs a string or a /regex/ to find, "
                        f"but found {find_tok.describe()}",
                        find_tok,
                    )
                self._expect_kw("with")
                repl = self._expect_string()
                morph = None
                if self._accept_kw("morph"):
                    if self._kw(self.peek()) in ("chars", "characters"):
                        self.next()
                    morph = "chars"
                return ast.PrimValue(replacement={
                    "find": find, "find_kind": kind,
                    "replace": repl, "morph": morph,
                })
            if self._is_kw(self.peek(), "swap"):
                self.next()
                self._expect_kw("to")
                if self._is_kw(self.peek(), "asset"):
                    self.next()
                    name = self._expect_name()
                    return ast.PrimValue(swap={"asset": name})
                return ast.PrimValue(swap={"to": self._expect_string()})
            self.error(
                "content needs 'replace \"old\" with \"new\"' or "
                "'swap to \"text\"' / 'swap to asset name'",
                self.peek(),
            )
        self.error(f"unknown attribute {attr!r}", self.peek())

    def _parse_prim(self):
        start = self.peek()
        attr = self.next().value.lower()
        prim = ast.Prim(attribute=attr, line=start.line)
        # target-first form:  skew chars of word[2], -12deg -> 0deg, ...
        # colon form:          skew: -12deg -> 0deg, ... on chars of word[2]
        if self._accept(":"):
            pass
        elif self._kw(self.peek()) in TARGET_STARTERS:
            prim.target = self.parse_target()
            if self._accept(","):
                pass
            elif self._accept(":"):
                pass
            else:
                self.error(
                    f"after the target, expected ',' or ':' but found "
                    f"{self.peek().describe()}",
                    self.peek(),
                )
        else:
            self.error(
                f"after {attr!r} expected ':' or a target (e.g. 'chars of "
                f"word[3]'), but found {self.peek().describe()}",
                self.peek(),
            )
        prim.value = self._parse_value_spec(attr)
        while self._accept(","):
            tok = self.peek()
            if tok.type == "NUMBER":
                prim.duration_value = self._parse_duration_number()
                prim.duration_mode = "fixed"
                if self._kw(self.peek()) in ("fixed", "stretch"):
                    prim.duration_mode = self.next().value.lower()
            elif self._is_kw(tok, "over"):
                self.next()
                if self._kw(self.peek()) in ("fixed", "stretch"):
                    prim.duration_mode = self.next().value.lower()
                else:
                    prim.duration_value = self._parse_duration_number()
                    prim.duration_mode = "fixed"
                    if self._kw(self.peek()) in ("fixed", "stretch"):
                        prim.duration_mode = self.next().value.lower()
            elif self._is_kw(tok, "ease") or self._is_kw(tok, "easing"):
                self.next()
                prim.easing = self._parse_easing()
            elif tok.type == "IDENT" and tok.value.lower().replace("-", "_") in EASINGS:
                prim.easing = self._parse_easing()
            elif tok.type == "IDENT" and tok.value.lower().startswith("ease"):
                # looks like an easing but isn't one -- say so plainly
                prim.easing = self._parse_easing()
            elif self._is_kw(tok, "hold"):
                self.next()
                prim.hold = self._parse_duration_number()
            elif self._is_kw(tok, "stagger"):
                self.next()
                stag = self._expect_number()
                if stag.unit == "%":
                    prim.stagger = stag.value / 100.0
                elif stag.unit is None:
                    prim.stagger = stag.value
                else:
                    self.error(
                        f"stagger is a fraction of the window (0..1) or a "
                        f"percentage, not {stag.value}{stag.unit}",
                        stag,
                    )
                if not 0.0 <= prim.stagger <= 1.0:
                    self.error(
                        f"stagger must be between 0 and 1 (a fraction of "
                        f"the window), not {prim.stagger}",
                        stag,
                    )
            elif self._is_kw(tok, "on"):
                self.next()
                prim.target = self.parse_target()
            elif self._is_kw(tok, "offset"):
                self.next()
                prim.offset = self._parse_offset()
            elif self._is_kw(tok, "pair"):
                self.next()
                if prim.value is None:
                    prim.value = ast.PrimValue()
                prim.value.pair = self._expect_string()
            elif self._is_kw(tok, "fixed"):
                self.next()
                self.error(
                    "a fixed duration needs a value, e.g. '0.35s fixed'",
                    tok,
                )
            elif self._is_kw(tok, "stretch"):
                self.next()
                prim.duration_mode = "stretch"
                prim.duration_value = None
            else:
                self.error(
                    f"unexpected clause {tok.describe()} -- expected a "
                    f"duration (0.35s fixed), 'stretch', an easing, 'hold', "
                    f"'stagger', 'on ...' or 'offset (...)'",
                    tok,
                )
        return prim

    # -- on blocks, links, create, use, section, group ---------------

    def _parse_on_block(self, body):
        self._expect_kw("on")
        target = self.parse_target()
        self._expect("{")
        inner = self._parse_body(allow_section=False, allow_use=False, allow_meta=False)
        self._expect("}")
        for prim in inner.moves:
            if prim.target is None:
                prim.target = target
        body.moves.extend(inner.moves)
        body.directives.extend(inner.directives)
        body.links.extend(inner.links)
        body.groups.extend(inner.groups)

    def _parse_link(self):
        start = self.peek()
        self._expect_kw("when")
        target = self.parse_target()
        event_tok = self.peek()
        if not (event_tok.type == "IDENT" and event_tok.value.lower() in EVENTS):
            self.error(
                f"expected an event (lands, starts, ends) but found "
                f"{event_tok.describe()}",
                event_tok,
            )
        event = self.next().value.lower()
        self._expect_kw("then")
        if self._is_kw(self.peek(), "create"):
            action = self._parse_create()
        elif self._kw(self.peek()) in ATTRIBUTES:
            action = self._parse_prim()
        else:
            self.error(
                f"after 'then' expected a prim or a create directive but "
                f"found {self.peek().describe()}",
                self.peek(),
            )
        return ast.Link(trigger_target=target, event=event, action=action, line=start.line)

    def _parse_create(self):
        start = self.peek()
        self._expect_kw("create")
        name = self._expect_ident()
        unit_kind = "text"
        content = name
        anchor = None
        place = None
        offset = None
        # defaults (documented in the spec): a 0.3s emission window and a
        # 1.0s lifetime when the author doesn't say otherwise
        duration_value = 0.3
        duration_mode = "fixed"
        lifetime = 1.0
        while True:
            tok = self.peek()
            if self._is_kw(tok, "as"):
                self.next()
                kind = self._expect_ident().lower()
                if kind not in UNIT_KINDS:
                    self.error(
                        f"create can spawn text, svg or formula, not {kind!r}",
                        tok,
                    )
                unit_kind = kind
                content = self._expect_string()
            elif self._is_kw(tok, "at"):
                self.next()
                anchor = self.parse_target()
                if self._kw(self.peek()) in PLACES:
                    place = self.next().value.lower()
                if self._is_kw(self.peek(), "offset"):
                    self.next()
                    offset = self._parse_offset()
            elif self._is_kw(tok, "duration"):
                self.next()
                duration_value = self._parse_duration_number()
                duration_mode = "fixed"
                if self._kw(self.peek()) in ("fixed", "stretch"):
                    duration_mode = self.next().value.lower()
            elif self._is_kw(tok, "lifetime"):
                self.next()
                lifetime = self._parse_duration_number()
            elif tok.type == ",":
                self.next()
                continue
            elif tok.type in ("{", "NEWLINE", "}", "EOF"):
                break
            else:
                self.error(
                    f"unexpected {tok.describe()} in a create directive -- "
                    f"expected 'as text/svg/formula ...', 'at ...', "
                    f"'duration ...', 'lifetime ...' or '{ ... }'",
                    tok,
                )
        moves = []
        if self.peek().type == "{":
            self.next()
            inner = self._parse_body(allow_section=False, allow_use=False, allow_meta=False)
            if inner.directives:
                self.error(
                    "create directives can't nest -- put the inner create "
                    "in its own 'when ... then create ...' link",
                    self.peek(),
                )
            moves = inner.moves
            self._expect("}")
        return ast.Create(
            name=name, unit_kind=unit_kind, content=content,
            anchor=anchor, place=place, offset=offset,
            duration_value=duration_value, duration_mode=duration_mode,
            lifetime=lifetime, moves=moves, line=start.line,
        )

    def _parse_use(self):
        self._expect_kw("use")
        name = self._expect_string()
        version = None
        if self._accept("@"):
            if self._is_kw(self.peek(), "version"):
                self.next()
                version = int(self._expect_number().value)
            else:
                tok = self._expect_ident()
                m = re.fullmatch(r"v(\d+)", tok, re.IGNORECASE)
                if not m:
                    self.error(
                        f"expected a version like @ v2 but found @{tok}",
                        self.peek(),
                    )
                version = int(m.group(1))
        target = None
        if self._is_kw(self.peek(), "on"):
            self.next()
            target = self.parse_target()
        return ast.Use(strategy=name, version=version, target=target)

    def _parse_section(self):
        self._expect_kw("section")
        name = self._expect_name()
        self._expect(",")
        rng = self.parse_lyric_range()
        time = None
        if self._accept(","):
            self._expect_kw("from")
            start = self._parse_time()
            self._expect_kw("to")
            end = self._parse_time()
            time = (start, end)
        self._expect("{")
        body = self._parse_body(allow_section=False, allow_use=True, allow_meta=False)
        self._expect("}")
        return ast.Section(
            name=name, range=rng, time=time, uses=body.uses,
            moves=body.moves, directives=body.directives, links=body.links,
        )

    def _parse_group(self):
        self._expect_kw("group")
        name = self._expect_ident()
        self._expect("=")
        ranges = [self.parse_lyric_range()]
        while self._accept(","):
            ranges.append(self.parse_lyric_range())
        return ast.GroupDecl(name=name, ranges=ranges)
