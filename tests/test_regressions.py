"""
Tests for problems found in the December 2026 review. Offline; each test is
skipped if the packages or programs it needs aren't installed.

    python -m unittest discover -s tests
"""
import importlib
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent


def load(folder, name, *packages):
    for package in packages:
        try:
            importlib.import_module(package)
        except ImportError:
            raise unittest.SkipTest(f"{package} is not installed")
    sys.path.insert(0, str(ROOT / folder))
    try:
        sys.modules.pop(name, None)
        return importlib.import_module(name)
    finally:
        sys.path.pop(0)


def run(script, *args):
    return subprocess.run([sys.executable, str(ROOT / script), *map(str, args)],
                          capture_output=True, text=True, encoding="utf-8", errors="replace")


class TempDirCase(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)


class Everything(unittest.TestCase):
    def test_every_script_compiles_on_this_python(self):
        # The HPC instructions load Python 3.11, which rejects some newer syntax.
        for path in ROOT.rglob("*.py"):
            with self.subTest(path=str(path.relative_to(ROOT))):
                compile(path.read_text(encoding="utf-8"), str(path), "exec")

    def test_slurm_scripts_have_unix_line_endings(self):
        for path in [*ROOT.rglob("*.script"), *ROOT.rglob("*.sh")]:
            with self.subTest(path=str(path.relative_to(ROOT))):
                self.assertNotIn(b"\r\n", path.read_bytes())


class PiiScanner(unittest.TestCase):
    def test_mask_also_covers_the_context(self):
        m = load("pii", "pii_scanner", "pdfminer")
        text = "Jane SSN 123-45-6789 email jane@x.org"
        masked = m.mask_text(text)
        self.assertEqual(len(masked), len(text))
        self.assertNotIn("6789", masked)
        self.assertNotIn("jane@", masked)


class GeminiOcr(unittest.TestCase):
    def setUp(self):
        self.m = load("ocr", "gemini_ocr_pdf", "pymupdf", "google.genai")

    def test_text_is_never_dropped(self):
        blocks = [{"text": "The quick brown fox", "box_2d": [100, 100, 120, 500]},
                  {"text": "“Curly” Łódź", "box_2d": [200, 100, 225, 400]},
                  {"text": "Two lines here\nand the second", "box_2d": [300, 100, 340, 600]}]
        for rotation in (0, 90, 180, 270):
            doc = self.m.fitz.open()
            page = doc.new_page()
            page.set_rotation(rotation)
            self.m.add_invisible_text_layer(page, blocks)
            text = page.get_text()
            for expected in ("quick brown fox", "“Curly” Łódź", "second"):
                self.assertIn(expected, text, f"rotation {rotation}")
            found = page.search_for("quick brown")[0] * page.rotation_matrix
            self.assertLess(abs(found.y0 - page.rect.height * 0.1), 25, f"rotation {rotation}")


class Bext(TempDirCase):
    def test_other_chunks_and_first_backup_are_kept(self):
        load("metadata", "embed_bext_metadata", "wave_bwf_rf64")
        path = self.dir / "a.wav"
        with wave.open(str(path), "wb") as w:
            w.setparams((1, 2, 8000, 0, "NONE", ""))
            w.writeframes(b"\1\2" * 801)
        info = b"INFOINAM" + struct.pack("<I", 6) + b"Title\0"
        data = bytearray(path.read_bytes() + b"LIST" + struct.pack("<I", len(info)) + info)
        data[4:8] = struct.pack("<I", len(data) - 8)
        path.write_bytes(data)
        table = self.dir / "m.csv"
        table.write_text("filename,description\na.wav,Hello\n", encoding="utf-8")
        for _ in range(2):
            r = run("metadata/embed_bext_metadata.py", self.dir, table, "--backup")
            self.assertIn("Processed: 1", r.stdout, r.stderr)
        out = path.read_bytes()
        self.assertIn(b"bext", out)
        self.assertIn(info, out)
        self.assertEqual(struct.unpack("<I", out[4:8])[0], len(out) - 8)
        self.assertEqual((self.dir / "a.wav.bak").read_bytes(), bytes(data))


    def test_float_audio_stays_labelled_as_float(self):
        load("metadata", "embed_bext_metadata", "wave_bwf_rf64")
        path, table = self.dir / "f.wav", self.dir / "m.csv"
        audio = struct.pack("<100f", *([0.25] * 100))
        body = (b"WAVEfmt " + struct.pack("<IHHIIHHHHI", 40, 0xFFFE, 1, 8000, 32000, 4, 32, 22, 32, 4)
                + bytes.fromhex("0300000000001000800000aa00389b71")      # "float" subtype
                + b"data" + struct.pack("<I", len(audio)) + audio)
        path.write_bytes(b"RIFF" + struct.pack("<I", len(body)) + body)
        table.write_text("filename,description\nf.wav,Hello\n", encoding="utf-8")
        run("metadata/embed_bext_metadata.py", self.dir, table)
        out = path.read_bytes()
        self.assertIn(b"bext", out)
        self.assertIn(audio, out)
        i = out.index(b"fmt ")
        self.assertEqual(struct.unpack("<H", out[i + 8:i + 10])[0], 3)


class ExiftoolLite(TempDirCase):
    def setUp(self):
        super().setUp()
        load("metadata", "exiftool_lite", "piexif", "PIL")
        from PIL import Image
        self.Image = Image

    def tool(self, *args):
        return run("metadata/exiftool_lite.py", *args)

    def test_multipage_tiff_is_refused_not_cut_down(self):
        path = self.dir / "m.tif"
        a = self.Image.new("RGB", (20, 20), "red")
        a.save(path, save_all=True, append_images=[a.copy()])
        before = path.read_bytes()
        for option in ("-Artist=Jane", "-all="):
            self.assertEqual(self.tool(option, path).returncode, 1)
        self.assertEqual(path.read_bytes(), before)

    def test_palette_png_keeps_its_colors_when_stripped(self):
        path = self.dir / "p.png"
        img = self.Image.new("P", (5, 5), 1)
        img.putpalette([0, 0, 0, 255, 0, 0])
        img.save(path)
        self.assertEqual(self.tool("-all=", path).returncode, 0)
        self.assertEqual(self.Image.open(path).convert("RGB").getpixel((1, 1)), (255, 0, 0))

    def test_numeric_tags_and_tags_from_file(self):
        import piexif
        a, b = self.dir / "a.jpg", self.dir / "b.jpg"
        for p in (a, b):
            self.Image.new("RGB", (20, 20)).save(p)
        r = self.tool("-ExposureTime=0.01", "-ISOSpeedRatings=200", "-GPSLatitude=42.5",
                      "-Description=Hi", a)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.tool("-TagsFromFile", a, b).returncode, 0)
        exif = piexif.load(str(b))
        self.assertEqual(exif["Exif"][piexif.ExifIFD.ExposureTime], (1, 100))
        self.assertEqual(exif["Exif"][piexif.ExifIFD.ISOSpeedRatings], 200)
        self.assertEqual(exif["0th"][piexif.ImageIFD.ImageDescription], b"Hi")
        self.assertIn(piexif.GPSIFD.GPSLatitude, exif["GPS"])


class SimilarImages(unittest.TestCase):
    def test_same_groups_as_comparing_every_pair(self):
        m = load("images", "find_similar_images", "imagehash", "numpy")
        import imagehash
        import numpy as np
        rng = np.random.default_rng(3)
        hashes = {}
        for i in range(60):
            bits = rng.random((8, 8)) > 0.5
            hashes[f"{i}a"] = imagehash.ImageHash(bits)
            if i % 3 == 0:
                near = bits.copy()
                near.flat[rng.choice(64, i % 8, replace=False)] ^= True
                hashes[f"{i}b"] = imagehash.ImageHash(near)
        got = {frozenset(p for p, _ in g) for g in m.group_similar_images(hashes, 5)}
        want = {frozenset((f"{i}a", f"{i}b")) for i in range(0, 60, 3) if i % 8 <= 5}
        self.assertEqual(got, want)


class PiiPipeline(TempDirCase):
    def test_csv_column_names_may_contain_commas(self):
        m = load("pii/pii_pipeline", "anonymize_pipeline", "presidio_anonymizer", "pytesseract")
        self.assertEqual(m.parse_location("column=Last, First,row=3"), ("Last, First", 3))


class PresidioReview(TempDirCase):
    def test_unanalyzed_files_are_not_output(self):
        load("pii/presidio_review", "anonymize", "presidio_anonymizer", "presidio_structured")
        docs, review, out = self.dir / "docs", self.dir / "review.csv", self.dir / "out"
        docs.mkdir()
        (docs / "seen.txt").write_text("nothing here", encoding="utf-8")
        (docs / "new.txt").write_text("Mary Brown 123-45-6789", encoding="utf-8")
        review.write_text("finding_id,file,action\n", encoding="utf-8")
        import hashlib
        import json
        sha = hashlib.sha256((docs / "seen.txt").read_bytes()).hexdigest()
        (self.dir / "review_settings.json").write_text(
            json.dumps({"analyzed_files": {"seen.txt": sha}}), encoding="utf-8")
        r = run("pii/presidio_review/anonymize.py", "--input", docs, "--review", review,
                "--output-dir", out)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue((out / "seen.txt").exists())
        self.assertFalse((out / "new.txt").exists())
        self.assertIn("new.txt: was NOT analyzed", r.stdout)


class WebArchiving(TempDirCase):
    def test_archiveit_password_may_contain_percent(self):
        m = load("web_archiving", "archiveit_monthly_stats", "requests")
        path = self.dir / "c.properties"
        path.write_text("[credentials]\nusername=u\npassword=ab%cd\n", encoding="utf-8-sig")
        with mock.patch.dict(os.environ):
            os.environ.pop("ARCHIVEIT_USER", None)
            os.environ.pop("ARCHIVEIT_PASS", None)
            self.assertEqual(m.load_credentials(str(path)), ("u", "ab%cd"))

    def test_state_files_hold_any_address_and_old_ones_still_load(self):
        m = load("web_archiving", "pdf_archive_gap")
        url = "https://uni.edu/漢 ł.pdf"
        m.save_state(str(self.dir), {url: {"found_on": "x", "first_seen": "y"}}, [url], lambda k: False)
        _, pdfs, queue = m.load_state(str(self.dir))
        self.assertEqual((list(pdfs), queue), ([url], [url]))
        self.assertEqual(m.ascii_url("https://uni.edu/a b/é?q=ü&x=%20"),
                         "https://uni.edu/a%20b/%C3%A9?q=%C3%BC&x=%20")
        (self.dir / "crawl_queue.txt").write_bytes("https://uni.edu/é\r\n".encode("cp1252"))
        self.assertEqual(m.load_state(str(self.dir))[2], ["https://uni.edu/é"])


class Jp2(TempDirCase):
    @unittest.skipUnless(shutil.which("tesseract"), "Tesseract is not installed")
    def test_dotted_names_do_not_overwrite_each_other(self):
        load("ocr", "ocr_jp2", "pytesseract", "PIL")
        from PIL import Image
        for name in ("page.001.jp2", "page.002.jp2", "UPPER.JP2"):
            Image.new("L", (200, 100), 255).save(self.dir / name, "JPEG2000")
        r = run("ocr/ocr_jp2.py", self.dir, "-d", self.dir / "out")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(sorted(p.name for p in (self.dir / "out").glob("*.pdf")),
                         ["UPPER.pdf", "page.001.pdf", "page.002.pdf"])


if __name__ == "__main__":
    unittest.main()
