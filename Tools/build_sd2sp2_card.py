#!/usr/bin/env python3
"""
Build a populated SD2SP2 image from a source directory.

Creates a FAT32 image and copies files from the source, with optional
filtering by extension or filename pattern.

Usage:
    python build_sd2sp2_card.py <source_dir> [output_image] [--size MB] [--include-ext .iso,.gcm] [--skip name,...]
"""

import argparse
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from create_sd2sp2_image import create_fat_image
from sd2sp2_fs import FATImage, _format_size


def to_83(name: str) -> tuple[str, str]:
    """Split a filename into (base, ext) cleaned for FAT 8.3."""
    clean = ""
    for c in name.upper():
        if c.isalnum() or c in '.!#$%&\'()-@^_`{}~ ':
            clean += c
        else:
            clean += '_'
    clean = clean.strip()
    if '.' in clean:
        base, ext = clean.rsplit('.', 1)
        return (base.strip()[:8], ext.strip()[:3])
    return (clean[:8], '')


class NameAllocator:
    """Assigns unique 8.3 names within a directory, using ~N suffixes for collisions."""

    def __init__(self):
        self.used = set()

    def allocate(self, original_name: str) -> str:
        base, ext = to_83(original_name)
        candidate = f"{base}.{ext}" if ext else base

        if candidate.upper() not in self.used:
            self.used.add(candidate.upper())
            return candidate

        for n in range(1, 1000):
            suffix = f"~{n}"
            max_base = 8 - len(suffix)
            short = base[:max_base] + suffix
            candidate = f"{short}.{ext}" if ext else short
            if candidate.upper() not in self.used:
                self.used.add(candidate.upper())
                return candidate

        raise RuntimeError(f"Could not allocate 8.3 name for '{original_name}'")


def copy_directory(img: FATImage, src_dir: str, dest_prefix: str,
                   skip: set, include_ext: set | None, depth: int = 0):
    """Recursively copy a directory into the image."""
    indent = "  " * depth
    entries = sorted(os.listdir(src_dir))
    alloc = NameAllocator()

    for entry_name in entries:
        src_path = os.path.join(src_dir, entry_name)

        if entry_name in skip:
            continue

        # If include_ext is set, only copy files with matching extensions
        if include_ext and os.path.isfile(src_path):
            ext = os.path.splitext(entry_name)[1].lower()
            if ext not in include_ext:
                continue

        fat = alloc.allocate(entry_name)
        dest_path = f"{dest_prefix}/{fat}" if dest_prefix else f"/{fat}"

        if os.path.isdir(src_path):
            print(f"{indent}  DIR  {dest_path}/")
            try:
                img.mkdir(dest_path)
            except (FileExistsError, OSError) as e:
                print(f"{indent}       Warning: {e}")
                continue
            copy_directory(img, src_path, dest_path, skip, include_ext, depth + 1)
        elif os.path.isfile(src_path):
            size = os.path.getsize(src_path)
            print(f"{indent}  FILE {dest_path} ({_format_size(size)})")
            if entry_name != fat:
                print(f"{indent}       (from: {entry_name})")
            start = time.time()
            try:
                img.write_file_streaming(dest_path, src_path)
            except OSError as e:
                print(f"{indent}       ERROR: {e}")
                continue
            elapsed = time.time() - start
            if elapsed > 1:
                rate = size / elapsed / (1024 * 1024)
                print(f"{indent}       -> {elapsed:.1f}s ({rate:.1f} MB/s)")


def main():
    parser = argparse.ArgumentParser(
        description="Build a populated SD2SP2 FAT32 image from a source directory.")
    parser.add_argument("source", help="Source directory to copy files from")
    parser.add_argument("output", nargs="?", default="sd2sp2.raw",
                        help="Output image path (default: sd2sp2.raw)")
    parser.add_argument("--size", type=int, default=64,
                        help="Image size in MB (default: 64)")
    parser.add_argument("--include-ext", type=str, default=None,
                        help="Comma-separated list of file extensions to include (e.g. .iso,.gcm)")
    parser.add_argument("--skip", type=str, default="System Volume Information",
                        help="Comma-separated list of filenames to skip")

    args = parser.parse_args()

    skip = set(s.strip() for s in args.skip.split(",") if s.strip())
    include_ext = None
    if args.include_ext:
        include_ext = set(e.strip().lower() if e.strip().startswith('.')
                          else f".{e.strip().lower()}"
                          for e in args.include_ext.split(","))

    if not os.path.isdir(args.source):
        print(f"Error: source directory '{args.source}' does not exist", file=sys.stderr)
        sys.exit(1)

    print(f"Creating {args.size} MB FAT32 image at {args.output}...")
    os.makedirs(os.path.dirname(args.output) or ".", exist_ok=True)

    if os.path.exists(args.output):
        print(f"  Removing existing image...")
        os.remove(args.output)

    create_fat_image(args.output, args.size)

    print(f"\nPopulating from {args.source}...")
    if include_ext:
        print(f"Including extensions: {', '.join(sorted(include_ext))}")
    print()

    with FATImage(args.output) as img:
        copy_directory(img, args.source, "", skip, include_ext)

        print("\n--- Final state ---")
        entries = img.ls('/')
        print("Root directory:")
        for e in entries:
            kind = '<DIR>' if e['is_dir'] else f"{e['size']:>12,}"
            print(f"  {kind}  {e['filename']}")

    print(f"\nDone! Image at: {args.output}")


if __name__ == '__main__':
    main()
