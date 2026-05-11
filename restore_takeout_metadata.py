#!/usr/bin/env python3
"""
Mirror a Google Takeout / Google Photos export tree into a new directory and
embed supplemental JSON metadata into image/video files as EXIF/XMP where
supported (via ExifTool — best compatibility with Synology Photos).

Shows a single updating status line (stderr): files processed, elapsed time, ETA in
your timezone (default US Pacific). Initial file count uses find | wc -l when
available, with a Python fallback. Use --no-progress for logs/non-TTY.

On real runs, copy/exiftool failures are written to destination errors.txt (one path
per line) and errors.log (path, tab, message). Logs are recreated each run.
Processing continues for all files.

ExifTool on PATH is not required for --dry-run.

Requires ExifTool on PATH for real runs:
  Debian/Ubuntu: sudo apt install libimage-exiftool-perl
  macOS:         brew install exiftool
  Or install from https://exiftool.org/
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import shutil
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

MEDIA_SUFFIXES = {
    ".jpg",
    ".jpeg",
    ".png",
    ".gif",
    ".webp",
    ".tif",
    ".tiff",
    ".bmp",
    ".heic",
    ".heif",
    ".avif",
    ".mp4",
    ".mov",
    ".m4v",
    ".avi",
    ".mkv",
    ".webm",
    ".3gp",
    ".3g2",
}

# Google Takeout uses several spellings; user sample had a typo "suppliemental".
SIDECAR_SUFFIXES = (
    ".supplementary-metadata.json",
    ".supplementary_metadata.json",
    ".supplemental-metadata.json",
    ".supplemental_metadata.json",
    ".suppliemental-metadata.json",
    ".suppliemental_metadata.json",
)


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Copy Takeout media and embed supplemental-metadata JSON into files."
    )
    p.add_argument(
        "--source",
        type=Path,
        required=True,
        help="Root of the exported library (read-only).",
    )
    p.add_argument(
        "--destination",
        type=Path,
        required=True,
        help="Output root; created if missing.",
    )
    p.add_argument(
        "--exiftool",
        type=str,
        default="exiftool",
        help="Path to exiftool binary (default: exiftool on PATH).",
    )
    p.add_argument(
        "--dry-run",
        "-n",
        action="store_true",
        help="Do not create directories, copy files, or run exiftool; only report what would happen.",
    )
    p.add_argument(
        "--verbose",
        "-v",
        action="store_true",
        help="Print each file action (stdout). Disables the one-line progress meter (stderr).",
    )
    p.add_argument(
        "--no-progress",
        action="store_true",
        help="Do not show the updating status line.",
    )
    p.add_argument(
        "--progress-min-interval",
        type=float,
        default=0.12,
        metavar="SEC",
        help="Minimum seconds between progress redraws (default: 0.12).",
    )
    p.add_argument(
        "--tz",
        type=str,
        default="America/Los_Angeles",
        help="IANA timezone for ETA (default: America/Los_Angeles → PDT/PST).",
    )
    return p.parse_args()


def require_exiftool(exiftool_bin: str) -> str:
    p = Path(exiftool_bin).expanduser()
    path = str(p.resolve()) if p.is_file() else shutil.which(exiftool_bin)
    if not path or not Path(path).is_file():
        print(
            "ExifTool not found. Install it, then re-run.\n"
            "  Debian/Ubuntu: sudo apt install libimage-exiftool-perl\n"
            "  macOS:         brew install exiftool\n"
            "  Website:       https://exiftool.org/",
            file=sys.stderr,
        )
        sys.exit(1)
    return path


def is_media_file(path: Path) -> bool:
    return path.suffix.lower() in MEDIA_SUFFIXES


def find_sidecar_json(media_path: Path) -> Path | None:
    parent = media_path.parent
    name = media_path.name
    stem = media_path.stem
    for suffix in SIDECAR_SUFFIXES:
        cand = parent / f"{name}{suffix}"
        if cand.is_file():
            return cand
        cand2 = parent / f"{stem}{suffix}"
        if cand2.is_file():
            return cand2
    return None


def load_json(path: Path) -> dict:
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def ts_to_exif_datetime(ts_str: str) -> str | None:
    if not ts_str:
        return None
    try:
        ts = int(ts_str)
    except (TypeError, ValueError):
        return None
    dt = datetime.fromtimestamp(ts, tz=timezone.utc)
    return dt.strftime("%Y:%m:%d %H:%M:%S")


def collect_exiftool_cli(meta: dict) -> list[str]:
    """Build exiftool -TAG=value arguments (no file paths)."""
    args: list[str] = []

    time_block = meta.get("photoTakenTime") or meta.get("creationTime") or {}
    if isinstance(time_block, dict):
        ds = ts_to_exif_datetime(str(time_block.get("timestamp", "")))
        if ds:
            # Broad coverage for images and common video containers.
            args.extend(
                [
                    f"-DateTimeOriginal={ds}",
                    f"-CreateDate={ds}",
                    f"-ModifyDate={ds}",
                    f"-MediaCreateDate={ds}",
                    f"-MediaModifyDate={ds}",
                ]
            )

    geo = meta.get("geoDataExif") or meta.get("geoData") or {}
    if isinstance(geo, dict):
        lat = geo.get("latitude")
        lon = geo.get("longitude")
        if lat is not None and lon is not None:
            args.append(f"-GPSLatitude={lat}")
            args.append(f"-GPSLongitude={lon}")
            args.append(f"-GPSLatitudeRef={'N' if float(lat) >= 0 else 'S'}")
            args.append(f"-GPSLongitudeRef={'E' if float(lon) >= 0 else 'W'}")
        alt = geo.get("altitude")
        if alt is not None:
            args.append(f"-GPSAltitude={alt}")

    title = (meta.get("title") or "").strip()
    if title:
        args.append(f"-ObjectName={title}")
        args.append(f"-Title={title}")
        args.append(f"-XMP:Title={title}")

    desc = (meta.get("description") or "").strip()
    if desc:
        args.append(f"-ImageDescription={desc}")
        args.append(f"-XMP:Description={desc}")

    people = meta.get("people")
    if isinstance(people, list):
        for p in people:
            if not isinstance(p, dict):
                continue
            name = (p.get("name") or "").strip()
            if name:
                args.append(f"-IPTC:Keywords+={name}")
                args.append(f"-XMP-dc:Subject+={name}")

    return args


def run_exiftool(
    exiftool: str, dest_file: Path, tag_args: list[str]
) -> tuple[bool, str]:
    """
    Write metadata with ExifTool. Returns (ok, message). Does not raise on
    exiftool failure; message is stderr/stdout or a short status string.
    """
    if not tag_args:
        return True, ""
    env = os.environ.copy()
    env.setdefault("LC_ALL", "C.UTF-8")
    cmd = [
        exiftool,
        "-m",
        "-P",
        "-charset",
        "filename=UTF8",
        "-overwrite_original",
        *tag_args,
        str(dest_file),
    ]
    r = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        check=False,
    )
    if r.returncode == 0:
        return True, ""
    parts = []
    if r.stderr and r.stderr.strip():
        parts.append(r.stderr.strip())
    if r.stdout and r.stdout.strip():
        parts.append(r.stdout.strip())
    detail = " | ".join(parts) if parts else f"exiftool exit {r.returncode}"
    return False, detail


class ErrorLog:
    """errors.txt (paths only) and errors.log (path + error), under destination root."""

    def __init__(self, dest_root: Path, *, dry_run: bool) -> None:
        self._dry_run = dry_run
        self._paths_fp = None
        self._log_fp = None
        self.paths_path = None
        self.log_path = None
        if not dry_run:
            self.paths_path = dest_root / "errors.txt"
            self.log_path = dest_root / "errors.log"

    def __enter__(self) -> ErrorLog:
        if self._dry_run:
            return self
        self._paths_fp = self.paths_path.open("w", encoding="utf-8")
        self._log_fp = self.log_path.open("w", encoding="utf-8")
        self._log_fp.write(
            f"# restore_takeout_metadata — {datetime.now(timezone.utc).isoformat()}\n"
        )
        self._log_fp.flush()
        return self

    def __exit__(self, *exc) -> None:
        if self._paths_fp:
            self._paths_fp.close()
            self._paths_fp = None
        if self._log_fp:
            self._log_fp.close()
            self._log_fp = None

    def record(self, path: Path, message: str) -> None:
        if self._dry_run:
            return
        if self._paths_fp is None or self._log_fp is None:
            return
        p = str(path.resolve())
        one_line = " ".join(message.strip().split())
        self._paths_fp.write(p + "\n")
        self._paths_fp.flush()
        self._log_fp.write(f"{p}\t{one_line}\n")
        self._log_fp.flush()


def count_files_find_subshell(source: Path) -> tuple[int, str]:
    """Count regular files under source; prefer find | wc -l, else os.walk."""
    src = str(source.resolve())
    try:
        proc = subprocess.run(
            ["/bin/sh", "-c", f"find {shlex.quote(src)} -type f | wc -l"],
            capture_output=True,
            text=True,
            timeout=None,
        )
        if proc.returncode != 0:
            raise RuntimeError(proc.stderr or "find failed")
        line = proc.stdout.strip()
        if not line:
            n = 0
        else:
            parts = line.split()
            n = int(parts[-1])
        if n < 0:
            raise ValueError
        return n, "find -type f | wc -l"
    except (ValueError, OSError, RuntimeError, subprocess.SubprocessError):
        n = sum(len(files) for _, _, files in os.walk(source))
        return n, "os.walk sum(len(files)) (fallback)"


def count_relevant_and_already_in_destination(
    source: Path, dest_root: Path
) -> tuple[int, int]:
    """
    Relevant files = metadata.json + media extensions (same rules as main loop).
    Already = those whose output path already exists under dest_root.
    """
    relevant = 0
    already = 0
    for root, _, files in os.walk(source):
        src_dir = Path(root)
        try:
            rel = src_dir.relative_to(source)
        except ValueError:
            continue
        dest_dir = dest_root / rel
        for fname in files:
            if fname == "metadata.json":
                relevant += 1
                if (dest_dir / "metadata.json").exists():
                    already += 1
            elif is_media_file(src_dir / fname):
                relevant += 1
                if (dest_dir / fname).exists():
                    already += 1
    return relevant, already


def format_elapsed(seconds: float) -> str:
    if seconds < 90:
        return f"{int(seconds)}s"
    if seconds < 3600:
        m = int(seconds // 60)
        s = int(seconds % 60)
        return f"{m}m {s:02d}s"
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    return f"{h}h {m:02d}m"


class StickyProgress:
    """One-line status: \\r + clear to EOL (TTY), or periodic full lines (non-TTY)."""

    def __init__(
        self,
        total_guess: int,
        *,
        work_total: int,
        tz: ZoneInfo,
        min_interval: float,
        stream,
        enabled: bool,
    ) -> None:
        self.total_guess = max(0, total_guess)
        self.work_total = max(0, work_total)
        self.tz = tz
        self.min_interval = max(0.05, min_interval)
        self.stream = stream
        self.enabled = enabled
        self.start_mono = time.monotonic()
        self.last_draw = 0.0
        self.is_tty = bool(enabled and stream.isatty())
        self._non_tty_last_print = 0

    def _display_total(self, processed: int) -> int:
        if self.total_guess <= 0 and processed <= 0:
            return 0
        return max(self.total_guess, processed)

    def _eta_string(
        self,
        *,
        processed: int,
        disp_total: int,
        work_done: int,
        elapsed: float,
    ) -> str:
        if disp_total == 0:
            return "—"
        if processed >= disp_total:
            return "done"
        if self.work_total <= 0:
            return "…"
        if work_done >= self.work_total:
            return "done"
        if work_done < 3 or elapsed <= 0:
            return "…"
        rate = work_done / elapsed
        if rate <= 0:
            return "…"
        rem = (self.work_total - work_done) / rate
        eta_wall = datetime.now(timezone.utc) + timedelta(seconds=rem)
        try:
            return eta_wall.astimezone(self.tz).strftime("%Y-%m-%d %H:%M %Z")
        except Exception:
            return eta_wall.strftime("%Y-%m-%d %H:%M UTC")

    def update(
        self, processed: int, *, work_done: int = 0, force: bool = False
    ) -> None:
        if not self.enabled:
            return
        now = time.monotonic()
        disp_total = self._display_total(processed)
        if (
            not force
            and disp_total > 0
            and processed < disp_total
            and (now - self.last_draw) < self.min_interval
        ):
            return

        elapsed = now - self.start_mono
        wd = (
            min(work_done, self.work_total)
            if self.work_total > 0
            else work_done
        )
        eta_str = self._eta_string(
            processed=processed,
            disp_total=disp_total,
            work_done=wd,
            elapsed=elapsed,
        )

        msg = (
            f"{processed} of {disp_total} files scanned | "
            f"work {wd}/{self.work_total} | "
            f"elapsed {format_elapsed(elapsed)} | "
            f"ETA: {eta_str}"
        )

        if self.is_tty:
            self.stream.write("\r\033[K" + msg)
            self.stream.flush()
        else:
            if force or processed - self._non_tty_last_print >= 200 or (now - self.last_draw) >= 30:
                self.stream.write(msg + "\n")
                self.stream.flush()
                self._non_tty_last_print = processed
        self.last_draw = now

    def finish(self) -> None:
        if self.enabled and self.is_tty:
            self.stream.write("\n")
            self.stream.flush()


def main() -> None:
    args = parse_args()
    source = args.source.resolve()
    dest_root = args.destination.resolve()
    dry_run = args.dry_run
    verbose = args.verbose

    if not source.is_dir():
        print(f"Source is not a directory: {source}", file=sys.stderr)
        sys.exit(1)

    try:
        tz = ZoneInfo(args.tz)
    except Exception:
        print(
            f"Invalid --tz {args.tz!r}; using America/Los_Angeles",
            file=sys.stderr,
        )
        tz = ZoneInfo("America/Los_Angeles")

    print("Counting files (subshell: find … | wc -l)…", file=sys.stderr, flush=True)
    total_files, count_method = count_files_find_subshell(source)
    print(
        f"  {total_files} file(s) — {count_method}",
        file=sys.stderr,
        flush=True,
    )

    print(
        "Scanning source vs destination (media + metadata.json for resume ETA)…",
        file=sys.stderr,
        flush=True,
    )
    relevant_n, already_in_dest = count_relevant_and_already_in_destination(
        source, dest_root
    )
    work_total = max(0, relevant_n - already_in_dest)
    print(
        f"  {relevant_n} to copy/embed scope; {already_in_dest} already in destination; "
        f"{work_total} remaining",
        file=sys.stderr,
        flush=True,
    )

    show_progress = not args.no_progress and not verbose
    prog = StickyProgress(
        total_files,
        work_total=work_total,
        tz=tz,
        min_interval=args.progress_min_interval,
        stream=sys.stderr,
        enabled=show_progress,
    )

    if dry_run:
        print(
            "Dry run: no directories created, no files copied, exiftool not run.",
            file=sys.stderr,
        )
    else:
        exiftool = require_exiftool(args.exiftool)
        dest_root.mkdir(parents=True, exist_ok=True)

    copied_metadata = 0
    skipped_dest = 0
    copied_media_plain = 0
    copied_media_embedded = 0
    errors = 0
    files_processed = 0

    with ErrorLog(dest_root, dry_run=dry_run) as error_log:
        for root, _dirs, files in os.walk(source):
            src_dir = Path(root)
            try:
                rel = src_dir.relative_to(source)
            except ValueError:
                continue
            dest_dir = dest_root / rel
            if not dry_run:
                dest_dir.mkdir(parents=True, exist_ok=True)

            for fname in files:
                src_file = src_dir / fname
                try:
                    if fname == "metadata.json":
                        dst_meta = dest_dir / "metadata.json"
                        if dst_meta.exists():
                            skipped_dest += 1
                            if verbose:
                                print(f"skip (exists): {dst_meta}")
                            continue
                        if dry_run:
                            copied_metadata += 1
                            if verbose:
                                print(f"would copy: {src_file} -> {dst_meta}")
                        else:
                            try:
                                shutil.copy2(src_file, dst_meta)
                            except OSError as e:
                                errors += 1
                                error_log.record(
                                    dst_meta, f"metadata.json copy failed: {e}"
                                )
                                if verbose:
                                    print(f"WARN: {dst_meta}: {e}", file=sys.stderr)
                                continue
                            copied_metadata += 1
                            if verbose:
                                print(f"copied: {dst_meta}")
                        continue

                    if not is_media_file(src_file):
                        continue

                    dst_media = dest_dir / fname
                    if dst_media.exists():
                        skipped_dest += 1
                        if verbose:
                            print(f"skip (exists): {dst_media}")
                        continue

                    if dry_run:
                        sidecar = find_sidecar_json(src_file)
                        if not sidecar:
                            copied_media_plain += 1
                            if verbose:
                                print(
                                    f"would copy (no sidecar): {src_file} -> {dst_media}"
                                )
                            continue
                        try:
                            meta = load_json(sidecar)
                            if not isinstance(meta, dict):
                                copied_media_plain += 1
                                if verbose:
                                    print(
                                        f"would copy (sidecar not object): {src_file} -> {dst_media}"
                                    )
                                continue
                            tag_args = collect_exiftool_cli(meta)
                            if not tag_args:
                                copied_media_plain += 1
                                if verbose:
                                    print(
                                        f"would copy (no tags from sidecar): {src_file} -> {dst_media}"
                                    )
                                continue
                            copied_media_embedded += 1
                            if verbose:
                                print(
                                    f"would copy + embed ({len(tag_args)} tags): "
                                    f"{src_file} -> {dst_media}"
                                )
                        except (OSError, json.JSONDecodeError) as e:
                            errors += 1
                            error_log.record(dst_media, str(e))
                            if verbose:
                                print(f"WARN: {dst_media}: {e}", file=sys.stderr)
                        continue

                    try:
                        shutil.copy2(src_file, dst_media)
                    except OSError as e:
                        errors += 1
                        error_log.record(dst_media, f"copy failed: {e}")
                        if verbose:
                            print(f"WARN: {dst_media}: {e}", file=sys.stderr)
                        continue

                    sidecar = find_sidecar_json(src_file)
                    if not sidecar:
                        copied_media_plain += 1
                        if verbose:
                            print(f"copied (no sidecar): {dst_media}")
                        continue

                    try:
                        meta = load_json(sidecar)
                        if not isinstance(meta, dict):
                            copied_media_plain += 1
                            if verbose:
                                print(f"copied (sidecar not object): {dst_media}")
                            continue
                        tag_args = collect_exiftool_cli(meta)
                        if not tag_args:
                            copied_media_plain += 1
                            if verbose:
                                print(f"copied (no tags from sidecar): {dst_media}")
                            continue
                        ok, detail = run_exiftool(exiftool, dst_media, tag_args)
                        if ok:
                            copied_media_embedded += 1
                            if verbose:
                                print(
                                    f"copied + embedded ({len(tag_args)} tags): {dst_media}"
                                )
                        else:
                            errors += 1
                            error_log.record(dst_media, detail)
                            if verbose:
                                print(f"WARN: {dst_media}: {detail}", file=sys.stderr)
                    except OSError as e:
                        errors += 1
                        error_log.record(dst_media, str(e))
                        if verbose:
                            print(f"WARN: {dst_media}: {e}", file=sys.stderr)
                    except json.JSONDecodeError as e:
                        errors += 1
                        error_log.record(dst_media, f"sidecar JSON: {e}")
                        if verbose:
                            print(f"WARN: {dst_media}: {e}", file=sys.stderr)
                finally:
                    files_processed += 1
                    work_done = (
                        copied_metadata
                        + copied_media_plain
                        + copied_media_embedded
                    )
                    prog.update(files_processed, work_done=work_done)

    work_done = copied_metadata + copied_media_plain + copied_media_embedded
    prog.update(files_processed, work_done=work_done, force=True)
    prog.finish()

    if files_processed != total_files:
        print(
            f"Note: walked {files_processed} file name(s) in directories vs "
            f"count {total_files} ({count_method}); progress used max(...) for the bar.",
            file=sys.stderr,
        )

    prefix = "Would " if dry_run else ""
    summary = (
        f"Done{' (dry run)' if dry_run else ''}.\n"
        f"  {prefix}copy metadata.json: {copied_metadata}\n"
        f"  {prefix}copy media (no sidecar / no tags): {copied_media_plain}\n"
        f"  {prefix}copy media + embed metadata: {copied_media_embedded}\n"
        f"  skipped (already in destination): {skipped_dest}\n"
        f"  errors: {errors}"
    )
    if errors and not dry_run:
        summary += (
            f"\n  failures logged to:\n"
            f"    {dest_root / 'errors.txt'}\n"
            f"    {dest_root / 'errors.log'}"
        )
    print(summary)


if __name__ == "__main__":
    main()
