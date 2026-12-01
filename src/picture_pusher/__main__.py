"""picture-pusher: take a Reolink snapshot every few minutes and push it to a server over SFTP."""

import argparse
import asyncio
import logging
import sys
from pathlib import Path

from pydantic import ValidationError
from reolink_api import CameraSettings, ReolinkCamera

from picture_pusher.pusher import Pusher
from picture_pusher.settings import PusherSettings
from picture_pusher.spool import Spool
from picture_pusher.uploader import SftpUploader

log = logging.getLogger("picture_pusher")


async def _run(pusher_settings: PusherSettings, camera_settings: CameraSettings, once: bool) -> int:
    spool = Spool(pusher_settings.spool_dir, pusher_settings.max_spool_files)
    async with ReolinkCamera.from_settings(camera_settings) as camera:
        pusher = Pusher(
            camera, spool, SftpUploader(pusher_settings), pusher_settings.interval_minutes * 60
        )
        if once:
            return 0 if await pusher.run_once() else 1
        log.info(
            "Pushing a snapshot from %s every %g minutes to %s@%s:%s",
            camera_settings.host,
            pusher_settings.interval_minutes,
            pusher_settings.ssh_user,
            pusher_settings.ssh_host,
            pusher_settings.remote_dir,
        )
        await pusher.run()
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(prog="picture-pusher", description=__doc__)
    parser.add_argument(
        "--env-file",
        type=Path,
        help="read PUSHER_* and REOLINK_* settings from this file (environment variables win)",
    )
    parser.add_argument(
        "--once", action="store_true", help="take one snapshot, upload, and exit (for testing)"
    )
    args = parser.parse_args()
    if args.env_file is not None and not args.env_file.is_file():
        parser.error(f"env file not found: {args.env_file}")

    try:
        pusher_settings = PusherSettings(_env_file=args.env_file)
        camera_settings = CameraSettings(_env_file=args.env_file)
    except ValidationError as e:
        sys.exit(f"Invalid settings:\n{e}")

    logging.basicConfig(
        level=pusher_settings.log_level.upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    # asyncssh logs every connection step at INFO; only its warnings are interesting here.
    logging.getLogger("asyncssh").setLevel(
        max(logging.WARNING, logging.getLogger().getEffectiveLevel())
    )
    try:
        sys.exit(asyncio.run(_run(pusher_settings, camera_settings, args.once)))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
