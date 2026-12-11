"""Compiler: DSL AST -> v2 staging-plan JSON (v0.2).

The output shape is the v2 staging plan the playground exports: moves
(prims), directives (creates, builds), links, addresses, groups. It is a
superset of the explorer plan shape (``primitives-explorer-plan.json``:
track / sections with label / prims / mode / lines / start / end) --
sections keep their lyric ranges and the prim detail lives in moves.

v0.2 additions are additive only, so every v0.1 file compiles to the
same JSON it did before: a named prim adds a ``"name"`` key to its
move; a qualified ``use`` adds ``"namespace"``; a named invocation
adds ``"as"``; a strategy that layers other strategies adds a top
level ``"uses"`` (only when non-empty); a link trigger can be a
``{"kind": "named", ...}`` target or carry a ``"condition"`` instead
of an ``"event"``; a build is a directive with ``"kind": "build"``;
a time-only section has ``"range": null``.

ASSUMPTIONS (the playground artifact itself isn't readable from here,
so these are recorded, not verified -- playground import/export
alignment is a follow-up):
  * the playground's v2 JSON has top-level ``moves``, ``directives``,
    ``links`` and ``groups`` collections, as its build handoff states;
  * a strategy is one staging decision: layout + prims + params;
  * times in a playbook are derived from the timings at render time,
    so the compiler records the lyric range and any explicitly given
    time, and leaves time as null when not given.
"""

from . import ast_nodes as ast
from .errors import DSLError

FORMAT = "kinetic-staging-plan"
FORMAT_VERSION = 2


def compile_source(source, filename="<string>", namespaces=None):
    """Parse DSL text and compile it to a staging-plan dict.

    ``namespaces`` is an optional registry for @handle/ references:
    {handle: {strategy, ...}}. See parser.parse_source.
    """
    from .parser import parse_source
    return compile_ast(
        parse_source(source, filename, namespaces), filename=filename,
    )


def compile_ast(node, filename=None):
    """Compile a parsed Strategy/Playbook AST to v2 plan JSON (dict).

    Validates that every name a link refers to is declared first — a
    dangling name is a DSLError here, not a silently inert video.
    Raises DSLError for any other node type.
    """
    _validate_names(node, filename)
    if isinstance(node, ast.Strategy):
        return _compile_strategy(node)
    if isinstance(node, ast.Playbook):
        return _compile_playbook(node)
    raise DSLError(f"cannot compile {type(node).__name__}")


def _validate_names(node, filename=None):
    """Check that every name a link refers to is actually declared.

    Names live in one scope per body: a strategy's body, a playbook's
    top level, or one section. A section link may refer to names from
    its own section or the playbook top level (the section's own name
    wins on a clash). A link that names something that doesn't exist,
    and a name declared twice in one scope, are both errors -- the
    alternative is a video that silently does nothing, or does the
    wrong thing. Forward references work: a link may name a prim
    declared later in the same body.
    """
    if isinstance(node, ast.Strategy):
        names = _collect_scope_names(
            node.moves, node.directives, node.links, node.uses, filename,
        )
        _check_links(node.links, names, filename, "strategy")
    elif isinstance(node, ast.Playbook):
        top = _collect_scope_names(
            node.moves, node.directives, node.links, node.uses, filename,
        )
        _check_links(node.links, top, filename, "playbook")
        for section in node.sections:
            sec = _collect_scope_names(
                section.moves, section.directives, section.links,
                section.uses, filename,
            )
            merged = dict(top)
            merged.update(sec)
            _check_links(
                section.links, merged, filename,
                f'section "{section.name}"',
            )


def _collect_scope_names(moves, directives, links, uses, filename):
    names = {}

    def add(name, line):
        if name in names:
            raise DSLError(
                f'"{name}" is already named in this scope (first named '
                f"at line {names[name]})",
                filename, line,
            )
        names[name] = line

    def collect_prims(prims):
        for prim in prims:
            if prim.name:
                add(prim.name, prim.line)

    collect_prims(moves)
    for d in directives:
        if isinstance(d, (ast.Create, ast.Build)):
            collect_prims(d.moves)
    for link in links:
        if isinstance(link.action, ast.Create):
            collect_prims(link.action.moves)
    for use in uses:
        if use.as_name:
            add(use.as_name, use.line)
    return names


def _check_links(links, names, filename, scope_label):
    for link in links:
        if link.trigger_name is not None and link.trigger_name not in names:
            raise DSLError(
                f'unknown prim or invocation "{link.trigger_name}" -- no '
                f"prim or strategy invocation named that in this "
                f"{scope_label}",
                filename, link.line,
            )


def _num(value):
    """Render integral floats as ints so the JSON stays readable."""
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


def _numval(nv):
    if nv is None:
        return None
    return {"value": _num(nv.value), "unit": nv.unit}


def _target_json(t):
    if t is None:
        return None
    out = {"kind": t.kind}
    if t.index is not None:
        out["index"] = t.index
    if t.line is not None:
        out["line"] = t.line
    if t.of is not None:
        out["of"] = _target_json(t.of)
    if t.range is not None:
        if t.kind == "range":
            out["lines"] = list(t.range[1])
        else:
            out["range"] = list(t.range)
    if t.name is not None:
        out["name"] = t.name
    return out


def _duration_json(mode, value, fraction=None):
    out = {"mode": mode}
    if value is not None:
        out["value"] = _num(value)
    if fraction is not None:
        # 0.8.5: fractional stretch — the exact rational, reduced
        # (2/4 compiles to 1/2), same {"num", "den"} shape as the
        # beat-grid proposal's `every` value.
        out["fraction"] = {
            "num": fraction.numerator, "den": fraction.denominator,
        }
    return out


def _value_json(attr, value):
    """from/to (or replacement/swap) for one prim, by attribute."""
    if value is None:
        return {}
    if value.replacement is not None:
        return {"replacement": dict(value.replacement)}
    if value.swap is not None:
        return {"swap": dict(value.swap)}
    out = {}
    if isinstance(value.from_val, dict):
        out["from"] = {
            k: _numval(v) if isinstance(v, ast.NumVal) else v
            for k, v in value.from_val.items()
        }
        out["to"] = {
            k: _numval(v) if isinstance(v, ast.NumVal) else v
            for k, v in value.to_val.items()
        }
    elif isinstance(value.from_val, ast.NumVal):
        out["from"] = _num(value.from_val.value)
        out["to"] = _num(value.to_val.value)
    else:
        out["from"] = value.from_val
        out["to"] = value.to_val
    out["unit"] = value.unit
    if value.pivot is not None:
        out["pivot"] = {
            "x": _numval(value.pivot["x"]),
            "y": _numval(value.pivot["y"]),
        }
    if value.pair is not None:
        out["pair"] = value.pair
    return out


def _prim_json(prim, default_granularity="word", default_target_json=None):
    if prim.target is None:
        if default_target_json is not None:
            target_json = default_target_json
        else:
            target_json = {"granularity": default_granularity}
    else:
        target_json = _target_json(prim.target)
    out = {
        "kind": "prim",
        "attribute": prim.attribute,
        "target": target_json,
    }
    if prim.name is not None:
        out["name"] = prim.name
    out.update(_value_json(prim.attribute, prim.value))
    out["duration"] = _duration_json(
        prim.duration_mode, prim.duration_value,
        getattr(prim, "duration_fraction", None),
    )
    out["easing"] = prim.easing
    out["hold"] = _num(prim.hold)
    out["stagger"] = prim.stagger
    if prim.offset is not None:
        out["offset"] = {
            "x": _numval(prim.offset["x"]),
            "y": _numval(prim.offset["y"]),
        }
    return out


def _create_json(create):
    anchor = None
    if create.anchor is not None:
        anchor = {"target": _target_json(create.anchor)}
        if create.place is not None:
            anchor["place"] = create.place
        if create.offset is not None:
            anchor["offset"] = {
                "x": _numval(create.offset["x"]),
                "y": _numval(create.offset["y"]),
            }
    spawned = {"kind": "spawned", "name": create.name}
    return {
        "kind": "create",
        "name": create.name,
        "unit": {"kind": create.unit_kind, "content": create.content},
        "anchor": anchor,
        "duration": _duration_json(create.duration_mode, create.duration_value),
        "lifetime": _num(create.lifetime) if create.lifetime is not None else None,
        # prims inside a create act on the spawned unit itself
        "moves": [
            _prim_json(m, default_target_json={"kind": "spawned", "name": create.name})
            for m in create.moves
        ],
        "spawned_target": spawned,
    }


def _build_json(build):
    # v0.2: a build directive. the target is a lyric-range dict or a
    # general target (group, ...); the moves ride along on each brick.
    if isinstance(build.target, dict):
        target_json = dict(build.target)
    else:
        target_json = _target_json(build.target)
    out = {
        "kind": "build",
        "target": target_json,
        "shape": build.shape,
        "persist": build.persist,
        "moves": [
            _prim_json(m, default_target_json={"granularity": "word"})
            for m in build.moves
        ],
    }
    if build.shape == "arc":
        # 0.8.3: the arc geometry, defaults filled in so the JSON is
        # self-describing; centre stays None when unwritten and the
        # renderer defaults it to the stage centre.
        out["arc"] = {
            "radius": _numval(build.arc_radius)
            if build.arc_radius is not None
            else {"value": 400, "unit": "px"},
            "sweep": _numval(build.arc_sweep)
            if build.arc_sweep is not None
            else {"value": 90, "unit": "deg"},
            "center": {
                "x": _numval(build.arc_center["x"]),
                "y": _numval(build.arc_center["y"]),
            } if build.arc_center is not None else None,
            "orientation": build.arc_orientation or "tangent",
            # 0.8.4: flip mirrors the arc to the bottom of its
            # circle (a smile); False when unwritten.
            "flip": bool(build.arc_flip),
        }
    return out


def _background_json(bg):
    # (0.9.8) a section's background layer. only the fields the
    # playbook wrote are present, so existing plans are
    # byte-identical: hold/group/dim fall back to the renderer's
    # defaults (0.5s / 1 frame / no dimming) when absent.
    out = {"kind": bg.kind}
    if bg.asset is not None:
        out["asset"] = bg.asset
    if bg.source is not None:
        out["source"] = bg.source
    if bg.seed is not None:
        out["seed"] = bg.seed
    if bg.hold is not None:
        out["hold"] = _num(bg.hold)
    if bg.group is not None:
        out["group"] = bg.group
    if bg.start is not None:
        out["start"] = _num(bg.start)
    if bg.end is not None:
        out["end"] = _num(bg.end)
    if bg.dim is not None:
        out["dim"] = _num(bg.dim)
    return out


def _directive_json(directive):
    if isinstance(directive, ast.Create):
        return _create_json(directive)
    if isinstance(directive, ast.Build):
        return _build_json(directive)
    raise DSLError(f"cannot compile directive {type(directive).__name__}")


def _condition_json(condition):
    if "state" in condition:
        return {"state": condition["state"]}
    out = {
        "attribute": condition["attribute"],
        "operator": condition["operator"],
        "value": _num(condition["value"]),
    }
    if condition.get("unit") is not None:
        out["unit"] = condition["unit"]
    return out


def _link_json(link):
    action = link.action
    if isinstance(action, ast.Prim):
        action_json = _prim_json(action)
    elif isinstance(action, ast.Create):
        action_json = _create_json(action)
    else:
        raise DSLError(f"cannot compile link action {type(action).__name__}")
    if link.trigger_name is not None:
        target_json = {"kind": "named", "name": link.trigger_name}
    else:
        target_json = _target_json(link.trigger_target)
    trigger = {"target": target_json}
    if link.condition is not None:
        trigger["condition"] = _condition_json(link.condition)
    else:
        trigger["event"] = link.event
    return {
        "kind": "link",
        "trigger": trigger,
        "action": action_json,
    }


def _use_json(use):
    out = {"strategy": use.strategy, "version": use.version}
    if use.namespace is not None:
        out["namespace"] = use.namespace
    if use.as_name is not None:
        out["as"] = use.as_name
    if use.target is not None:
        out["target"] = _target_json(use.target)
    return out


def _group_json(group):
    return {"name": group.name, "ranges": [dict(r) for r in group.ranges]}


def _body_json(moves, directives, links, default_granularity="word"):
    return {
        "moves": [_prim_json(m, default_granularity) for m in moves],
        "directives": [_directive_json(d) for d in directives],
        "links": [_link_json(l) for l in links],
    }


def _compile_strategy(node):
    out = {
        "format": FORMAT,
        "format_version": FORMAT_VERSION,
        "kind": "strategy",
        "name": node.name,
        "version": node.version,
    }
    if node.layout is not None:
        out["layout"] = {"name": node.layout[0], "params": dict(node.layout[1])}
    else:
        out["layout"] = {"name": "line", "params": {}}
    out["default_target"] = {"granularity": node.default_target or "word"}
    out["palette"] = node.palette if node.palette is not None else {"name": "default"}
    out["groups"] = [_group_json(g) for g in node.groups]
    out.update(_body_json(
        node.moves, node.directives, node.links,
        default_granularity=node.default_target or "word",
    ))
    # v0.2: a strategy can layer other strategies on (system or
    # workspace). only present when the strategy actually uses any,
    # so v0.1 files compile byte-identical.
    if node.uses:
        out["uses"] = [_use_json(u) for u in node.uses]
    return out


def _section_json(section):
    out = {
        "name": section.name,
        # v0.2: a time-only section has no lyric range -- null, not
        # an object. the times are the section.
        "range": dict(section.range) if section.range is not None else None,
        "time": (
            {"start": _num(section.time[0]), "end": _num(section.time[1])}
            if section.time is not None else None
        ),
        "uses": [_use_json(u) for u in section.uses],
    }
    # (0.9.3) `phrase per line`: only present when set, so existing
    # plans are byte-identical.
    if section.phrase_per_line:
        out["phrase_per_line"] = True
    # (0.9.5) `voice <name>` on the section header: only present
    # when set, so existing plans are byte-identical.
    if section.voice is not None:
        out["voice"] = section.voice
    # (0.9.8) `background ...` in the section body: only present
    # when set, so existing plans are byte-identical.
    if section.background is not None:
        out["background"] = _background_json(section.background)
    out.update(_body_json(section.moves, section.directives, section.links))
    return out


def _compile_playbook(node):
    # (0.9.5) defensive check for direct-AST use: the parser already
    # validates section voices against the voices block with a
    # location; the compiler repeats it so a hand-built AST can't
    # slip an undeclared voice through.
    for s in node.sections:
        if s.voice is not None and s.voice not in node.voices:
            raise DSLError(
                f'section "{s.name}" uses voice "{s.voice}", which is '
                f"not declared in the voices block"
            )
    out = {
        "format": FORMAT,
        "format_version": FORMAT_VERSION,
        "kind": "playbook",
        "name": node.name,
        "song": node.song,
        "groups": [_group_json(g) for g in node.groups],
        "uses": [_use_json(u) for u in node.uses],
        "sections": [_section_json(s) for s in node.sections],
    }
    # (0.9.8) `output W x H [, F fps]` at the top of the playbook:
    # only present when set, so existing plans are byte-identical.
    if node.output:
        out["output"] = dict(node.output)
    # (0.9.5) the voice to color binding, only when the playbook
    # declares one, so existing plans are byte-identical.
    if node.voices:
        out["voices"] = dict(node.voices)
    # v0.2: song-wide moves/directives/links at the top of a playbook
    # were parsed in v0.1 but silently dropped. they are kept now, and
    # only present when the playbook actually has any.
    body = _body_json(node.moves, node.directives, node.links)
    for key in ("moves", "directives", "links"):
        if body[key]:
            out[key] = body[key]
    return out
