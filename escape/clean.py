# SPDX-License-Identifier: AGPL-3.0-only
"""Deletes old versions of world packs, before the game starts:

    python3 -m escape.clean --into /worlds

Each pack keeps the version in use and the one before it. Do not run this while a game is running,
because the game may still use an older version.
"""
import argparse
import re
import shutil
from pathlib import Path

from .world import PACK_NAME

# The names that escape.install gives. A folder that was replaced by the first installed version is called "before".
VERSION = re.compile(rf"({PACK_NAME.pattern})@(before-)?(\d{{8}}-\d{{6}}-\d{{9}})")


def clean(into, keep=""):
    """Yields a line of text about each deleted version. The one called keep is never deleted."""
    into = Path(into)
    in_use = {path.resolve() for path in into.iterdir() if path.is_symlink()} | {(into / keep).resolve()}
    versions = {}
    for path in into.iterdir():
        match = VERSION.fullmatch(path.name)
        # Without a version in use, it is not clear what is old.
        if match and path.is_dir() and not path.is_symlink() and (into / match[1] / "world.json").is_file():
            versions.setdefault(match[1], []).append((match[3], not match[2], path))
    for name in sorted(versions):
        unused = [path for *_, path in sorted(versions[name]) if not any(used.is_relative_to(path.resolve()) for used in in_use)]
        for path in unused[:-1]:
            try:
                shutil.rmtree(path)
                yield f"Deleted the old version {path.name}"
            except OSError as err:
                yield f"Could not delete {path.name}: {err}"


def main():
    p = argparse.ArgumentParser(prog="python3 -m escape.clean", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--into", default="/worlds", help="folder that holds the packs")
    p.add_argument("--keep", default="", help="a version to keep in any case, such as mypack@DATE")
    a = p.parse_args()
    try:
        for line in clean(a.into, a.keep):
            print(line, flush=True)
    except OSError as err:   # the game can start without this
        print(f"Old versions were not deleted. {err}", flush=True)


if __name__ == "__main__":
    main()
