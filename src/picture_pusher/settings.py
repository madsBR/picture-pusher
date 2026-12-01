from pathlib import Path, PurePosixPath

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class PusherSettings(BaseSettings):
    """Where and how often to push, read from PUSHER_* env vars (or an --env-file).

    The camera itself is configured with REOLINK_* (see reolink_api.CameraSettings).
    """

    model_config = SettingsConfigDict(env_prefix="PUSHER_", extra="ignore")

    # ---------- remote server ----------
    ssh_host: str
    ssh_port: int = 22
    ssh_user: str = "sheeppush"
    # Private key used to log in. Password login is never attempted.
    ssh_key: Path
    # Must contain the server's host key; unknown or changed host keys are refused.
    known_hosts: Path = Path("~/.ssh/known_hosts")
    # Folder on the server the pictures are written to. With the chroot setup from the
    # README this is relative to the chroot, e.g. /incoming/south_barn.
    remote_dir: PurePosixPath = PurePosixPath("/incoming")
    # Seconds allowed for connecting, and for each file upload.
    timeout: float = Field(default=60.0, gt=0)

    # ---------- schedule ----------
    interval_minutes: float = Field(default=5.0, gt=0)

    # ---------- local buffer ----------
    # Pictures wait here until they are uploaded, so nothing is lost while the server is down.
    spool_dir: Path = Path("spool")
    # When the buffer is full, the oldest pictures are deleted first.
    max_spool_files: int = Field(default=1000, ge=1)

    log_level: str = "INFO"

    @field_validator("ssh_key", "known_hosts", "spool_dir")
    @classmethod
    def _expand_home(cls, path: Path) -> Path:
        return path.expanduser()
