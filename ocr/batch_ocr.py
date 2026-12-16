#!/usr/bin/env python3
"""
batch_ocr.py

Run Tesseract OCR over a directory of image files and produce, for each
input file, four output formats:
    - .txt        (plain text)
    - .pdf        (searchable PDF)
    - .hocr       (hOCR, saved with .hocr extension)
    - .xml        (ALTO XML)

Requirements:
    - Tesseract OCR 5.x must be installed and on PATH
      (https://github.com/tesseract-ocr/tesseract). The latest release is
      5.5.4; it contains security fixes, so use it where your package
      manager or installer offers it.
      e.g. on Debian/Ubuntu: sudo apt-get install tesseract-ocr
    - Optional: additional language packs, e.g. tesseract-ocr-fra

Usage:
    python batch_ocr.py -i /path/to/input_dir -o /path/to/output_dir
    python batch_ocr.py -i ./scans -o ./ocr_out -l eng+fra --dpi 300
    python batch_ocr.py -i ./scans -o ./ocr_out --workers 4

Notes:
    - Input files are matched by extension (see DEFAULT_EXTENSIONS below).
    - Multi-page TIFFs are supported directly by Tesseract; all pages end up
      in one set of output files.
    - PDFs are NOT supported as input: Tesseract cannot read them
      ("Pdf reading is not supported"). Use ocr_pdfs.py for PDFs.
    - Each output format is written into its own subfolder under the
      output directory: txt/, pdf/, hocr/, alto/. With --recursive, the
      input folder structure is mirrored inside each of those subfolders so
      same-named files in different folders don't overwrite each other.
"""

import argparse
import concurrent.futures
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

# Image types Tesseract reads through Leptonica. PDF is deliberately absent.
DEFAULT_EXTENSIONS = {
    ".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".pnm", ".pgm",
    ".ppm", ".webp",
}

# Newest Tesseract release this script was last checked against.
LATEST_KNOWN_VERSION = (5, 5, 4)

# Maps a human-friendly name to (tesseract configname, output file suffix, subfolder)
OUTPUT_FORMATS = {
    "txt":  {"config": "txt",  "suffix": ".txt",  "subdir": "txt"},
    "pdf":  {"config": "pdf",  "suffix": ".pdf",  "subdir": "pdf"},
    "hocr": {"config": "hocr", "suffix": ".hocr", "subdir": "hocr"},
    "alto": {"config": "alto", "suffix": ".xml",  "subdir": "alto"},
}

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("batch_ocr")


def get_tesseract_version():
    """Return the installed Tesseract version as a tuple, e.g. (5, 5, 4), or None."""
    try:
        proc = subprocess.run(
            ["tesseract", "--version"], capture_output=True, text=True, check=False
        )
    except OSError:
        return None
    # First line looks like "tesseract 5.3.4" or, on Windows, "tesseract v5.5.0.20241111"
    match = re.search(r"tesseract\s+v?(\d+)\.(\d+)\.(\d+)", proc.stdout + proc.stderr)
    return tuple(int(n) for n in match.groups()) if match else None


def check_tesseract_available():
    """Verify tesseract is installed and reachable on PATH, and log its version."""
    if shutil.which("tesseract") is None:
        log.error(
            "Tesseract executable not found on PATH. Install it first, e.g.\n"
            "  Ubuntu/Debian: sudo apt-get install tesseract-ocr\n"
            "  macOS (Homebrew): brew install tesseract\n"
            "  Windows (64-bit): https://github.com/UB-Mannheim/tesseract/wiki"
        )
        sys.exit(1)

    version = get_tesseract_version()
    if version is None:
        log.warning("Could not determine the Tesseract version; continuing anyway.")
    elif version < (5, 0, 0):
        log.warning(
            "Tesseract %s is older than 5.0. ALTO output needs 4.1 or later, "
            "and this script is written for 5.x; consider upgrading.",
            ".".join(map(str, version)),
        )
    elif version < LATEST_KNOWN_VERSION:
        log.info(
            "Using Tesseract %s (newest known release is %s, which includes "
            "security fixes).",
            ".".join(map(str, version)),
            ".".join(map(str, LATEST_KNOWN_VERSION)),
        )
    else:
        log.info("Using Tesseract %s.", ".".join(map(str, version)))


def discover_input_files(input_dir: Path, extensions: set, recursive: bool):
    """Find candidate files in the input directory."""
    pattern = "**/*" if recursive else "*"
    files = [
        p for p in input_dir.glob(pattern)
        if p.is_file() and p.suffix.lower() in extensions
    ]
    return sorted(files)


def ensure_output_dirs(output_dir: Path):
    """Create one subdirectory per output format."""
    for fmt in OUTPUT_FORMATS.values():
        (output_dir / fmt["subdir"]).mkdir(parents=True, exist_ok=True)


def run_tesseract(
    input_file: Path,
    input_dir: Path,
    output_dir: Path,
    lang: str,
    dpi: int,
    oem: int,
    psm: int,
    extra_config: list,
):
    """
    Run ONE tesseract invocation that writes all four output formats.

    Tesseract's command line is:
        tesseract <input> <outputbase> [options] [configfiles...]
    Listing several configfiles (txt pdf hocr alto) makes it write
    <outputbase>.txt, .pdf, .hocr and .xml (ALTO) from a single OCR pass.

    The files are written to a scratch folder first and then moved into
    <output_dir>/<format>/<same relative folder as the input>/, so formats
    stay in their own subfolders and same-named inputs in different
    folders can't overwrite each other.
    """
    stem = input_file.stem
    rel_parent = input_file.relative_to(input_dir).parent
    results = {name: False for name in OUTPUT_FORMATS}

    # Scratch folder lives inside output_dir so os.replace() stays on one
    # filesystem; it is removed automatically, even on failure.
    with tempfile.TemporaryDirectory(dir=output_dir, prefix=".tmp_") as tmp:
        scratch = Path(tmp)
        out_base = scratch / stem  # tesseract appends each format's extension

        cmd = ["tesseract", str(input_file), str(out_base)]
        cmd += ["-l", lang, "--dpi", str(dpi), "--oem", str(oem), "--psm", str(psm)]
        cmd += extra_config
        cmd += [fmt["config"] for fmt in OUTPUT_FORMATS.values()]

        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
        except FileNotFoundError:
            log.error("Tesseract executable disappeared mid-run.")
            return input_file, results

        # Tesseract can print "Error during processing." (e.g. for an
        # unreadable image) yet still exit 0 and leave empty output files,
        # so the exit code alone is not enough to detect failure.
        if proc.returncode != 0 or "Error during processing" in proc.stderr:
            log.error(
                "  FAILED for %s: %s",
                input_file.name, proc.stderr.strip() or "unknown error"
            )
            return input_file, results  # scratch folder (and any empty files) discarded

        for name, fmt in OUTPUT_FORMATS.items():
            # Append the suffix rather than using Path.with_suffix(), which
            # would clobber part of names like "scan.001".
            produced = scratch / (stem + fmt["suffix"])
            if not produced.exists():
                log.error("  [%s] no output produced for %s", name, input_file.name)
                continue
            dest_dir = output_dir / fmt["subdir"] / rel_parent
            dest_dir.mkdir(parents=True, exist_ok=True)
            os.replace(produced, dest_dir / (stem + fmt["suffix"]))
            results[name] = True

    return input_file, results


def main():
    parser = argparse.ArgumentParser(
        description="Batch OCR a directory of files with Tesseract, "
                     "producing .txt, .pdf, .hocr, and ALTO .xml outputs."
    )
    parser.add_argument("-i", "--input-dir", required=True, type=Path,
                         help="Directory containing files to OCR.")
    parser.add_argument("-o", "--output-dir", required=True, type=Path,
                         help="Directory to write output files into "
                              "(subfolders txt/, pdf/, hocr/, alto/ are created).")
    parser.add_argument("-l", "--lang", default="eng",
                         help="Tesseract language(s), e.g. 'eng' or 'eng+fra'. Default: eng")
    parser.add_argument("--dpi", type=int, default=300,
                         help="DPI hint for tesseract (useful for images without DPI metadata). Default: 300")
    parser.add_argument("--oem", type=int, default=3,
                         help="OCR Engine Mode (0-3). Default: 3 (default engine, LSTM+legacy).")
    parser.add_argument("--psm", type=int, default=3,
                         help="Page Segmentation Mode (0-13). Default: 3 (fully automatic).")
    parser.add_argument("--extensions", nargs="*", default=None,
                         help="Override list of file extensions to process, "
                              "e.g. --extensions .png .tif (PDFs are not supported; "
                              "use ocr_pdfs.py)")
    parser.add_argument("--recursive", action="store_true",
                         help="Recurse into subdirectories of the input directory.")
    parser.add_argument("--workers", type=int, default=1,
                         help="Number of files to process in parallel. Default: 1 (sequential).")
    parser.add_argument("--config", nargs="*", default=[],
                         help="Extra tesseract config options, e.g. --config txt_config.txt")

    args = parser.parse_args()

    check_tesseract_available()

    input_dir = args.input_dir.expanduser().resolve()
    output_dir = args.output_dir.expanduser().resolve()

    if not input_dir.is_dir():
        log.error("Input directory does not exist: %s", input_dir)
        sys.exit(1)

    extensions = (
        {e.lower() if e.startswith(".") else f".{e.lower()}" for e in args.extensions}
        if args.extensions else DEFAULT_EXTENSIONS
    )

    files = discover_input_files(input_dir, extensions, args.recursive)
    if not files:
        log.warning("No matching files found in %s (extensions: %s)",
                     input_dir, sorted(extensions))
        sys.exit(0)

    log.info("Found %d file(s) to OCR.", len(files))
    ensure_output_dirs(output_dir)

    summary = {"ok": 0, "partial": 0, "failed": 0}

    if args.workers > 1:
        with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as executor:
            futures = {
                executor.submit(
                    run_tesseract, f, input_dir, output_dir, args.lang, args.dpi,
                    args.oem, args.psm, args.config
                ): f
                for f in files
            }
            for future in concurrent.futures.as_completed(futures):
                f = futures[future]
                try:
                    _, results = future.result()
                    _tally(f, results, summary)
                except Exception as exc:
                    log.error("Unhandled error processing %s: %s", f.name, exc)
                    summary["failed"] += 1
    else:
        for f in files:
            log.info("Processing: %s", f.name)
            _, results = run_tesseract(
                f, input_dir, output_dir, args.lang, args.dpi, args.oem, args.psm, args.config
            )
            _tally(f, results, summary)

    log.info(
        "Done. %d fully succeeded, %d partially succeeded, %d fully failed.",
        summary["ok"], summary["partial"], summary["failed"],
    )
    log.info("Outputs written under: %s", output_dir)


def _tally(f, results, summary):
    n_ok = sum(1 for v in results.values() if v)
    if n_ok == len(results):
        summary["ok"] += 1
        log.info("  -> %s: all formats OK", f.name)
    elif n_ok == 0:
        summary["failed"] += 1
        log.error("  -> %s: all formats FAILED", f.name)
    else:
        summary["partial"] += 1
        ok_list = [k for k, v in results.items() if v]
        log.warning("  -> %s: partial success (%s)", f.name, ", ".join(ok_list))


if __name__ == "__main__":
    main()
