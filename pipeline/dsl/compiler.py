"""Compiler: DSL AST -> v2 staging-plan JSON.

The output shape is the v2 staging plan the playground exports: moves
(prims), directives (creates), links, addresses, groups. It is a
superset of the explorer plan shape (``primitives-explorer-plan.json``:
track / sections with label / prims / mode / lines / start / end) --
sections keep their lyric ranges and the prim detail lives in moves.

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


def compile_source(source, filename="<string>"):
    """Parse DSL text and compile it to a staging-plan dict."""
    from .parser import parse_source
    return compile_ast(parse_source(source, filename))


def compile_ast(node):
    if isinstance(node, ast.Strategy):
        return _compile_strategy(node)
    if isinstance(node, ast.Playbook):
        return _compile_playbook(node)
    raise DSLError(f"cannot compile {type(node).__name__}")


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


def _duration_json(mode, value):
    out = {"mode": mode}
    if value is not None:
        out["value"] = _num(value)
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
    out.update(_value_json(prim.attribute, prim.value))
    out["duration"] = _duration_json(prim.duration_mode, prim.duration_value)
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


def _link_json(link):
    action = link.action
    if isinstance(action, ast.Prim):
        action_json = _prim_json(action)
    elif isinstance(action, ast.Create):
        action_json = _create_json(action)
    else:
        raise DSLError(f"cannot compile link action {type(action).__name__}")
    return {
        "kind": "link",
        "trigger": {
            "target": _target_json(link.trigger_target),
            "event": link.event,
        },
        "action": action_json,
    }


def _use_json(use):
    out = {"strategy": use.strategy, "version": use.version}
    if use.target is not None:
        out["target"] = _target_json(use.target)
    return out


def _group_json(group):
    return {"name": group.name, "ranges": [dict(r) for r in group.ranges]}


def _body_json(moves, directives, links, default_granularity="word"):
    return {
        "moves": [_prim_json(m, default_granularity) for m in moves],
        "directives": [_create_json(d) for d in directives],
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
    return out


def _section_json(section):
    out = {
        "name": section.name,
        "range": dict(section.range),
        "time": (
            {"start": _num(section.time[0]), "end": _num(section.time[1])}
            if section.time is not None else None
        ),
        "uses": [_use_json(u) for u in section.uses],
    }
    out.update(_body_json(section.moves, section.directives, section.links))
    return out


def _compile_playbook(node):
    return {
        "format": FORMAT,
        "format_version": FORMAT_VERSION,
        "kind": "playbook",
        "name": node.name,
        "song": node.song,
        "groups": [_group_json(g) for g in node.groups],
        "uses": [_use_json(u) for u in node.uses],
        "sections": [_section_json(s) for s in node.sections],
    }
