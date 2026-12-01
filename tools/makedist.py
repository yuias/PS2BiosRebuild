#!/usr/bin/env python3
"""Pack a built image and every licence that covers it into
ps2bios-rebuild-<version>-<githash>.zip.

The hash is the one tools/makestamp.py stamps into the image, so the archive name and
the boot screen agree, including the trailing "+" of a dirty tree.

    tools/makedist.py <bios.bin> <source-dir> <version> <out-dir>
"""

from __future__ import annotations

import argparse
import pathlib
import zipfile

from makestamp import git, stamp

# A fixed timestamp makes two packings of the same inputs byte-identical.
ZIP_DATE = (1980, 1, 1, 0, 0, 0)


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("image", type=pathlib.Path)
    parser.add_argument("source", type=pathlib.Path)
    parser.add_argument("version")
    parser.add_argument("out_dir", type=pathlib.Path)
    args = parser.parse_args()

    # Only tracked files under licenses/, so a stray local file never ships and a new
    # third-party entry ships without this script changing.
    tracked = git(args.source, "ls-files", "-z", "--", "LICENSE", "licenses")
    if not tracked:
        parser.error(f"no tracked LICENSE or licenses/ under {args.source}")
    members = [(args.image, "bios.bin")]
    members += [(args.source / name, name) for name in sorted(tracked.split("\0")) if name]

    args.out_dir.mkdir(parents=True, exist_ok=True)
    out = args.out_dir / f"ps2bios-rebuild-{args.version}-{stamp(args.source)}.zip"
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for path, name in members:
            info = zipfile.ZipInfo(name, ZIP_DATE)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            archive.writestr(info, path.read_bytes())
    print(out)


if __name__ == "__main__":
    main()
