"""Takes a snapshot every interval and uploads it, without letting one block the other."""

import asyncio
import logging
import math

import aiohttp
import asyncssh
from reolink_api import ReolinkCamera, ReolinkError

from picture_pusher.spool import Spool
from picture_pusher.uploader import SftpUploader

log = logging.getLogger(__name__)


class Pusher:
    def __init__(
        self,
        camera: ReolinkCamera,
        spool: Spool,
        uploader: SftpUploader,
        interval_s: float,
    ) -> None:
        self._camera = camera
        self._spool = spool
        self._uploader = uploader
        self._interval_s = interval_s
        self._wake_uploader = asyncio.Event()

    async def run(self) -> None:
        """Run forever: snapshots on a fixed schedule, uploads in the background."""
        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(self._upload_loop())
            tasks.create_task(self._snapshot_loop())

    async def run_once(self) -> bool:
        """Take one snapshot and upload everything pending. True if both worked."""
        took = await self.take_snapshot()
        await self.flush()
        return took and not self._spool.pending()

    async def take_snapshot(self) -> bool:
        try:
            data = await self._camera.snapshot()
        except (ReolinkError, aiohttp.ClientError, TimeoutError) as e:
            log.warning("Snapshot failed: %s", e or type(e).__name__)
            return False
        path = await asyncio.to_thread(self._spool.add, data)
        log.info("Took snapshot %s (%d bytes)", path.name, len(data))
        return True

    async def flush(self) -> None:
        """Upload all pending pictures. Errors are logged; the pictures are retried next time."""
        pending = await asyncio.to_thread(self._spool.pending)
        if not pending:
            return
        try:
            uploaded = await self._uploader.upload(pending)
        except (OSError, asyncssh.Error, TimeoutError) as e:
            left = len(await asyncio.to_thread(self._spool.pending))
            log.warning("Upload failed, %d pictures waiting: %s", left, e or type(e).__name__)
        else:
            log.info("Uploaded %d pictures", uploaded)

    async def _snapshot_loop(self) -> None:
        loop = asyncio.get_running_loop()
        next_at = loop.time()
        while True:
            await self.take_snapshot()
            self._wake_uploader.set()
            next_at += self._interval_s
            now = loop.time()
            if next_at < now:
                # The snapshot took longer than the interval: skip the slots we missed.
                next_at += math.ceil((now - next_at) / self._interval_s) * self._interval_s
            await asyncio.sleep(next_at - now)

    async def _upload_loop(self) -> None:
        while True:
            await self._wake_uploader.wait()
            self._wake_uploader.clear()
            await self.flush()
