# Web UI and Docker

The image is published at `ghcr.io/torrentlinker/torrentlinker` for amd64 and arm64. Pick a tag:

| Tag | Contents |
| --- | --- |
| `beta` | newest preview (recommended) |
| `latest` | newest stable release |
| `1.0.0-beta.53` | one fixed version, so upgrades happen only when you choose |

## Start without the source

Copy [deploy/compose.example.yaml](../../../deploy/compose.example.yaml) into an empty folder as `compose.yaml`. Put a `web-password.txt` next to it (12 characters or more, `chmod 600`), replace `/srv/media` with your downloads folder, then run:

```bash
docker compose pull
docker compose up -d
```

To upgrade, run both commands again. The `config` volume keeps your settings.

## Start from the source

From the repository root, create a private password file. Use at least 12 characters:

```bash
python3 - <<'PY'
import getpass, os
password = getpass.getpass('Web UI password: ')
if len(password) < 12:
    raise SystemExit('Use at least 12 characters.')
fd = os.open('deploy/web-password.txt', os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
with os.fdopen(fd, 'w') as output:
    output.write(password)
PY
docker compose up -d --build
```

Without `--build`, Compose uses the published image named by `TL_IMAGE_TAG` (`latest` by default; `TL_IMAGE_TAG=beta` for the preview).

Open `http://localhost:8787` and sign in. The default port binding is host-only. Set `TL_BIND_ADDRESS` to your host's LAN address for LAN access. For remote access, use an HTTPS reverse proxy and `TL_SECURE_COOKIE=1`; that proxy can also replace this password (see [Sign in through a reverse proxy](#sign-in-through-a-reverse-proxy)). Do not expose the plain HTTP port directly to the Internet.

Only if you still use the browser extension: to keep it updating itself, mount a host folder and set `TL_COMPANION_DIR`, `TL_PUBLIC_URL` and optionally `TL_COMPANION_HOST_DIR`: see [Automatic updates](companion.md#automatic-updates).

## GPU access for streaming

Choose the instructions for the machine **running the container**. A viewer on Windows, Mac or iPhone can use the web player without changing Docker. CPU conversion is the default. After exposing a card, the owner can enable it under **Media → Options → Video processing**. The checks below establish whether the container sees it.

**Windows with an NVIDIA card.** Use Docker Desktop in Linux container mode with the WSL 2 backend, a current NVIDIA Windows driver and an up-to-date WSL kernel (`wsl --update`). Run `nvidia-smi -L` on the host to identify the card. This example grants the service access to NVIDIA GPU 0. Substitute the index of the card you want to dedicate to streaming. Merge these keys into your existing service and keep its existing environment entries. [Docker Desktop GPU prerequisites](https://docs.docker.com/desktop/features/gpu/) · [Docker Compose GPU reservations](https://docs.docker.com/compose/how-tos/gpu-support/)

```yaml
services:
  torrentlinker:
    environment:
      NVIDIA_DRIVER_CAPABILITIES: compute,video,utility
    deploy:
      resources:
        reservations:
          devices:
            - driver: nvidia
              device_ids: ["0"]
              capabilities: [gpu]
```

In the Compose directory, run `docker compose config --quiet`. When playback and file operations are idle, apply the change with `docker compose up -d --no-deps --no-build --pull never torrentlinker`. Then run `docker compose exec -T torrentlinker nvidia-smi -L`. The output should name your selected card. If the host sees it but the container does not, check the WSL backend and driver before changing any player settings.

**Windows with AMD Radeon.** Docker Desktop documents its WSL 2 GPU setup for NVIDIA. With the standard TorrentLinker image, use CPU conversion or check the Radeon through the [native Windows app](media.md#video-hardware-on-windows-and-macos). A Linux Radeon device mapping such as `/dev/dri/renderD128` alone does not set up a Windows container host. [Docker Desktop GPU support](https://docs.docker.com/desktop/features/gpu/)

**Mac with Docker Desktop.** Keep CPU conversion for the Linux container. Docker Desktop on macOS does not expose Apple's VideoToolbox to this image. On Apple silicon or Intel, use the [native Mac instructions](media.md#video-hardware-on-windows-and-macos) to check the Mac's hardware video encoder. [Docker Desktop GPU support](https://docs.docker.com/desktop/features/gpu/) · [Apple VideoToolbox](https://developer.apple.com/documentation/videotoolbox)

**Linux with NVIDIA CDI.** If `nvidia-ctk cdi list` shows `nvidia.com/gpu=0`, you can select that card with `devices: ["nvidia.com/gpu=0"]` directly under the service. Keep the driver capabilities shown above and omit the reservation when using CDI. This mapping passed a hardware decode and encode test on a Linux RTX 5070. [NVIDIA CDI guide](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/cdi-support.html)

**Linux with AMD Radeon.** Use an image with FFmpeg, VA-API and the Radeon Mesa video driver. On the host, list `/dev/dri/by-path/*-render` to identify the card by PCI address. Map its render node under `devices` (for example `/dev/dri/renderD128:/dev/dri/renderD128`). Grant the app user the numeric group of that node via `group_add`; the direct non-root user mode described below preserves supplementary groups. Confirm the node is readable and writable as the app user, then select that card in Media. Leave GPUs used by other services unchecked. Linux AMD video encoding still needs verification on a physical card with this version.

## Container user and permissions

The image still starts as UID/GID 1000 by default. Existing deployments with `cap_drop: [ALL]` need no change. `TL_UID` and `TL_GID` remain build-time options.

Runtime PUID/PGID support is available from **1.0.0-beta.21**. Select that version or the `beta` tag; the older `latest` stable image does not include it. To use a NAS account, enable initialization explicitly. Once beta.52 is published, this command pins that exact image.

```bash
TL_IMAGE_TAG=1.0.0-beta.53 PUID=1001 PGID=100 docker compose \
  -f compose.yaml -f deploy/compose.identity.yaml up -d --pull always
```

The override starts the entrypoint as root and restores `CHOWN`, `DAC_OVERRIDE`, `SETUID` and `SETGID`, which the base Compose file drops. It repairs ownership only under `/config`, then starts the application as `PUID:PGID`, with no supplementary groups or effective capabilities. Both IDs must be positive integers. Without these variables, root initialization uses the image's build-time account IDs. Setting `PUID`/`PGID` alone does not activate initialization.

For a standalone Compose file, set `user: "0:0"`, add `PUID` and `PGID` to `environment`, and add `cap_add: [CHOWN, DAC_OVERRIDE, SETUID, SETGID]` alongside `cap_drop: [ALL]`. With `docker run`, use `--user 0:0 -e PUID=1001 -e PGID=100`; Docker's default capabilities suffice. Never use `--privileged` for this.

Alternatively, use `user: "1001:100"` with a configuration volume already writable by that account. This skips identity changes and ownership repair, ignores `PUID`/`PGID`, and preserves supplementary groups supplied through `group_add`. Use this mode for root-squashed NFS storage whose ownership must be prepared on the NAS.

Reserve `/config` for application state. Ownership repair never follows symlinks, changes hardlinked files, or touches nested mounts, including same-filesystem bind mounts. It leaves already-correct ownership unchanged and does not run chmod. Linux may clear setuid/setgid bits when ownership changes. Mount media outside `/config`, read-only where possible. Do not modify the configuration tree concurrently with initialization. `TL_CONFIG_DIR` or `--config` pointing elsewhere does not extend the ownership allowlist; prepare that location yourself.

The image uses `/config/home`, `/config/cache` and `/config/tmp` for `HOME`, `XDG_CACHE_HOME` and `TMPDIR`. It creates them as the application user. With a custom `TL_CONFIG_DIR` or `--config`, these directories follow the effective configuration path, without extending root ownership repair beyond `/config`. If an ownership change fails, initialization warns and still drops privileges. Startup can then fail if the configuration or runtime directories are not writable; it never falls back to running the application as root. Missing initialization capabilities or invalid IDs stop startup before repair.

Tini is included in the image to forward shutdown signals and reap orphaned children, including with `docker run` without `--init`. Existing Compose `init: true` remains compatible.

## First setup

On a new installation, the Web UI opens **Settings → Connections**.

![Connections settings in the browser](../images/en/settings-connections.png)

1. In **Clients**, choose qBittorrent, Deluge, Transmission, rTorrent or µTorrent. Test its address and credentials, then save. Deluge uses its Web UI password.
2. In **Client Paths**, review the folders the client reports. API-only seedbox users can continue without mounted files.
3. In **c411**, add your key, or do this later. Search needs `torznab:read`; the Zen profile needs `profile:read`.
4. Open **Torrents**. Each connection remains editable in Settings.

Testing does not replace saved settings. Blank password fields retain the saved value. Credentials supplied through secret files must be edited in those files. A VPN or proxy for the app is set in [Network and VPN](getting-started.md#vpn-and-proxies); the container needs no extra right for it.

## Mounted NAS or seedbox storage

```bash
TL_MEDIA_PATH=/srv/media docker compose \
  -f compose.yaml -f deploy/compose.storage.yaml up -d --build
```

The host directory must already exist. TorrentLinker sees it as `/data`; your client may see the same files as `/downloads`. Use **Detect matching folders** for suggestions, or enter both paths and check the mapping. If an existing torrent file cannot confirm the mapping, TorrentLinker creates a random 16 KiB temporary file and asks the Torrent Client to hash-check a private, trackerless torrent while stopped. It then removes the test torrent without deleting client data and deletes its own temporary file. No manual sample or download is needed.

The example mount is read-only. Checking an empty folder with a temporary file requires write access from TorrentLinker; change the storage volume to read/write if you want this check. Existing torrent samples can still verify read-only mounts. The temporary-file check proves that the client can read the mapped content; it does not prove the client's write permissions. New downloads are written by the Torrent Client through its own filesystem. Explicit deletion of torrent files also happens in the Torrent Client, so TorrentLinker's read-only mount does not prevent it.

The folder browser lists server directories within configured storage roots. Web scans reject symbolic links in scanned trees; choose the real directory directly.

For a hosted seedbox, use the provider's HTTPS URL, including any URL prefix. Without a mount, management, Zen and Search remain available. Scan, comparison, Upload preparation, safe downloads and planning require access to the seedbox's actual files. Mount its storage on the host first, then use the same Compose override. TorrentLinker does not mount SSHFS/NFS/SMB shares automatically.

A seedbox that offers SFTP, FTPS or FTP can be mounted on the host with rclone, as [Multiple Torrent Clients](clients.md#seedbox-files-over-sftp-ftps-or-ftp) describes. Add `--allow-other` to the `rclone mount` command so the container's user can read the mount; on Linux this needs `user_allow_other` in `/etc/fuse.conf`. Start the mount before the container, and bind it with slave propagation so the container sees the mount again after rclone restarts:

```yaml
    volumes:
      - config:/config
      - type: bind
        source: /mnt/seedbox
        target: /data
        read_only: true
        bind:
          propagation: rslave
```

Remove an old folder from Settings before disconnecting its storage. Folder removal remains possible if the mount is already unavailable. Download and Plan jobs validate the destination using an existing sample or the temporary-file check. Successful probes are remembered for five minutes for the same client, paths and mounted directory identity; they are not saved across restarts. A failed check blocks the operation.

Entering a path does not provide access. Missing storage is never treated as empty, and container free space is never substituted for seedbox capacity.

### Add multiple shared folders with Docker Compose

Docker makes each folder visible through a mount in `volumes`. TorrentLinker allows access to the paths in `TL_STORAGE_ROOTS` and their subfolders. If you see “This path is outside the configured storage roots” for `/data1`, check both settings. Allowing `/data` does not cover `/data1`.

In your Compose file, update the existing sections of the `torrentlinker` service as shown in this excerpt. Replace the paths on the left with your NAS paths. Keep your `/config` mount, password settings and other options.

```yaml
services:
  torrentlinker:
    environment:
      TL_STORAGE_ROOTS: "/data:/data1"
    volumes:
      - /volume1/video:/data:ro
      - /volume2/films:/data1:ro
```

Separate the **container paths** with `:` on a single `TL_STORAGE_ROOTS` line. The `:ro` suffix keeps media read-only and belongs only in `volumes`.

Redeploy the project in Container Manager or run `docker compose up -d` from the project directory. In **Library → Add folder → Browse**, check that both `/data` and `/data1` appear. Add them one at a time and choose a content type for each.

### Disks mounted after Docker starts

A container sees a host disk only if the disk was mounted before the container started. A disk listed with `nofail` in `/etc/fstab` can finish mounting after Docker has already started its containers, for example a large hard disk that spins up slowly. The container then sees the empty folder under the mount point. TorrentLinker finds no media there, and anything the Torrent Client writes to that folder lands on the system disk.

To check, compare the disk the host sees with the one each container sees. Replace `/library` with your mount point and `qbittorrent` with your client's container name:

```bash
findmnt /library
```

```bash
docker exec torrentlinker df -h /library
```

```bash
docker exec qbittorrent df -h /library
```

All three should name the same device, such as `/dev/sdc1`. If a container shows the system disk instead, restart it. Downloads pause for a few seconds:

```bash
docker restart qbittorrent torrentlinker
```

To stop it happening at the next boot, make Docker wait for your disks. This drop-in names the systemd mount units of `/library`, `/saves` and `/storage`. List yours with `systemctl list-units --type=mount`, then run:

```bash
sudo mkdir -p /etc/systemd/system/docker.service.d && printf '[Unit]\nWants=library.mount saves.mount storage.mount\nAfter=library.mount saves.mount storage.mount\n' | sudo tee /etc/systemd/system/docker.service.d/wait-for-disks.conf && sudo systemctl daemon-reload
```

`systemctl show docker -p After` should now list the three units. If a disk fails to mount at all, Docker still starts so your other containers keep running, and that disk's folder is empty again in the containers. If you'd rather Docker not start without the disk, write `RequiresMountsFor=/library /saves /storage` instead of the two lines. That also keeps every other container down until the disk is back.

## Client addresses

Containers on one Docker network can use service names, such as `http://qbittorrent:8080`. Docker Desktop provides `host.docker.internal` for host services. Native Linux Docker Engine may need `extra_hosts: ["host.docker.internal:host-gateway"]`. The service must listen on a reachable interface and its firewall must allow the connection. `localhost` always means the TorrentLinker container in this deployment.

## Catalogue and plans

Building a Plan refreshes recent catalogue entries first. Zen and note estimates remain provisional. Catalogue status reports known paging limits and snapshot provenance. If a refresh is slow or unavailable, stop it in Activity, then enable **Use cached catalogue without refreshing** and build again.

## Persistence and recovery

The `torrentlinker_config` volume holds configuration, catalogue, queue, job history and Verification records. Jobs survive browser disconnects. Activity shows progress and cancellation; an in-flight client command finishes before cancellation takes effect.

After an abrupt restart, unfinished jobs are marked interrupted and are not replayed. Check the Torrent Client before retrying. Persisted Reseed Verification is monitored again. A queue entry with an uncertain send remains visible and is not automatically sent a second time.

Repeating the same action for the same client and parameters while it is queued or running follows the existing job. Different parameters create separate jobs, and you can run the same action again after it ends. Confirmation requirements still apply. Separate agent proposals keep their own approval and budget handling, so they remain separate jobs; repeating approval of the same proposal follows its existing job. Automatic Catalogue refreshes only fetch new releases and remain separate from a manual history fetch.

UI-entered credentials are encrypted in `credentials.enc`. Back up it and `credentials.key` together and protect the configuration volume. Someone who can read both files can decrypt the credentials. Desktop credentials still use the operating system keyring.

Unless a reverse proxy signs users in, the Web UI password comes from `TL_WEB_PASSWORD_FILE` (recommended). Where files are impractical, such as a Portainer stack, set `TL_WEB_PASSWORD` instead. The file wins if both are set. Environment variables are visible through `docker inspect`, so prefer the file when you can.

In a Portainer stack, or anywhere you would rather not manage a file, replace the `TL_WEB_PASSWORD_FILE` line and the `web_password` secret with `TL_WEB_PASSWORD: ${WEB_PASSWORD}` and define `WEB_PASSWORD` in the stack's environment variables.

Secret-file overrides: `TL_INDEXER_API_KEY_FILE`, `TL_QBIT_PASSWORD_FILE`, `TL_QBIT_API_KEY_FILE`, `TL_DELUGE_PASSWORD_FILE`, `TL_TRANSMISSION_PASSWORD_FILE`, `TL_UTORRENT_PASSWORD_FILE`, `TL_ANNOUNCE_URL_FILE`, `TL_PROXY_PASSWORD_FILE`. Credentials never appear in setup API responses.

## Sign in through a reverse proxy

A reverse proxy that already signs users in (Traefik, Caddy, nginx or another), through forward auth to an identity provider such as Authentik or through basic auth, can replace the Web UI password. Set `TL_WEB_AUTH=proxy` and list the proxy's addresses in `TL_TRUSTED_PROXIES` (comma-separated, CIDR allowed), or pass `--web-auth proxy --trusted-proxy ADDRESS`. The server then needs no password and refuses to start without trusted proxies.

Every request from those addresses acts as the owner; any other address gets `403`. Trust only the proxy's own address, not its Docker network, and publish no port: a request through a published port comes from the Docker gateway, which is inside that network. Give the proxy a fixed address outside the network's dynamic range (`--ip-range`), so no other container receives it while the proxy is stopped. Every container that can join that network is inside the trust boundary.

The two modes ignore each other's settings: in proxy mode `TL_WEB_PASSWORD` and `TL_WEB_PASSWORD_FILE` protect nothing, and in password mode `TL_TRUSTED_PROXIES` is not read. Any other `TL_WEB_AUTH` value than `password` or `proxy` stops the server at start, so a typo cannot fall back to the password silently.

Two clients cannot pass the proxy's sign-in, and sign in on their own instead:

- Agents connect to `/mcp`. They are programs, not browsers, so they cannot follow a sign-in page; each request carries the agent token you create, and can revoke, in the Web UI.
- The browser extension, needed only when TorrentLinker is not [signed in to c411 itself](companion.md), uses five paths under `/api/companion/`. It runs in the background and sends no cookies, so it never carries the proxy's session; each request carries the token it received when you paired it from Profile, and must come from the paired extension.

To keep them working, route only these paths around the proxy's sign-in: `/mcp` and everything under `/mcp/`, and exactly `/api/companion/pair`, `/api/companion/snapshot`, `/api/companion/disconnect`, `/api/companion/commands` and `/api/companion/result`. Never bypass a wider prefix: a request routed around the sign-in still arrives from the proxy's address, so any other path under `/api/` would treat it as the owner. With basic auth, agents need this bypass, since their `Authorization` header carries their token. Leave out the bypass for a client you do not use.

With `TL_ROOT_PATH`, the bypass matches the public paths, for example `/torrentlinker/mcp` and `/torrentlinker/api/companion/pair`.

Sign out from the proxy: the Web UI hides its own **Sign out** button in this mode.

For Traefik, [deploy/compose.traefik.yaml](../../../deploy/compose.traefik.yaml) is a ready example:

```bash
docker compose -f compose.yaml -f deploy/compose.traefik.yaml up -d
```

Without the source, copy the override next to your `compose.yaml` and pass `-f compose.traefik.yaml`. Keep one middleware in it: Authentik's forward auth, or a basic-auth users file. Its optional `torrentlinker-tokens` router is the token bypass described above.

## Run without Docker

```bash
pip install '.[web]'
torrentlinker serve --config ./torrentlinker-data \
  --password-file ./deploy/web-password.txt --root /path/to/media
```

The server targets Linux and Linux NAS systems. Install the desktop from source with `pip install '.[desktop]'`. Only one server process may use a configuration directory. For a reverse proxy under `/torrentlinker`, set `TL_ROOT_PATH=/torrentlinker`, strip that prefix upstream, and open the URL with its trailing slash.

## Initial interface limits

Archive extraction and the disk-renaming confirmations of µTorrent and rTorrent remain in the desktop application. Web Uploads support category rules, hosted images, descriptions, NFO, options and Draft creation. The desktop retains the 3D renderer. Publish Drafts on c411 after review. A prepared Upload can be seeded during the same server session; after a restart, inspect the Draft and use the desktop workflow if needed.

Run API tests with `pytest tests/test_web_setup.py tests/test_web_jobs.py`. For the real browser flow, install `.[browser-test]`, run `playwright install chromium`, then `TL_WEB_BROWSER=1 pytest tests/test_web_browser.py`. Tests use fake clients and temporary media.

## Use the Web UI day to day

The selected workspace and tab are kept in the URL fragment, such as `#/library/folders` or `#/zen/plan`. Reloading, signing back in and browser Back/Forward restore that location. You can bookmark it, including when TorrentLinker runs under a URL prefix. Form contents and selected files are not saved in the URL.

Once connected, **Torrents** shows the connected client. Filter by tracker, category or state, then select the torrents to manage. Commands ask for confirmation when needed. **Activity** tracks progress and lets you cancel a running job.

![Torrent management in the browser](../images/web/torrents-en.png)

Open **Settings → Client Paths** to revisit storage: import client folders and map them to folders the server can access. Without a mount, skip this step to manage torrents remotely; features requiring file access remain unavailable.

![Client Paths in the browser](../images/en/settings-paths.png)

**Documentation**, above **Settings**, opens these guides inside the Web UI. Choose a guide from the selector; the arrow returns to the previous guide. The sidebar language selector also changes the guides’ language. **GitHub** opens their online version.

### Activity

*From beta.53.* **Activity** is the Owner's dashboard. Each fact appears once. Beta.52 and earlier show the job list only.

![Activity dashboard](../images/en/activity.png)

- **Right now** lists the players watching (title, who, direct or transcoded, current bitrate), your torrent clients (speeds, active and stalled torrents, or "Not responding") and the running tasks, which you can stop.
- **Indicators** switch between 7 and 30 days. Cards compare with the previous period and draw a trend: library additions, titles watched, peak simultaneous streams, transcoded share, most watched titles, requests fulfilled with their median wait, failed downloads, free space with the days left until full, space freed by cleanup rules. Upload, ratio, c411 buffer and seeding stay on Profile, Community figures on Community and the Catalogue's freshness on Catalogue. Figures that have no history of their own (titles watched, free space, streaming) are recorded from the day you update; until two days exist the card says "Data collected since" that date.
- **By member** gives each Member's watched hours, requests and streaming bandwidth. The server adds each playing session's bitrate times the time it played to the day's total, so the figure is what was really streamed. A Member only receives their own line; the Owner sees everyone.
- **Health** lists what needs a look: indexer limits and the c411 session, or the browser extension while it does that work. Click ⓘ for the explanation. Torrent client problems are shown in Right now, not here.
- **History** groups identical jobs ("×48 today"). Filter by **All**, **Failures only** or **Today**; **Details** opens the job's result. A Catalogue refresh only appears here when it failed.

### Feature switches

The Owner can turn **Cross-seed**, **Files**, **Organisation**, **Ranger** and **Disks** on or off in **Settings → Features**, each on its own. Organisation and Disks work on Files, and Ranger (with Auto) works on Organisation, so turning one off also stops what builds on it. A feature that is off runs nothing in the background, moves or trashes nothing, and answers "not found" on its routes, and no agent tool acts for it. Turning an operation off lets the one in progress finish and refuses the next. Turning it back on restores its settings and history. On a new installation, Files, Organisation, Ranger and Disks start off until the Owner turns them on. An upgraded installation keeps them on, as they were before the switches existed, if a folder already has a role in Organisation. Without one they did nothing, so they start off as on a new installation. An acting feature added in a later version starts off. Cross-seed keeps an existing opt-in. Members and agents cannot change these switches.

You can also hide individual pages from navigation. For example, hiding RSS feeds leaves the schedules you already approved running. Library, Reseed, Torrents, Tasks, Settings and Documentation stay available.

For a server-wide restriction, set `TL_WEB_FEATURES_OFF=files,cross-seed` before starting the web server or container. Separate multiple feature names with commas. A feature forced off also locks off what builds on it. Settings marks them as locked. Removing a name and restarting restores the Owner's saved choice. Page names accepted by the variable are `zen`, `search`, `upload`, `feeds`, `media`, `assistant`, `community` and `profile`. The Members sign-in setting is separate.

### Optional Members

Members are off by default. Set `TL_WEB_MEMBERS=on` or pass `--members on` to enable personal accounts, invitations, Shared Screens and Requests. Restart the server after changing this setting.

With Members off, the startup password or a trusted proxy still signs in as the Owner. Proxy user headers are ignored, including headers sent by Authelia or Authentik. Member routes return 404 and the Members controls are hidden. Disabling Members revokes existing invitation/password links, Member sessions and Shared Screen tokens. Accounts and their history remain, but users must sign in again after re-enabling Members.

### Using Members

The Owner opens **Settings → Users** to create a Member, choose their Permissions (features, Library Folders, Content Kinds, adult content, making or accepting Requests, managing Members) and send an invitation link. A Member signs in with their own name and password, sees only what their Permissions allow, and manages their password, Viewers and PINs under **My account**.

To offer **Sign in with Jellyfin**, connect the server in **Settings → Connections → Media servers**, then enable Jellyfin sign-in in **Users**. You can link a Jellyfin user to an existing Member. Members imported from Seerr with a matching Jellyfin identity can sign in without an invitation. A new Jellyfin user waits for your approval. After approving the user, grant Permissions on their Member card. [Import members from Seerr](imports.md).

![A pending Jellyfin sign-in in Users](../images/en/jellyfin-approval.png)

- **Viewers and Shared Screens.** A Viewer watches under an account without signing in, with their own progress and playlists. A browser marked as a Shared Screen asks who is watching; a less restricted Viewer needs a PIN.
- **Age Ratings.** Films and series carry a minimum age (All audiences, −10, −12, −16, −18). A Member's age limit hides anything above it, and unrated titles under any limit.
- **Title requests.** In **Media → My Requests**, search for a film or series. For a series, choose the seasons you want. An Approver reviews the request, selects a release or gives a reason for declining. You can also ask for a film from **On the tracker**. [Title requests and series follows](media.md).
- **Household Asks.** In **My account**, an account holder (or the Owner) can turn on **Can ask for films** for a Viewer, off by default. That Viewer can then ask for a film from a Shared Screen; the ask waits in the holder's **My requests** (the bell → **My requests**, in Media) under **My household's asks**, where the holder accepts it into a Request of their own, on their own quota, or refuses it with a word. On the Owner's own account, accepting opens the release choice and downloads directly.
- **Member Assistant.** Each Member has a private Assistant with daily caps set by the Owner.

### Send Owner notifications to a webhook

In **Settings → Notifications → Webhooks**, click **Add a webhook** and enter a name and destination URL. Choose **Generic JSON**, Discord, ntfy or Gotify. Under **Receives**, select downloads, requests, cross-seed events or failures. Save the webhook and click **Send a test notice** to check delivery. To receive counts of new removals and replacement versions, select **c411 replacements** for this receiver.

Only the host is shown after saving. Use **Replace the address** to change the destination. A failed delivery is retried after 30 seconds, one minute and two minutes. If all attempts fail, **Undelivered notices** shows the error and attempt count. Fix the destination, test it again and dismiss the old entry. Members manage their own email and browser notifications separately.

### Member notifications

With Members enabled, a bell in the top bar of every page, Media's included, shows how many lines of your notifications are new. Select it for the latest six lines, **See all** (the Notifications page) and, for a Member who asks, **My requests** (Media's requests drawer, with the quota, follows and household asks). Opening the panel or the page marks the lines it shows as read; their dots stay until you leave. On a phone the bell is an entry of the ☰ menu with its count, and ☰ shows a dot while anything is new. Viewers on a Shared Screen have no bell.

The Notifications page has one line per ask (a series with its seasons is one line) or per batch (the Cross-seeds added in the same minute), with who, the current state, the time and, under the caret, each item. Select a line to act where it leads: Requests on that ask, Settings → Users, or Torrents. Chips filter by Requests, Members, Torrents and System. Read notifications are deleted after 90 days; unread ones stay until read.

Approvers receive new Requests and Wishes; requesters receive decisions, availability updates and the cancellation of a Request that the server or an approver cancelled for them (a Member's own cancel notifies the approvers instead). The Owner also receives invitation, Shared Screen, sign-in lockout and configured download-margin alerts.

In Settings → Notifications, the Owner can enable SMTP email and browser push, choose event defaults, and set the public app address. The OVHcloud MX Plan preset uses `ssl0.ovh.net`, port 465 and SSL/TLS. Use your full email address as the login. Each account chooses its own delivery preferences. Email and browser delivery start disabled; in-app notices remain available. Emails contain the title, state and app link. Refusal notes stay in the app.

Browser delivery requires HTTPS and permission in that browser. Signing out removes its subscription. Failed delivery retries up to five times. SMTP credentials and browser signing keys use the configured secret store. Invitation and password links can also be sent from Users after SMTP is configured.
