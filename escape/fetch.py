# SPDX-License-Identifier: AGPL-3.0-only
"""Fetches world packs from a GitHub repository, before the game starts:

    python3 -m escape.fetch OWNER/REPOSITORY --into /worlds --need mypack

Every folder at the top of the repository that has a world.json is a pack. A pack that has changed is checked
and installed as a new version. The token for a private repository is read from ESCAPE_GITHUB_TOKEN.

When fetching fails, the packs that are already there stay in use. It counts as an error only if the needed
pack is missing.
"""
import argparse
import http.client
import os
import re
import shutil
import signal
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from .game import Game
from .install import adopt
from .world import WorldError

API = "https://api.github.com"
TIME_LIMIT = 180   # seconds for everything, because the game waits meanwhile


class FetchError(Exception):
    pass


def download(repository, branch, token, folder, api=API):
    """Unpacks the newest commit of the branch into the folder."""
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository):
        raise FetchError("Give the repository as OWNER/REPOSITORY.")
    # Checked here because an error from the HTTP library would show the token in the log.
    if token and not re.fullmatch(r"[!-~]+", token):
        raise FetchError("The token has characters that do not belong in a token.")
    request = urllib.request.Request(f"{api}/repos/{repository}/tarball" + (f"/{urllib.parse.quote(branch)}" if branch else ""),
                                     headers={"User-Agent": "escape-framework", "Accept": "application/vnd.github+json"})
    if token:
        # GitHub redirects to a download address, which must not get the token.
        request.add_unredirected_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(request, timeout=20) as answer, tarfile.open(fileobj=answer, mode="r|gz") as tar:
            tar.extractall(folder, filter="data")
    except urllib.error.HTTPError as err:
        if err.code >= 500:
            raise   # a passing problem, so it is worth another try
        why = {401: "The token is wrong or has expired.",
               403: "The token may not read this repository, or GitHub's rate limit is reached.",
               404: "There is no such repository or branch, or the token may not read it."}.get(err.code, err.reason)
        raise FetchError(f"GitHub answered {err.code}. {why}") from None


def same(a, b):
    """Whether two folders hold the same files."""
    def files(folder):
        return {p.relative_to(folder): p for p in folder.rglob("*") if p.is_file()}
    a, b = files(a), files(b)
    return a.keys() == b.keys() and all(a[name].read_bytes() == b[name].read_bytes() for name in a)


def check_links(pack):
    """The pack is moved out of the repository, which would break links to anything outside its own folder."""
    for path in (pack, *pack.rglob("*")):
        if path.is_symlink() and (path == pack or not path.resolve().is_relative_to(pack.resolve())):
            raise WorldError(f"{path.name} is a link to something outside the pack.")


def fetch(repository, branch, token, into, need="", api=API, waits=(2, 5)):
    """Installs the packs that have changed. Yields a line of text about each pack.

    The needed pack and all that can be reached from it are updated together or not at all, so they always match.
    """
    into = Path(into)
    for left_over in into.glob(".incoming-*"):
        shutil.rmtree(left_over, ignore_errors=True)
    for wait in (*waits, None):
        with tempfile.TemporaryDirectory(prefix=".incoming-", dir=into) as incoming:
            try:
                download(repository, branch, token, incoming, api)
            except (OSError, http.client.HTTPException, tarfile.TarError, EOFError) as err:
                # The network may need a moment when a pod has just started.
                if wait is None:
                    raise FetchError(f"The download failed: {err}") from None
                time.sleep(wait)
                continue
            packs = sorted(p.parent for p in Path(incoming).glob("*/*/world.json"))
            if not packs:
                raise FetchError("The repository has no folder with a world.json.")
            first, connected = next((pack for pack in packs if pack.name == need), None), {}
            if first:
                try:
                    connected = Game(first).worlds
                    for name in connected:
                        check_links(first.parent / name)
                except WorldError as err:
                    raise FetchError(f"Everything stays as it was, because the game would not start. {err}") from None
            # Only quick local work remains, and stopping halfway would leave packs that do not match.
            signal.alarm(0)
            # The needed pack comes last, when everything it leads to is in place.
            packs.sort(key=lambda pack: (pack.name == need, pack.name))
            for pack in packs:
                name = pack.name
                try:
                    check_links(pack)
                    if (into / name).is_dir() and same(pack, into / name):
                        yield f"{name}: unchanged"
                    else:
                        yield f"{name}: installed in {adopt(pack, name, into)}"
                except (WorldError, OSError) as err:
                    if name in connected:
                        raise FetchError(f"{name} could not be installed. {err}") from None
                    yield f"{name}: refused, so an older version stays in use. {err}"
            return


def main():
    p = argparse.ArgumentParser(prog="python3 -m escape.fetch", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("repository", help="OWNER/REPOSITORY on GitHub")
    p.add_argument("--branch", default="", help="branch or tag; the default branch when left out")
    p.add_argument("--into", default="/worlds", help="folder that holds the packs")
    p.add_argument("--need", default="", help="pack that the game cannot start without")
    a = p.parse_args()

    def give_up(*_):
        raise FetchError(f"It took longer than {TIME_LIMIT} seconds.")
    signal.signal(signal.SIGALRM, give_up)
    signal.alarm(TIME_LIMIT)
    try:
        for line in fetch(a.repository, a.branch, os.environ.get("ESCAPE_GITHUB_TOKEN", "").strip(), a.into, a.need):
            print(line, flush=True)
    except Exception as err:  # whatever went wrong, the game can still start with the packs it has
        print(f"No packs fetched from {a.repository}. {err if isinstance(err, FetchError) else repr(err)}", flush=True)
    signal.alarm(0)
    if a.need and not (Path(a.into) / a.need / "world.json").is_file():
        sys.exit(f"The pack {a.need} is not in {a.into}, so the game cannot start yet.")


if __name__ == "__main__":
    main()
