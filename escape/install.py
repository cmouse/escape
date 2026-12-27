# SPDX-License-Identifier: AGPL-3.0-only
"""Installs a world pack from a tar archive on standard input:

    tar -C worlds/mypack -c . | python3 -m escape.install mypack --into /worlds

The pack is checked before it is used. Every version gets a folder of its own, and the pack's name is a
link to the newest one, so a running game keeps the version it started with. Old versions are never deleted.
"""
import argparse
import os
import re
import sys
import tarfile
import tempfile
import time
from pathlib import Path

from .world import World, WorldError


def install(archive, name, into):
    """Returns the folder that now holds the pack."""
    into = Path(into)
    with tempfile.TemporaryDirectory(prefix=".incoming-", dir=into) as incoming:
        unpacked = Path(incoming) / "pack"
        unpacked.mkdir()
        with tarfile.open(fileobj=archive, mode="r|*") as tar:
            tar.extractall(unpacked, filter="data")
        return adopt(unpacked, name, into)


def adopt(unpacked, name, into):
    """Puts an unpacked pack in use, from a folder on the same volume. It gets its dated name only if it passes the check."""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", name):
        raise WorldError("Use only letters, digits, - and _ in the name.")
    World(unpacked)
    stamp = f"{time.strftime('%Y%m%d-%H%M%S')}-{time.time_ns() % 10**9:09d}"
    folder, link = into / f"{name}@{stamp}", into / name
    unpacked.rename(folder)
    fresh = into / f".{name}@{stamp}"
    fresh.symlink_to(folder.name)
    if link.is_dir() and not link.is_symlink():
        link.rename(into / f"{name}@before-{stamp}")
    os.replace(fresh, link)
    return folder


def main():
    p = argparse.ArgumentParser(prog="python3 -m escape.install", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("name", help="name of the pack")
    p.add_argument("--into", default="/worlds", help="folder that holds the packs")
    a = p.parse_args()
    if sys.stdin.isatty():
        p.error("send the pack as a tar archive on standard input")
    try:
        folder = install(sys.stdin.buffer, a.name, a.into)
    except (WorldError, tarfile.TarError, OSError) as err:
        sys.exit(f"Not installed, and the old version is unchanged.\n{err}")
    print(f"Installed {a.name} in {folder}. Restart the game to use it.")


if __name__ == "__main__":
    main()
