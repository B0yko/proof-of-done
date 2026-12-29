"""Stage private audit artifacts beside their destinations before replacement."""

from __future__ import annotations

import contextlib
import os
import tempfile
from collections.abc import Iterable
from pathlib import Path


def check_destinations(inputs: Iterable[str], outputs: Iterable[str | None]) -> None:
    """Reject collisions, including aliases through existing hard links and symlinks."""
    used: set[str] = set()
    inodes: set[tuple[int, int]] = set()

    def register(path: str, *, output: bool) -> None:
        key = os.path.normcase(os.path.realpath(path))
        inode = None
        try:
            stat = os.stat(path)
        except FileNotFoundError:
            pass
        else:
            inode = (stat.st_dev, stat.st_ino)
        if output:
            if key in used or inode in inodes:
                raise ValueError("audit outputs must be distinct from inputs and each other")
            if os.path.islink(path) or (inode and not os.path.isfile(path)):
                raise ValueError(
                    "expected a regular file for audit output, not a link or directory"
                )
        used.add(key)
        if inode:
            inodes.add(inode)

    for path in inputs:
        register(path, output=False)
    for destination in outputs:
        if destination:
            register(destination, output=True)


class StagedFile:
    """Publish a complete file with owner-only permissions, or keep the old one."""

    def __init__(self, path: str) -> None:
        self._target = Path(path)
        self._fh = tempfile.NamedTemporaryFile(  # noqa: SIM115
            dir=self._target.parent, mode="w", encoding="utf-8", delete=False
        )

    def close(self, *, commit: bool = True) -> None:
        try:
            self._fh.close()
            if commit:
                os.replace(self._fh.name, self._target)
                return
        except BaseException:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(self._fh.name)
            raise
        os.unlink(self._fh.name)


def write_report(path: str, text: str) -> None:
    output = StagedFile(path)
    try:
        output._fh.write(text)
    except BaseException:
        output.close(commit=False)
        raise
    output.close()
