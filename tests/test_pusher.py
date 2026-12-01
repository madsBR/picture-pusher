import asyncio
import os
import sys
import uuid
from pathlib import Path

import asyncssh
from pydantic import SecretStr
from reolink_api import CameraSettings, ReolinkCamera
from reolink_api.testing import SNAPSHOT_JPEG

from picture_pusher.pusher import Pusher
from picture_pusher.settings import PusherSettings
from picture_pusher.spool import Spool
from picture_pusher.uploader import SftpUploader

from .conftest import SftpServer


def make_pusher(
    camera: ReolinkCamera, settings: PusherSettings, interval_s: float = 300
) -> tuple[Pusher, Spool]:
    spool = Spool(settings.spool_dir, settings.max_spool_files)
    return Pusher(camera, spool, SftpUploader(settings), interval_s), spool


async def test_snapshot_is_pushed_under_a_uuid_name(
    camera_settings: CameraSettings, pusher_settings: PusherSettings, sftp_server: SftpServer
):
    async with ReolinkCamera.from_settings(camera_settings) as camera:
        pusher, spool = make_pusher(camera, pusher_settings)
        assert await pusher.run_once()

    [name] = sftp_server.files()
    stem, suffix = name.split(".")
    assert suffix == "jpg"
    assert uuid.UUID(stem).version == 7  # sorts by capture time
    assert (sftp_server.incoming / name).read_bytes() == SNAPSHOT_JPEG
    assert spool.pending() == []  # local copy removed after upload


async def test_server_down_keeps_picture_and_uploads_it_later(
    camera_settings: CameraSettings, pusher_settings: PusherSettings, sftp_server: SftpServer
):
    down = pusher_settings.model_copy(update={"ssh_port": _closed_port()})
    async with ReolinkCamera.from_settings(camera_settings) as camera:
        pusher, spool = make_pusher(camera, down)
        assert not await pusher.run_once()
        [waiting] = spool.pending()

        pusher, spool = make_pusher(camera, pusher_settings)  # server is back
        await pusher.flush()

    assert sftp_server.files() == [waiting.name]
    assert spool.pending() == []


async def test_unknown_host_key_is_refused(
    camera_settings: CameraSettings,
    pusher_settings: PusherSettings,
    sftp_server: SftpServer,
    tmp_path: Path,
):
    other_key = asyncssh.generate_private_key("ssh-ed25519").export_public_key().decode()
    known_hosts = tmp_path / "other_known_hosts"
    known_hosts.write_text(f"[127.0.0.1]:{sftp_server.port} {other_key}")
    settings = pusher_settings.model_copy(update={"known_hosts": known_hosts})

    async with ReolinkCamera.from_settings(camera_settings) as camera:
        pusher, spool = make_pusher(camera, settings)
        assert not await pusher.run_once()

    assert sftp_server.files() == []
    assert len(spool.pending()) == 1


async def test_unauthorized_client_key_is_refused(
    camera_settings: CameraSettings,
    pusher_settings: PusherSettings,
    sftp_server: SftpServer,
    tmp_path: Path,
):
    wrong_key = tmp_path / "wrong_key"
    wrong_key.write_bytes(asyncssh.generate_private_key("ssh-ed25519").export_private_key())
    settings = pusher_settings.model_copy(update={"ssh_key": wrong_key})

    async with ReolinkCamera.from_settings(camera_settings) as camera:
        pusher, spool = make_pusher(camera, settings)
        assert not await pusher.run_once()

    assert sftp_server.files() == []
    assert len(spool.pending()) == 1


async def test_camera_down_still_uploads_the_backlog(
    camera_settings: CameraSettings, pusher_settings: PusherSettings, sftp_server: SftpServer
):
    spool = Spool(pusher_settings.spool_dir, 10)
    waiting = spool.add(b"older picture")
    broken = camera_settings.model_copy(update={"password": SecretStr("wrong")})

    async with ReolinkCamera.from_settings(broken) as camera:
        pusher, _ = make_pusher(camera, pusher_settings)
        assert not await pusher.run_once()

    assert sftp_server.files() == [waiting.name]


async def test_runs_on_a_schedule(
    camera_settings: CameraSettings, pusher_settings: PusherSettings, sftp_server: SftpServer
):
    async with ReolinkCamera.from_settings(camera_settings) as camera:
        pusher, spool = make_pusher(camera, pusher_settings, interval_s=0.2)
        task = asyncio.create_task(pusher.run())
        await asyncio.sleep(0.5)  # snapshots at 0, 0.2 and 0.4 s
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    # The last upload may still have been running when the task was cancelled.
    assert len(sftp_server.files()) + len(spool.pending()) == 3
    assert len(sftp_server.files()) >= 2


def test_spool_deletes_oldest_when_full(tmp_path: Path):
    spool = Spool(tmp_path / "spool", max_files=3)
    added = [spool.add(bytes([i])) for i in range(5)]
    assert spool.pending() == added[2:]


def test_spool_removes_half_written_files(tmp_path: Path):
    (tmp_path / "spool").mkdir()
    (tmp_path / "spool" / "x.jpg.tmp").write_bytes(b"half")
    spool = Spool(tmp_path / "spool", 10)
    assert list(spool.directory.iterdir()) == []


def test_settings_from_env_file(tmp_path: Path, monkeypatch):
    for name in ("PUSHER_SSH_HOST", "PUSHER_SSH_KEY", "PUSHER_REMOTE_DIR"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    env_file = tmp_path / "pusher.env"
    env_file.write_text(
        "PUSHER_SSH_HOST=example.org\n"
        "PUSHER_SSH_KEY=~/keys/id_ed25519\n"
        "PUSHER_REMOTE_DIR=/incoming/south_barn\n"
        "PUSHER_INTERVAL_MINUTES=0.5\n"
    )
    s = PusherSettings(_env_file=env_file)
    assert s.ssh_host == "example.org"
    assert s.ssh_key == tmp_path / "keys" / "id_ed25519"
    assert str(s.remote_dir / "x.jpg") == "/incoming/south_barn/x.jpg"
    assert s.interval_minutes == 0.5
    assert s.known_hosts == tmp_path / ".ssh" / "known_hosts"


async def test_command_line_once(
    camera_settings: CameraSettings,
    pusher_settings: PusherSettings,
    sftp_server: SftpServer,
    tmp_path: Path,
):
    env_file = tmp_path / "pusher.env"
    env_file.write_text(
        f"""
REOLINK_HOST={camera_settings.host}
REOLINK_USERNAME={camera_settings.username}
REOLINK_PASSWORD={camera_settings.password.get_secret_value()}
PUSHER_SSH_HOST=127.0.0.1
PUSHER_SSH_PORT={sftp_server.port}
PUSHER_SSH_KEY={sftp_server.client_key}
PUSHER_KNOWN_HOSTS={sftp_server.known_hosts}
PUSHER_REMOTE_DIR=/incoming
PUSHER_SPOOL_DIR={tmp_path / "cli-spool"}
"""
    )
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "picture_pusher",
        "--once",
        "--env-file",
        str(env_file),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    output, _ = await process.communicate()
    assert process.returncode == 0, output.decode()
    assert len(sftp_server.files()) == 1


def _closed_port() -> int:
    import socket

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_spool_flushes_picture_and_folder_to_disk(tmp_path: Path, monkeypatch):
    synced: list[int] = []
    real_fsync = os.fsync
    monkeypatch.setattr(os, "fsync", lambda fd: (synced.append(fd), real_fsync(fd)))
    spool = Spool(tmp_path / "spool", 10)

    path = spool.add(b"picture")

    assert path.read_bytes() == b"picture"
    assert len(synced) == 2  # the file's data, then the folder entry for the rename
