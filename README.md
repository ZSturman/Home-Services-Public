# Home Services

A small private server for a Raspberry Pi or another Linux computer. It keeps a USB drive's files, backup history and
camera recordings available to your iPhone, iPad and Mac, also when your Mac is asleep.

It is **optional**. The two apps work without it:

| | What it is | Get it |
| --- | --- | --- |
| **Files & Backups** | App for files on your own drives | [Source and Mac download](https://github.com/ZSturman/Files-and-Backups-Public) |
| **Camera Monitor** | App for your own cameras | [Source and Mac download](https://github.com/ZSturman/Camera-Monitor-Public) |
| **Home Services** | This server, for both apps | [Install guide](docs/INSTALL.md) |

[Project page](https://zacharysturman.com/projects/home-services)

## What it adds

- **Files:** uploads that resume, SHA-256 checks on the server, and a Trash that keeps deleted files for 7 days.
- **Safe storage:** before every write it checks that the right disk is mounted. If the disk is missing or is a
  different one, nothing is written.
- **Backups:** browse the snapshots of an existing [restic](https://restic.net) repository, download single files, and
  restore into a new folder. It reports overdue and empty backups. It does not make backups itself.
- **Cameras:** records an HLS stream, keeps footage with motion longer, and says when a picture is black, blocked or
  frozen. (`ffmpeg` required.)
- **Alerts:** optional messages through [ntfy](https://ntfy.sh), also when the server itself goes silent.
- **Access per app:** every device gets its own token with only the permissions it needs. Pair with a one-time
  invitation, revoke at any time.

## Try it without a server or a disk

Everything goes into the ignored `.dev` folder.

```sh
uv venv --python 3.11 .venv
uv pip install --python .venv/bin/python -e ".[dev]"
HS=".venv/bin/home-services --config config/development.toml"
$HS dev-fixtures
$HS tokens create --name demo --preset files-backups     # shown once
$HS serve                                                # http://127.0.0.1:8790/healthz
```

On the same Mac, add a **Home Services** location in Files & Backups with `http://127.0.0.1:8790` and the token.

## Install

See the [install guide](docs/INSTALL.md). Needs Linux on arm64 or x86-64, systemd and Python 3.11 or later. `restic` and
`ffmpeg` are needed only for backups and cameras.

**Never open it to the internet.** It listens on this computer only and refuses public addresses. Use a private network
such as Tailscale to reach it from your devices.

## Documentation

[Install, update and troubleshoot](docs/INSTALL.md) · [Pairing](docs/PAIRING.md) · [API](docs/API.md) and
[OpenAPI file](contracts/v1/openapi.json) · [Changes](CHANGELOG.md)

## Known limits

- One household server for people who are comfortable with a terminal. There is no web page to manage it.
- Used every day on a Raspberry Pi 5 with Debian 13. Other systems are tested only by the automated tests and a clean
  Debian container.
- A single disk is a single copy. Home Services does not replace a second backup.
- The code also contains relays for the author's other apps. They do nothing unless you create a token for them.

## Tests

```sh
.venv/bin/python -m pytest      # tests that need a real server skip themselves
```

## License

[MIT](LICENSE). Dependencies are installed from PyPI under their own licenses (see
[third-party software](THIRD_PARTY_NOTICES.md)).
