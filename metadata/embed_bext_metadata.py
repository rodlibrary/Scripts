#!/usr/bin/env python3
"""
embed_bext_metadata.py

Embed Broadcast Wave Format (BWF) 'bext' chunk metadata into a directory of
.wav files, using a CSV file as the source of the metadata. Uses the
`wave-bwf-rf64` package (a BWF/RF64-aware fork of Python's stdlib `wave`
module) to read and rewrite the files.

Install the dependency first:
    pip install wave-bwf-rf64

CSV format
----------
The CSV must have a header row. One column identifies which wav file the
row applies to; the rest supply bext fields. Recognized columns
(case-insensitive, all optional except `filename`):

    filename              - required. Name of the .wav file in the target
                             directory (with or without the .wav extension).
    description           - free text, max 256 bytes (bext "Description").
    originator             - free text, max 32 bytes.
    originator_reference    - free text, max 32 bytes.
    origination_date        - "YYYY-MM-DD". Defaults to today if omitted.
    origination_time        - "HH:MM:SS". Defaults to now if omitted.
    time_reference_samples  - integer sample count since midnight (the
                              64-bit SMPTE time reference). Defaults to 0.
    coding_history          - free text. If omitted, an EBU R98-style
                              coding history line is auto-generated from the
                              file's own audio format.

Any row whose `filename` doesn't match a file found in the directory is
reported and skipped. Any wav file in the directory with no matching CSV
row is left untouched.

Usage
-----
    python embed_bext_metadata.py /path/to/wav_dir metadata.csv
    python embed_bext_metadata.py /path/to/wav_dir metadata.csv --backup
    python embed_bext_metadata.py /path/to/wav_dir metadata.csv --dry-run
"""

import argparse
import csv
import datetime
import os
import io
import shutil
import struct
import sys
import tempfile

try:
    import wave_bwf_rf64 as wb
except ImportError:
    sys.exit(
        "The 'wave-bwf-rf64' package is required but not installed.\n"
        "Install it with:  pip install wave-bwf-rf64"
    )

# Max byte lengths defined by the BWF spec (struct.pack truncates/pads to
# these automatically, but we validate up front so problems are reported
# clearly instead of silently truncating).
MAX_DESCRIPTION_BYTES = 256
MAX_ORIGINATOR_BYTES = 32
MAX_ORIGINATOR_REF_BYTES = 32

FRAMES_PER_CHUNK = 1_000_000  # read/write audio in chunks to bound memory


def to_bytes(value, max_len=None, field_name=""):
    """Encode a CSV string field to bytes, warning (not failing) on overlong values."""
    if value is None:
        return b""
    value = value.strip()
    if value == "":
        return b""
    data = value.encode("utf-8", errors="replace")
    if max_len is not None and len(data) > max_len:
        print(
            f"  ! warning: {field_name!r} is {len(data)} bytes, "
            f"will be truncated to {max_len} bytes"
        )
    return data


def parse_date(value):
    """Return [year, month, day] from 'YYYY-MM-DD', or today's date if blank."""
    if value and value.strip():
        d = datetime.date.fromisoformat(value.strip())
        return [d.year, d.month, d.day]
    now = datetime.date.today()
    return [now.year, now.month, now.day]


def parse_time(value):
    """Return [hour, minute, second] from 'HH:MM:SS', or current time if blank."""
    if value and value.strip():
        t = datetime.time.fromisoformat(value.strip())
        return [t.hour, t.minute, t.second]
    now = datetime.datetime.now().time()
    return [now.hour, now.minute, now.second]


def parse_time_reference(value):
    """Return [low32, high32] signed-32-bit words from an integer sample count."""
    if not value or not value.strip():
        return [0, 0]
    samples = int(value.strip())
    samples &= 0xFFFFFFFFFFFFFFFF  # wrap to unsigned 64-bit
    low = samples & 0xFFFFFFFF
    high = (samples >> 32) & 0xFFFFFFFF
    # the library packs these as signed 32-bit ints, so re-sign if needed
    if low >= 0x80000000:
        low -= 0x100000000
    if high >= 0x80000000:
        high -= 0x100000000
    return [low, high]


def load_metadata_rows(csv_path):
    """Load the CSV into a dict keyed by lowercase filename (with .wav extension)."""
    rows = {}
    with open(csv_path, "rb") as fh:
        raw = fh.read()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        print("  ! note: CSV is not valid UTF-8; reading it as Windows-1252 (common for Excel)")
        text = raw.decode("cp1252")
    with io.StringIO(text, newline="") as f:
        reader = csv.DictReader(f)
        if reader.fieldnames is None:
            sys.exit("CSV file has no header row.")
        # normalize header names to lowercase for lookups
        normalized = {name: name.lower().strip() for name in reader.fieldnames}
        for raw_row in reader:
            row = {normalized[k]: v for k, v in raw_row.items() if k in normalized}
            filename = (row.get("filename") or "").strip()
            if not filename:
                print("  ! skipping CSV row with no filename")
                continue
            if not filename.lower().endswith(".wav"):
                filename += ".wav"
            rows[filename.lower()] = row
    return rows


# Chunks the wave library writes itself. Every other chunk is copied across.
REWRITTEN_CHUNKS = {b"fmt ", b"data", b"bext", b"ds64", b"JUNK", b"junk", b"FLLR", b"PAD "}


def other_chunks(f):
    """Yield (id, data offset, size) for the chunks the library would drop
    (LIST/INFO, cue, iXML, axml, ...)."""
    f.seek(0)
    form = f.read(12)
    if form[:4] not in (b"RIFF", b"RF64") or form[8:12] != b"WAVE":
        raise ValueError("not a RIFF/RF64 WAVE file")
    data_size_64 = None
    while True:
        header = f.read(8)
        if len(header) < 8:
            return
        chunk_id, size = header[:4], struct.unpack("<I", header[4:])[0]
        start = f.tell()
        if chunk_id == b"ds64":
            data_size_64 = struct.unpack("<Q", f.read(16)[8:16])[0]
        elif chunk_id == b"data" and size == 0xFFFFFFFF and data_size_64 is not None:
            size = data_size_64
        elif chunk_id not in REWRITTEN_CHUNKS:
            yield chunk_id, start, size
        f.seek(start + size + size % 2)


def copy_other_chunks(src_path, dst_path):
    """Append src's remaining chunks to dst and update dst's RIFF size."""
    with open(src_path, "rb") as src:
        chunks = list(other_chunks(src))
        if not chunks:
            return
        with open(dst_path, "r+b") as dst:
            dst.seek(0, os.SEEK_END)
            if dst.tell() % 2:
                dst.write(b"\0")
            for chunk_id, start, size in chunks:
                src.seek(start)
                data = src.read(size)
                dst.write(chunk_id + struct.pack("<I", len(data)) + data + b"\0" * (len(data) % 2))
            riff_size = dst.tell() - 8
            dst.seek(0)
            if dst.read(4) == b"RF64":
                dst.seek(12)
                if dst.read(4) != b"ds64":
                    raise ValueError("RF64 file without a ds64 chunk")
                dst.seek(20)
                dst.write(struct.pack("<Q", riff_size))
            elif riff_size > 0xFFFFFFFF:
                raise ValueError("file would exceed 4 GB with its other metadata chunks")
            else:
                dst.seek(4)
                dst.write(struct.pack("<I", riff_size))


def sample_format(f):
    """(offset of the format tag, tag) from an open wav's fmt chunk; for the
    'extensible' layout, the tag of the actual sample format (1 = PCM, 3 = float)."""
    f.seek(12)
    while True:
        header = f.read(8)
        if len(header) < 8:
            raise ValueError("no fmt chunk")
        size = struct.unpack("<I", header[4:])[0]
        start = f.tell()
        if header[:4] == b"fmt ":
            fmt = f.read(size)
            tag = struct.unpack("<H", fmt[:2])[0]
            if tag == 0xFFFE and size >= 26:
                tag = struct.unpack("<H", fmt[24:26])[0]
            return start, tag
        f.seek(start + size + size % 2)


def keep_sample_format(src_path, dst_path):
    """The library labels all audio as PCM. Restore the real label, or floating-point
    recordings would play back as noise."""
    with open(src_path, "rb") as src, open(dst_path, "r+b") as dst:
        _, tag = sample_format(src)
        offset, written = sample_format(dst)
        if written != tag:
            dst.seek(offset)
            dst.write(struct.pack("<H", tag))


def embed_bext(wav_path, row, dry_run=False):
    """Rewrite wav_path in place with bext metadata from `row`."""
    reader = wb.open(wav_path, "rb")
    try:
        params = reader.getparams()
        nframes_total = reader.getnframes()

        if dry_run:
            # Fail here on the values that would fail in the real run.
            parse_date(row.get("origination_date"))
            parse_time(row.get("origination_time"))
            parse_time_reference(row.get("time_reference_samples"))
            reader.close()
            return

        fd, tmp_path = tempfile.mkstemp(
            suffix=".wav", dir=os.path.dirname(os.path.abspath(wav_path))
        )
        os.close(fd)
        try:
            writer = wb.open(tmp_path, "wb")
            try:
                writer.setparams(params)

                writer.set_bext_description(
                    to_bytes(row.get("description"), MAX_DESCRIPTION_BYTES, "description")
                )
                writer.set_bext_originator(
                    to_bytes(row.get("originator"), MAX_ORIGINATOR_BYTES, "originator")
                )
                writer.set_bext_originator_reference(
                    to_bytes(
                        row.get("originator_reference"),
                        MAX_ORIGINATOR_REF_BYTES,
                        "originator_reference",
                    )
                )
                writer.set_bext_origination_date(parse_date(row.get("origination_date")))
                writer.set_bext_origination_time(parse_time(row.get("origination_time")))
                writer.set_bext_time_reference(
                    parse_time_reference(row.get("time_reference_samples"))
                )

                coding_history = row.get("coding_history")
                if coding_history and coding_history.strip():
                    ch_bytes = coding_history.strip().encode("utf-8")
                    if not ch_bytes.endswith(b"\r\n"):
                        ch_bytes += b"\r\n"
                    if len(ch_bytes) % 2 == 1:
                        ch_bytes += b"\0"
                    writer.set_bext_coding_history(ch_bytes)
                # else: leave blank so set_bext() auto-generates it below

                writer.set_bext()

                # copy audio data in bounded chunks to avoid loading huge
                # files entirely into memory
                remaining = nframes_total
                while remaining > 0:
                    n = min(FRAMES_PER_CHUNK, remaining)
                    data = reader.readframes(n)
                    if not data:
                        break
                    writer.writeframes(data)
                    remaining -= n
            finally:
                writer.close()
            if remaining:
                raise ValueError(f"audio ends early: {remaining} of {nframes_total} frames missing")
            keep_sample_format(wav_path, tmp_path)
            copy_other_chunks(wav_path, tmp_path)
            shutil.copymode(wav_path, tmp_path)   # the temporary file is private to its owner
        except Exception:
            os.remove(tmp_path)
            raise
        finally:
            reader.close()

        shutil.move(tmp_path, wav_path)
    except Exception:
        try:
            reader.close()
        except Exception:
            pass
        raise


def main():
    parser = argparse.ArgumentParser(
        description="Embed BWF bext metadata into a directory of wav files from a CSV."
    )
    parser.add_argument("wav_dir", help="Directory containing .wav files")
    parser.add_argument("csv_file", help="CSV file with bext metadata (see script docstring)")
    parser.add_argument(
        "--backup",
        action="store_true",
        help="Keep a .bak copy of each original file before overwriting it",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate the CSV against the directory without writing any files",
    )
    args = parser.parse_args()

    if not os.path.isdir(args.wav_dir):
        sys.exit(f"Not a directory: {args.wav_dir}")
    if not os.path.isfile(args.csv_file):
        sys.exit(f"CSV file not found: {args.csv_file}")

    print(f"Reading metadata from {args.csv_file} ...")
    rows_by_filename = load_metadata_rows(args.csv_file)
    print(f"  {len(rows_by_filename)} metadata row(s) loaded")

    wav_files = sorted(
        f for f in os.listdir(args.wav_dir) if f.lower().endswith(".wav")
    )
    print(f"Found {len(wav_files)} .wav file(s) in {args.wav_dir}")

    processed = failed = 0
    skipped_no_row = []
    matched_filenames = set()

    for filename in wav_files:
        row = rows_by_filename.get(filename.lower())
        if row is None:
            skipped_no_row.append(filename)
            continue
        matched_filenames.add(filename.lower())

        wav_path = os.path.join(args.wav_dir, filename)
        print(f"Processing {filename} ...")

        # Keep the first backup: on a rerun the file is no longer the original.
        if args.backup and not args.dry_run and not os.path.exists(wav_path + ".bak"):
            shutil.copy2(wav_path, wav_path + ".bak")

        try:
            embed_bext(wav_path, row, dry_run=args.dry_run)
            processed += 1
        except Exception as e:
            print(f"  ! error: failed to process {filename} (left unchanged): {e}")
            failed += 1

    unmatched_rows = [
        fn for fn in rows_by_filename if fn not in matched_filenames
    ]

    print()
    print("Summary")
    print("-------")
    print(f"  Processed: {processed}{' (dry run, nothing written)' if args.dry_run else ''}")
    if skipped_no_row:
        print(f"  Wav files with no matching CSV row ({len(skipped_no_row)}):")
        for fn in skipped_no_row:
            print(f"    - {fn}")
    if unmatched_rows:
        print(f"  CSV rows with no matching wav file ({len(unmatched_rows)}):")
        for fn in unmatched_rows:
            print(f"    - {fn}")
    if failed:
        print(f"  Failed: {failed}")
        sys.exit(1)


if __name__ == "__main__":
    main()
