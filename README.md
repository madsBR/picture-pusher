# picture-pusher

Takes a snapshot from a Reolink camera every few minutes and pushes it to a server over SFTP.

It runs on a machine on the home network (a Raspberry Pi, a Linux box or a Windows PC), next to
the camera. The server never connects to the home network: the only connection is the pusher's
outgoing SSH connection, and the account it logs in with can only create files in one folder.

```
 home network                                     server
┌──────────┐  HTTP (LAN)  ┌────────────────┐  SFTP over SSH  ┌───────────────────────────────┐
│  camera  │◀─────────────│ picture-pusher │────────────────▶│ /srv/sheep-push/incoming/<cam> │
└──────────┘              └────────────────┘   key only,     └───────────────────────────────┘
                                               write only
```

The camera client comes from [reolink-api](https://github.com/madsBR/reolink-api), included as a
git submodule.

## How it works

- Every `PUSHER_INTERVAL_MINUTES` it takes a snapshot and saves it in a local folder (the
  spool) as `<uuid>.jpg`. The UUID is a UUIDv7, so names sort by capture time and the capture
  time (to the millisecond) can be read back from the name.
- A separate task uploads everything in the spool, oldest first. Each file is written as
  `<uuid>.jpg.part` and then renamed to `<uuid>.jpg`, so a `.jpg` on the server is always
  complete. The local copy is deleted once the file is on the server.
- If the server or the internet is down, pictures wait in the spool and go up with the next
  successful upload. When the spool holds `PUSHER_MAX_SPOOL_FILES`, the oldest are deleted.
- If the camera is down, the snapshot is skipped and logged; the pusher keeps running.
- Logins use one SSH key. Passwords, ssh-agent keys and `~/.ssh/config` are never used, and the
  server's host key must already be in `PUSHER_KNOWN_HOSTS`, otherwise nothing is sent.

## What the pusher account can and can't do

Set up as below, the `sheeppush` account on the server can:

- log in with its key, over SFTP only
- create files in its camera folders and rename them

It can't: log in with a password, get a shell or run commands, forward ports, see anything
outside `/srv/sheep-push`, list folders, delete files, create folders or change permissions.

It can still open a file whose exact name it knows. It can't list folders, so it only knows the
names of pictures it uploaded itself, which it could take from the camera anyway.

So if the home machine is ever compromised, the attacker can upload junk pictures, and nothing
else. Remove its line from `/etc/ssh/authorized_keys/sheeppush` and even that stops.

---

## Remote (to): set up the server

Tested with OpenSSH 9.6 on Ubuntu 24.04. Run as root.

**1. A user and group for the pusher**, without a shell or home folder:

```bash
groupadd --system sheeppush
useradd --system --gid sheeppush --home-dir /nonexistent --no-create-home \
  --shell /usr/sbin/nologin sheeppush
```

**2. The folders.** The chroot and everything above it must be owned by root and not writable
by anyone else (sshd refuses the login otherwise). Each camera gets its own folder, which the
pusher can write to but not list:

```bash
install -d -o root -g root -m 0755 /srv/sheep-push
install -d -o root -g root -m 0711 /srv/sheep-push/incoming
install -d -o READER -g sheeppush -m 0730 /srv/sheep-push/incoming/south_barn
```

Replace `READER` with the user that will read and delete the pictures, for example whatever
imports them into sheep-eye-mcp. If that is the sheep-eye-mcp Docker image, its user is uid
`1000`. `0730` means: the reader can do anything, the pusher (group) can create files but not
list them, everyone else gets nothing. Uploaded files are readable by the reader (`0644`).

**3. sshd config.** Copy [deploy/sshd-sheep-push.conf](deploy/sshd-sheep-push.conf) to
`/etc/ssh/sshd_config.d/50-sheep-push.conf`. It turns off password login for **all** users
and locks `sheeppush` into SFTP with only the requests needed to write a file.

> Before reloading, make sure you can log in to the server with an SSH key yourself, and keep
> your current session open until you've checked that a new login works.

```bash
install -d -o root -g root -m 0755 /etc/ssh/authorized_keys
cp deploy/sshd-sheep-push.conf /etc/ssh/sshd_config.d/50-sheep-push.conf
sshd -t                      # check the config; prints nothing if it's fine
systemctl reload ssh         # "sshd" on Fedora, Arch and others
```

To check what applies to whom:

```bash
sshd -T -C user=sheeppush,host=x,addr=127.0.0.1 | grep -E 'chroot|forcecommand|passwordauth'
```

**4. Allow the pusher's key.** Once the home machine has made its key (host step 3), put its
public key in `/etc/ssh/authorized_keys/sheeppush`, prefixed with `restrict`:

```
restrict ssh-ed25519 AAAA... picture-pusher@home
```

If your home has a fixed IP address, also limit the key to it:
`restrict,from="203.0.113.7" ssh-ed25519 AAAA...`. The file stays owned by root (`0644`), so the
pusher can't change it.

**5. Tell the home machine your host key fingerprint**, so it can check it's talking to the
right server (host step 4):

```bash
ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub
```

**6. Collect the pictures.** Files appear as `/srv/sheep-push/incoming/<camera>/<uuid>.jpg`.
Whatever reads them should ignore `*.part` files (uploads in progress), and delete pictures
once imported, since the pusher can't. A `.part` older than a day is a failed upload and can be
deleted.

More cameras: one folder per camera (step 2) and one pusher instance per camera, each with its
own `PUSHER_REMOTE_DIR`. They can all share the same key, or each have its own.

---

## Host (from): set up the machine at home

Two ways to run it on Linux or a Raspberry Pi: [with Docker](#linux-and-raspberry-pi-with-docker)
(simplest to install and update), or [directly with systemd](#linux-and-raspberry-pi-with-systemd).
On Windows, see [Windows](#windows).

### Linux and Raspberry Pi with Docker

CI publishes `DOCKERHUB_USER/picture-pusher` for x86 (`linux/amd64`) and 64-bit ARM
(`linux/arm64`: Raspberry Pi 3 or newer with **64-bit** Raspberry Pi OS). Run as root.

**1. Install Docker,** and make it start containers only once the clock is synced (see
[the clock](#the-clock) below for why):

```bash
curl -fsSL https://get.docker.com | sh
systemctl enable systemd-time-wait-sync
mkdir -p /etc/systemd/system/docker.service.d
printf '[Unit]\nWants=time-sync.target\nAfter=time-sync.target\n' \
  > /etc/systemd/system/docker.service.d/wait-for-time.conf
systemctl daemon-reload
```

If the image is private on Docker Hub (it contains the private reolink-api code, so it should
be), log in with a **read-only** Docker Hub access token: `docker login -u DOCKERHUB_USER`.

**2. SSH key and server host key,** in `/etc/picture-pusher`, readable by the container's user
(uid 1000) and nobody else. On Raspberry Pi OS, uid 1000 is also your own login user; it can
use sudo anyway, so that gives it nothing new.

```bash
install -d -m 0750 -o root -g 1000 /etc/picture-pusher
ssh-keygen -t ed25519 -N "" -C picture-pusher@home -f /etc/picture-pusher/id_ed25519
chown 1000:1000 /etc/picture-pusher/id_ed25519 && chmod 0600 /etc/picture-pusher/id_ed25519
ssh-keyscan -t ed25519 server.example.org > /etc/picture-pusher/known_hosts
ssh-keygen -lf /etc/picture-pusher/known_hosts      # must match the server's fingerprint
cat /etc/picture-pusher/id_ed25519.pub              # send this to the server's admin
```

Compare the fingerprint with the one from the server (remote step 5) and send the `.pub` file
to the server's admin (remote step 4), as in the systemd steps 3 and 4 below.

**3. Settings,** one file per camera, from [pusher.env.example](pusher.env.example). **Leave out**
`PUSHER_SSH_KEY`, `PUSHER_KNOWN_HOSTS` and `PUSHER_SPOOL_DIR`: the image sets them to
`/config/...` and `/spool`. Docker reads the file literally, so no quotes around values.

```bash
nano /etc/picture-pusher/south_barn.env && chmod 0600 /etc/picture-pusher/south_barn.env
```

**4. Try it once, then run it:**

```bash
docker run --rm --env-file /etc/picture-pusher/south_barn.env \
  -v /etc/picture-pusher:/config:ro DOCKERHUB_USER/picture-pusher:latest --once

docker run -d --name picture-pusher-south_barn --restart unless-stopped \
  --env-file /etc/picture-pusher/south_barn.env \
  -v /etc/picture-pusher:/config:ro -v picture-pusher-south_barn:/spool \
  --log-opt max-size=10m --log-opt max-file=3 \
  DOCKERHUB_USER/picture-pusher:latest
docker logs -f picture-pusher-south_barn
```

`--restart unless-stopped` starts it again after a reboot or a crash. The `/spool` volume keeps
pictures that are waiting for upload across restarts and updates. The `--log-opt` settings
cap the log at 30 MB; Docker's default log never shrinks, which slowly fills an SD card.

**Updating:**

```bash
docker pull DOCKERHUB_USER/picture-pusher:latest
docker rm -f picture-pusher-south_barn     # then the `docker run -d ...` from step 4 again
```

More cameras: one settings file, container name and spool volume per camera.

### Linux and Raspberry Pi with systemd

Raspberry Pi 3 or newer with 64-bit Raspberry Pi OS, or any x86 Linux with systemd. uv
downloads Python 3.14 itself, so the system Python doesn't matter. Run as root.

**1. Install** uv and git, then the pusher into `/opt/picture-pusher`:

```bash
apt install -y git curl
curl -LsSf https://astral.sh/uv/install.sh | sh     # installs to ~/.local/bin
git clone --recurse-submodules https://github.com/madsBR/picture-pusher /opt/picture-pusher
cd /opt/picture-pusher
UV_PYTHON_INSTALL_DIR=/opt/picture-pusher/python UV_PYTHON_PREFERENCE=only-managed \
  ~/.local/bin/uv sync --frozen --no-dev
```

`reolink-api` is a private repository, so the clone needs GitHub access to it, for example
after `gh auth login`, or with a fine-grained token that can read it.
The two `UV_PYTHON_*` variables put Python inside `/opt/picture-pusher`, so the service user
below can run it; without them it would land in root's home folder.

**2. A user to run it as,** and a folder for its settings and key:

```bash
useradd --system --home-dir /nonexistent --shell /usr/sbin/nologin picture-pusher
install -d -o root -g picture-pusher -m 0750 /etc/picture-pusher
```

**3. An SSH key** for logging in to the server, without a passphrase (it has to start
unattended). Send the `.pub` file to the server's admin (remote step 4):

```bash
ssh-keygen -t ed25519 -N "" -C picture-pusher@home -f /etc/picture-pusher/id_ed25519
chgrp picture-pusher /etc/picture-pusher/id_ed25519 && chmod 0640 /etc/picture-pusher/id_ed25519
cat /etc/picture-pusher/id_ed25519.pub
```

**4. Trust the server's host key.** Fetch it and compare the fingerprint with the one from the
server (remote step 5). Don't skip the comparison: it's what stops someone in between from
posing as your server.

```bash
ssh-keyscan -t ed25519 server.example.org > /etc/picture-pusher/known_hosts
ssh-keygen -lf /etc/picture-pusher/known_hosts      # must match the server's fingerprint
```

For a port other than 22: `ssh-keyscan -p 2222 ...`.

**5. Settings,** one file per camera:

```bash
cp pusher.env.example /etc/picture-pusher/south_barn.env
chgrp picture-pusher /etc/picture-pusher/south_barn.env && chmod 0640 /etc/picture-pusher/south_barn.env
nano /etc/picture-pusher/south_barn.env
```

**6. Try it once.** This takes one snapshot, uploads it and exits; exit code 0 means both
worked:

```bash
install -d -o picture-pusher -g picture-pusher -m 0750 /var/lib/picture-pusher/south_barn
cd / && sudo -u picture-pusher env PUSHER_SPOOL_DIR=/var/lib/picture-pusher/south_barn \
  /opt/picture-pusher/.venv/bin/picture-pusher --once --env-file /etc/picture-pusher/south_barn.env
```

**7. Run it as a service** that starts at boot and restarts if it stops:

```bash
cp /opt/picture-pusher/deploy/picture-pusher@.service /etc/systemd/system/
systemctl enable systemd-time-wait-sync             # start only once the clock is right
systemctl daemon-reload
systemctl enable --now picture-pusher@south_barn
journalctl -u picture-pusher@south_barn -f          # follow the log
```

#### The clock

The capture time is part of every picture's name, so the clock must be right before the first
snapshot. A Raspberry Pi has no battery-backed clock: after a reboot it starts from the last
saved time until it has synced over the network. `systemd-time-wait-sync` holds the service
back until then. The catch: if the Pi boots without internet, it takes no pictures until the
internet is back. This needs `systemd-timesyncd`, the default on Raspberry Pi OS and Debian; with
chrony, enable `chrony-wait` instead. To check that the clock is synced:

```bash
timedatectl status | grep synchronized              # "System clock synchronized: yes"
```

Each picture is flushed to the disk before it counts as taken, so a power cut can't leave a
damaged picture in the spool. Still, use a good power supply and a "high endurance" SD card (or
a USB SSD); `vcgencmd get_throttled` should print `throttled=0x0`.

The part after `@` is the camera: `picture-pusher@north_barn` reads
`/etc/picture-pusher/north_barn.env`. The spool is `/var/lib/picture-pusher/<camera>`.

**Updating:**

```bash
cd /opt/picture-pusher && git pull --recurse-submodules
UV_PYTHON_INSTALL_DIR=/opt/picture-pusher/python UV_PYTHON_PREFERENCE=only-managed \
  ~/.local/bin/uv sync --frozen --no-dev
systemctl restart 'picture-pusher@*'
```

### Windows

Not tested on Windows yet. Run PowerShell as Administrator. OpenSSH (`ssh-keygen`,
`ssh-keyscan`) is built into Windows 10 and 11.

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
git clone --recurse-submodules https://github.com/madsBR/picture-pusher C:\picture-pusher
cd C:\picture-pusher
uv sync --frozen --no-dev

mkdir C:\ProgramData\picture-pusher
ssh-keygen -t ed25519 -N '""' -C picture-pusher@home -f C:\ProgramData\picture-pusher\id_ed25519
# Out-File -Encoding ascii: PowerShell's ">" would write UTF-16, which can't be read back.
ssh-keyscan -t ed25519 server.example.org | Out-File -Encoding ascii C:\ProgramData\picture-pusher\known_hosts
ssh-keygen -lf C:\ProgramData\picture-pusher\known_hosts
copy pusher.env.example C:\ProgramData\picture-pusher\south_barn.env
notepad C:\ProgramData\picture-pusher\south_barn.env
```

In the settings file, use Windows paths, and an absolute spool folder:
`PUSHER_SSH_KEY=C:\ProgramData\picture-pusher\id_ed25519`,
`PUSHER_KNOWN_HOSTS=C:\ProgramData\picture-pusher\known_hosts`,
`PUSHER_SPOOL_DIR=C:\ProgramData\picture-pusher\spool\south_barn`.

Try it once, then make it start at boot with Task Scheduler (runs as your user, also when
you're not logged in; it asks for your password):

```powershell
C:\picture-pusher\.venv\Scripts\picture-pusher.exe --once --env-file C:\ProgramData\picture-pusher\south_barn.env
schtasks /Create /TN "picture-pusher south_barn" /SC ONSTART /RU $env:USERNAME /RP * /TR "C:\picture-pusher\.venv\Scripts\picture-pusher.exe --env-file C:\ProgramData\picture-pusher\south_barn.env"
```

In Task Scheduler, open the task's Settings tab and set "If the task fails, restart every"
1 minute, and untick "Stop the task if it runs longer than".

---

## Settings

Read from environment variables, or from the file given with `--env-file` (environment
variables win). Paths may start with `~`.

| Variable | Default | |
| --- | --- | --- |
| `PUSHER_SSH_HOST` | required | Server name or address |
| `PUSHER_SSH_PORT` | `22` | |
| `PUSHER_SSH_USER` | `sheeppush` | |
| `PUSHER_SSH_KEY` | required | Private key file |
| `PUSHER_KNOWN_HOSTS` | `~/.ssh/known_hosts` | Must contain the server's host key |
| `PUSHER_REMOTE_DIR` | `/incoming` | Folder on the server, inside the chroot, e.g. `/incoming/south_barn` |
| `PUSHER_INTERVAL_MINUTES` | `5` | Time between snapshots; fractions allowed (`0.5` = 30 s) |
| `PUSHER_SPOOL_DIR` | `spool` | Local buffer; relative to the working folder, so use an absolute path |
| `PUSHER_MAX_SPOOL_FILES` | `1000` | When full, the oldest pictures are deleted |
| `PUSHER_TIMEOUT` | `60` | Seconds for connecting, and for each file upload |
| `PUSHER_LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING`, ... |

The camera is configured with the `REOLINK_*` variables of reolink-api: `REOLINK_HOST`
(required), `REOLINK_USERNAME`, `REOLINK_PASSWORD`, `REOLINK_CHANNEL`, `REOLINK_SNAPSHOT_WIDTH` /
`_HEIGHT` and more; see the reolink-api README. For the pusher it's worth creating a camera
user that can only view, instead of using `admin`.

Rough upload volume: a full-resolution 4K snapshot is 1–2 MB, so one every 5 minutes is about
0.5 GB a day. Set `REOLINK_SNAPSHOT_WIDTH`/`_HEIGHT` to send less.

## Command line

```
picture-pusher [--env-file FILE] [--once]
```

`--once` takes one snapshot, uploads everything waiting, and exits with 0 if both worked and 1
otherwise. Without it, it runs until stopped.

## Releases

[.github/workflows/build-n-push.yaml](.github/workflows/build-n-push.yaml) runs the linter and
tests, and if they pass, builds the image for `linux/amd64` and `linux/arm64` and pushes it to
Docker Hub as `DOCKERHUB_USER/picture-pusher`. It runs on:

| Event | Image tags |
| --- | --- |
| push to the `prod` branch | `latest`, `prod`, `sha-<commit>` |
| tag `prod.v1.2.3` | `prod.v1.2.3`, `sha-<commit>` |
| "Run workflow" in the Actions tab | the branch name, `sha-<commit>` |

It needs, in the repository settings:

- repository secret `SUBMODULE_TOKEN`: fine-grained token with Contents: read on
  `madsBR/reolink-api` and this repository (for the submodule)
- environment `docker` with variable `DOCKERHUB_USERNAME` and secret `DOCKERHUB_TOKEN`
  (a Docker Hub access token with read & write)

## Development

```bash
git clone --recurse-submodules https://github.com/madsBR/picture-pusher
cd picture-pusher
uv sync
uv run pytest
```

The tests start the fake camera from `reolink_api.testing` and an SFTP server with key login in
the test process, so nothing has to be running.

| File | Purpose |
| --- | --- |
| `src/picture_pusher/__main__.py` | Command line, settings, logging |
| `src/picture_pusher/settings.py` | `PusherSettings` (`PUSHER_*`) |
| `src/picture_pusher/pusher.py` | Snapshot schedule and the upload task |
| `src/picture_pusher/spool.py` | Local buffer of pictures waiting to be uploaded |
| `src/picture_pusher/uploader.py` | SFTP upload with key login and host-key check |
| `deploy/sshd-sheep-push.conf` | sshd config for the server |
| `deploy/picture-pusher@.service` | systemd unit, one instance per camera |
| `pusher.env.example` | Settings template |
| `Dockerfile` | The image (amd64 and arm64) |
| `reolink-api/` | Submodule: Reolink camera client and fake camera |
