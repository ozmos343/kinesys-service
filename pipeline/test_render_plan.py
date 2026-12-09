"""Tests for pipeline/render_plan.py (0.9.6).

Word elements replace a line element, never layer over it; link
triggers and create anchors never build throwaway elements.

Run from ~/workspace/kinesys-service/pipeline:
    python -m unittest test_render_plan -v
"""
import unittest

import render_plan as rp


def _words():
    # two lines: line 1 "alpha beta gamma" 10.0-11.6, line 2
    # "delta epsilon" 12.0-13.0.
    return [
        {"word": "alpha", "start": 10.0, "end": 10.4, "line": 1,
         "voice": "dj", "method": "matched"},
        {"word": "beta", "start": 10.5, "end": 10.9, "line": 1,
         "voice": "dj", "method": "matched"},
        {"word": "gamma", "start": 11.0, "end": 11.6, "line": 1,
         "voice": "dj", "method": "matched"},
        {"word": "delta", "start": 12.0, "end": 12.4, "line": 2,
         "voice": "oz", "method": "matched"},
        {"word": "epsilon", "start": 12.5, "end": 13.0, "line": 2,
         "voice": "oz", "method": "matched"},
    ]


def _events():
    return [
        {"line": 1, "start": 10.0, "end": 11.6, "voice": "solo",
         "text": "alpha beta gamma"},
        {"line": 2, "start": 12.0, "end": 13.0, "voice": "solo",
         "text": "delta epsilon"},
    ]


def _prim(attr, frm, to, target, dur=0.25):
    return {"kind": "prim", "attribute": attr,
            "target": target, "from": frm, "to": to,
            "duration": {"mode": "fixed", "value": dur},
            "easing": "ease_out_quad", "hold": 0, "stagger": None}


def _ring_link(line_no):
    return {"kind": "link",
            "trigger": {"target": {"kind": "word", "index": 1,
                                   "line": line_no},
                        "event": "starts"},
            "action": {"kind": "create", "name": "ring",
                       "unit": {"kind": "text", "content": "ring"},
                       "anchor": {"target": {"kind": "word"},
                                  "place": "center"},
                       "duration": {"mode": "fixed", "value": 0.3},
                       "lifetime": 0.6, "moves": [],
                       "spawned_target": {"kind": "spawned",
                                          "name": "ring"}}}


class TestSplit(unittest.TestCase):
    def _ctx(self, plan):
        colors = dict(rp.DEFAULT_COLORS)
        colors["dj"] = (0, 255, 102, 255)
        colors["oz"] = (255, 0, 200, 255)
        ctx = rp.Ctx(_words(), _events(), 20.0, rp.FONT_DEFAULT,
                     colors)
        sec_of = {}
        for s in plan.get("sections", []):
            rng = s.get("range")
            if rng:
                lo, hi = rng["lines"]
                for ln in range(lo, hi + 1):
                    sec_of[ln] = s["name"]
        ctx.section_of = lambda line_no: sec_of.get(line_no)
        ctx.phrases = rp.build_phrases(_events(), ctx.section_of)
        resolver = rp.Resolver(None, rp._load_strats(None))
        rp.apply_plan(ctx, plan, resolver)
        rp.fallback_word_elements(ctx)
        rp.finalize_elements(ctx)
        return ctx

    def _plan(self, sections):
        return {"kind": "playbook", "name": "t", "song": "t",
                "groups": [], "uses": [], "moves": [],
                "directives": [], "links": [], "sections": sections}

    def _section(self, name, lines, moves, links=None):
        return {"name": name, "range": {"lines": lines},
                "moves": moves, "uses": [], "directives": [],
                "links": links or []}

    def test_line_only_section_keeps_line_element(self):
        # sanity: no mixing, no split.
        plan = self._plan([self._section(
            "s", [1, 1],
            [_prim("opacity", 0, 1, {"kind": "line"})])])
        ctx = self._ctx(plan)
        self.assertIn(("line", 1), ctx.by_key)
        self.assertNotIn(1, ctx._split_lines)
        self.assertNotIn(("word", 0), ctx.by_key)

    def test_word_prim_after_line_prim_splits(self):
        # line prim first, word prim second: the line element drops,
        # its tweens replay onto the words, no double-draw.
        plan = self._plan([self._section(
            "s", [1, 1],
            [_prim("opacity", 0, 1, {"kind": "line"}),
             _prim("scale", 1.3, 1.0, {"granularity": "word"})])])
        ctx = self._ctx(plan)
        self.assertIn(1, ctx._split_lines)
        self.assertNotIn(("line", 1), ctx.by_key)
        self.assertNotIn(("line", 1),
                         [getattr(e, "_line_no", None)
                          for e in ctx.elements])
        for wi in (0, 1, 2):
            el = ctx.by_key.get(("word", wi))
            self.assertIsNotNone(el, f"word {wi} has no element")
            attrs = [tw.attr for tw in el.tweens]
            # the line's opacity tween replayed + its own scale.
            self.assertIn("opacity", attrs)
            self.assertIn("scale", attrs)
            # one element covers the word — no line + word pair.
            self.assertEqual(len(ctx.word_elements[wi]), 1)

    def test_exit_fade_starts_from_the_capped_opacity(self):
        # (0.9.7) an outro line capped at 0.7 used to flash to full
        # brightness for its 0.12s exit fade: the fade tween started
        # at 1.0 whatever the element's opacity was. the fade must
        # start at the opacity the element actually has (0.7 here),
        # and the element must never exceed its cap on screen.
        stretch_cap = {"kind": "prim", "attribute": "opacity",
                       "target": {"kind": "line"}, "from": 0,
                       "to": 0.7, "duration": {"mode": "stretch"},
                       "easing": "ease_out_quad", "hold": 0,
                       "stagger": None}
        plan = self._plan([self._section("s", [1, 1], [stretch_cap])])
        ctx = self._ctx(plan)
        el = ctx.by_key[("line", 1)]
        fades = [tw for tw in el.tweens
                 if getattr(tw, "_is_exit_fade", False)]
        self.assertEqual(len(fades), 1)
        self.assertAlmostEqual(fades[0].v0, 0.7, places=3)
        # no flash anywhere in the element's window.
        t = el.enter
        peak = 0.0
        while t < el.exit:
            st = el.state_at(t)
            if st is not None:
                peak = max(peak, st["opacity"])
            t += 0.01
        self.assertLessEqual(peak, 0.71)

    def test_line_prim_after_word_prim_distributes(self):
        # word prims first, line prim second: the line prim
        # distributes to the word elements, no line element built.
        plan = self._plan([self._section(
            "s", [1, 1],
            [_prim("scale", 1.3, 1.0, {"granularity": "word"}),
             _prim("opacity", 0, 1, {"kind": "line"})])])
        ctx = self._ctx(plan)
        self.assertIn(1, ctx._split_lines)
        self.assertNotIn(("line", 1), ctx.by_key)
        for wi in (0, 1, 2):
            el = ctx.by_key.get(("word", wi))
            self.assertIsNotNone(el)
            attrs = [tw.attr for tw in el.tweens]
            self.assertIn("opacity", attrs)
            self.assertIn("scale", attrs)
            self.assertEqual(len(ctx.word_elements[wi]), 1)

    def test_split_replays_position_offsets_per_word(self):
        # a line rise of 60px becomes a 60px rise from EACH word's
        # own slot, not a jump to the line's absolute positions.
        plan = self._plan([self._section(
            "s", [1, 1],
            [_prim("position", {"x": 0, "y": 60}, {"x": 0, "y": 0},
                   {"kind": "line"}),
             _prim("opacity", 0, 1, {"granularity": "word"})])])
        ctx = self._ctx(plan)
        for wi in (0, 1, 2):
            el = ctx.by_key[("word", wi)]
            pos = [tw for tw in el.tweens if tw.attr == "position"]
            self.assertEqual(len(pos), 1)
            sx, sy = el._slot
            self.assertAlmostEqual(pos[0].v0[0], sx, places=3)
            self.assertAlmostEqual(pos[0].v0[1], sy + 60, places=3)
            self.assertAlmostEqual(pos[0].v1[0], sx, places=3)
            self.assertAlmostEqual(pos[0].v1[1], sy, places=3)


class TestTriggerNoMaterialization(unittest.TestCase):
    def _ctx(self):
        colors = dict(rp.DEFAULT_COLORS)
        colors["dj"] = (0, 255, 102, 255)
        colors["oz"] = (255, 0, 200, 255)
        ctx = rp.Ctx(_words(), _events(), 20.0, rp.FONT_DEFAULT,
                     colors)
        ctx.section_of = lambda line_no: "s" if line_no == 1 else None
        ctx.phrases = rp.build_phrases(_events(), ctx.section_of)
        return ctx

    def test_word_trigger_builds_no_element(self):
        # the 0.9.6 bug: a ring link on a line-staged section built
        # a full-size center-stack word element that flashed.
        ctx = self._ctx()
        plan = {"kind": "playbook", "name": "t", "song": "t",
                "groups": [], "uses": [], "moves": [],
                "directives": [], "links": [],
                "sections": [{"name": "s", "range": {"lines": [1, 1]},
                              "moves": [_prim("opacity", 0, 1,
                                             {"kind": "line"})],
                              "uses": [], "directives": [],
                              "links": [_ring_link(1)]}]}
        resolver = rp.Resolver(None, rp._load_strats(None))
        rp.apply_plan(ctx, plan, resolver)
        # the trigger word has no word element: only the line
        # element stages it. the ring exists; the stray word does not.
        self.assertNotIn(("word", 0), ctx.by_key)
        self.assertIn(("line", 1), ctx.by_key)
        self.assertEqual(len(ctx.spawned.get("ring", [])), 1)

    def test_trigger_time_is_word_start(self):
        ctx = self._ctx()
        link = _ring_link(1)
        t, _els = rp.resolve_trigger_time(
            ctx, link, [0, 1, 2], [1], "s")
        self.assertAlmostEqual(t, 10.0)
        self.assertNotIn(("word", 0), ctx.by_key)

    def test_ring_anchors_on_the_word_not_screen_centre(self):
        # "at word center" sits on the word: word 1 "alpha" is left
        # of centre in its phrase row, so the ring must be too.
        ctx = self._ctx()
        plan = {"kind": "playbook", "name": "t", "song": "t",
                "groups": [], "uses": [], "moves": [],
                "directives": [], "links": [],
                "sections": [{"name": "s", "range": {"lines": [1, 1]},
                              "moves": [_prim("opacity", 0, 1,
                                             {"kind": "line"})],
                              "uses": [], "directives": [],
                              "links": [_ring_link(1)]}]}
        resolver = rp.Resolver(None, rp._load_strats(None))
        rp.apply_plan(ctx, plan, resolver)
        ring = ctx.spawned["ring"][0]
        wcx, _wcy, _size = rp._slot_for_word_line(ctx, 0)
        self.assertAlmostEqual(ring._slot[0], wcx, places=3)
        self.assertLess(ring._slot[0], 512)


if __name__ == "__main__":
    unittest.main()
