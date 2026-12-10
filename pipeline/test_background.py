"""Tests for pipeline/background.py + the render_plan.py background
hook (0.9.8).

A section background names its footage by bare filename; the
renderer resolves it against the job's assets directory, composites
it under the type (contain fit, optional dim), and fails cleanly —
naming the asset — when it cannot be built.

Run from ~/workspace/kinesys-service/pipeline:
    python -m unittest test_background -v

Needs ffmpeg/ffprobe on PATH (the service installs both).
"""
import os
import shutil
import subprocess
import tempfile
import unittest

import background as bg
import render_plan as rp


def _make_video(path, size="320x180", rate=10, duration=5):
    """A testsrc video: every frame differs, so a wrong frame (or a
    black one) is detectable by bytes."""
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "lavfi",
         "-i", f"testsrc=size={size}:rate={rate}:duration={duration}",
         "-c:v", "libx264", "-pix_fmt", "yuv420p", path],
        check=True, timeout=120)


class BackgroundTestBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="kinesys-bg-test-")
        cls.assets = os.path.join(cls.tmp, "assets")
        os.makedirs(cls.assets)
        cls.video = os.path.join(cls.assets, "source.mp4")
        _make_video(cls.video)
        cls.out = os.path.join(cls.tmp, "out")
        os.makedirs(cls.out)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def _layer(self, spec, start=0.0, end=5.0, out_w=320, out_h=180,
               fps=10):
        return bg.BackgroundLayer(spec, start, end, self.assets,
                                  out_w, out_h, fps, self.out)


class TestContainFit(unittest.TestCase):
    def test_widescreen_into_square_pillarbars(self):
        # 16:9 into 1024x1024: full width, black bars top/bottom.
        x, y, w, h = bg.contain_box(1280, 720, 1024, 1024)
        self.assertEqual((x, w), (0, 1024))
        self.assertEqual(h, 576)
        self.assertEqual(y, (1024 - 576) // 2)

    def test_matching_aspect_fills_exactly(self):
        # the expected case: output follows the source, no bars.
        self.assertEqual(bg.contain_box(1280, 720, 1280, 720),
                         (0, 0, 1280, 720))
        self.assertEqual(bg.contain_box(320, 180, 320, 180),
                         (0, 0, 320, 180))

    def test_tall_source_into_widescreen_pillarbars(self):
        x, y, w, h = bg.contain_box(720, 1280, 1280, 720)
        self.assertEqual((y, h), (0, 720))
        self.assertEqual(w, 405)
        self.assertEqual(x, (1280 - 405) // 2)

    def test_nothing_is_cropped(self):
        # contain never crops: the fitted box always covers the
        # whole source aspect, never more than the frame.
        for sw, sh in ((1920, 1080), (1080, 1920), (100, 100)):
            for dw, dh in ((1024, 1024), (1280, 720), (720, 1280)):
                x, y, w, h = bg.contain_box(sw, sh, dw, dh)
                self.assertGreaterEqual(x, 0)
                self.assertGreaterEqual(y, 0)
                self.assertLessEqual(x + w, dw)
                self.assertLessEqual(y + h, dh)
                self.assertAlmostEqual(w / h, sw / sh, places=2)


class TestSamplePlan(unittest.TestCase):
    def test_same_seed_same_plan(self):
        # determinism: the same seed renders the same frames.
        a = bg.sample_plan(5.0, 10, 7, 0.5, 3)
        b = bg.sample_plan(5.0, 10, 7, 0.5, 3)
        self.assertEqual(a, b)

    def test_different_seed_different_plan(self):
        a = bg.sample_plan(5.0, 10, 7, 0.5, 3)
        b = bg.sample_plan(5.0, 10, 8, 0.5, 3)
        self.assertNotEqual(a, b)

    def test_sample_count_follows_hold(self):
        self.assertEqual(len(bg.sample_plan(5.0, 10, 7, 0.5, 1)), 10)
        self.assertEqual(len(bg.sample_plan(5.0, 10, 7, 1.0, 1)), 5)
        self.assertEqual(len(bg.sample_plan(5.0, 10, 7, 0.4, 1)), 13)

    def test_group_frames_are_consecutive_and_in_range(self):
        plan = bg.sample_plan(5.0, 10, 7, 0.5, 3)
        for _start, frames in plan:
            self.assertEqual(len(frames), 3)
            for i, f in enumerate(frames):
                self.assertGreaterEqual(f, 0)
                self.assertLess(f, 50)
            # consecutive, wrapping at the end of the source.
            self.assertEqual(frames[1], (frames[0] + 1) % 50)
            self.assertEqual(frames[2], (frames[0] + 2) % 50)


class TestDimAndGlitch(unittest.TestCase):
    def test_dim_zero_is_identity(self):
        from PIL import Image
        img = Image.new("RGB", (8, 8), (200, 100, 50))
        self.assertEqual(bg.apply_dim(img, 0).tobytes(), img.tobytes())

    def test_dim_one_is_black(self):
        from PIL import Image
        img = Image.new("RGB", (8, 8), (200, 100, 50))
        self.assertEqual(bg.apply_dim(img, 1).tobytes(),
                         Image.new("RGB", (8, 8), (0, 0, 0)).tobytes())

    def test_dim_half_darkens(self):
        from PIL import Image
        img = Image.new("RGB", (2, 2), (200, 100, 50))
        px = bg.apply_dim(img, 0.5).load()
        self.assertEqual(px[0, 0], (100, 50, 25))

    def test_glitch_zero_strength_is_identity(self):
        import random
        from PIL import Image
        img = Image.new("RGB", (16, 16), (120, 130, 140))
        out = bg.transmission_glitch(img, random.Random(1), 0)
        self.assertEqual(out.tobytes(), img.tobytes())

    def test_glitch_is_deterministic_per_seed(self):
        import random
        from PIL import Image
        img = Image.new("RGB", (64, 64), (120, 130, 140))
        a = bg.transmission_glitch(img.copy(), random.Random(42), 0.8)
        b = bg.transmission_glitch(img.copy(), random.Random(42), 0.8)
        self.assertEqual(a.tobytes(), b.tobytes())
        c = bg.transmission_glitch(img.copy(), random.Random(43), 0.8)
        self.assertNotEqual(a.tobytes(), c.tobytes())


class TestAssetResolution(BackgroundTestBase):
    def test_missing_assets_dir_is_a_clean_error(self):
        with self.assertRaises(bg.BackgroundError) as ctx:
            bg.resolve_asset(os.path.join(self.tmp, "no-such-dir"),
                             "source.mp4")
        self.assertIn("no assets directory", str(ctx.exception))
        self.assertIn("source.mp4", str(ctx.exception))

    def test_missing_asset_names_what_the_job_has(self):
        with self.assertRaises(bg.BackgroundError) as ctx:
            bg.resolve_asset(self.assets, "not-here.mp4")
        self.assertIn("not-here.mp4", str(ctx.exception))
        self.assertIn("source.mp4", str(ctx.exception))

    def test_asset_name_must_be_a_bare_filename(self):
        for name in ("dir/source.mp4", "../source.mp4",
                     "/abs/source.mp4", ".hidden.mp4"):
            with self.assertRaises(bg.BackgroundError) as ctx:
                bg.resolve_asset(self.assets, name)
            self.assertIn("bare filename", str(ctx.exception))

    def test_resolve_found_asset(self):
        self.assertEqual(bg.resolve_asset(self.assets, "source.mp4"),
                         self.video)

    def test_probe_video(self):
        info = bg.probe_video(self.video)
        self.assertAlmostEqual(info["duration"], 5.0, places=1)
        self.assertAlmostEqual(info["fps"], 10.0, places=1)
        self.assertEqual((info["width"], info["height"]), (320, 180))

    def test_probe_unreadable_is_a_clean_error(self):
        bad = os.path.join(self.assets, "bad.mp4")
        with open(bad, "wb") as f:
            f.write(b"not a video")
        with self.assertRaises(bg.BackgroundError) as ctx:
            bg.probe_video(bad)
        self.assertIn("bad.mp4", str(ctx.exception))


class TestLayers(BackgroundTestBase):
    def test_footage_frame_is_real_and_output_sized(self):
        layer = self._layer({"kind": "footage", "asset": "source.mp4"})
        img, key = layer.frame_at(0.5)
        self.assertEqual(img.size, (320, 180))
        self.assertEqual(img.mode, "RGB")
        # testsrc is never black: the background is really there.
        self.assertNotEqual(img.tobytes(),
                            b"\x00" * (320 * 180 * 3))
        layer.close()

    def test_footage_moves_with_time(self):
        layer = self._layer({"kind": "footage", "asset": "source.mp4"})
        a, _ = layer.frame_at(0.5)
        b, _ = layer.frame_at(2.5)
        self.assertNotEqual(a.tobytes(), b.tobytes())
        layer.close()

    def test_footage_loops_at_the_source_end(self):
        layer = self._layer({"kind": "footage", "asset": "source.mp4"})
        a, _ = layer.frame_at(0.5)
        b, _ = layer.frame_at(5.5)
        self.assertEqual(a.tobytes(), b.tobytes())
        layer.close()

    def test_clip_plays_its_range_and_loops(self):
        layer = self._layer({"kind": "clip", "asset": "source.mp4",
                             "start": 2.0, "end": 3.0})
        a, _ = layer.frame_at(0.0)
        # a clip frame at section t=0 is the source at 2.0s: compare
        # against a footage layer at the same source time.
        foot = self._layer({"kind": "footage", "asset": "source.mp4"})
        f, _ = foot.frame_at(2.0)
        self.assertEqual(a.tobytes(), f.tobytes())
        # the clip loops: section t=1.0 is back at source 2.0s.
        c, _ = layer.frame_at(1.0)
        self.assertEqual(c.tobytes(), a.tobytes())
        layer.close()
        foot.close()

    def test_clip_past_the_source_end_is_a_clean_error(self):
        with self.assertRaises(bg.BackgroundError) as ctx:
            self._layer({"kind": "clip", "asset": "source.mp4",
                         "start": 4.0, "end": 9.0})
        self.assertIn("only 5.00s", str(ctx.exception))

    def test_sample_is_deterministic_per_seed(self):
        spec = {"kind": "sample", "asset": "source.mp4", "seed": 7,
                "hold": 0.5, "group": 3}
        a = self._layer(spec)
        b = self._layer(spec)
        for t in (0.1, 0.6, 1.2, 2.3, 4.9):
            ia, _ = a.frame_at(t)
            ib, _ = b.frame_at(t)
            self.assertEqual(ia.tobytes(), ib.tobytes(), f"t={t}")
        a.close()
        b.close()

    def test_sample_differs_by_seed(self):
        a = self._layer({"kind": "sample", "asset": "source.mp4",
                         "seed": 7, "hold": 0.5, "group": 1})
        b = self._layer({"kind": "sample", "asset": "source.mp4",
                         "seed": 8, "hold": 0.5, "group": 1})
        # mid-sample (past the glitch burst) so only the frame
        # choice differs, not the glitch phase.
        ia, _ = a.frame_at(0.3)
        ib, _ = b.frame_at(0.3)
        self.assertNotEqual(ia.tobytes(), ib.tobytes())
        a.close()
        b.close()

    def test_sample_glitch_burst_then_settles(self):
        # the first 0.12s of a sample carries the glitch; later in
        # the same sample the frame is the clean source frame.
        layer = self._layer({"kind": "sample", "asset": "source.mp4",
                            "seed": 7, "hold": 1.0, "group": 1})
        burst, _ = layer.frame_at(0.05)
        settled, _ = layer.frame_at(0.5)
        self.assertNotEqual(burst.tobytes(), settled.tobytes())
        layer.close()

    def test_missing_asset_fails_at_construction(self):
        # a missing asset is a clean error before any frame renders,
        # not a crash mid-render.
        with self.assertRaises(bg.BackgroundError) as ctx:
            self._layer({"kind": "footage", "asset": "gone.mp4"})
        self.assertIn("gone.mp4", str(ctx.exception))

    def test_unknown_animation_is_a_clean_error(self):
        with self.assertRaises(bg.BackgroundError) as ctx:
            self._layer({"kind": "animation", "source": "plasma"})
        self.assertIn("plasma", str(ctx.exception))
        self.assertIn("no source registered", str(ctx.exception))

    def test_registered_animation_resolves(self):
        from PIL import Image
        bg.register_animation(
            "test-solid",
            lambda t, w, h: Image.new("RGB", (w, h), (9, 9, 9)))
        try:
            layer = self._layer({"kind": "animation",
                                 "source": "test-solid"})
            img, _ = layer.frame_at(1.0)
            self.assertEqual(img.getpixel((0, 0)), (9, 9, 9))
            layer.close()
        finally:
            bg.ANIMATION_SOURCES.pop("test-solid", None)

    def test_compositor_black_outside_background_sections(self):
        comp = bg.BackgroundCompositor(
            [{"start": 1.0, "end": 2.0,
              "spec": {"kind": "footage", "asset": "source.mp4"},
              "section": "s"}],
            self.assets, 320, 180, 10, self.out)
        img, key = comp.frame_at(0.5)
        self.assertIsNone(img)
        self.assertIsNone(key)
        img, key = comp.frame_at(1.5)
        self.assertIsNotNone(img)
        self.assertIsNotNone(key)
        img, key = comp.frame_at(2.5)
        self.assertIsNone(img)
        comp.close()


def _words():
    return [
        {"word": "alpha", "start": 10.0, "end": 10.4, "line": 1,
         "voice": "solo", "method": "matched"},
        {"word": "beta", "start": 10.5, "end": 10.9, "line": 1,
         "voice": "solo", "method": "matched"},
        {"word": "gamma", "start": 11.0, "end": 11.6, "line": 1,
         "voice": "solo", "method": "matched"},
        {"word": "delta", "start": 12.0, "end": 12.4, "line": 2,
         "voice": "solo", "method": "matched"},
        {"word": "epsilon", "start": 12.5, "end": 13.0, "line": 2,
         "voice": "solo", "method": "matched"},
    ]


def _events():
    return [
        {"line": 1, "start": 10.0, "end": 11.6, "voice": "solo",
         "text": "alpha beta gamma"},
        {"line": 2, "start": 12.0, "end": 13.0, "voice": "solo",
         "text": "delta epsilon"},
    ]


class TestRenderPlanHook(unittest.TestCase):
    def setUp(self):
        self._saved = (rp.W, rp.H, rp.FPS, rp.BASE_FONT,
                       rp.MAX_WIDTH, rp.MAX_ROWS_H)
        self.tmp = tempfile.mkdtemp(prefix="kinesys-rp-test-")
        self.assets = os.path.join(self.tmp, "assets")
        os.makedirs(self.assets)
        self.video = os.path.join(self.assets, "source.mp4")
        _make_video(self.video)

    def tearDown(self):
        (rp.W, rp.H, rp.FPS, rp.BASE_FONT,
         rp.MAX_WIDTH, rp.MAX_ROWS_H) = self._saved
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _ctx(self, plan):
        ctx = rp.Ctx(_words(), _events(), 20.0, rp.FONT_DEFAULT,
                     dict(rp.DEFAULT_COLORS))
        ctx.section_of = lambda line_no: "s" if line_no == 1 else None
        ctx.phrases = rp.build_phrases(_events(), ctx.section_of)
        resolver = rp.Resolver(None, rp._load_strats(None))
        rp.apply_plan(ctx, plan, resolver)
        return ctx

    def _plan(self, sections, output=None):
        plan = {"kind": "playbook", "name": "t", "song": "t",
                "groups": [], "uses": [], "moves": [],
                "directives": [], "links": [], "sections": sections}
        if output is not None:
            plan["output"] = output
        return plan

    def test_section_background_registers_its_window(self):
        plan = self._plan([{
            "name": "s", "range": {"lines": [1, 1]},
            "background": {"kind": "footage", "asset": "source.mp4"},
            "moves": [{"kind": "prim", "attribute": "opacity",
                       "target": {"kind": "line"}, "from": 0, "to": 1,
                       "duration": {"mode": "fixed", "value": 0.25},
                       "easing": "linear", "hold": 0,
                       "stagger": None}],
            "uses": [], "directives": [], "links": []}])
        ctx = self._ctx(plan)
        self.assertEqual(len(ctx.backgrounds), 1)
        # the window is the section's own span: line 1, 10.0-11.6.
        self.assertEqual(ctx.backgrounds[0]["start"], 10.0)
        self.assertEqual(ctx.backgrounds[0]["end"], 11.6)
        self.assertEqual(ctx.backgrounds[0]["spec"]["asset"],
                         "source.mp4")

    def test_missing_asset_fails_at_build_backgrounds(self):
        plan = self._plan([{
            "name": "s", "range": {"lines": [1, 1]},
            "background": {"kind": "footage", "asset": "gone.mp4"},
            "moves": [], "uses": [], "directives": [], "links": []}])
        ctx = self._ctx(plan)
        with self.assertRaises(bg.BackgroundError) as exc:
            rp.build_backgrounds(ctx, self.assets, self.tmp)
        self.assertIn("gone.mp4", str(exc.exception))

    def test_no_background_builds_nothing(self):
        plan = self._plan([{
            "name": "s", "range": {"lines": [1, 1]},
            "moves": [], "uses": [], "directives": [], "links": []}])
        ctx = self._ctx(plan)
        comp, tmpdir = rp.build_backgrounds(ctx, self.assets, self.tmp)
        self.assertIsNone(comp)
        self.assertIsNone(tmpdir)

    def test_configure_output_default_is_exactly_the_old_stage(self):
        rp.configure_output(1024, 1024, 24)
        self.assertEqual((rp.W, rp.H, rp.FPS), (1024, 1024, 24))
        self.assertEqual(rp.BASE_FONT, 150)
        self.assertEqual(rp.MAX_WIDTH, 920)
        self.assertEqual(rp.MAX_ROWS_H, 620)

    def test_configure_output_scales_layout_constants(self):
        rp.configure_output(1280, 720, 24)
        self.assertEqual((rp.W, rp.H, rp.FPS), (1280, 720, 24))
        self.assertEqual(rp.BASE_FONT, 105)
        self.assertEqual(rp.MAX_WIDTH, 1150)
        self.assertEqual(rp.MAX_ROWS_H, 435)

    def test_configure_output_rejects_insane_sizes(self):
        for args in ((0, 720, 24), (5000, 720, 24), (1280, 720, 0),
                     (1280, 720, 120), (1280.5, 720, 24)):
            with self.assertRaises(rp.RenderPlanError):
                rp.configure_output(*args)

    def test_output_from_plan_precedence(self):
        plan = {"output": {"width": 1280, "height": 720, "fps": 30}}
        # plan output wins over the default.
        self.assertEqual(rp.output_from_plan(plan, None, None, None),
                         (1280, 720, 30))
        # CLI flags win over the plan, one at a time.
        self.assertEqual(rp.output_from_plan(plan, 1920, None, None),
                         (1920, 720, 30))
        self.assertEqual(rp.output_from_plan(plan, None, None, 12),
                         (1280, 720, 12))
        # no plan output: the default.
        self.assertEqual(rp.output_from_plan({}, None, None, None),
                         (1024, 1024, 24))


if __name__ == "__main__":
    unittest.main()
