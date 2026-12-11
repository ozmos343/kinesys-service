"""Recursive descent parser for the kinetic typography DSL (v0.2).

One grammar, two dialects: a file is either a ``strategy`` or a
``playbook``. The playbook dialect is the strategy dialect plus song
orchestration (``playbook`` / ``section`` / ``use``); inside a section
you can call a strategy by name or write prims and directives inline.

v0.2 adds: named prims (``prim "drop" = ...``), namespaces
(``@system/name``, ``@handle/name``, workspace-first unqualified),
time-only sections, the ``build`` directive, condition links
(``when word[3].opacity >= 0.5 then ...``), syntactic sugar for
system treatments (a bare ``rgb-split`` line), and ``use`` inside
strategies (a strategy can layer system/other strategies on).

Statements are newline-terminated; blocks use ``{ ... }``.
"""

import re
from fractions import Fraction

from . import ast_nodes as ast
from .errors import DSLError
from .lexer import tokenize
from .system_library import system_names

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
# wordy aliases for attribute names, so the spec's own examples
# compile: `rotate: ...` means the rotation prim.
ALIASES = {"rotate": "rotation"}
BUILD_SHAPES = {"square", "grid", "arc", "row", "column"}
BUILD_PERSISTS = {"section", "song", "phrase"}
# units a condition on an attribute may be written in (None = bare number)
_CONDITION_UNITS = {
    "position": {"px"}, "scale": {None, "%"}, "rotation": {"deg"},
    "opacity": {None, "%"}, "blur": {"px"}, "tracking": {"px"},
    "kerning": {"px"}, "skew": {"deg"},
}


def parse_source(source, filename="<string>", namespaces=None):
    """Parse DSL text into a Strategy or Playbook AST node.

    ``namespaces`` is an optional registry for @handle/ references:
    {handle: {strategy, ...}}. When given, a @handle/name reference
    is checked against it; when omitted, @handle/ references are
    recorded as-is and resolved by the service layer.
    """
    return Parser(tokenize(source, filename), filename, namespaces).parse()


class Parser:
    """Recursive-descent parser for the kinetic DSL.

    One file is either a strategy or a playbook. namespaces, when
    given, maps a handle to its strategy names so @handle/ references
    can be checked at parse time.
    """
    def __init__(self, tokens, filename="<string>", namespaces=None):
        """tokens from lexer.tokenize; filename labels errors;
        namespaces optionally enables @handle/ checking (copied, so the
        caller's sets are never mutated).
        """
        self.tokens = tokens
        self.pos = 0
        self.filename = filename
        if namespaces is not None:
            self.namespaces = {k: set(v) for k, v in namespaces.items()}
        else:
            self.namespaces = None

    # -- token stream -------------------------------------------------

    def peek(self, offset=0):
        """Token at pos+offset without consuming it; clamps at EOF."""
        i = min(self.pos + offset, len(self.tokens) - 1)
        return self.tokens[i]

    def next(self):
        """Consume and return the current token; EOF is never consumed past."""
        tok = self.tokens[self.pos]
        if tok.type != "EOF":
            self.pos += 1
        return tok

    def error(self, message, tok=None):
        """Raise DSLError at tok (default: current token) with message."""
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
        """Parse the whole file: a Strategy or Playbook AST node.

        Trailing content after the top-level block is an error, so a
        second playbook in one file cannot be silently ignored.
        """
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
        body = self._parse_body(allow_section=False, allow_use=True)
        self._expect("}")
        return ast.Strategy(
            name=name, version=version,
            layout=body.layout, default_target=body.default_target,
            palette=body.palette, groups=body.groups,
            moves=body.moves, directives=body.directives, links=body.links,
            uses=body.uses,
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
        # v0.2: a playbook never sets layout/target/palette (those
        # belong to strategies) -- allow_meta=False so a stray one
        # errors instead of being silently dropped, as in v0.1.
        # (0.9.5) a playbook may declare a voices block (voice to
        # color), which its sections name with `, voice <name>`.
        # (0.9.8) a playbook may declare its output size with
        # `output 1280 x 720 [, 24 fps]`; a section may declare a
        # `background ...` layer (footage under the type).
        body = self._parse_body(allow_section=True, allow_use=True,
                                allow_meta=False, allow_voices=True,
                                allow_output=True)
        self._expect("}")
        # (0.9.5) every section voice must be declared in the voices
        # block -- an undeclared voice is a compile error, located
        # at the voice name on the section header.
        for s in body.sections:
            if s.voice is not None and s.voice not in body.voices:
                raise DSLError(
                    f'section "{s.name}" uses voice "{s.voice}", which '
                    f"is not declared in the voices block",
                    self.filename, s.voice_line, s.voice_col,
                )
        return ast.Playbook(
            name=name, song=song, groups=body.groups,
            sections=body.sections, uses=body.uses,
            moves=body.moves, directives=body.directives, links=body.links,
            voices=body.voices, output=body.output,
        )

    # -- bodies -------------------------------------------------------

    def _parse_body(self, allow_section, allow_use, allow_meta=True,
                    allow_group=True, allow_phrase=False,
                    allow_voices=False, allow_background=False,
                    allow_output=False):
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
            elif word == "voices":
                # (0.9.5) playbook-level voice to color binding:
                # `voices { dj: #00ff66, oz: #ff00c8 }`. sections name
                # a voice with `, voice <name>` on the header.
                if not allow_voices:
                    self.error("voices belong in a playbook, not here", tok)
                if body.voices:
                    self.error("voices is already set", tok)
                body.voices = self._parse_voices()
            elif word == "background":
                # (0.9.8) section-level background layer: footage
                # (or a generative animation) under the type.
                if not allow_background:
                    self.error(
                        "background belongs in a section, not here",
                        tok,
                    )
                if body.background is not None:
                    self.error("background is already set", tok)
                body.background = self._parse_background()
            elif word == "output":
                # (0.9.8) playbook-level output size:
                # `output 1280 x 720 [, 24 fps]`.
                if not allow_output:
                    self.error(
                        "output belongs at the top of a playbook, "
                        "not here",
                        tok,
                    )
                if body.output is not None:
                    self.error("output is already set", tok)
                body.output = self._parse_output()
            elif word == "group":
                if not allow_group:
                    self.error(
                        "groups are declared at the playbook or strategy "
                        "level, not inside a section, a create, or a build",
                        tok,
                    )
                body.groups.append(self._parse_group())
            elif word == "phrase":
                # (0.9.3) `phrase per line` — a section-level directive:
                # each lyric line in the section is its own phrase, so
                # line elements exit at their own line's end instead of
                # piling up until the phrase end. Only in a section.
                if not allow_phrase:
                    self.error(
                        "phrase per line belongs in a section, not here",
                        tok,
                    )
                if body.phrase_per_line:
                    self.error("phrase per line is already set", tok)
                self.next()  # consume 'phrase'
                self._expect_kw("per")
                self._expect_kw("line")
                body.phrase_per_line = True
            elif word == "on":
                self._parse_on_block(body, allow_group=allow_group)
            elif word == "when":
                body.links.append(self._parse_link())
            elif word == "create":
                body.directives.append(self._parse_create())
            elif word == "build":
                body.directives.append(self._parse_build())
            elif word == "prim":
                body.moves.append(self._parse_named_prim())
            elif word == "section" and allow_section:
                body.sections.append(self._parse_section())
            elif word == "section":
                self.error("sections belong in a playbook, not a strategy", tok)
            elif word == "use":
                if allow_use:
                    body.uses.append(self._parse_use())
                else:
                    self.error(
                        "'use' can't appear here -- it belongs at the top "
                        "of a strategy, a playbook, or a section",
                        tok,
                    )
            elif (word in ATTRIBUTES or word in ALIASES):
                body.moves.append(self._parse_prim())
            elif word in system_names() or word.replace("-", " ") in system_names():
                # v0.2 sugar: a bare system-treatment name applies it,
                # e.g. `rgb-split` means `use "@system/rgb-split"`.
                if not allow_use:
                    self.error(
                        "a system treatment can't appear here -- use it at "
                        "the top of a strategy, a playbook, or a section, "
                        "or as `rgb-split on word[3]`",
                        tok,
                    )
                body.uses.append(self._parse_sugar())
            else:
                self.error(
                    f"unexpected {tok.describe()} -- expected a prim "
                    f"({', '.join(sorted(ATTRIBUTES))}), 'prim \"name\" = ...', "
                    f"'create', 'build', 'on', 'when', 'group', 'layout', "
                    f"'phrase per line', 'target', 'palette', 'voices', "
                    f"'background' or 'output' (or a system treatment: "
                    f"{', '.join(sorted(system_names()))})",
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

    def _parse_voices(self):
        # (0.9.5) `voices { dj: #00ff66, oz: #ff00c8 }` -- a
        # playbook-level voice to color binding. entries are
        # `name: color`, separated by commas or newlines. colors are
        # #hex or a named color (white/black/gold/green/pink/cyan).
        self._expect_kw("voices")
        self._expect("{")
        voices = {}
        while True:
            self._skip_newlines()
            tok = self.peek()
            if tok.type == "}":
                self.next()
                break
            if tok.type == "EOF":
                self.error("unterminated voices block", tok)
            name_tok = tok
            name = self._expect_ident()
            self._expect(":")
            ctok = self.peek()
            if ctok.type == "COLOR":
                color = self.next().value
            elif ctok.type == "IDENT" and ctok.value.lower() in NAMED_COLORS:
                color = NAMED_COLORS[self.next().value.lower()]
            else:
                self.error(f"expected a color but found {ctok.describe()}", ctok)
            if name in voices:
                self.error(f"voice {name!r} is declared twice", name_tok)
            voices[name] = color
            self._skip_newlines()
            self._accept(",")
        if not voices:
            self.error("voices block declares no voices", tok)
        return voices

    def _parse_voice_clause(self):
        # `, voice <name>` on a section header, after the range/time.
        # returns (name, line, col) of the voice name.
        self._expect_kw("voice")
        tok = self.peek()
        name = self._expect_ident()
        return name, tok.line, tok.col

    def _check_asset_name(self, name, tok):
        # (0.9.8) a job asset is named by its bare filename: no
        # directories, no parent references, no absolute paths. the
        # playbook never carries a path — the renderer resolves the
        # name against the job's assets directory, so a playbook
        # written on one machine renders on the box unchanged.
        if not name or name in (".", "..") or "/" in name \
                or "\\" in name or name.startswith("."):
            self.error(
                f"an asset is named by its bare filename, not a path "
                f"-- got {name!r}",
                tok,
            )

    def _parse_dim(self, tok):
        # (0.9.8) `dim <fraction>`: how much to darken the
        # background so the type stays legible. a bare rational
        # (0.35, 1/3) or a percentage (35%) — 0 means no dimming,
        # 1 means black. outside 0..1 is an error, not a clamp.
        if tok.unit is not None and tok.unit != "%":
            self.error(
                "a dim is a bare number (0.35, 1/3, 35%), not a "
                f"duration -- got {tok.value}{tok.unit}",
                tok,
            )
        if getattr(tok, "fraction", None) is not None:
            frac = tok.fraction
        elif tok.unit == "%":
            frac = Fraction(str(tok.value)) / 100
        else:
            frac = Fraction(str(tok.value))
        if frac < 0 or frac > 1:
            shown = (f"{frac.numerator}/{frac.denominator}"
                     if frac.denominator != 1 else str(frac.numerator))
            self.error(
                "a dim must be between 0 and 1 (0.35 darkens the "
                f"background by about a third), not {shown}",
                tok,
            )
        return float(frac)

    def _parse_int_clause(self, word, minimum, what):
        # an integer clause value: `seed 7`, `group 3`. must be a
        # whole number at or above `minimum`.
        tok = self._expect_number()
        if tok.unit is not None:
            self.error(f"a {word} is a bare integer, not "
                       f"{tok.value}{tok.unit}", tok)
        if tok.value != int(tok.value) or tok.value < minimum:
            self.error(
                f"a {word} must be a whole number at least {minimum} "
                f"-- got {tok.value:g}",
                tok,
            )
        return int(tok.value)

    def _parse_background(self):
        # (0.9.8) a section's background layer, one per section:
        #   background footage "file.mp4" [, dim 0.3]
        #   background sample "file.mp4", seed 7
        #       [, hold 0.5s] [, group 3] [, dim 0.3]
        #   background clip "file.mp4", from 1:12.5 to 1:18 [, dim 0.3]
        #   background animation "plasma" [, dim 0.3]
        # footage plays in full, synced to the section, looping when
        # the section outlasts it. sample shows seeded random frames
        # (or groups of frames), each held `hold` seconds, with a
        # glitchy transmission-style transition at every change.
        # clip plays one time-range of the source, looping. the
        # asset is a job asset by bare filename (see
        # _check_asset_name); an animation names a generative source
        # the renderer resolves through its animation registry.
        self._expect_kw("background")
        kind_tok = self.peek()
        kind = self._expect_ident().lower()
        if kind not in ("footage", "sample", "clip", "animation"):
            self.error(
                f"unknown background kind {kind!r} -- expected "
                "footage, sample, clip or animation",
                kind_tok,
            )
        name_tok = self.peek()
        name = self._expect_string()
        bg = ast.Background(kind=kind, line=name_tok.line)
        if kind == "animation":
            bg.source = name
        else:
            self._check_asset_name(name, name_tok)
            bg.asset = name
        while self._accept(","):
            ctok = self.peek()
            word = self._kw(ctok)
            if word == "seed":
                if kind != "sample":
                    self.error(
                        f"seed belongs on a sample background, not "
                        f"{kind}",
                        ctok,
                    )
                self.next()
                bg.seed = self._parse_int_clause("seed", 0, "seed")
            elif word == "hold":
                if kind != "sample":
                    self.error(
                        f"hold belongs on a sample background, not "
                        f"{kind}",
                        ctok,
                    )
                self.next()
                bg.hold = self._parse_duration_number()
            elif word == "group":
                if kind != "sample":
                    self.error(
                        f"group belongs on a sample background, not "
                        f"{kind}",
                        ctok,
                    )
                self.next()
                bg.group = self._parse_int_clause("group", 1, "group")
            elif word == "from":
                if kind != "clip":
                    self.error(
                        f"from ... to ... belongs on a clip "
                        f"background, not {kind}",
                        ctok,
                    )
                self.next()
                bg.start = self._parse_time()
                self._expect_kw("to")
                bg.end = self._parse_time()
            elif word == "dim":
                self.next()
                bg.dim = self._parse_dim(self._expect_number())
            else:
                self.error(
                    f"unknown background clause {ctok.describe()} -- "
                    "expected seed, hold, group, from ... to ... or "
                    "dim",
                    ctok,
                )
        if kind == "sample" and bg.seed is None:
            self.error(
                "a sample background needs a seed -- the same seed "
                "renders the same frames, so a render without one "
                "would not be reproducible",
                kind_tok,
            )
        if kind == "clip" and bg.start is None:
            self.error(
                "a clip background needs a time range -- "
                "'from 1:12.5 to 1:18'",
                kind_tok,
            )
        if kind == "clip" and bg.end <= bg.start:
            self.error(
                f"a clip background's end ({bg.end}s) comes before "
                f"its start ({bg.start}s)",
                kind_tok,
            )
        if bg.hold is not None and bg.hold <= 0:
            self.error("a sample hold must be over 0s", kind_tok)
        return bg

    def _parse_output(self):
        # (0.9.8) `output 1280 x 720 [, 24 fps]` — the rendered
        # video's size (and frame rate), at the top of a playbook.
        # without it the renderer keeps its 1024x1024 @ 24fps
        # default. the framing follows the source: a 16:9 source
        # wants a 16:9 output, so the background fills the frame
        # with no bars. sizes are whole pixels, 64..4096; fps is
        # 1..60.
        self._expect_kw("output")
        w_tok = self._expect_number()
        width = self._check_output_dim(w_tok, "width")
        x_tok = self.peek()
        if not (x_tok.type == "IDENT" and x_tok.value.lower() == "x"):
            self.error(
                f"expected 'x' between the output width and height "
                f"but found {x_tok.describe()}",
                x_tok,
            )
        self.next()
        h_tok = self._expect_number()
        height = self._check_output_dim(h_tok, "height")
        fps = 24
        if self._accept(","):
            f_tok = self._expect_number()
            fps = self._check_output_dim(f_tok, "fps", lo=1, hi=60)
            self._expect_kw("fps")
        return {"width": width, "height": height, "fps": fps}

    def _check_output_dim(self, tok, what, lo=64, hi=4096):
        if tok.unit is not None:
            self.error(
                f"the output {what} is a bare number of pixels, not "
                f"{tok.value}{tok.unit}",
                tok,
            )
        if tok.value != int(tok.value) or not lo <= tok.value <= hi:
            self.error(
                f"the output {what} must be a whole number from {lo} "
                f"to {hi} -- got {tok.value:g}",
                tok,
            )
        return int(tok.value)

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
        """Parse a prim target (word/line/chars/words/group/range/...).

        Public because target grammar is reused by several productions.
        """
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
        """Parse a lyric range (lines a..b / line n / words a..b of
        line n) into the dict shape sections and groups carry.
        """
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

    def _parse_stretch_fraction(self, tok):
        """A stretch fraction: the NUMBER token after `stretch`.

        A bare rational — `1/2`, `0.5`, `50%` — naming a fraction of
        the element's window. The valid range is over 0 and at most 1:
        `stretch 1` is the full window (the same as plain `stretch`),
        and anything 0, negative, or over 1 is an error, not a silent
        clamp — a fraction over the window is not a fraction of it.
        A unit other than % is an error: a fraction is not a duration.
        """
        if tok.unit is not None and tok.unit != "%":
            self.error(
                "a stretch fraction is a bare number (1/2, 0.5, 50%), "
                f"not a duration -- got {tok.value}{tok.unit}",
                tok,
            )
        if getattr(tok, "fraction", None) is not None:
            frac = tok.fraction
        elif tok.unit == "%":
            frac = Fraction(str(tok.value)) / 100
        else:
            frac = Fraction(str(tok.value))
        shown = (
            f"{frac.numerator}/{frac.denominator}"
            if frac.denominator != 1 else str(frac.numerator)
        )
        if frac <= 0 or frac > 1:
            self.error(
                "a stretch fraction must be over 0 and at most 1 "
                f"(half the window is 'stretch 1/2'), not {shown}",
                tok,
            )
        return frac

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
        attr = ALIASES.get(attr, attr)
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
                prim.duration_fraction = None
                if self._kw(self.peek()) in ("fixed", "stretch"):
                    prim.duration_mode = self.next().value.lower()
            elif self._is_kw(tok, "over"):
                self.next()
                if self._kw(self.peek()) in ("fixed", "stretch"):
                    prim.duration_mode = self.next().value.lower()
                    if prim.duration_mode == "stretch" \
                            and self.peek().type == "NUMBER":
                        prim.duration_fraction = \
                            self._parse_stretch_fraction(self.next())
                    else:
                        prim.duration_fraction = None
                else:
                    prim.duration_value = self._parse_duration_number()
                    prim.duration_mode = "fixed"
                    prim.duration_fraction = None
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
                # 0.8.5: `stretch 1/2` — a fraction of the window.
                # a NUMBER directly after `stretch` (no comma) can
                # only be the fraction; the next clause starts with
                # a comma.
                if self.peek().type == "NUMBER":
                    prim.duration_fraction = \
                        self._parse_stretch_fraction(self.next())
                else:
                    prim.duration_fraction = None
            else:
                self.error(
                    f"unexpected clause {tok.describe()} -- expected a "
                    f"duration (0.35s fixed), 'stretch', an easing, 'hold', "
                    f"'stagger', 'on ...' or 'offset (...)'",
                    tok,
                )
        return prim

    # -- on blocks, links, create, use, section, group ---------------

    def _parse_on_block(self, body, allow_group=True):
        self._expect_kw("on")
        target = self.parse_target()
        self._expect("{")
        inner = self._parse_body(allow_section=False, allow_use=False,
                                 allow_meta=False, allow_group=allow_group)
        self._expect("}")
        for prim in inner.moves:
            if prim.target is None:
                prim.target = target
        body.moves.extend(inner.moves)
        body.directives.extend(inner.directives)
        body.links.extend(inner.links)
        body.groups.extend(inner.groups)

    def _parse_named_prim(self):
        # v0.2: prim "drop" = rotation: pivot (50%, -120%), -38deg -> 0deg, ...
        # the name is how links refer to this prim: when "drop" lands then ...
        self._expect_kw("prim")
        name = self._expect_string()
        self._expect("=")
        prim = self._parse_prim()
        prim.name = name
        return prim

    def _parse_link(self):
        start = self.peek()
        self._expect_kw("when")
        trigger_name = None
        trigger_target = None
        if self.peek().type == "STRING":
            # v0.2: a link can aim at a named prim or a named strategy
            # invocation: when "drop" lands then ...
            trigger_name = self.next().value
        else:
            trigger_target = self.parse_target()
        condition = None
        event = None
        tok = self.peek()
        if tok.type == ".":
            # v0.2: a condition on a unit's property:
            # when word[3].opacity >= 0.5 then rotate ...
            self.next()
            attr = self._expect_ident().lower()
            attr = ALIASES.get(attr, attr)
            if attr not in ATTRIBUTES:
                self.error(
                    f"a condition needs one of the prim attributes "
                    f"({', '.join(sorted(ATTRIBUTES))}), not {attr!r}",
                    tok,
                )
            if attr in ("color", "content"):
                self.error(
                    f"a condition on {attr} isn't a number -- conditions "
                    f"compare numeric attributes (opacity, scale, rotation, "
                    f"...) or use 'is visible' / 'is hidden'",
                    tok,
                )
            op_tok = self.peek()
            op = None
            for cand in (">=", "<=", "==", "!=", ">", "<"):
                if op_tok.type == cand or op_tok.value == cand:
                    op = cand
                    self.next()
                    break
            if op is None:
                self.error(
                    f"expected a comparison (>=, <=, >, <, ==, !=) but "
                    f"found {op_tok.describe()}",
                    op_tok,
                )
            val_tok = self._expect_number()
            allowed = _CONDITION_UNITS[attr]
            if val_tok.unit is not None and val_tok.unit not in allowed:
                want = "a bare number" if None in allowed else ", ".join(
                    sorted(u for u in allowed if u is not None))
                self.error(
                    f"a condition on {attr} is {want}, not "
                    f"{val_tok.value}{val_tok.unit}",
                    val_tok,
                )
            condition = {
                "attribute": attr, "operator": op, "value": val_tok.value,
            }
            if val_tok.unit is not None:
                condition["unit"] = val_tok.unit
        elif self._is_kw(tok, "is"):
            # when word[3] is visible then ...
            self.next()
            state = self._expect_ident().lower()
            if state not in ("visible", "hidden"):
                self.error(
                    f"expected 'visible' or 'hidden' after 'is' but found "
                    f"{state!r}",
                    self.peek(),
                )
            condition = {"state": state}
        elif tok.type == "IDENT" and tok.value.lower() in EVENTS:
            event = self.next().value.lower()
        else:
            self.error(
                f"expected an event (lands, starts, ends), a condition "
                f"(.opacity >= 0.5) or 'is visible' but found {tok.describe()}",
                tok,
            )
        self._expect_kw("then")
        if self._is_kw(self.peek(), "create"):
            action = self._parse_create()
        elif self._kw(self.peek()) in ATTRIBUTES or self._kw(self.peek()) in ALIASES:
            action = self._parse_prim()
        else:
            self.error(
                f"after 'then' expected a prim or a create directive but "
                f"found {self.peek().describe()}",
                self.peek(),
            )
        return ast.Link(
            trigger_target=trigger_target, trigger_name=trigger_name,
            event=event, condition=condition, action=action, line=start.line,
        )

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
            inner = self._parse_body(allow_section=False, allow_use=False,
                                     allow_meta=False, allow_group=False)
            if inner.directives:
                self.error(
                    "directives can't nest inside a create -- put the inner "
                    "create or build in its own 'when ... then ...' link",
                    self.peek(),
                )
            if inner.links:
                self.error(
                    "links can't live inside a create -- put the link at "
                    "the top of the strategy, playbook, or section",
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

    def _parse_build(self):
        # v0.2: the build directive. build is a composite (translate +
        # slot layout + persistence), not a prim, so it gets its own
        # syntax: build <what> as <shape>, persist <scope> { prims... }
        # the prims in the block ride along on each brick as it lands.
        start = self.peek()
        self._expect_kw("build")
        if self._kw(self.peek()) in ("lines", "line", "words"):
            target = self.parse_lyric_range()
        elif self._is_kw(self.peek(), "group"):
            self.next()
            target = ast.Target(
                kind="group", name=self._parse_bracket_or_bare_name(),
            )
        else:
            target = self.parse_target()
        shape = "square"
        if self._is_kw(self.peek(), "as"):
            self.next()
            shape = self._expect_ident().lower()
            if shape not in BUILD_SHAPES:
                self.error(
                    f"unknown build shape {shape!r} -- expected one of "
                    f"{', '.join(sorted(BUILD_SHAPES))}",
                    self.peek(),
                )
        persist = "section"
        arc_radius = arc_sweep = arc_center = arc_orientation = None
        arc_flip = False
        # arc clauses: comma-separated, between the shape and persist,
        # arc builds only. radius px (default 400), sweep deg (default
        # 90), center (x, y) (default stage centre), orientation
        # tangent (default) | upright, flip (bare clause, default off
        # — a smile instead of a rainbow). bounds are checked here so
        # a bad value fails at compile time with its location, not
        # mid-render.
        while self.peek().type == ",":
            nxt = self.peek(1)
            if nxt.type == "IDENT" and nxt.value.lower() == "persist":
                break
            if nxt.type == "{":
                break
            self.next()  # consume ","
            kw = self.peek()
            if self._is_kw(kw, "radius"):
                if shape != "arc":
                    self.error(
                        "radius only applies to an arc build -- this "
                        f"build is {shape!r}", kw)
                self.next()
                if arc_radius is not None:
                    self.error("radius given twice in one arc build", kw)
                arc_radius = self._parse_number_with_unit("px")
                if arc_radius.value <= 0:
                    self.error(
                        f"arc radius must be > 0, not "
                        f"{arc_radius.value}", kw)
            elif self._is_kw(kw, "sweep"):
                if shape != "arc":
                    self.error(
                        "sweep only applies to an arc build -- this "
                        f"build is {shape!r}", kw)
                self.next()
                if arc_sweep is not None:
                    self.error("sweep given twice in one arc build", kw)
                arc_sweep = self._parse_number_with_unit("deg")
                if arc_sweep.value <= 0 or arc_sweep.value > 360:
                    self.error(
                        f"arc sweep must be over 0 and at most 360 "
                        f"degrees, not {arc_sweep.value}", kw)
            elif self._is_kw(kw, "center"):
                if shape != "arc":
                    self.error(
                        "center only applies to an arc build -- this "
                        f"build is {shape!r}", kw)
                self.next()
                if arc_center is not None:
                    self.error("center given twice in one arc build", kw)
                arc_center = self._parse_offset()
            elif self._is_kw(kw, "orientation"):
                if shape != "arc":
                    self.error(
                        "orientation only applies to an arc build -- "
                        f"this build is {shape!r}", kw)
                self.next()
                if arc_orientation is not None:
                    self.error(
                        "orientation given twice in one arc build", kw)
                arc_orientation = self._expect_ident().lower()
                if arc_orientation not in ("tangent", "upright"):
                    self.error(
                        f"unknown arc orientation "
                        f"{arc_orientation!r} -- expected tangent or "
                        f"upright", kw)
            elif self._is_kw(kw, "flip"):
                # bare clause, no value: a smile (bottom of the
                # circle) instead of a rainbow.
                if shape != "arc":
                    self.error(
                        "flip only applies to an arc build -- this "
                        f"build is {shape!r}", kw)
                self.next()
                if arc_flip:
                    self.error("flip given twice in one arc build", kw)
                arc_flip = True
            else:
                self.error(
                    f"unknown clause {kw.value!r} in a build -- "
                    f"expected radius, sweep, center, orientation, or "
                    f"flip (arc builds) or persist", kw)
        self._accept(",")
        if self._is_kw(self.peek(), "persist"):
            self.next()
            persist = self._expect_ident().lower()
            if persist not in BUILD_PERSISTS:
                self.error(
                    f"unknown persist scope {persist!r} -- expected one of "
                    f"{', '.join(sorted(BUILD_PERSISTS))}",
                    self.peek(),
                )
        moves = []
        if self.peek().type == "{":
            self.next()
            inner = self._parse_body(allow_section=False, allow_use=False,
                                     allow_meta=False, allow_group=False)
            if inner.directives:
                self.error(
                    "directives can't nest inside a build -- put the inner "
                    "create or build in its own 'when ... then ...' link",
                    self.peek(),
                )
            if inner.links:
                self.error(
                    "links can't live inside a build -- put the link at "
                    "the top of the strategy, playbook, or section",
                    self.peek(),
                )
            moves = inner.moves
            self._expect("}")
        return ast.Build(
            target=target, shape=shape, persist=persist,
            moves=moves, line=start.line,
            arc_radius=arc_radius, arc_sweep=arc_sweep,
            arc_center=arc_center, arc_orientation=arc_orientation,
            arc_flip=arc_flip,
        )

    def _parse_sugar(self):
        # v0.2: a bare system-treatment name is sugar for
        # use "@system/<name>", with an optional target:
        #   rgb-split
        #   rgb-split on word[3]
        tok = self.next()
        name = tok.value
        system_name = name if name in system_names() else name.replace("-", " ")
        target = None
        if self._is_kw(self.peek(), "on"):
            self.next()
            target = self.parse_target()
        return ast.Use(strategy=system_name, version=None, target=target,
                       namespace="system", line=tok.line)

    def _split_qualified_name(self, raw, tok):
        """Split a strategy reference into (namespace, name).

        "@system/rgb-split" -> ("system", "rgb-split");
        "@handle/strategy"  -> ("handle", "strategy");
        "plain name"        -> (None, "plain name") -- workspace-first.
        Validates @system/ against the built-in library and @handle/
        against the registry when one was given.
        """
        if raw.startswith("@"):
            if "/" not in raw:
                self.error(
                    'a qualified strategy name looks like '
                    '"@system/rgb-split" or "@handle/strategy" -- a '
                    'namespace, a slash, a name',
                    tok,
                )
            ns, _, bare = raw[1:].partition("/")
            if not ns or not bare or "/" in bare:
                self.error(
                    'a qualified strategy name looks like '
                    '"@system/rgb-split" -- one namespace, one slash, '
                    'one name',
                    tok,
                )
            if ns == "system":
                names = system_names()
                if bare not in names:
                    self.error(
                        f'unknown system strategy "{bare}" -- the system '
                        f'library has: {", ".join(sorted(names))}',
                        tok,
                    )
            elif self.namespaces is not None:
                if ns not in self.namespaces:
                    self.error(
                        f'unknown namespace "@{ns}" -- no registry entry '
                        f'for it (pass --registry, or use the name '
                        f'unqualified to resolve workspace-first)',
                        tok,
                    )
                if bare not in self.namespaces[ns]:
                    self.error(
                        f'unknown strategy "{bare}" in namespace "@{ns}"',
                        tok,
                    )
            return ns, bare
        if "/" in raw:
            self.error(
                'a "/" in a strategy name needs a namespace, e.g. '
                '"@system/rgb-split"',
                tok,
            )
        return None, raw

    def _parse_use(self):
        start = self.peek()
        self._expect_kw("use")
        raw = self._expect_string()
        namespace, name = self._split_qualified_name(raw, start)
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
        as_name = None
        if self._is_kw(self.peek(), "as"):
            self.next()
            as_name = self._expect_string()
        target = None
        if self._is_kw(self.peek(), "on"):
            self.next()
            target = self.parse_target()
        return ast.Use(strategy=name, version=version, target=target,
                       namespace=namespace, as_name=as_name, line=start.line)

    def _parse_section(self):
        self._expect_kw("section")
        name = self._expect_name()
        self._expect(",")
        # v0.2: a section is a lyric range, a time range, or both.
        # `section bridge, from 1:24 to 1:40 { ... }` has no lyric
        # range at all -- its range is null in the JSON and the times
        # are the section.
        time = None
        voice = None
        voice_line = 0
        voice_col = 0
        if self._is_kw(self.peek(), "from"):
            self.next()
            start = self._parse_time()
            self._expect_kw("to")
            end = self._parse_time()
            if end <= start:
                self.error(
                    f"a section's end ({end}s) comes before its start "
                    f"({start}s)",
                    self.peek(),
                )
            rng = None
            time = (start, end)
        else:
            rng = self.parse_lyric_range()
            if self._accept(","):
                if self._is_kw(self.peek(), "from"):
                    self.next()
                    start = self._parse_time()
                    self._expect_kw("to")
                    end = self._parse_time()
                    if end <= start:
                        self.error(
                            f"a section's end ({end}s) comes before its start "
                            f"({start}s)",
                            self.peek(),
                        )
                    time = (start, end)
                elif self._is_kw(self.peek(), "voice"):
                    voice, voice_line, voice_col = self._parse_voice_clause()
                else:
                    self.error(
                        "expected 'from' or 'voice' after a section range",
                        self.peek(),
                    )
        # (0.9.5) a voice clause may follow the range/time:
        # `section verse-1a, lines 2..4, voice dj { ... }`.
        if time is not None and voice is None and self._accept(","):
            voice, voice_line, voice_col = self._parse_voice_clause()
        self._expect("{")
        body = self._parse_body(allow_section=False, allow_use=True,
                                allow_meta=False, allow_group=False,
                                allow_phrase=True, allow_background=True)
        self._expect("}")
        if body.phrase_per_line and rng is None:
            self.error(
                "phrase per line needs a lyric range -- a time-only "
                "section has no lines to break",
                self.peek(),
            )
        return ast.Section(
            name=name, range=rng, time=time, uses=body.uses,
            moves=body.moves, directives=body.directives, links=body.links,
            phrase_per_line=body.phrase_per_line,
            voice=voice, voice_line=voice_line, voice_col=voice_col,
            background=body.background,
        )

    def _parse_group(self):
        self._expect_kw("group")
        name = self._expect_ident()
        self._expect("=")
        ranges = [self.parse_lyric_range()]
        while self._accept(","):
            ranges.append(self.parse_lyric_range())
        return ast.GroupDecl(name=name, ranges=ranges)
