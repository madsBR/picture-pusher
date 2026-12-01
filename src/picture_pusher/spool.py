"""Local buffer: every snapshot is written here first and deleted once it is on the server."""

import logging
import os
import uuid
from pathlib import Path

log = logging.getLogger(__name__)

SUFFIX = ".jpg"


class Spool:
    """A folder of JPEGs named <uuid7>.jpg. UUIDv7 sorts by creation time, so names sort oldest first."""

    def __init__(self, directory: Path, max_files: int) -> None:
        self.directory = directory
        self.max_files = max_files
        directory.mkdir(parents=True, exist_ok=True)
        # Half-written files from a crash; their snapshot is lost either way.
        for leftover in directory.glob("*.tmp"):
            leftover.unlink(missing_ok=True)

    def add(self, data: bytes) -> Path:
        """Store one picture under a new UUIDv7 name and return its path."""
        path = self.directory / f"{uuid.uuid7()}{SUFFIX}"
        tmp = path.with_name(path.name + ".tmp")
        with tmp.open("wb") as f:
            f.write(data)
            f.flush()
            # Make sure the bytes are on the disk before the rename, so a power cut can't
            # leave a complete-looking .jpg with missing data (SD cards on a Pi, in particular).
            os.fsync(f.fileno())
        os.replace(tmp, path)  # never leave a half-written .jpg
        _fsync_dir(self.directory)  # and make the rename itself survive a power cut
        self._trim()
        return path

    def pending(self) -> list[Path]:
        """Pictures not uploaded yet, oldest first."""
        return sorted(self.directory.glob(f"*{SUFFIX}"))

    def _trim(self) -> None:
        pending = self.pending()
        excess = len(pending) - self.max_files
        if excess > 0:
            log.warning("Spool is full (%d pictures); deleting the %d oldest", len(pending), excess)
            for path in pending[:excess]:
                path.unlink(missing_ok=True)


def _fsync_dir(directory: Path) -> None:
    """Flush a folder's entries (new and renamed files) to disk. Not possible on Windows,
    where the rename is durable once it returns."""
    if os.name != "posix":
        return
    fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
