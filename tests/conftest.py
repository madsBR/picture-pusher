from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path

import asyncssh
import pytest
from aiohttp import web
from pydantic import SecretStr
from reolink_api import CameraSettings
from reolink_api.testing import (
    API_PATH,
    DEFAULT_PASSWORD,
    DEFAULT_USERNAME,
    FakeReolink,
)

from picture_pusher.settings import PusherSettings


@dataclass
class RunningFake:
    camera: FakeReolink
    host: str


@pytest.fixture
async def fake_camera() -> AsyncIterator[RunningFake]:
    """A fake Reolink camera on a free local port."""
    camera = FakeReolink()
    runner = web.AppRunner(camera.app())
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 0).start()
    host, port = runner.addresses[0][:2]
    try:
        yield RunningFake(camera, f"{host}:{port}")
    finally:
        await runner.cleanup()


@pytest.fixture
def camera_settings(fake_camera: RunningFake) -> CameraSettings:
    return CameraSettings(
        host=fake_camera.host,
        username=DEFAULT_USERNAME,
        password=SecretStr(DEFAULT_PASSWORD),
        api_path=API_PATH,
        channel=0,
        snapshot_width=None,
        snapshot_height=None,
    )


@dataclass
class SftpServer:
    port: int
    root: Path  # the folder the client sees as "/"
    incoming: Path  # root / "incoming"
    client_key: Path
    known_hosts: Path

    def files(self) -> list[str]:
        return sorted(p.name for p in self.incoming.iterdir())


def _write_key(path: Path, key: asyncssh.SSHKey) -> Path:
    path.write_bytes(key.export_private_key())
    path.chmod(0o600)
    return path


@pytest.fixture
async def sftp_server(tmp_path: Path) -> AsyncIterator[SftpServer]:
    """An SFTP server that only accepts the generated client key, chrooted to a temp folder."""
    root = tmp_path / "remote"
    incoming = root / "incoming"
    incoming.mkdir(parents=True)
    host_key = asyncssh.generate_private_key("ssh-ed25519")
    client_key = asyncssh.generate_private_key("ssh-ed25519")

    server = await asyncssh.listen(
        "127.0.0.1",
        0,
        server_host_keys=[host_key],
        authorized_client_keys=asyncssh.import_authorized_keys(
            client_key.export_public_key().decode()
        ),
        sftp_factory=lambda chan: asyncssh.SFTPServer(chan, chroot=str(root).encode()),
        allow_scp=False,
    )
    port = server.sockets[0].getsockname()[1]
    known_hosts = tmp_path / "known_hosts"
    known_hosts.write_text(f"[127.0.0.1]:{port} {host_key.export_public_key().decode()}")
    try:
        yield SftpServer(
            port, root, incoming, _write_key(tmp_path / "id_ed25519", client_key), known_hosts
        )
    finally:
        server.close()
        await server.wait_closed()


@pytest.fixture
def pusher_settings(sftp_server: SftpServer, tmp_path: Path) -> PusherSettings:
    return PusherSettings(
        ssh_host="127.0.0.1",
        ssh_port=sftp_server.port,
        ssh_user="sheeppush",
        ssh_key=sftp_server.client_key,
        known_hosts=sftp_server.known_hosts,
        remote_dir="/incoming",
        spool_dir=tmp_path / "spool",
        timeout=5,
        interval_minutes=5,
        max_spool_files=1000,
    )
