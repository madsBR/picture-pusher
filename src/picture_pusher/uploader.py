"""Uploads spooled pictures to the server over SFTP, with key login only."""

import asyncio
import logging
from pathlib import Path

import asyncssh

from picture_pusher.settings import PusherSettings

log = logging.getLogger(__name__)

PART_SUFFIX = ".part"


class SftpUploader:
    def __init__(self, settings: PusherSettings) -> None:
        self._settings = settings

    async def upload(self, files: list[Path]) -> int:
        """Upload files in order, deleting each local copy once it is on the server.

        Stops at the first error and raises it; files not uploaded yet stay where they are.
        Returns how many files were uploaded.
        """
        if not files:
            return 0
        s = self._settings
        async with (
            asyncssh.connect(
                s.ssh_host,
                port=s.ssh_port,
                username=s.ssh_user,
                client_keys=[str(s.ssh_key)],
                known_hosts=str(s.known_hosts),  # refuse unknown or changed host keys
                preferred_auth="publickey",
                agent_path=None,  # only the configured key, never keys from an ssh-agent
                config=[],  # ignore ~/.ssh/config, so these settings are all that counts
                connect_timeout=s.timeout,
            ) as conn,
            conn.start_sftp_client() as sftp,
        ):
            for count, path in enumerate(files):
                try:
                    await asyncio.wait_for(self._put(sftp, path), s.timeout)
                except BaseException:
                    if count:
                        log.info("Uploaded %d pictures before the error", count)
                    raise
                path.unlink(missing_ok=True)
        return len(files)

    async def _put(self, sftp: asyncssh.SFTPClient, path: Path) -> None:
        remote = self._settings.remote_dir / path.name
        part = remote.with_name(remote.name + PART_SUFFIX)
        data = await asyncio.to_thread(path.read_bytes)
        # Write under a temporary name and rename, so the server never sees half a picture.
        async with sftp.open(str(part), "wb") as f:
            await f.write(data)
        try:
            await sftp.rename(str(part), str(remote))
        except asyncssh.SFTPError:
            # A previous attempt may have renamed it just before the connection dropped.
            if not await sftp.exists(str(remote)):
                raise
            log.warning("%s was already on the server; left %s behind", remote.name, part.name)
