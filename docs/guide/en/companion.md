# c411 session

[Documentation](../../README.md) · [Français](../fr/companion.md)

Some things on c411 need a signed-in member, not only the API key: comments, votes, messages,
requests, notifications, XXX results and part of your statistics. TorrentLinker signs in itself.

## Sign in to c411

*From beta.54: the Web UI on Linux, where the Docker image has all it needs, and the desktop app.* TorrentLinker holds the c411
session itself.

1. Open **Settings → Connections → c411** and click **Sign in to c411** on the **c411 account** card.
2. c411's own page opens in a window of TorrentLinker. Sign in as usual: name, password, anti-robot
   box, then your 2FA code if you use one. This works from a phone too.
3. Wait up to 40 seconds after the last step: the window closes by itself once c411 accepts the
   session, and the card says until when it lasts.

c411 ends every session after 7 days, even when it is used. **Notify me the day before it ends**
reminds you; **Renew now** signs in again before that.

**Save your login, as in any browser.** Once you are signed in, the window's browser offers to save your
password. Choose **Save** and the window closes; next time c411's form is already filled in, and only the
anti-robot box, the 2FA code and the button are left. **Done** finishes without saving. The card shows
the saved login, and **Forget** deletes it.

The window is an ordinary Chromium running on your server. You use it yourself: TorrentLinker passes
on your pointer and keys and reads nothing in the page. It keeps the session, and the login if you let
the browser save it, encrypted with its other secrets; your 2FA code is never saved. The browser's
profile is deleted when the window closes. The c411 account must be the one of the API key. Passkeys do not work there: use your password.

In a container, Chromium cannot use its own sandbox. TorrentLinker then starts it behind a wall kept
by the Linux kernel (Landlock): it cannot read TorrentLinker's files, keys or memory, and can open
TCP connections only to HTTPS sites, or to your proxy. Chromium shows a `--no-sandbox` notice, which you can close.
Where the kernel is too old for that wall (before Linux 6.12), the window does not open: keep using
the extension.

**In the desktop app**, c411 opens in a window beside TorrentLinker: your Chrome or Chromium on Linux, with a
separate empty profile, or a window of TorrentLinker on Windows and Mac or when neither is installed. That
last window cannot save your password. If c411 refuses it, keep using the extension.

**Download .torrent files with my c411 session**, on the same card, is described
[below](#enable-session-downloads).

## Leave the extension

*From beta.54.* Until you sign in, the extension keeps working and the **Companion** tab stays.
Once you are signed in, the extension rests, the tab disappears, and the **c411 account** card offers
**Remove the extension**:

1. **Unpair** in TorrentLinker. Your c411 session stays open.
2. In your browser, right-click the extension's icon and remove it. An up-to-date extension also has
   a **Delete the extension** button on its own page.

If you sign out while the extension is still paired, it takes over again.

## The browser extension

The TorrentLinker companion connects a signed-in c411 browser tab to TorrentLinker. You only need
it where the sign-in window cannot run. It supports Chrome, Brave and Edge, not
Firefox. Manage it in **Settings → Connections → Companion**.

## What it can do

| Capability | How it works |
| --- | --- |
| Sync account statistics | Updates account identity, Zen balance, Class, level, transfer totals, total seed time, validated upload count and active seed count every two minutes. |
| Fill earlier Zen history | Every six hours, reads about three months of your c411 Zen ledger (the date and amount of each entry, never its reason) so the Profile's Zen curve covers days before TorrentLinker started recording. Days recorded from the API are never replaced. |
| Read XXX search results | With **Show XXX content** on, Search reads the XXX category through your c411 session. Update the extension for this. The first read can take about 30 seconds. |
| Read c411 requests, and propose one release | Reads the open [c411 requests](upload.md#answer-a-c411-request) through your session, read-only, for **Upload → c411 requests**. It sends one proposal to a request only when you confirm it in TorrentLinker, for a torrent you published on c411. |
| Read c411 removals and replacements | Reads only your notifications about [removed or replaced torrents](torrents.md#c411-removed-and-replaced-torrents), newest first, until the last one it already gave TorrentLinker. It never marks a notification read. |
| Fetch `.torrent` files through your browser session | Optional, off by default. Uses the signed-in c411 account when TorrentLinker needs torrent metadata, including Library checks, queue sends and Plan sends. |

The companion supplements the API profile; it does not replace API values or your
planning settings. You still configure your c411 API key in TorrentLinker for
search and API access. The key needs `profile:read` so TorrentLinker can identify
the account to connect.

The browser fetches `.torrent` metadata, not the media itself. TorrentLinker still
sends work to your configured torrent client, which downloads or verifies the
files. The companion does not directly manage torrent clients or publish uploads. Its only write to a c411 request is the one proposal you confirm.

## Install and connect

1. Open **Settings → Connections → Companion**. When the card shows a **Managed
   folder**, use that folder in step 2: TorrentLinker keeps it current and the
   extension updates itself (see [Automatic updates](#automatic-updates)).
   Otherwise choose **Save extension…** on desktop or **Download extension** in the
   WebUI, then extract the ZIP to a folder you will keep. For a local desktop installation, you can also use
   `TorrentLinker-companion.zip` from the release downloads.
2. Open `chrome://extensions`, `brave://extensions` or `edge://extensions` in the
   browser you will use. Enable **Developer mode**, choose **Load unpacked**, and
   select the extracted `torrentlinker-companion` folder containing `manifest.json`.
3. Sign in to c411 in that browser with the same account as the API key configured
   in TorrentLinker. Keep a c411 tab open.
4. Return to **Settings → Connections → Companion** and click **Connect companion**. TorrentLinker
   opens a connection page and passes the connection details to the installed
   extension. There is no code to copy. On desktop, this opens your default browser;
   install the extension and sign in to c411 in that browser profile.
5. Check the connection status in Settings and the statistics in **Zen → Profile**.
   Clicking the extension icon opens its connection and sync status page. That page
   can be closed; the signed-in c411 tab must stay open.

If **Connect companion** is disabled, check the API key and refresh the API profile
in **Zen → Profile**. A successful API account lookup is required before connecting.
If you installed the extension after opening the connection page, return to
TorrentLinker and click **Connect companion** again.

### Remote WebUI and Docker

Use HTTPS and download the extension from **Settings → Connections → Companion on that server**.
That ZIP is configured for the server's address and reverse-proxy path. The ZIP
from a release supports the local desktop receiver and a localhost WebUI; it is
not configured for your remote server. Install the server's ZIP in the browser on
your computer, not inside the Docker container. The browser must be able to reach
both c411 and the WebUI.

Over plain HTTP the browser does not let a remote page talk to the extension, so
an address like `http://100.x.y.z:8787` cannot connect. On Tailscale, run
`tailscale serve --bg 8787` on the server and open the `https://….ts.net`
address it prints, then download the extension again from there.

When a reverse proxy signs users in for the WebUI, the extension sends no cookies
and cannot pass that sign-in. Route its five paths around it, as described in
[Sign in through a reverse proxy](web-docker.md#sign-in-through-a-reverse-proxy).

## Enable session downloads

Once signed in, enable **Download .torrent files with my c411 session** in
**Settings → Connections → c411** (with the extension: **Connections → Companion**). This setting is
off by default and survives restarts.

For `.torrent` files not already cached, TorrentLinker now
fetches them with the c411 session instead of the API key. Queue and Plan sends can
request up to 100 files ahead, with four concurrent requests by default.
TorrentLinker adds no download quota of its own, but c411's permissions and rate
limits still apply. This is not a guarantee of unlimited downloads or throughput.

- A session refusal, such as HTTP 401 or 403, stops the send. Check the signed-in
  account and reconnect. TorrentLinker does not fall back to the API key.
- HTTP 429 makes TorrentLinker respect c411's requested wait. The status in Settings
  shows the remaining delay; reconnecting does not clear that delay.
- A missing torrent or an individual timeout is reported for that item. A closed,
  signed-out or unresponsive browser tab can prevent the batch from completing.

Turn the setting off to use the API key for subsequent uncached `.torrent`
requests. Signing out of c411, or disconnecting the extension when it does this work, stops it too.

## Data exchanged and stored

Profile synchronization sends account statistics only, without torrent titles,
info hashes or file lists. Session downloads exchange the requested info hashes
and return `.torrent` files to TorrentLinker. Those files contain torrent metadata,
including file names and tracker URLs. TorrentLinker checks the account, metadata
size and expected info hash before accepting a file.

Browser login cookies and the c411 API key are not exported by the extension.
The extension stores its connection token locally; TorrentLinker stores a hash of
that token and cached profile data. Session-download requests temporarily hold
metadata in memory, but accepted `.torrent` files can also be saved in
TorrentLinker's normal metadata cache and passed to the torrent client. They are
not guaranteed to remain only in memory.

## Pause, disconnect and update

- **Pause automatic sync** in the extension pauses profile updates and polling for
  session-download requests. Resume it before using session downloads again.
- **Disconnect & clear** in TorrentLinker revokes the connection, clears the saved
  companion statistics and disables session downloads. It does not remove cached
  torrent metadata or stop torrents already running in the client.
- Changing the Indexer address or API key clears the connection and cached account
  data. Connect again for the new account.
- Without a managed folder, update by downloading a fresh ZIP from the same
  TorrentLinker installation, replacing the files in your extracted extension
  folder, then clicking **Reload** on the browser's Extensions page. Reconnect if
  asked. A remote WebUI needs its own ZIP again, rather than the generic release ZIP.

### Automatic updates

TorrentLinker can keep the extension in one **managed folder**. Load the extension
unpacked from that folder once; after that, whenever TorrentLinker brings a newer
companion, it rewrites the folder and the extension reloads itself on its next
sync (within two minutes), once per version. Your pairings survive the reload.
An extension loaded from another folder is never reloaded.

- **Desktop**: the folder is in the application data folder; the Companion card
  shows its path.
- **Docker or Web server**: mount a host folder into the container and point
  `TL_COMPANION_DIR` at it. The server must also know its public HTTPS address,
  set with `TL_PUBLIC_URL` (otherwise it waits until you open Settings over HTTPS).
  `TL_COMPANION_HOST_DIR` only changes the path the card shows, so it names the
  host folder you load in the browser rather than the container path:

  ```yaml
  services:
    torrentlinker:
      environment:
        TL_COMPANION_DIR: /companion
        TL_PUBLIC_URL: https://torrentlinker.example.org
        TL_COMPANION_HOST_DIR: /home/me/torrentlinker-companion
      volumes:
        - /home/me/torrentlinker-companion:/companion
  ```

  The browser that loads the folder must run on the machine that has this folder,
  usually the Docker host. The folder must be writable by the container's user
  (UID 1000 by default).

The Companion card's line "Companion in the browser: version … · last contact …"
shows which version reached TorrentLinker last; **Refresh** updates it.

The connection normally survives application and browser restarts. If the browser
is closed, c411 is signed out or the account differs, the last profile statistics
stay visible with their sync time. After five minutes they are marked as waiting
for a browser update. Profile sync resumes when the matching signed-in tab is
available and the extension is not paused. A refused download session may still
require reconnecting before another send. *From beta.53*, TorrentLinker tries the session again five minutes after a refusal, so signing in again in the c411 tab is enough.
