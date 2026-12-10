"""Tests for the kinetic typography DSL (v0.2).

Run from ~/workspace/suno/lyric-video:
    python -m unittest dsl.tests.test_dsl -v
"""

import json
import os
import unittest

from dsl import DSLError, compile_source, parse_source

EXAMPLES = os.path.join(os.path.dirname(__file__), "..", "examples")


def _load(name):
    with open(os.path.join(EXAMPLES, name), encoding="utf-8") as fh:
        return fh.read()


class TestExamples(unittest.TestCase):
    def test_the_slam_compiles(self):
        plan = compile_source(_load("the-slam.strat"), filename="the-slam.strat")
        self.assertEqual(plan["kind"], "strategy")
        self.assertEqual(plan["name"], "the slam")
        self.assertEqual(plan["version"], 1)
        self.assertEqual(plan["layout"]["name"], "center-stack")
        self.assertEqual(plan["default_target"]["granularity"], "word")
        self.assertEqual(len(plan["moves"]), 3)

        rotation = plan["moves"][0]
        self.assertEqual(rotation["attribute"], "rotation")
        self.assertEqual(rotation["pivot"]["x"], {"value": 50, "unit": "%"})
        self.assertEqual(rotation["pivot"]["y"], {"value": -120, "unit": "%"})
        self.assertEqual(rotation["from"], -38)
        self.assertEqual(rotation["to"], 0)
        self.assertEqual(rotation["unit"], "deg")
        self.assertEqual(rotation["duration"], {"mode": "fixed", "value": 0.35})
        self.assertEqual(rotation["easing"], "ease_out_back")
        # no explicit target: the strategy's default granularity
        self.assertEqual(rotation["target"], {"granularity": "word"})

        position = plan["moves"][1]
        self.assertEqual(position["from"], {"y": {"value": 180, "unit": "px"}})
        self.assertEqual(position["to"], {"y": {"value": 0, "unit": "px"}})

        scale = plan["moves"][2]
        self.assertEqual((scale["from"], scale["to"]), (1.4, 1.0))

        self.assertEqual(len(plan["directives"]), 1)
        dust = plan["directives"][0]
        self.assertEqual(dust["kind"], "create")
        self.assertEqual(dust["name"], "dust")
        self.assertEqual(dust["unit"], {"kind": "text", "content": "dust"})
        self.assertEqual(dust["anchor"]["target"], {"kind": "word"})
        self.assertEqual(dust["anchor"]["place"], "corner")
        self.assertEqual(dust["duration"], {"mode": "fixed", "value": 0.3})
        self.assertEqual(dust["lifetime"], 0.6)
        self.assertEqual(len(dust["moves"]), 2)
        # prims inside a create act on the spawned unit
        self.assertEqual(
            dust["moves"][0]["target"], {"kind": "spawned", "name": "dust"},
        )

    def test_demo_song_playbook_compiles(self):
        plan = compile_source(_load("demo-song.play"), filename="demo-song.play")
        self.assertEqual(plan["kind"], "playbook")
        self.assertEqual(plan["name"], "demo_song")
        self.assertEqual(plan["song"], "demo_song")
        self.assertEqual(
            [g["name"] for g in plan["groups"]], ["hook", "response"],
        )
        self.assertEqual(plan["groups"][0]["ranges"], [{"lines": [23, 30]}])
        self.assertEqual(len(plan["sections"]), 3)

        intro, verse, hook = plan["sections"]
        self.assertEqual(intro["name"], "intro")
        self.assertEqual(intro["range"], {"lines": [1, 4]})
        self.assertIsNone(intro["time"])  # times are derived, not written
        self.assertEqual(intro["uses"], [{"strategy": "line fade", "version": None}])

        self.assertEqual(verse["name"], "verse-1")
        self.assertEqual(verse["range"], {"lines": [5, 22]})
        # version pin floats by default; @ v2 pins
        self.assertEqual(verse["uses"][0], {"strategy": "tracking bloom", "version": 2})
        self.assertEqual(
            verse["uses"][1],
            {"strategy": "the slam", "version": None,
             "target": {"kind": "word", "index": 3, "line": 9}},
        )
        # the inline prim: skew on chars of word[2] of line 14
        self.assertEqual(len(verse["moves"]), 1)
        skew = verse["moves"][0]
        self.assertEqual(skew["attribute"], "skew")
        self.assertEqual(skew["target"], {
            "kind": "chars",
            "of": {"kind": "word", "index": 2, "line": 14},
        })
        self.assertEqual((skew["from"], skew["to"]), (-12, 0))

        self.assertEqual(hook["name"], "hook")
        self.assertEqual(
            hook["uses"][0],
            {"strategy": "kitchen sink", "version": None,
             "target": {"kind": "group", "name": "hook"}},
        )
        # the linked create: when word[1] of line 23 lands, spawn a ring
        self.assertEqual(len(hook["links"]), 1)
        link = hook["links"][0]
        self.assertEqual(link["trigger"], {
            "target": {"kind": "word", "index": 1, "line": 23},
            "event": "lands",
        })
        ring = link["action"]
        self.assertEqual(ring["kind"], "create")
        self.assertEqual(ring["name"], "ring")
        self.assertEqual(ring["anchor"]["target"], {"kind": "word"})
        self.assertEqual(ring["anchor"]["place"], "center")
        self.assertEqual(ring["lifetime"], 0.8)


class TestPrimForms(unittest.TestCase):
    def _strategy(self, body):
        return compile_source(
            'strategy "t" {\n' + body + "\n}\n", filename="t.strat",
        )

    def test_all_ten_attributes(self):
        plan = self._strategy(
            '  layout: line\n'
            '  position: x 0px -> 120px, y 180px -> 0px, 0.5s fixed\n'
            '  scale: x 1.4 -> 1.0, y 0.8 -> 1.0, stretch\n'
            '  rotation: -20deg -> 0deg, 0.4s fixed\n'
            '  opacity: 0 -> 1, stretch\n'
            '  color: white -> #00ff66, 1s fixed\n'
            '  blur: 8px -> 0px, 0.4s fixed\n'
            '  tracking: 0px -> 26px, stretch\n'
            '  kerning: pair "av", 0px -> -2px, 0.2s fixed\n'
            '  skew: -12deg -> 0deg, 0.3s fixed\n'
            '  content: replace "can\'t" with "cannot" morph chars\n'
        )
        attrs = [m["attribute"] for m in plan["moves"]]
        self.assertEqual(attrs, [
            "position", "scale", "rotation", "opacity", "color",
            "blur", "tracking", "kerning", "skew", "content",
        ])
        position = plan["moves"][0]
        self.assertEqual(position["from"]["x"], {"value": 0, "unit": "px"})
        self.assertEqual(position["to"]["y"], {"value": 0, "unit": "px"})
        scale = plan["moves"][1]
        self.assertEqual(scale["from"]["x"], {"value": 1.4, "unit": "ratio"})
        self.assertEqual(scale["duration"], {"mode": "stretch"})
        color = plan["moves"][4]
        self.assertEqual((color["from"], color["to"]), ("#ffffff", "#00ff66"))
        kerning = plan["moves"][7]
        self.assertEqual(kerning["pair"], "av")
        content = plan["moves"][9]
        self.assertEqual(content["replacement"], {
            "find": "can't", "find_kind": "string",
            "replace": "cannot", "morph": "chars",
        })

    def test_content_regex_replace(self):
        plan = self._strategy(
            '  content: replace /(\\w+)ing/ with "$1in\'" morph chars\n'
        )
        repl = plan["moves"][0]["replacement"]
        self.assertEqual(repl["find_kind"], "regex")
        self.assertEqual(repl["find"], r"(\w+)ing")
        self.assertEqual(repl["replace"], "$1in'")
        self.assertEqual(repl["morph"], "chars")

    def test_content_swap_to_asset(self):
        plan = self._strategy('  content: swap to asset pony\n')
        self.assertEqual(plan["moves"][0]["swap"], {"asset": "pony"})

    def test_stagger_is_a_fraction(self):
        plan = self._strategy('  opacity: 0 -> 1, stretch, stagger 0.35\n')
        self.assertEqual(plan["moves"][0]["stagger"], 0.35)
        plan = self._strategy('  opacity: 0 -> 1, stretch, stagger 35%\n')
        self.assertEqual(plan["moves"][0]["stagger"], 0.35)

    def test_stagger_over_one_is_an_error(self):
        with self.assertRaises(DSLError) as ctx:
            self._strategy('  opacity: 0 -> 1, stretch, stagger 1.5\n')
        self.assertIn("between 0 and 1", str(ctx.exception))

    def test_easing_hyphens_normalize_to_underscores(self):
        plan = self._strategy('  scale: 1.4 -> 1.0, 0.35s fixed, ease-out-back\n')
        self.assertEqual(plan["moves"][0]["easing"], "ease_out_back")

    def test_hold_and_on_clause(self):
        plan = self._strategy(
            '  scale: 1.4 -> 1.0, 0.35s fixed, hold 0.2s, on chars of word[3]\n'
        )
        move = plan["moves"][0]
        self.assertEqual(move["hold"], 0.2)
        self.assertEqual(move["target"], {
            "kind": "chars", "of": {"kind": "word", "index": 3},
        })

    def test_on_block_applies_target(self):
        plan = self._strategy(
            '  on chars of word[3] {\n'
            '    skew: -12deg -> 0deg, 0.3s fixed\n'
            '    opacity: 0 -> 1, stretch\n'
            '  }\n'
        )
        for move in plan["moves"]:
            self.assertEqual(move["target"], {
                "kind": "chars", "of": {"kind": "word", "index": 3},
            })

    def test_create_svg_and_formula(self):
        plan = self._strategy(
            '  create ring as svg "<circle r=\\"10\\"/>", at word[3] offset (10px, -5px), lifetime 0.8s {\n'
            '    scale: 0.4 -> 1.6, 0.8s fixed\n'
            '  }\n'
            '  create wave as formula "sin(x)", duration 0.5s, lifetime 2s\n'
        )
        ring, wave = plan["directives"]
        self.assertEqual(ring["unit"], {"kind": "svg", "content": '<circle r="10"/>'})
        self.assertEqual(ring["anchor"]["target"], {"kind": "word", "index": 3})
        self.assertEqual(ring["anchor"]["offset"]["x"], {"value": 10, "unit": "px"})
        self.assertEqual(ring["anchor"]["offset"]["y"], {"value": -5, "unit": "px"})
        self.assertEqual(wave["unit"], {"kind": "formula", "content": "sin(x)"})
        self.assertEqual(wave["duration"], {"mode": "fixed", "value": 0.5})
        self.assertEqual(wave["lifetime"], 2)

    def test_layout_params_and_palette(self):
        plan = self._strategy(
            '  layout: structure shape square persist section\n'
            '  palette: #ffffff, #ffd166\n'
        )
        self.assertEqual(plan["layout"], {
            "name": "structure",
            "params": {"shape": "square", "persist": "section"},
        })
        self.assertEqual(plan["palette"], {"colors": ["#ffffff", "#ffd166"]})

    def test_section_with_explicit_time(self):
        plan = compile_source(
            'playbook "p" for song demo_song {\n'
            '  section intro, lines 1..4, from 0:00 to 0:24 {\n'
            '    use "line fade"\n'
            '  }\n'
            '}\n',
            filename="p.play",
        )
        section = plan["sections"][0]
        self.assertEqual(section["range"], {"lines": [1, 4]})
        self.assertEqual(section["time"], {"start": 0, "end": 24})


class TestErrors(unittest.TestCase):
    def test_syntax_error_has_line_number_not_traceback(self):
        with self.assertRaises(DSLError) as ctx:
            compile_source(
                'strategy "t" {\n  scale: 1.4 -> \n}\n',
                filename="bad.strat",
            )
        err = ctx.exception
        self.assertEqual(err.line, 2)
        self.assertIn("bad.strat:2", str(err))
        # a DSLError formats as one clean line, not a traceback
        self.assertNotIn("Traceback", str(err))

    def test_unknown_easing(self):
        with self.assertRaises(DSLError) as ctx:
            compile_source(
                'strategy "t" {\n  scale: 1.4 -> 1.0, 0.35s fixed, ease-wobbly\n}\n',
                filename="bad.strat",
            )
        self.assertIn("unknown easing", str(ctx.exception))

    def test_unknown_attribute(self):
        with self.assertRaises(DSLError) as ctx:
            compile_source('strategy "t" {\n  wobble: 1 -> 2\n}\n', filename="bad.strat")
        self.assertIn("unexpected", str(ctx.exception))

    def test_fixed_without_value(self):
        with self.assertRaises(DSLError) as ctx:
            compile_source(
                'strategy "t" {\n  scale: 1.4 -> 1.0, fixed\n}\n',
                filename="bad.strat",
            )
        self.assertIn("needs a value", str(ctx.exception))

    def test_json_output_is_serializable(self):
        plan = compile_source(_load("demo-song.play"), filename="demo-song.play")
        json.dumps(plan)  # must not raise

    def test_v01_output_has_no_v02_keys(self):
        # v0.2 is additive: a v0.1 file compiles to the same JSON shape
        # it did before -- no "name" on moves, no "namespace"/"as" on
        # uses, no "uses" on a strategy, no "range": null anywhere.
        slam = compile_source(_load("the-slam.strat"), filename="the-slam.strat")
        self.assertNotIn("uses", slam)
        for move in slam["moves"]:
            self.assertNotIn("name", move)
        play = compile_source(_load("demo-song.play"), filename="demo-song.play")
        for section in play["sections"]:
            self.assertIsNotNone(section["range"])
            for use in section["uses"]:
                self.assertNotIn("namespace", use)
                self.assertNotIn("as", use)
        self.assertNotIn("moves", play)
        self.assertNotIn("directives", play)
        self.assertNotIn("links", play)

    def test_glitch_slam_compiles(self):
        plan = compile_source(_load("glitch-slam.strat"), filename="glitch-slam.strat")
        self.assertEqual(plan["kind"], "strategy")
        self.assertEqual(plan["name"], "glitch slam")
        # the named prim carries its name; the link aims at it
        self.assertEqual(plan["moves"][0]["name"], "drop")
        self.assertEqual(plan["links"][0]["trigger"], {
            "target": {"kind": "named", "name": "drop"}, "event": "lands",
        })
        # the sugar line became a system use
        self.assertEqual(plan["uses"], [
            {"strategy": "rgb-split", "version": None, "namespace": "system"},
        ])

    def test_namespaces_playbook_compiles(self):
        plan = compile_source(_load("namespaces.play"), filename="namespaces.play")
        self.assertEqual(plan["kind"], "playbook")
        intro, bridge, outro = plan["sections"]
        self.assertEqual(intro["uses"], [
            {"strategy": "line fade", "version": None, "namespace": "system"},
            {"strategy": "word fly-in", "version": None, "namespace": "system",
             "target": {"kind": "word", "index": 1}},
        ])
        # the time-only section: no lyric range, times are the section
        self.assertEqual(bridge["name"], "bridge")
        self.assertIsNone(bridge["range"])
        self.assertEqual(bridge["time"], {"start": 84, "end": 100})
        self.assertEqual(bridge["uses"], [
            {"strategy": "the slam", "version": None, "as": "slam-1"},
        ])
        build = bridge["directives"][0]
        self.assertEqual(build["kind"], "build")
        self.assertEqual(build["target"], {"kind": "group", "name": "hook"})
        self.assertEqual(build["shape"], "square")
        self.assertEqual(build["persist"], "section")
        self.assertEqual(len(build["moves"]), 1)
        self.assertEqual(bridge["links"][0]["trigger"], {
            "target": {"kind": "named", "name": "slam-1"}, "event": "ends",
        })
        # @handle/ with no registry is recorded as-is, unresolved
        self.assertEqual(outro["uses"], [
            {"strategy": "kitchen sink", "version": None, "namespace": "handle"},
        ])
        # the visibility condition
        self.assertEqual(outro["links"][0]["trigger"], {
            "target": {"kind": "word", "index": 1, "line": 39},
            "condition": {"state": "visible"},
        })


class TestNamedPrims(unittest.TestCase):
    def _playbook(self, body):
        return compile_source(
            'playbook "p" for song demo_song {\n' + body + "\n}\n",
            filename="p.play",
        )

    def test_named_prim_in_section(self):
        plan = self._playbook(
            '  section intro, lines 1..4 {\n'
            '    prim "drop" = rotation: -38deg -> 0deg, 0.35s fixed\n'
            '    when "drop" lands then create dust at word corner\n'
            '  }\n'
        )
        move = plan["sections"][0]["moves"][0]
        self.assertEqual(move["name"], "drop")
        self.assertEqual(move["attribute"], "rotation")
        link = plan["sections"][0]["links"][0]
        self.assertEqual(link["trigger"]["target"],
                         {"kind": "named", "name": "drop"})

    def test_named_prim_target_first_form(self):
        plan = self._playbook(
            '  section intro, lines 1..4 {\n'
            '    prim "lean" = skew chars of word[2], -12deg -> 0deg, 0.3s fixed\n'
            '  }\n'
        )
        move = plan["sections"][0]["moves"][0]
        self.assertEqual(move["name"], "lean")
        self.assertEqual(move["target"], {
            "kind": "chars", "of": {"kind": "word", "index": 2},
        })

    def test_link_may_name_a_prim_declared_later(self):
        # forward references work -- names resolve at compile time
        plan = self._playbook(
            '  section intro, lines 1..4 {\n'
            '    when "drop" lands then create dust at word corner\n'
            '    prim "drop" = rotation: -38deg -> 0deg, 0.35s fixed\n'
            '  }\n'
        )
        self.assertEqual(plan["sections"][0]["links"][0]["trigger"]["target"],
                         {"kind": "named", "name": "drop"})

    def test_unknown_name_is_an_error(self):
        with self.assertRaises(DSLError) as ctx:
            self._playbook(
                '  section intro, lines 1..4 {\n'
                '    when "ghost" lands then create dust at word corner\n'
                '  }\n'
            )
        self.assertIn('unknown prim or invocation "ghost"', str(ctx.exception))

    def test_duplicate_name_is_an_error(self):
        with self.assertRaises(DSLError) as ctx:
            self._playbook(
                '  section intro, lines 1..4 {\n'
                '    prim "drop" = rotation: -38deg -> 0deg, 0.35s fixed\n'
                '    prim "drop" = scale: 1.4 -> 1.0, 0.35s fixed\n'
                '  }\n'
            )
        self.assertIn('already named', str(ctx.exception))

    def test_name_in_one_section_is_not_visible_in_another(self):
        with self.assertRaises(DSLError) as ctx:
            self._playbook(
                '  section a, lines 1..4 {\n'
                '    prim "drop" = rotation: -38deg -> 0deg, 0.35s fixed\n'
                '  }\n'
                '  section b, lines 5..8 {\n'
                '    when "drop" lands then create dust at word corner\n'
                '  }\n'
            )
        self.assertIn('unknown prim or invocation "drop"', str(ctx.exception))

    def test_section_name_may_shadow_a_playbook_name(self):
        plan = self._playbook(
            '  prim "drop" = rotation: -38deg -> 0deg, 0.35s fixed\n'
            '  section a, lines 1..4 {\n'
            '    prim "drop" = scale: 1.4 -> 1.0, 0.35s fixed\n'
            '    when "drop" lands then create dust at word corner\n'
            '  }\n'
        )
        self.assertEqual(plan["sections"][0]["links"][0]["trigger"]["target"],
                         {"kind": "named", "name": "drop"})


class TestConditionLinks(unittest.TestCase):
    def _playbook(self, body):
        return compile_source(
            'playbook "p" for song demo_song {\n' + body + "\n}\n",
            filename="p.play",
        )

    def test_opacity_threshold(self):
        plan = self._playbook(
            '  section intro, lines 1..4 {\n'
            '    when word[3].opacity >= 0.5 then rotate: -10deg -> 0deg, 0.2s fixed\n'
            '  }\n'
        )
        trigger = plan["sections"][0]["links"][0]["trigger"]
        self.assertEqual(trigger, {
            "target": {"kind": "word", "index": 3},
            "condition": {"attribute": "opacity", "operator": ">=", "value": 0.5},
        })

    def test_condition_on_named_prim(self):
        plan = self._playbook(
            '  section intro, lines 1..4 {\n'
            '    prim "fade" = opacity: 0 -> 1, stretch\n'
            '    when "fade".opacity >= 0.5 then rotate: -10deg -> 0deg, 0.2s fixed\n'
            '  }\n'
        )
        trigger = plan["sections"][0]["links"][0]["trigger"]
        self.assertEqual(trigger["target"], {"kind": "named", "name": "fade"})
        self.assertEqual(trigger["condition"]["attribute"], "opacity")

    def test_is_visible_and_is_hidden(self):
        plan = self._playbook(
            '  section intro, lines 1..4 {\n'
            '    when word[3] is visible then scale: 1.0 -> 1.1, 0.2s fixed\n'
            '    when word[3] is hidden then opacity: 0 -> 1, stretch\n'
            '  }\n'
        )
        triggers = [l["trigger"] for l in plan["sections"][0]["links"]]
        self.assertEqual(triggers[0]["condition"], {"state": "visible"})
        self.assertEqual(triggers[1]["condition"], {"state": "hidden"})

    def test_condition_with_unit(self):
        plan = self._playbook(
            '  section intro, lines 1..4 {\n'
            '    when word[3].blur <= 2px then opacity: 0 -> 1, stretch\n'
            '  }\n'
        )
        cond = plan["sections"][0]["links"][0]["trigger"]["condition"]
        self.assertEqual(cond, {"attribute": "blur", "operator": "<=",
                                "value": 2, "unit": "px"})

    def test_condition_wrong_unit_is_an_error(self):
        with self.assertRaises(DSLError) as ctx:
            self._playbook(
                '  section intro, lines 1..4 {\n'
                '    when word[3].opacity >= 2px then opacity: 0 -> 1, stretch\n'
                '  }\n'
            )
        self.assertIn("condition on opacity", str(ctx.exception))

    def test_condition_on_color_is_an_error(self):
        with self.assertRaises(DSLError) as ctx:
            self._playbook(
                '  section intro, lines 1..4 {\n'
                '    when word[3].color >= 0.5 then opacity: 0 -> 1, stretch\n'
                '  }\n'
            )
        self.assertIn("isn't a number", str(ctx.exception))

    def test_condition_needs_a_comparison(self):
        with self.assertRaises(DSLError) as ctx:
            self._playbook(
                '  section intro, lines 1..4 {\n'
                '    when word[3].opacity then opacity: 0 -> 1, stretch\n'
                '  }\n'
            )
        self.assertIn("comparison", str(ctx.exception))


class TestNamespaces(unittest.TestCase):
    def _playbook(self, body, **kw):
        return compile_source(
            'playbook "p" for song demo_song {\n' + body + "\n}\n",
            filename="p.play", **kw,
        )

    def test_system_reference(self):
        plan = self._playbook(
            '  section intro, lines 1..4 {\n'
            '    use "@system/rgb-split"\n'
            '    use "@system/line fade" @ v1\n'
            '  }\n'
        )
        self.assertEqual(plan["sections"][0]["uses"], [
            {"strategy": "rgb-split", "version": None, "namespace": "system"},
            {"strategy": "line fade", "version": 1, "namespace": "system"},
        ])

    def test_unknown_system_strategy_is_an_error(self):
        with self.assertRaises(DSLError) as ctx:
            self._playbook(
                '  section intro, lines 1..4 {\n'
                '    use "@system/no-such-strategy"\n'
                '  }\n'
            )
        self.assertIn('unknown system strategy "no-such-strategy"',
                      str(ctx.exception))
        self.assertIn("system library has", str(ctx.exception))

    def test_handle_without_registry_is_recorded(self):
        plan = self._playbook(
            '  section intro, lines 1..4 {\n'
            '    use "@oz/kitchen sink"\n'
            '  }\n'
        )
        self.assertEqual(plan["sections"][0]["uses"], [
            {"strategy": "kitchen sink", "version": None, "namespace": "oz"},
        ])

    def test_handle_with_registry(self):
        plan = self._playbook(
            '  section intro, lines 1..4 {\n'
            '    use "@oz/kitchen sink"\n'
            '  }\n',
            namespaces={"oz": {"kitchen sink", "the slam"}},
        )
        self.assertEqual(
            plan["sections"][0]["uses"][0]["namespace"], "oz",
        )

    def test_handle_missing_from_registry_is_an_error(self):
        with self.assertRaises(DSLError) as ctx:
            self._playbook(
                '  section intro, lines 1..4 {\n'
                '    use "@nobody/kitchen sink"\n'
                '  }\n',
                namespaces={"oz": {"kitchen sink"}},
            )
        self.assertIn('unknown namespace "@nobody"', str(ctx.exception))

    def test_strategy_missing_from_handle_registry_is_an_error(self):
        with self.assertRaises(DSLError) as ctx:
            self._playbook(
                '  section intro, lines 1..4 {\n'
                '    use "@oz/no-such-strategy"\n'
                '  }\n',
                namespaces={"oz": {"kitchen sink"}},
            )
        self.assertIn('unknown strategy "no-such-strategy" in namespace "@oz"',
                      str(ctx.exception))

    def test_slash_without_namespace_is_an_error(self):
        with self.assertRaises(DSLError) as ctx:
            self._playbook(
                '  section intro, lines 1..4 {\n'
                '    use "oz/kitchen sink"\n'
                '  }\n'
            )
        self.assertIn('needs a namespace', str(ctx.exception))

    def test_unqualified_use_has_no_namespace_key(self):
        plan = self._playbook(
            '  section intro, lines 1..4 {\n'
            '    use "the slam"\n'
            '  }\n'
        )
        self.assertEqual(plan["sections"][0]["uses"], [
            {"strategy": "the slam", "version": None},
        ])


class TestBuildDirective(unittest.TestCase):
    def _playbook(self, body):
        return compile_source(
            'playbook "p" for song demo_song {\n' + body + "\n}\n",
            filename="p.play",
        )

    def test_build_lines_defaults(self):
        plan = self._playbook(
            '  section verse, lines 5..22 {\n'
            '    build lines 5..22\n'
            '  }\n'
        )
        build = plan["sections"][0]["directives"][0]
        self.assertEqual(build, {
            "kind": "build", "target": {"lines": [5, 22]},
            "shape": "square", "persist": "section", "moves": [],
        })

    def test_build_group_with_shape_persist_and_block(self):
        plan = self._playbook(
            '  group hook = lines 23..30\n'
            '  section hook, lines 23..30 {\n'
            '    build group[hook] as arc, radius 400, sweep 90, '
            'persist song {\n'
            '      scale: 0.5 -> 1.0, 0.25s fixed, ease-out-back\n'
            '    }\n'
            '  }\n'
        )
        build = plan["sections"][0]["directives"][0]
        self.assertEqual(build["shape"], "arc")
        self.assertEqual(build["persist"], "song")
        self.assertEqual(build["target"], {"kind": "group", "name": "hook"})
        self.assertEqual(len(build["moves"]), 1)
        self.assertEqual(build["moves"][0]["attribute"], "scale")
        self.assertEqual(build["arc"], {
            "radius": {"value": 400, "unit": "px"},
            "sweep": {"value": 90, "unit": "deg"},
            "center": None,
            "orientation": "tangent",
            "flip": False,
        })

    def test_build_word_range_target(self):
        plan = self._playbook(
            '  section intro, lines 1..4 {\n'
            '    build words 2..5 of line 3 as row\n'
            '  }\n'
        )
        build = plan["sections"][0]["directives"][0]
        self.assertEqual(build["target"], {"line": 3, "words": [2, 5]})
        self.assertEqual(build["shape"], "row")

    def test_build_column_shape_compiles(self):
        # column is a supported build shape: a single column of
        # lyric-line rows (same slot layout as square/grid/row).
        plan = self._playbook(
            '  section verse, lines 61..68 {\n'
            '    build lines 61..64 as column, persist section {\n'
            '      position: (0px, 160px) -> (0px, 0px), 0.2s fixed, '
            'ease-out-quad\n'
            '    }\n'
            '  }\n'
        )
        build = plan["sections"][0]["directives"][0]
        self.assertEqual(build["shape"], "column")
        self.assertEqual(build["persist"], "section")
        self.assertEqual(build["target"], {"lines": [61, 64]})
        self.assertEqual(len(build["moves"]), 1)

    def test_build_arc_full_params(self):
        # arc is a real shape again in 0.8.3, with geometry: radius,
        # sweep, center, orientation. every clause written out.
        plan = self._playbook(
            '  section hook, lines 23..30 {\n'
            '    build lines 23..30 as arc, radius 500px, sweep 120deg, '
            'center (512, 600), orientation upright, persist song\n'
            '  }\n'
        )
        build = plan["sections"][0]["directives"][0]
        self.assertEqual(build["shape"], "arc")
        self.assertEqual(build["arc"], {
            "radius": {"value": 500, "unit": "px"},
            "sweep": {"value": 120, "unit": "deg"},
            "center": {"x": {"value": 512, "unit": "px"},
                       "y": {"value": 600, "unit": "px"}},
            "orientation": "upright",
            "flip": False,
        })

    def test_build_arc_defaults(self):
        # bare `as arc`: radius 400, sweep 90, stage centre (None
        # here — the renderer defaults it), orientation tangent,
        # flip off.
        plan = self._playbook(
            '  section hook, lines 23..30 {\n'
            '    build lines 23..30 as arc, persist section\n'
            '  }\n'
        )
        build = plan["sections"][0]["directives"][0]
        self.assertEqual(build["shape"], "arc")
        self.assertEqual(build["arc"], {
            "radius": {"value": 400, "unit": "px"},
            "sweep": {"value": 90, "unit": "deg"},
            "center": None,
            "orientation": "tangent",
            "flip": False,
        })

    def test_build_arc_bad_radius_is_an_error(self):
        for bad in ("radius 0", "radius -10"):
            with self.assertRaises(DSLError) as ctx:
                self._playbook(
                    '  section hook, lines 23..30 {\n'
                    f'    build lines 23..30 as arc, {bad}\n'
                    '  }\n'
                )
            self.assertIn("radius must be > 0", str(ctx.exception))

    def test_build_arc_bad_sweep_is_an_error(self):
        for bad in ("sweep 0", "sweep 361"):
            with self.assertRaises(DSLError) as ctx:
                self._playbook(
                    '  section hook, lines 23..30 {\n'
                    f'    build lines 23..30 as arc, {bad}\n'
                    '  }\n'
                )
            self.assertIn("sweep must be over 0 and at most 360",
                          str(ctx.exception))

    def test_build_arc_bad_orientation_is_an_error(self):
        with self.assertRaises(DSLError) as ctx:
            self._playbook(
                '  section hook, lines 23..30 {\n'
                '    build lines 23..30 as arc, orientation sideways\n'
                '  }\n'
            )
        self.assertIn("unknown arc orientation", str(ctx.exception))

    def test_build_arc_flip_compiles(self):
        # 0.8.4: bare `flip` clause — a smile (bottom of the
        # circle) instead of a rainbow. carried into the JSON.
        plan = self._playbook(
            '  section hook, lines 23..30 {\n'
            '    build lines 23..30 as arc, radius 400, sweep 180, '
            'flip, persist section\n'
            '  }\n'
        )
        build = plan["sections"][0]["directives"][0]
        self.assertEqual(build["shape"], "arc")
        self.assertEqual(build["arc"], {
            "radius": {"value": 400, "unit": "px"},
            "sweep": {"value": 180, "unit": "deg"},
            "center": None,
            "orientation": "tangent",
            "flip": True,
        })

    def test_build_arc_flip_with_upright_compiles(self):
        # flip composes with orientation upright: unrotated words
        # placed on the smile.
        plan = self._playbook(
            '  section hook, lines 23..30 {\n'
            '    build lines 23..30 as arc, flip, orientation '
            'upright, persist section\n'
            '  }\n'
        )
        build = plan["sections"][0]["directives"][0]
        self.assertEqual(build["arc"]["flip"], True)
        self.assertEqual(build["arc"]["orientation"], "upright")

    def test_build_arc_flip_on_square_is_an_error(self):
        with self.assertRaises(DSLError) as ctx:
            self._playbook(
                '  section intro, lines 1..4 {\n'
                '    build lines 1..4 as square, flip\n'
                '  }\n'
            )
        self.assertIn("only applies to an arc build", str(ctx.exception))

    def test_build_arc_flip_twice_is_an_error(self):
        with self.assertRaises(DSLError) as ctx:
            self._playbook(
                '  section hook, lines 23..30 {\n'
                '    build lines 23..30 as arc, flip, flip\n'
                '  }\n'
            )
        self.assertIn("flip given twice", str(ctx.exception))

    def test_build_arc_clause_on_square_is_an_error(self):
        with self.assertRaises(DSLError) as ctx:
            self._playbook(
                '  section intro, lines 1..4 {\n'
                '    build lines 1..4 as square, radius 400\n'
                '  }\n'
            )
        self.assertIn("only applies to an arc build", str(ctx.exception))

    def test_build_unknown_shape_is_an_error(self):
        with self.assertRaises(DSLError) as ctx:
            self._playbook(
                '  section intro, lines 1..4 {\n'
                '    build lines 1..4 as pyramid\n'
                '  }\n'
            )
        self.assertIn("unknown build shape", str(ctx.exception))

    def test_build_inside_create_is_an_error(self):
        with self.assertRaises(DSLError) as ctx:
            compile_source(
                'strategy "t" {\n'
                '  create dust {\n'
                '    build lines 1..4 as square\n'
                '  }\n'
                '}\n',
                filename="t.strat",
            )
        self.assertIn("can't nest", str(ctx.exception))


class TestTimeOnlySections(unittest.TestCase):
    def test_time_only_section(self):
        plan = compile_source(
            'playbook "p" for song demo_song {\n'
            '  section bridge, from 1:24 to 1:40 {\n'
            '    use "line fade"\n'
            '  }\n'
            '}\n',
            filename="p.play",
        )
        section = plan["sections"][0]
        self.assertIsNone(section["range"])
        self.assertEqual(section["time"], {"start": 84, "end": 100})

    def test_time_only_section_seconds_form(self):
        plan = compile_source(
            'playbook "p" for song demo_song {\n'
            '  section bridge, from 84s to 100s {\n'
            '    use "line fade"\n'
            '  }\n'
            '}\n',
            filename="p.play",
        )
        self.assertEqual(plan["sections"][0]["time"],
                         {"start": 84, "end": 100})

    def test_section_with_neither_range_nor_time_is_an_error(self):
        with self.assertRaises(DSLError) as ctx:
            compile_source(
                'playbook "p" for song demo_song {\n'
                '  section bridge {\n'
                '    use "line fade"\n'
                '  }\n'
                '}\n',
                filename="p.play",
            )
        self.assertIn("expected ','", str(ctx.exception))

    def test_section_end_before_start_is_an_error(self):
        with self.assertRaises(DSLError) as ctx:
            compile_source(
                'playbook "p" for song demo_song {\n'
                '  section bridge, from 1:40 to 1:24 {\n'
                '    use "line fade"\n'
                '  }\n'
                '}\n',
                filename="p.play",
            )
        self.assertIn("end", str(ctx.exception))


class TestPhrasePerLine(unittest.TestCase):
    # (0.9.3) `phrase per line`: each lyric line in the section is
    # its own phrase, so line elements exit at their own line's end
    # instead of piling up until the phrase end.
    def test_phrase_per_line_in_section_compiles(self):
        plan = compile_source(
            'playbook "p" for song demo_song {\n'
            '  section verse, lines 1..3 {\n'
            '    phrase per line\n'
            '    use "@system/line fade"\n'
            '  }\n'
            '  section chorus, lines 4..6 {\n'
            '    use "@system/line fade"\n'
            '  }\n'
            '}\n',
            filename="p.play",
        )
        self.assertTrue(plan["sections"][0]["phrase_per_line"])
        self.assertNotIn("phrase_per_line", plan["sections"][1])

    def test_phrase_per_line_in_time_only_section_is_an_error(self):
        with self.assertRaises(DSLError) as ctx:
            compile_source(
                'playbook "p" for song demo_song {\n'
                '  section bridge, from 1:24 to 1:40 {\n'
                '    phrase per line\n'
                '  }\n'
                '}\n',
                filename="p.play",
            )
        self.assertIn("lyric range", str(ctx.exception))

    def test_phrase_per_line_in_strategy_is_an_error(self):
        with self.assertRaises(DSLError) as ctx:
            compile_source(
                'strategy "s" {\n'
                '  phrase per line\n'
                '}\n',
                filename="s.strat",
            )
        self.assertIn("belongs in a section", str(ctx.exception))

    def test_phrase_per_line_twice_is_an_error(self):
        with self.assertRaises(DSLError) as ctx:
            compile_source(
                'playbook "p" for song demo_song {\n'
                '  section verse, lines 1..3 {\n'
                '    phrase per line\n'
                '    phrase per line\n'
                '  }\n'
                '}\n',
                filename="p.play",
            )
        self.assertIn("already set", str(ctx.exception))


class TestSystemLibrary(unittest.TestCase):
    def test_library_loads_and_compiles(self):
        from dsl.system_library import list_system_strategies, system_names

        names = system_names()
        self.assertEqual(names, {
            "rgb-split", "scanlines", "flicker", "line fade",
            "word fly-in", "scale pop", "letter reveal", "tracking spread",
        })
        plans = list_system_strategies()
        self.assertEqual(set(plans), set(names))
        for name, plan in plans.items():
            self.assertEqual(plan["format"], "kinetic-staging-plan")
            self.assertEqual(plan["format_version"], 2)
            self.assertEqual(plan["kind"], "strategy")
            self.assertEqual(plan["name"], name)
            json.dumps(plan)

    def test_sugar_bare_name(self):
        plan = compile_source(
            'playbook "p" for song demo_song {\n'
            '  section hook, lines 23..30 {\n'
            '    rgb-split\n'
            '  }\n'
            '}\n',
            filename="p.play",
        )
        self.assertEqual(plan["sections"][0]["uses"], [
            {"strategy": "rgb-split", "version": None, "namespace": "system"},
        ])

    def test_sugar_with_target_and_hyphenated_name(self):
        plan = compile_source(
            'playbook "p" for song demo_song {\n'
            '  section hook, lines 23..30 {\n'
            '    scanlines on word[3]\n'
            '    line-fade\n'
            '  }\n'
            '}\n',
            filename="p.play",
        )
        uses = plan["sections"][0]["uses"]
        self.assertEqual(uses[0], {
            "strategy": "scanlines", "version": None, "namespace": "system",
            "target": {"kind": "word", "index": 3},
        })
        # line-fade (hyphens) is sugar for the "line fade" strategy
        self.assertEqual(uses[1]["strategy"], "line fade")
        self.assertEqual(uses[1]["namespace"], "system")

    def test_unknown_bare_word_still_errors(self):
        with self.assertRaises(DSLError) as ctx:
            compile_source(
                'playbook "p" for song demo_song {\n'
                '  section hook, lines 23..30 {\n'
                '    wobble\n'
                '  }\n'
                '}\n',
                filename="p.play",
            )
        self.assertIn("unexpected", str(ctx.exception))


class TestStrategyUses(unittest.TestCase):
    def test_strategy_may_layer_other_strategies(self):
        plan = compile_source(
            'strategy "glitchy" version 1 {\n'
            '  layout: center-stack\n'
            '  target: word\n'
            '  scale: 1.4 -> 1.0, 0.35s fixed, ease-out-back\n'
            '  rgb-split\n'
            '  use "@system/flicker"\n'
            '}\n',
            filename="g.strat",
        )
        self.assertEqual(plan["uses"], [
            {"strategy": "rgb-split", "version": None, "namespace": "system"},
            {"strategy": "flicker", "version": None, "namespace": "system"},
        ])

    def test_strategy_without_uses_has_no_uses_key(self):
        plan = compile_source(_load("the-slam.strat"), filename="the-slam.strat")
        self.assertNotIn("uses", plan)


class TestPlaybookTopLevel(unittest.TestCase):
    def test_top_level_prims_and_links_are_kept(self):
        # v0.1 parsed them and silently dropped them; v0.2 keeps them.
        plan = compile_source(
            'playbook "p" for song demo_song {\n'
            '  prim "drop" = rotation: -38deg -> 0deg, 0.35s fixed\n'
            '  when "drop" lands then create dust at word corner\n'
            '  section intro, lines 1..4 {\n'
            '    use "line fade"\n'
            '  }\n'
            '}\n',
            filename="p.play",
        )
        self.assertEqual(len(plan["moves"]), 1)
        self.assertEqual(plan["moves"][0]["name"], "drop")
        self.assertEqual(len(plan["links"]), 1)

    def test_layout_in_a_playbook_is_an_error(self):
        with self.assertRaises(DSLError) as ctx:
            compile_source(
                'playbook "p" for song demo_song {\n'
                '  layout: line\n'
                '}\n',
                filename="p.play",
            )
        self.assertIn("layout belongs", str(ctx.exception))

    def test_group_inside_a_section_is_an_error(self):
        with self.assertRaises(DSLError) as ctx:
            compile_source(
                'playbook "p" for song demo_song {\n'
                '  section intro, lines 1..4 {\n'
                '    group hook = lines 1..4\n'
                '  }\n'
                '}\n',
                filename="p.play",
            )
        self.assertIn("playbook or strategy level", str(ctx.exception))


class TestFractionalStretch(unittest.TestCase):
    # 0.8.5: `stretch <rational>` — a fraction of the element's
    # window. the V4 tracking-spread shape (spread over half the
    # window, close over the other half) is the motivating case.

    def _strategy(self, body):
        return compile_source(
            'strategy "t" {\n' + body + "\n}\n", filename="t.strat",
        )

    def test_stretch_half_fraction(self):
        plan = self._strategy(
            '  tracking: 0px -> 26px, stretch 1/2\n'
        )
        self.assertEqual(plan["moves"][0]["duration"], {
            "mode": "stretch", "fraction": {"num": 1, "den": 2},
        })

    def test_stretch_fraction_forms_are_the_same_value(self):
        # decimals, fractions and percentages all mean the same
        # value, per the spec's numbers section.
        for form in ("1/2", "0.5", "50%"):
            plan = self._strategy(
                f'  tracking: 0px -> 26px, stretch {form}\n'
            )
            self.assertEqual(plan["moves"][0]["duration"], {
                "mode": "stretch", "fraction": {"num": 1, "den": 2},
            })

    def test_stretch_fraction_reduces(self):
        plan = self._strategy('  tracking: 0px -> 26px, stretch 2/4\n')
        self.assertEqual(plan["moves"][0]["duration"], {
            "mode": "stretch", "fraction": {"num": 1, "den": 2},
        })
        plan = self._strategy('  tracking: 0px -> 26px, stretch 1/3\n')
        self.assertEqual(plan["moves"][0]["duration"], {
            "mode": "stretch", "fraction": {"num": 1, "den": 3},
        })

    def test_stretch_one_is_the_full_window(self):
        plan = self._strategy('  tracking: 0px -> 26px, stretch 1\n')
        self.assertEqual(plan["moves"][0]["duration"], {
            "mode": "stretch", "fraction": {"num": 1, "den": 1},
        })

    def test_plain_stretch_is_unchanged(self):
        # no fraction key at all: v0.2 playbooks compile byte-identical.
        plan = self._strategy('  tracking: 0px -> 26px, stretch\n')
        self.assertEqual(plan["moves"][0]["duration"], {"mode": "stretch"})

    def test_over_stretch_fraction(self):
        plan = self._strategy(
            '  tracking: 0px -> 26px, over stretch 1/2\n'
        )
        self.assertEqual(plan["moves"][0]["duration"], {
            "mode": "stretch", "fraction": {"num": 1, "den": 2},
        })

    def test_stretch_fraction_with_other_clauses(self):
        plan = self._strategy(
            '  tracking: 0px -> 26px, stretch 1/2, ease-in-out-cubic, '
            'hold 0.1s\n'
        )
        move = plan["moves"][0]
        self.assertEqual(move["duration"], {
            "mode": "stretch", "fraction": {"num": 1, "den": 2},
        })
        self.assertEqual(move["easing"], "ease_in_out_cubic")
        self.assertEqual(move["hold"], 0.1)

    def test_v4_spread_close_shape_compiles(self):
        # the exact v2 shape, not the proof's full-window + snap
        # approximation: spread over half the window, close over the
        # other half, the close fired by the tracking condition.
        plan = compile_source(
            'playbook "p" for song demo_song {\n'
            '  section v4, lines 53..60 {\n'
            '    tracking word[1] of line[53], 0px -> 36px, stretch 1/2, '
            'ease-in-out-cubic\n'
            '    when word[1] of line[53].tracking >= 36 then '
            'tracking: 36px -> 0px, stretch 1/2, ease-in-out-cubic, '
            'on word[1] of line[53]\n'
            '  }\n'
            '}\n',
            filename="p.play",
        )
        section = plan["sections"][0]
        self.assertEqual(section["moves"][0]["duration"], {
            "mode": "stretch", "fraction": {"num": 1, "den": 2},
        })
        self.assertEqual(section["links"][0]["action"]["duration"], {
            "mode": "stretch", "fraction": {"num": 1, "den": 2},
        })

    def test_stretch_zero_is_an_error(self):
        with self.assertRaises(DSLError) as ctx:
            self._strategy('  tracking: 0px -> 26px, stretch 0\n')
        self.assertIn("over 0 and at most 1", str(ctx.exception))

    def test_stretch_over_one_is_an_error(self):
        for form in ("2", "3/2", "150%"):
            with self.assertRaises(DSLError) as ctx:
                self._strategy(
                    f'  tracking: 0px -> 26px, stretch {form}\n'
                )
            self.assertIn("over 0 and at most 1", str(ctx.exception))

    def test_stretch_negative_is_an_error(self):
        with self.assertRaises(DSLError) as ctx:
            self._strategy('  tracking: 0px -> 26px, stretch -1/2\n')
        self.assertIn("over 0 and at most 1", str(ctx.exception))

    def test_stretch_with_a_unit_is_an_error(self):
        # a fraction is a bare number, not a duration.
        with self.assertRaises(DSLError) as ctx:
            self._strategy('  tracking: 0px -> 26px, stretch 0.5s\n')
        self.assertIn("bare number", str(ctx.exception))

    def test_fraction_literal_works_elsewhere_a_number_does(self):
        # the lexer change is general: 1/2 is a number wherever a
        # bare number is read.
        plan = self._strategy('  opacity: 0 -> 1, stretch, stagger 1/2\n')
        self.assertEqual(plan["moves"][0]["stagger"], 0.5)


class TestVoices(unittest.TestCase):
    # (0.9.5) `voices { name: color, ... }` on a playbook and
    # `, voice <name>` on a section header: who delivers the section,
    # and what color the renderer draws them in.

    def _playbook(self, body):
        return compile_source(
            'playbook "p" for song demo_song {\n' + body + "\n}\n",
            filename="p.play",
        )

    def test_voices_block_and_section_voice(self):
        plan = self._playbook(
            '  voices {\n'
            '    dj: #00ff66,\n'
            '    oz: #ff00c8\n'
            '  }\n'
            '  section verse-1a, lines 2..4, voice dj {\n'
            '    phrase per line\n'
            '    use "@system/line fade"\n'
            '  }\n'
            '  section verse-3, lines 5..6, voice oz {\n'
            '    phrase per line\n'
            '    on line { opacity: 0 -> 1, stretch }\n'
            '  }\n'
        )
        self.assertEqual(plan["voices"], {"dj": "#00ff66", "oz": "#ff00c8"})
        self.assertEqual(plan["sections"][0]["voice"], "dj")
        self.assertEqual(plan["sections"][1]["voice"], "oz")

    def test_voice_on_time_only_section(self):
        plan = self._playbook(
            '  voices { dj: #00ff66 }\n'
            '  section intro, from 0:00 to 0:18, voice dj {\n'
            '    create titleswell as text "hi", lifetime 18s {\n'
            '      opacity: 0 -> 1, 6s fixed\n'
            '    }\n'
            '  }\n'
        )
        section = plan["sections"][0]
        self.assertIsNone(section["range"])
        self.assertEqual(section["voice"], "dj")

    def test_voice_after_range_and_time(self):
        plan = self._playbook(
            '  voices { dj: #00ff66 }\n'
            '  section intro, lines 1..4, from 0:00 to 0:24, voice dj {\n'
            '    use "line fade"\n'
            '  }\n'
        )
        section = plan["sections"][0]
        self.assertEqual(section["range"], {"lines": [1, 4]})
        self.assertEqual(section["time"], {"start": 0, "end": 24})
        self.assertEqual(section["voice"], "dj")

    def test_section_without_voice_has_no_voice_key(self):
        # additive: existing playbooks compile byte-identical.
        plan = self._playbook(
            '  section verse-1a, lines 2..4 {\n'
            '    phrase per line\n'
            '    use "@system/line fade"\n'
            '  }\n'
        )
        self.assertNotIn("voices", plan)
        self.assertNotIn("voice", plan["sections"][0])

    def test_named_color_in_voices_block(self):
        plan = self._playbook(
            '  voices { dj: green, oz: pink }\n'
            '  section v, lines 1..2, voice dj {\n'
            '    use "line fade"\n'
            '  }\n'
        )
        self.assertEqual(plan["voices"], {"dj": "#00ff66", "oz": "#ff00c8"})

    def test_undeclared_voice_is_an_error_with_location(self):
        with self.assertRaises(DSLError) as ctx:
            self._playbook(
                '  voices { dj: #00ff66 }\n'
                '  section v, lines 1..2, voice oz {\n'
                '    use "line fade"\n'
                '  }\n'
            )
        err = ctx.exception
        self.assertIn('voice "oz"', str(err))
        self.assertIn("not declared", str(err))
        self.assertEqual(err.line, 3)

    def test_duplicate_voice_is_an_error(self):
        with self.assertRaises(DSLError) as ctx:
            self._playbook('  voices { dj: #00ff66, dj: #ff00c8 }\n')
        self.assertIn("declared twice", str(ctx.exception))

    def test_empty_voices_block_is_an_error(self):
        with self.assertRaises(DSLError) as ctx:
            self._playbook('  voices { }\n')
        self.assertIn("no voices", str(ctx.exception))

    def test_voices_in_strategy_is_an_error(self):
        with self.assertRaises(DSLError) as ctx:
            compile_source(
                'strategy "t" {\n'
                '  layout: line\n'
                '  target: word\n'
                '  voices { dj: #00ff66 }\n'
                '  opacity: 0 -> 1, stretch\n'
                '}\n',
                filename="t.strat",
            )
        self.assertIn("voices belong in a playbook", str(ctx.exception))

    def test_voices_block_twice_is_an_error(self):
        with self.assertRaises(DSLError) as ctx:
            self._playbook(
                '  voices { dj: #00ff66 }\n'
                '  voices { oz: #ff00c8 }\n'
            )
        self.assertIn("voices is already set", str(ctx.exception))


class TestBackground(unittest.TestCase):
    # (0.9.8) `background ...` in a section body: footage (or a
    # generative animation) playing underneath the type, and
    # `output W x H [, F fps]` at the top of a playbook.

    def _playbook(self, body):
        return compile_source(
            'playbook "p" for song demo_song {\n' + body + "\n}\n",
            filename="p.play",
        )

    def _section(self, body):
        return self._playbook(
            '  section s, lines 1..4 {\n' + body + "\n  }\n"
        )["sections"][0]

    def test_footage_background(self):
        section = self._section(
            '    background footage "dracula-flow-3.mp4"\n'
            '    use "line fade"\n'
        )
        self.assertEqual(section["background"],
                         {"kind": "footage",
                          "asset": "dracula-flow-3.mp4"})

    def test_footage_background_with_dim(self):
        section = self._section(
            '    background footage "dracula-flow-3.mp4", dim 0.3\n'
            '    use "line fade"\n'
        )
        self.assertEqual(section["background"]["dim"], 0.3)

    def test_sample_background(self):
        section = self._section(
            '    background sample "dracula-flow-3.mp4", seed 7, '
            'hold 0.5s, group 3\n'
            '    rgb-split\n'
        )
        self.assertEqual(section["background"],
                         {"kind": "sample",
                          "asset": "dracula-flow-3.mp4",
                          "seed": 7, "hold": 0.5, "group": 3})

    def test_sample_defaults_are_omitted(self):
        # only what the playbook wrote is in the JSON; the renderer
        # fills hold/group from its defaults (0.5s / 1 frame).
        section = self._section(
            '    background sample "dracula-flow-3.mp4", seed 7\n'
            '    rgb-split\n'
        )
        self.assertEqual(section["background"],
                         {"kind": "sample",
                          "asset": "dracula-flow-3.mp4", "seed": 7})

    def test_clip_background_mm_ss(self):
        section = self._section(
            '    background clip "dracula-flow-3.mp4", '
            'from 1:12.5 to 1:18\n'
            '    use "line fade"\n'
        )
        self.assertEqual(section["background"],
                         {"kind": "clip",
                          "asset": "dracula-flow-3.mp4",
                          "start": 72.5, "end": 78})

    def test_clip_background_seconds(self):
        section = self._section(
            '    background clip "dracula-flow-3.mp4", '
            'from 72.5s to 78s, dim 35%\n'
            '    use "line fade"\n'
        )
        self.assertEqual(section["background"]["start"], 72.5)
        self.assertEqual(section["background"]["end"], 78)
        self.assertAlmostEqual(section["background"]["dim"], 0.35)

    def test_animation_background(self):
        section = self._section(
            '    background animation "plasma", dim 0.2\n'
            '    use "line fade"\n'
        )
        self.assertEqual(section["background"],
                         {"kind": "animation", "source": "plasma",
                          "dim": 0.2})

    def test_section_without_background_has_no_key(self):
        # additive: existing playbooks compile byte-identical.
        section = self._section('    use "line fade"\n')
        self.assertNotIn("background", section)

    def test_sample_without_seed_is_an_error(self):
        with self.assertRaises(DSLError) as ctx:
            self._section(
                '    background sample "dracula-flow-3.mp4"\n'
                '    rgb-split\n'
            )
        self.assertIn("needs a seed", str(ctx.exception))

    def test_clip_without_range_is_an_error(self):
        with self.assertRaises(DSLError) as ctx:
            self._section(
                '    background clip "dracula-flow-3.mp4"\n'
                '    use "line fade"\n'
            )
        self.assertIn("needs a time range", str(ctx.exception))

    def test_clip_end_before_start_is_an_error(self):
        with self.assertRaises(DSLError) as ctx:
            self._section(
                '    background clip "dracula-flow-3.mp4", '
                'from 1:18 to 1:12.5\n'
                '    use "line fade"\n'
            )
        self.assertIn("comes before", str(ctx.exception))

    def test_dim_out_of_range_is_an_error(self):
        for dim in ("1.5", "-0.1", "150%"):
            with self.assertRaises(DSLError) as ctx:
                self._section(
                    f'    background footage "x.mp4", dim {dim}\n'
                    '    use "line fade"\n'
                )
            self.assertIn("between 0 and 1", str(ctx.exception))

    def test_seed_must_be_a_whole_non_negative_number(self):
        for seed in ("-1", "1.5"):
            with self.assertRaises(DSLError) as ctx:
                self._section(
                    f'    background sample "x.mp4", seed {seed}\n'
                    '    rgb-split\n'
                )
            self.assertIn("seed", str(ctx.exception))

    def test_group_must_be_at_least_one(self):
        with self.assertRaises(DSLError) as ctx:
            self._section(
                '    background sample "x.mp4", seed 7, group 0\n'
                '    rgb-split\n'
            )
        self.assertIn("group", str(ctx.exception))

    def test_seed_on_footage_is_an_error(self):
        with self.assertRaises(DSLError) as ctx:
            self._section(
                '    background footage "x.mp4", seed 7\n'
                '    use "line fade"\n'
            )
        self.assertIn("belongs on a sample", str(ctx.exception))

    def test_from_on_footage_is_an_error(self):
        with self.assertRaises(DSLError) as ctx:
            self._section(
                '    background footage "x.mp4", from 0s to 5s\n'
                '    use "line fade"\n'
            )
        self.assertIn("belongs on a clip", str(ctx.exception))

    def test_asset_name_must_be_a_bare_filename(self):
        for name in ("dir/x.mp4", "../x.mp4", "/abs/x.mp4",
                     ".hidden.mp4"):
            with self.assertRaises(DSLError) as ctx:
                self._section(
                    f'    background footage "{name}"\n'
                    '    use "line fade"\n'
                )
            self.assertIn("bare filename", str(ctx.exception))

    def test_two_backgrounds_in_one_section_is_an_error(self):
        with self.assertRaises(DSLError) as ctx:
            self._section(
                '    background footage "a.mp4"\n'
                '    background footage "b.mp4"\n'
                '    use "line fade"\n'
            )
        self.assertIn("already set", str(ctx.exception))

    def test_background_in_strategy_is_an_error(self):
        with self.assertRaises(DSLError) as ctx:
            compile_source(
                'strategy "t" {\n'
                '  layout: line\n'
                '  target: word\n'
                '  background footage "x.mp4"\n'
                '  opacity: 0 -> 1, stretch\n'
                '}\n',
                filename="t.strat",
            )
        self.assertIn("belongs in a section", str(ctx.exception))

    def test_background_at_playbook_top_level_is_an_error(self):
        with self.assertRaises(DSLError) as ctx:
            self._playbook('  background footage "x.mp4"\n')
        self.assertIn("belongs in a section", str(ctx.exception))

    def test_unknown_background_kind_is_an_error(self):
        with self.assertRaises(DSLError) as ctx:
            self._section(
                '    background hologram "x.mp4"\n'
                '    use "line fade"\n'
            )
        self.assertIn("unknown background kind", str(ctx.exception))

    def test_output_size_and_fps(self):
        plan = self._playbook(
            '  output 1280 x 720, 24 fps\n'
            '  section s, lines 1..4 {\n'
            '    use "line fade"\n'
            '  }\n'
        )
        self.assertEqual(plan["output"],
                         {"width": 1280, "height": 720, "fps": 24})

    def test_output_fps_defaults_to_24(self):
        plan = self._playbook(
            '  output 1920 x 1080\n'
            '  section s, lines 1..4 {\n'
            '    use "line fade"\n'
            '  }\n'
        )
        self.assertEqual(plan["output"],
                         {"width": 1920, "height": 1080, "fps": 24})

    def test_playbook_without_output_has_no_key(self):
        plan = self._playbook(
            '  section s, lines 1..4 {\n'
            '    use "line fade"\n'
            '  }\n'
        )
        self.assertNotIn("output", plan)

    def test_output_must_be_sane_pixels(self):
        for output in ("output 0 x 720", "output 5000 x 720",
                       "output 1280.5 x 720", "output 1280 x 720, 0 fps",
                       "output 1280 x 720, 120 fps"):
            with self.assertRaises(DSLError) as ctx:
                self._playbook(
                    f'  {output}\n'
                    '  section s, lines 1..4 {\n'
                    '    use "line fade"\n'
                    '  }\n'
                )
            self.assertIn("output", str(ctx.exception))

    def test_output_in_strategy_is_an_error(self):
        with self.assertRaises(DSLError) as ctx:
            compile_source(
                'strategy "t" {\n'
                '  layout: line\n'
                '  target: word\n'
                '  output 1280 x 720\n'
                '  opacity: 0 -> 1, stretch\n'
                '}\n',
                filename="t.strat",
            )
        self.assertIn("belongs at the top of a playbook",
                      str(ctx.exception))

    def test_output_twice_is_an_error(self):
        with self.assertRaises(DSLError) as ctx:
            self._playbook(
                '  output 1280 x 720\n'
                '  output 1920 x 1080\n'
            )
        self.assertIn("already set", str(ctx.exception))

    def test_background_example_compiles(self):
        plan = compile_source(_load("background.play"),
                              filename="background.play")
        self.assertEqual(plan["kind"], "playbook")
        self.assertEqual(plan["output"],
                         {"width": 1280, "height": 720, "fps": 24})
        kinds = [s["background"]["kind"]
                 for s in plan["sections"]]
        self.assertEqual(kinds, ["footage", "sample", "clip"])


if __name__ == "__main__":
    unittest.main()
