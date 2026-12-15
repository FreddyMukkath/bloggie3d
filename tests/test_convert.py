#!/usr/bin/env python3
"""Convert a short generated 3D clip and check the result against what the camera needs.
Needs ffmpeg and the patched encoder (run ./build_x264.sh first). Run: python3 tests/test_convert.py

It can't prove that a real Bloggie plays the clip; only the camera can."""
import json, os, re, subprocess, sys, tempfile, unittest

sys.dont_write_bytecode = True
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import convert


def out(*cmd):
    return subprocess.run(cmd, check=True, capture_output=True, text=True)


class Convert(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            cls.x264 = convert._find_x264()
        except SystemExit:
            if os.getenv("CI"):
                raise AssertionError("patched x264 not found")
            raise unittest.SkipTest("patched x264 not found: run ./build_x264.sh")
        cls.tmp = tempfile.TemporaryDirectory()
        t = cls.tmp.name
        cls.src = os.path.join(t, "sbs.mkv")
        out("ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=1920x1080:r=24000/1001:d=4",
            "-f", "lavfi", "-i", "sine=440:d=4", "-c:v", "libx264", "-preset", "ultrafast", "-qp", "10",
            "-c:a", "aac", cls.src)
        out(sys.executable, os.path.join(ROOT, "convert.py"), cls.src, "-o", t, "--name", "MA300050", "-q", "standard")
        cls.mp4, cls.thm = os.path.join(t, "MA300050.MP4"), os.path.join(t, "MA300050.THM")
        cls.info = json.loads(out("ffprobe", "-v", "error", "-count_frames", "-show_streams", "-of", "json", cls.mp4).stdout)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def stream(self, kind):
        return next(s for s in self.info["streams"] if s["codec_type"] == kind)

    def test_video_format(self):
        v = self.stream("video")
        self.assertEqual((v["codec_name"], v["profile"], v["level"]), ("h264", "Main", 40))
        self.assertEqual((v["width"], v["height"], v["r_frame_rate"]), (1920, 1080, "30000/1001"))
        self.assertAlmostEqual(int(v["nb_read_frames"]), 120, delta=3)

    def test_audio_format(self):
        a = self.stream("audio")
        self.assertEqual((a["codec_name"], a["sample_rate"], a["channels"]), ("aac", "48000", 2))

    def test_decodes_without_errors(self):
        r = out("ffmpeg", "-v", "error", "-i", self.mp4, "-f", "null", "-")
        self.assertEqual(r.stderr, "")

    def test_sony_boxes(self):
        with open(self.mp4, "rb") as f:
            data = f.read()
        self.assertEqual(data[4:12], b"ftypMSNV")
        for box in (b"PROF", b"USMT", b"3DDS"):
            self.assertIn(box, data)

    def test_thumbnail(self):
        t = json.loads(out("ffprobe", "-v", "error", "-f", "mjpeg", "-show_streams", "-of", "json", self.thm).stdout)["streams"][0]
        self.assertEqual((t["width"], t["height"]), (160, 120))

    def test_encoder_avoids_modes_the_camera_cannot_decode(self):
        y4m = os.path.join(self.tmp.name, "t.y4m")
        out("ffmpeg", "-v", "error", "-i", self.src, "-t", "1", "-pix_fmt", "yuv420p", y4m)
        log = out(self.x264, "--profile", "main", "--keyint", "1", "--crf", "18", "-o", os.devnull, y4m).stderr

        def percentages(label):
            names, values = re.search(re.escape(label) + r" ([\w,]+): *([\d% ]+)", log).groups()
            return dict(zip(names.split(","), map(int, re.findall(r"\d+", values))))
        i16, i4, chroma = percentages("i16"), percentages("i4"), percentages("i8c")
        self.assertGreater(i4["v"] + i4["h"] + i4["dc"], 0)
        self.assertEqual({m for m, p in i16.items() if p}, {m for m, p in i16.items() if p} & {"v", "h", "dc"})
        self.assertEqual({m: p for m, p in i4.items() if p and m not in ("v", "h", "dc")}, {})
        self.assertEqual(chroma["p"], 0)


if __name__ == "__main__":
    unittest.main()
