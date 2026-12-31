# Install, update and troubleshoot

You need a Linux computer (arm64 or x86-64) with systemd, Python 3.11 or later, and a disk for the data. Use an
account that may use `sudo`. The commands were written for Debian and Raspberry Pi OS.

## 1. Prepare the disk

Mount the disk at a fixed place through `/etc/fstab` with the `nofail` option, for example at `/mnt/data`. Then:

```sh
findmnt -no SOURCE,FSTYPE /mnt/data                    # for example: /dev/sda1 ext4
sudo blkid -s UUID -o value /dev/sda1                  # note this for step 3
```

exFAT works too. It has no file owners, so the service must run as the account that owns the mount (`uid=` in fstab).

## 2. Install

Download the wheel and `home-services-<version>-deploy.tar.gz` from
[Releases](https://github.com/ZSturman/Home-Services-Public/releases/latest) and compare them with the published
SHA-256 values. Then, with your version:

```sh
sudo apt install python3-venv                          # also: restic ffmpeg, for backups and cameras
tar xzf home-services-0.5.10-deploy.tar.gz
sudo useradd --system --home /var/lib/home-services --shell /usr/sbin/nologin home-services
sudo bash deploy/install.sh --wheel home_services-0.5.10-py3-none-any.whl            # shows the plan only
sudo bash deploy/install.sh --wheel home_services-0.5.10-py3-none-any.whl --apply
```

The installer never starts a service and never touches a disk. Dependencies are pinned and checked by hash. To use an
existing account instead, add `--service-user <account>`.

## 3. Configure

```sh
sudoedit /etc/home-services/config.toml                # set mount, uuid and fstype of your disk
sudo install -d -o home-services -g home-services /mnt/data/home-services
hs() { sudo -u home-services /opt/home-services/current/venv/bin/home-services --config /etc/home-services/config.toml "$@"; }
hs volumes prepare --volume data                       # shows the plan
hs volumes prepare --volume data --yes                 # creates its folders
hs doctor
```

`doctor` names each thing that is not right yet.

## 4. Start

```sh
sudo systemctl daemon-reload
sudo systemctl enable --now home-services-gateway home-services-worker@storage
curl -s http://127.0.0.1:8790/healthz                  # {"status":"ok"}
```

## 5. Reach it from your devices

The apps require HTTPS. With Tailscale on the server and your devices, this address works only in your own network:

```sh
sudo tailscale serve --bg --https=8443 http://127.0.0.1:8790
```

Do not use `tailscale funnel` and do not forward a port on your router.

Pair an app with an invitation, which works once and for five minutes:

```sh
hs connections invite --preset files-backups --name "My iPhone" --base-url https://server.example.ts.net:8443
```

It prints a `pairing_uri`. In Files & Backups choose **Add a Location › Raspberry Pi with Home Services** and paste it. For Camera Monitor use
`--preset camera-monitor`. Or create a token and enter the address and token by hand:

```sh
hs tokens create --name "My iPhone" --preset files-backups       # shown once
hs connections list
hs connections revoke <id>
```

## Optional parts

**Backups.** Set `enabled = true` under `[backup]`, set `restic_repository` to the folder of an existing repository on
the disk, and put its password into `/etc/home-services/secrets/restic-password` (owner `home-services`, mode 600). Then
start `home-services-worker@backup`. Home Services reads the repository; it never creates or prunes it.

**Cameras.** Set `engine = "hls-recorder"` and the camera's `source` (an HLS playlist: a file or an address), then start
`home-services-worker@camera`.

**Alerts.** Put a private ntfy topic address into `/etc/home-services/secrets/ntfy-url`, set `enabled = true` under
`[notifications]`, and start `home-services-notifier`. Anyone who knows the topic can read the messages, so make it long
and random.

## Update and roll back

Run `install.sh --apply` with the new files, then restart the services. Earlier versions stay installed:

```sh
sudo /opt/home-services/rollback.sh --restart
```

## Problems

| What you see | What it means |
| --- | --- |
| `volume_unavailable` | The disk is not mounted. Nothing was written elsewhere. Mount it; uploads continue. |
| `wrong_volume` | Another disk is mounted there. Check it with `blkid`. Do not just change the UUID in the settings. |
| doctor: `mountpoint` | The empty mount point can be written to. While unmounted: `sudo chown root:root` and `chmod 755`. |
| Backups unavailable | The repository or its password file is missing. `hs doctor` says which. |
| Camera stale or offline | The stream stopped. Check the program that produces it. |
| 401 in an app | The token was revoked or has expired. Pair the app again. |

```sh
journalctl -u home-services-gateway -u 'home-services-worker@*' -n 100 --no-pager
```

Logs contain no tokens, passwords or file paths.

## Remove

```sh
sudo systemctl disable --now home-services-gateway home-services-notifier \
  home-services-worker@storage home-services-worker@backup home-services-worker@camera
```

Your files stay on the disk under `home-services/`.
