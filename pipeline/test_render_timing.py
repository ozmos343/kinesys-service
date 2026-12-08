"""Tests for pipeline/render_timing.py (0.8.7).

Run from ~/workspace/kinesys-service/pipeline:
    python -m unittest test_render_timing -v
"""
import json
import os
import tempfile
import unittest

from render_timing import RenderClock


class TestRenderClock(unittest.TestCase):
    def _clock(self, tmp):
        return RenderClock(os.path.join(tmp, "video.mp4"), "render_plan")

    def test_phases_add_up_and_subs_survive(self):
        with tempfile.TemporaryDirectory() as d:
            clock = self._clock(d)
            with clock.phase("load"):
                pass
            with clock.phase("staging"):
                with clock.sub("staging", "display_words"):
                    pass
                with clock.sub("staging", "apply_plan"):
                    pass
            clock.loop_start(10)
            with clock.phase("frame_loop"):
                for f in range(10):
                    clock.note_frame(0.001, 0.010, 0.005, f, f / 24.0)
            with clock.phase("ffmpeg_drain"):
                pass
            b = clock.finish()
            self.assertEqual(b["renderer"], "render_plan")
            self.assertIn("display_words",
                          b["phases"]["staging"]["sub"])
            self.assertIn("apply_plan", b["phases"]["staging"]["sub"])
            total = (b["phases"]["load"]["seconds"]
                     + b["phases"]["staging"]["seconds"]
                     + b["phases"]["frame_loop"]["seconds"]
                     + b["phases"]["ffmpeg_drain"]["seconds"])
            self.assertAlmostEqual(total, b["total_s"], delta=0.05)
            self.assertEqual(b["phases"]["frame_loop"]["rendered"], 10)
            self.assertEqual(b["phases"]["frame_loop"]["reused"], 0)
            sidecar = os.path.join(d, "render-timing.json")
            self.assertTrue(os.path.exists(sidecar))
            with open(sidecar) as fh:
                self.assertEqual(json.load(fh)["version"], 1)

    def test_slowest_phase_names_ffmpeg_when_pipe_dominates(self):
        with tempfile.TemporaryDirectory() as d:
            clock = self._clock(d)
            with clock.phase("load"):
                pass
            with clock.phase("staging"):
                pass
            clock.loop_start(100)
            with clock.phase("frame_loop"):
                for f in range(100):
                    # renderer CPU is fast; the pipe wait dominates.
                    clock.note_frame(0.001, 0.005, 0.050, f, f / 24.0)
            with clock.phase("ffmpeg_drain"):
                pass
            b = clock.finish()
            self.assertEqual(b["slowest_phase"], "ffmpeg")
            self.assertGreater(b["derived"]["ffmpeg_s"],
                               b["derived"]["cpu_render_s"])

    def test_slowest_phase_names_cpu_when_frame_dominates(self):
        with tempfile.TemporaryDirectory() as d:
            clock = self._clock(d)
            with clock.phase("load"):
                pass
            with clock.phase("staging"):
                pass
            clock.loop_start(100)
            with clock.phase("frame_loop"):
                for f in range(100):
                    clock.note_frame(0.001, 0.050, 0.001, f, f / 24.0)
            with clock.phase("ffmpeg_drain"):
                pass
            b = clock.finish()
            self.assertEqual(b["slowest_phase"], "frame_loop_cpu")

    def test_slowest_frames_carry_timestamps(self):
        with tempfile.TemporaryDirectory() as d:
            clock = self._clock(d)
            clock.loop_start(10)
            with clock.phase("frame_loop"):
                for f in range(10):
                    slow = 0.200 if f == 7 else 0.010
                    clock.note_frame(0.001, slow, 0.001, f, f / 24.0)
            b = clock.finish()
            self.assertEqual(b["slowest_frames"][0]["frame"], 7)
            self.assertAlmostEqual(
                b["slowest_frames"][0]["t_video_s"], 7 / 24.0, places=2)
            self.assertAlmostEqual(
                b["phases"]["frame_loop"]["frame_stats"]["max_s"],
                0.2, places=3)


if __name__ == "__main__":
    unittest.main()
