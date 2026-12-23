# Media

[Documentation](../../README.md) · [Français](../fr/media.md)

Open **Media** and choose **Video** or **Music**. **Add media folder** registers an ordinary Library Folder. **Refresh media** reads its media files in the background, including files that have no connection to c411. While Media is open, it reads the Library Folders again every minute and each time you open it, so new films and episodes appear on their own; the screen reloads only when something changed. Playback never edits the source files.

## Play a video

1. Add or check the folder under **Library options** on desktop or **Options** on the web, then refresh Media.
2. Choose a title and check its release or episode. Click **Play** to start it.
3. Click or tap the picture to show the controls; they hide after a few seconds while the film plays. **Audio and subtitles** in the bottom controls chooses the tracks.
4. Leave the player and return later through **Continue watching** to resume.

A video opens in a full-width theatre player above the library. The picture scrolls with the page. The large selected-film banner, with its poster, title and actions, stays pinned at the top while the rows scroll beneath it. The menu stays visible above the pinned banner. Over the theatre player it hides on scroll down and returns on scroll up, without moving the banner. A single poster click changes the selection; **Play** starts that selection. The poster keeps the same space even when artwork is missing, with a TL logo as its placeholder. The banner keeps its height when you change films. The complete synopsis scrolls within its own area when needed. Small cards show languages, genre, version and file size. Playback or download controls sit at the bottom of the banner. Open **ⓘ**, then **File details**, for the version and episode actions. **×** stops playback and returns to browsing. Leaving Media pauses a video until you return; music keeps its bar.

To remove a title from **Continue watching**, click the small **×** on its resume card. This clears its saved resume position and removes that card; it does not delete the video file.

## Play, extract or find subtitles

In the web player, open **Audio and subtitles** to choose a language, a forced track or an SDH track where available. With FFmpeg on the server, TorrentLinker can convert embedded text subtitles such as SRT or ASS to WebVTT for playback. This works without writing an extra file beside the video.

To keep a separate file, open the video’s **File details** as the Owner. Under **Embedded tracks**, choose **Extract as .srt** on the text track you want. The result names the file written beside the video, for example `Film.fr.srt`. If that name is taken, the next file is `Film.fr.2.srt`. The original video and torrent contents stay intact. Image subtitles such as PGS and VobSub have no text to extract.

For a missing language, choose **Search for subtitles** in the same detail view. TorrentLinker tries the configured providers in order, first by file fingerprint where supported, then by title identifiers and episode. The result names each added file and provider, lists missing languages and reports provider errors or quota waits. Set preferred languages and providers in the [subtitle connection settings](imports.md).

## If playback does not start

| Symptom | Next step |
| --- | --- |
| Folder or file is unavailable | Check the local disk or mounted share on the app/server host, then refresh |
| Picture plays without sound | Try another exposed audio track or open the file in an external player |
| An audio/subtitle choice is missing | The browser may not expose that embedded track; use an external player |
| Download is unfinished | Use the explicit partial-preview action only when it is offered |

Desktop uses native playback. **Original** uses the original file and depends on the player’s codecs. With FFmpeg and ffprobe installed on the app/server host, choose **Quality → 360p, 480p, 720p or 1080p** for an H.264/AAC stream. The Docker image includes these tools. The Web player checks once which formats this browser or phone decodes and remembers it, along with any file it failed to play. A file it cannot play as it is starts converted, at its own resolution: only the sound is converted when the picture plays, otherwise the picture becomes H.264. It never lowers the resolution by itself; a Member's quality limit still applies. A quality or audio change briefly reloads the stream at the current film position and preserves pause state and speed. External subtitle cues follow that position. Embedded subtitles that the selected player cannot expose still need an external player.

The frosted settings menu also contains audio, subtitles, playback speed, repeat and the queue. The grey timeline shows media actually buffered by the player. Lower qualities reduce mobile data use; their hourly estimates are approximate. Conversion keeps the original intact and writes no converted movie to disk. The web server budgets two video conversions per enabled GPU, two on the CPU and one additional stream that copies the picture and converts only the audio. When compatible slots are full, the player waits and retries automatically. Stopping releases the slot. The native player uses one private loopback stream. Full films are supported; the five-minute limit was only for the prototype.

## Video hardware on Windows and macOS

Only the computer running TorrentLinker needs FFmpeg for compatible playback. If you watch from a phone, a browser or another computer, there is nothing to configure on that device. Playing the original file uses the viewer's player. On the server, open **Media → Options → Video processing** as the owner. Check the cards TorrentLinker may use. Leave a card unchecked to reserve it for other work, or leave all unchecked for CPU only (the default). For SDR video the server uses an allowed card with a free slot, then the CPU. HDR tone mapping and rotated video stay on the CPU. If hardware startup fails, the server retries before sending video. A device in this list has been detected; actual codec support depends on its driver and the source.

**Windows desktop app.** In PowerShell, run `ffmpeg -version` and `ffprobe -version`. If either command is missing, install a Windows FFmpeg build that includes both programs, add its `bin` folder to your user `PATH`, then reopen PowerShell and TorrentLinker. A native installation uses the Windows graphics driver directly. [FFmpeg downloads](https://ffmpeg.org/download.html)

To check the encoder separately, use the command for your card while it is idle. Each test generates one second of video and writes no file. An exit code of zero (`$LASTEXITCODE` in PowerShell) verifies that this FFmpeg can encode H.264 through that driver. Movie decoding and TorrentLinker's choice of encoder are separate checks. [NVIDIA FFmpeg guide](https://docs.nvidia.com/video-technologies/video-codec-sdk/13.1/ffmpeg-with-nvidia-gpu/index.html) · [AMD FFmpeg guide](https://github.com/GPUOpen-LibrariesAndSDKs/AMF/wiki/FFmpeg-and-AMF-HW-Acceleration)

```powershell
# NVIDIA GeForce
ffmpeg -v error -f lavfi -i testsrc2=size=1280x720:rate=24 -t 1 -c:v h264_nvenc -f null -
# AMD Radeon
ffmpeg -v error -f lavfi -i testsrc2=size=1280x720:rate=24 -t 1 -c:v h264_amf -f null -
```

**Mac desktop app.** On Intel and Apple silicon Macs, the native video interface is VideoToolbox. In Terminal, check `ffmpeg -version` and `ffprobe -version`. With a VideoToolbox-enabled build, the following command checks hardware H.264 encoding on this Mac. The `-allow_sw 0` option disables software fallback during this test. If the check fails, compatible playback can still use the CPU. [Apple VideoToolbox](https://developer.apple.com/documentation/videotoolbox) · [FFmpeg downloads](https://ffmpeg.org/download.html)

```sh
ffmpeg -v error -f lavfi -i testsrc2=size=1280x720:rate=24 -t 1 -c:v h264_videotoolbox -allow_sw 0 -f null -
```

Running the server in a container? Follow the [Docker Desktop GPU instructions](web-docker.md#gpu-access-for-streaming).

## Browse and control the library

Beta.52 and earlier have an **Options → Anime** view. *From the next version after beta.52*, there is no separate Anime view: Films and Series hold everything, and two chips at the top of each, **Anime** and **OAV**, narrow the list, its rows and the "On the tracker" row (**Anime on the tracker**, **OAV on the tracker**). **Anime** means Japanese animation: a video is anime when its c411 description says so; without one, when it sits in a folder named Anime or Manga. Western animation (The Simpsons) stays in Series, reachable by the Animation genre. A tracker series is anime by the same rule, using the Library's copy or TMDb's and c411's details; c411's category decides only when none of them is known. The Anime permission now hides anime from a Member who lacks it, wherever it would appear. Episode names like `Session 01`, `e01` or `OAV 2` are understood, and each OAV opens on its own episodes.

*From the next version after beta.52*, a series page shows its seasons as buttons up to six seasons, and above that as a dropdown ("Season 29 · 8/24 watched") with previous and next arrows. The **…** menu next to it marks the whole season as watched or unwatched (each Member or Viewer marks their own). **Show OAV** (with the OAV count) adds the series' OAVs to the timeline, badged **OAV**: an OAV follows the last season that began in or before its year, or the last season when a year is unknown, in OAV order.

With **Show XXX content** enabled in Settings, **XXX** becomes available under **Options**. It shows only media from Library Folders of the XXX kind, which never appear in the other tabs, in Continue watching or in the Assistant's media tools. Without the setting, that media stays hidden.

Media has a compact bar with **Home**, **Films**, **Series**, **Resume**, search and Media Center. **Options** groups Music, ratings, Assistant, pre-rolls, the target client and filters. The two-colour TorrentLinker wordmark appears here only in enlarged view; otherwise it remains in the sidebar.

**Cinematic home** is the default video interface, with a featured title, continue-watching row and posters. The menu stays visible above the pinned title while the rows scroll, and choosing another poster fades the new title in; the wheel over a row scrolls that row sideways. Choose **Focus** for a large selected-title view with a compact selection strip, or **Horizon**, inspired by Kodi's Aeon Nox: the selected title's artwork fills the screen behind frosted panels with its file flags (resolution, HDR, codec, audio), and the chosen poster grows. **Horizon view** in Settings picks its screen: **Home** (the title over one category of posters: pick the category from its title, the wheel moves the selection, and the chosen poster lifts in a soft light; **See all** opens the Wall's grid), **Showcase** (one title with a carousel the wheel moves through) or **Wall** (a dense poster wall; a poster shows its title in the band above, double-click opens its details); Media's **Options** switches it too, next to the layout. Horizon stays dark whatever the theme. Media layout saved as Collection by an earlier version opens Horizon's Wall. Change **Media interface** in desktop Settings or **Media layout** in the web Interface settings; the selector in Media changes the same preference. Desktop remembers it in the app settings, while each browser remembers its own choice, like its theme. Changing layouts keeps playback, the queue and chat active. Use the compact menu for layout choices and **Library options** on desktop, or **Options** on the web for folder maintenance and additional filters. Grids load more titles as you scroll. The search control opens an integrated search field. Title details include releases, episodes and explicit partial-preview actions where available. Artwork and descriptions depend on available library metadata.

Choose **Media Center mode** in Media to make the whole app fullscreen and hide its normal navigation. Video and music browsing, the player and chat stay available. Use **Return to TorrentLinker** or **Escape** to restore the normal interface. This mode is separate from player-only fullscreen. For a shared screen nobody clicks, open the address with `?mode=center` (for example `https://server/?mode=center`): after sign-in it opens Media directly in Media Center mode. The browser may refuse real fullscreen without a click; the layout then stays anyway, and only **Return to TorrentLinker**, **Escape** or leaving Media ends it.

In Media Center, use the arrows or the D-pad to move the highlighted control. Enter or A plays a local poster or opens the selected control. Escape or B goes back. During playback, Space or Start pauses and resumes, left and right skip ten seconds, and up and down adjust the volume. Press T or Y to open **Audio and subtitles**. Choose a track with the arrows and Enter or A.

If a Shared Screen restarts during playback, reopen TorrentLinker in the same browser within ten minutes of the last playback update. Media Center returns to the same Viewer and title at the last reported position, with the selected audio and subtitles. A paused title stays paused. A title that was playing resumes without the pre-roll if the browser allows autoplay. If the title has ended, the Viewer has changed, or access has expired, TorrentLinker opens normally. When the Owner listens to an audiobook on a Shared Screen, the Reading room reopens the same chapter at the saved position.

Video controls sit along the bottom of the picture: back and forward 10 seconds, play or pause, volume, timeline, time, **Audio and subtitles**, **Next**, **Fullscreen** and **×**. Moving the pointer or tapping the picture reveals them; they hide after a few seconds during playback. The selected title's full description sits in the banner beneath the picture. The eye icon changes the selected title's watched status and turns green when watched. Music keeps its compact playback bar.

Use **Fullscreen** in the player to show the film alone. Press **Escape** or **Exit fullscreen** to return, keeping playback and subtitles. In Media Center mode the window is full screen already: **Fullscreen** then fills the app, and leaving it keeps Media Center mode.

Video offers recent additions, continue watching, films and series. Select a card for its description, releases, episodes and available subtitles. Play uses TorrentLinker's own player and remembers your position. You can also change watched status. *From the next version after beta.52*, **Settings → General → Mark as watched at** (Owner only, 80 to 100 %, 95 % by default) sets the share of its length at which the player marks a video watched; lower it when credits are long. Genre, year and language filters use available metadata; an empty field means unknown. Files with a verified shared identity can share a card. Filename guesses alone do not merge films.

Music has visible **Albums**, **Artists** and **Tracks** tabs, square album covers, and track rows with available artist, album and duration metadata. Queue and playlist controls remain directly accessible. Add tracks to the playback queue, use shuffle or repeat, and save a named playlist. Albums in different folders remain separate editions even if their tags match. Music playlists and playback queues are separate from the Download Queue. The player stays alive while you browse other views or open chat.

The desktop player uses the codecs available to QtMultimedia. Its audio and subtitle selectors show available languages and track titles. Track choices survive seeking and fullscreen, and reset when another file starts. The web player uses the browser's codecs and track support. Some browsers play a file's video without its audio, and may not expose embedded audio or subtitle tracks. Use the external-player link when sound, subtitles or track switching are unavailable. Browser compatibility notes remain visible during video playback; a detected playback failure also shows an error. Normal playback requires a complete file. Missing files and unavailable mounts cannot play; unfinished downloads may qualify for the explicit preview described below. A web browser can only play files accessible to the existing TorrentLinker server through its configured storage roots. Media adds no outside-network access service.

**Chat** opens Assistant beside the player and creates or reuses a discussion in the **Media** folder. It receives the current browsing context or the current video and position, or track and queue. It avoids spoilers beyond the current video position by default. A newly created Media discussion has permission to control its attached player and save playlists or watched status. Existing discussions retain their permission settings; enable **Media playback, queues and playlists** with execute mode to allow these actions. Assistant can control playback, seeking, volume, queues, audio tracks and subtitles. For example: “Play this film in English with full French subtitles”, then “Switch to French VFF and turn subtitles off”. Starting with track preferences prepares the film paused and resumes only after the player confirms the requested choices. If several tracks match, specify the track label; a missing or unsupported track leaves the film paused with an explanation. During playback, track changes use the current player’s actual inventory and do not restart the film. The same tools are available through MCP. Browser track control remains limited to tracks its player exposes. Chat always controls the player instance attached to that discussion. Another browser tab or desktop window keeps its own player session.

Configure a model connection in Assistant settings before sending a message. You can open the panel and browse your library without a model connection.

## Browse films, series and albums on the tracker

*From the next version after beta.52*, **On the tracker** in the web app is one page for films, series and, for the Owner, music albums. Open it from the bar at the top of **Media**. The desktop application keeps the page described in the next section.

- Search a title, an actor, a director or an artist. Choosing a person shows everything they are in.
- **Browse by genre** opens a genre. Without a search, rows show what is new, most shared and well rated.
- **Filters** narrows the grid by genre, year, language, quality and rating. **Hide what I have** leaves out what your library already holds.

A film or series opens the same panel as before, with its releases. The names of its actors and director lead to their other titles. The Owner downloads an album from its card. If nothing fits, **Search every tracker in Search** passes your words to the Search page.

## Films on the tracker

The Home and Films views add a row of films only, **On the tracker**, right after your recent additions, and the Owner also gets **Better versions on the tracker**. **On the tracker** lists every film c411 seeds, one poster per film with its releases grouped, drawn from the Catalogue: **See all** opens its page of rows, **New on the tracker**, **Most shared**, then one row per genre. A grid always shows one genre: **See all** on a genre row opens it, the small line **On the tracker · Genre** switches genre, **Narrow with…** keeps films of two genres, and the sort offers new, most shared, year and title. The grid loads from the server as you scroll, with **Load more** as a fallback; searching looks at the French title, the original title and the release names. A film with no TMDb match yet shows its title on a plain poster; a background job identifies each film once (poster, synopsis, genres, runtime and Age Rating), then only new Catalogue entries. The Owner's films already in the Library carry an **In the Library** badge; films the job cannot identify, or whose year the release does not name, stay with the Owner (**Not identified**).

A film's panel shows its synopsis, genres, duration and Age Rating. As the Owner it also shows the pre-selected release (the best under your active ReleaseScore profile, a tie going to the Tracker first in your Tracker order, then to the better seeded one, with a warning when none reaches the threshold), **Download**, **Releases (N)**, which lists every release of every Tracker with **Download** and **Wrong film**, and **Fix the film**, which matches the film to another TMDb film by its link or number; both corrections are kept when the film is identified again. **Better versions on the tracker** shows films you already have with a Catalogue release scoring at least 5 points more than your file; it costs no request and is worked out daily. Releases are scored with your active ReleaseScore profile when shown, so changing the profile or the threshold in **Settings → ReleaseScore** (90 by default) changes them at once. **Download** sends a release to your Torrent Client at once, through the download queue; its category needs a Download Folder. Series, adult categories and season packs are not listed.

A Member with the Films Permission sees the same page without releases, names, sizes or sources: only identified films not already in the Library, and, under an Age Rating limit, only films rated at or under it. With the Request Permission the panel shows **Ask the owner** and the quota the pre-selected release's size would use; the owner chooses the release, and a bigger one never costs the Member more. Members asking for the same film while it is pending share one Request and its quota. A Viewer on a Shared Screen sees the page too; if its account holder allowed it, **Ask** sends the film to the holder's **My requests** (the bell → **My requests**), under **My household's asks**, where the holder accepts it into a Request or refuses it with a word.

## Request a title or follow a series

In the web app, open the bell in the top bar of **Media**, then **My requests**. Under **Ask for a title**, search TMDb for a film or series. For a series, choose the seasons you want, then select **Ask**. You can request a title before it appears in the Catalogue. The Owner configures the TMDb key, and your account permissions and age limit determine which titles appear.

On an airing series, open **Ask the owner → Follow the series**. Choose **Notify me** for a pending Request when a new season pack appears, or **Follow with automatic download** to get complete seasons after one approval. Turn on **Episodes as they air** for individual episodes. **My follows** in the bell shows the approval status and lets you stop future downloads.

Approvers open **Requests → Series follows** to approve or refuse follows. Automatic downloads split their actual size between the Members following the series. Downloads held for quota wait here. **Send anyway** charges the Members even if they exceed their quota. For a title Request, compare releases from the Catalogue and configured Indexers, check the selected release and destination, then choose **Accept**. If the local folder needs verification, TorrentLinker checks it and its free space before sending the download. Three cards at the top of **Requests** show the space available for Requests, the Library and the C411 margin, each with its gauge, the source of the measurement and its age; **Disks, folders and transfers detail** expands them. One card per Member shows the quota left (unlimited, unknown or exhausted) and the pending Requests. Under the release table, **Selection impact** shows the effect of the chosen release on the C411 margin, the space at the destination and the quota charged to each Member.

*From the next version after beta.52*, **Requests** shows one card per Member ask ("Invincible (2021) · Léa → seasons 1 to 4"), not one per season. Its detail has one **Request** line (who, when, what was asked: the whole series, some seasons or a film; "follow the rest" when the Member asked to follow; their note) and a **To download** table with one row per asked season: a tick box, the release it will use (shortened name, full name on hover), its publication date, its size and **Change**, which opens the release list. An Intégrale covering several asked seasons is one row ("Seasons 1 to 4"). A season with no pack says why: **Airing · N episodes out · last episode on…** (a series is airing when TMDb says so; without TMDb, when its last season has no full pack and episodes published in the last 21 days), **Impossible season** (more than one above the last season the Trackers know, with nothing on it) or **No pack**. Seasons you untick are left pending or refused (**Leave pending**, **Refuse**). On an airing series, **Follow the series** offers **Complete seasons** (each new full season pack becomes a pending Request), **Episodes as they air** (the episodes already out are sent now, then each new one; they count in the total and in the Member's quota; TMDb must identify the series) or **Do not follow**, set to the Member's wish. One button says exactly what it does ("Send 4 seasons · 33.8 GiB", "Send season 1 · 8 GiB + follow the series") and sends only the ticked rows; **Refuse the request** refuses the whole ask. Before, **Accept** sent every pending season of the series at once.

## Preview a video while it downloads

See the [client compatibility table](clients.md#client-compatibility) for the supported features.

For an unfinished **single-file qBittorrent sequential download**, choose **Preview downloaded portion** on the title card or featured title. It is also available in details and for unfinished episode/release choices. Other Torrent Clients do not show this action because their current adapters cannot prove the downloaded piece layout.

![Explicit preview action on a downloading video](../images/en/media-preview-action.png)

If preview reports that sequential mode is disabled, enable it in qBittorrent and retry after any hash check finishes. If the start of the file is not yet verified, let it download further. The action does not enable unsupported client features or treat missing bytes as complete.

On desktop it plays the file while it downloads, like qBittorrent's preview: it reads only verified pieces, and when playback catches up with the download it waits for the next pieces, then carries on. In the web player the byte window stays fixed until **Refresh preview**. Films and series TorrentLinker sends download in order, first and last pieces first. Turn this off under **Settings → Download Folders → Download films and series in order**. Other Torrent Clients and multi-file torrents do not have a proven preview layout yet. Files using qBittorrent's `.!qB` suffix are included. A format that needs the missing end of the file can remain unplayable until more is downloaded. Preview does not transcode or read download gaps.

## Listen to your music

*From the next version after beta.52*, **Media → Music** in the web app has a home page, a player that stays with you and full playlist management. The desktop application keeps its **Albums**, **Artists** and **Tracks** lists, with **Add to queue** and **Save playlist**.

- **Home** shows shortcuts, a **Mix** that shuffles your music, your artists, recently added albums and, once you have listened to something, what you played recently, what you play most and what you have not played for a long time.
- **My music** holds your playlists, albums, artists and tracks, with a filter and a sort.
- **On the tracker** opens [the Trackers' albums](#browse-films-series-and-albums-on-the-tracker).

![Music home page with shortcuts, artists and the player](../images/en/media-music-home.png)

The player stays at the bottom while you browse, also over films. It has shuffle, repeat, volume and the heart that adds a track to **Favourites**. Open **Queue** to reorder or remove what comes next, or to choose **Save as a playlist**. On a phone, tap the bar for the full-screen player. Music is played as it is, never converted: when the browser cannot read a format, such as WMA, choose **Open the file in another player**.

This playback queue is separate from the Download Queue.

### Make and manage playlists

In **My music → Playlists**, choose **New playlist**, or **Add to a playlist…** in the **⋯** menu of a track, an album or an artist. In a playlist:

- Drag a track by its handle to move it, or use the arrow keys. Tick several tracks to move or remove them together. **Undo** reverses the last change.
- **Suggestions from your library** adds tracks close to those already there.
- The **⋯** menu renames, duplicates or deletes the playlist. **Export (.m3u8)** saves it for another player, and **Import a file (.m3u8)…** reads one, keeping the tracks your library has.

An **Automatic playlist** fills itself with the tracks that follow your rules: genre, artist, release year or favourites. It stays up to date when music is added.

![A playlist with its tracks, their hearts and handles](../images/en/media-music-playlist.png)

Playlists, favourites and what you played belong to your account, or to the Viewer on a Shared Screen. Deleting a playlist never deletes files.

## Complete your albums

*From the next version after beta.52*, the web app can recognise your music albums, add missing covers and show missing tracks. It is off by default. As the Owner, open **Settings → Connections → Music**, tick **Complete my albums with MusicBrainz** and save. The tab counts the albums recognised, to check and not found. Folders named under **Folders to skip**, such as sample packs, are left out.

TorrentLinker looks up your own albums only, one request per second at most, so a large library takes a while. When MusicBrainz is overloaded, the tab says so and the search resumes on its own. Your files are never renamed, moved or changed.

- **To check**, in **Media → Music**, appears when an album is uncertain. Compare your files with the possible albums, then choose **This is the album**, **None of these** or **Later**. You can also search by artist, album or catalogue number.
- **Incomplete**, above the albums, keeps those with missing tracks. Their cards read "10 of 15 tracks", and the album's details show each missing track in its place. **Search for the album** opens Search with its name typed; nothing is downloaded until you choose a release. **Other edition…** sends the album back to **To check**.

![An album to check, with its possible editions and the titles side by side](../images/en/media-music-check.png)

MusicBrainz is free and needs no account. A Discogs token is optional and helps with vinyl records: create one in your Discogs account, under Settings → Developers. MusicBrainz receives the artist, album and identifiers read from your files, or the folder name when the files have no album name. Discogs receives the artist, the album or folder name and the catalogue number, only when a token is saved. This application uses Discogs' API but is not affiliated with, sponsored or endorsed by Discogs. 'Discogs' is a trademark of Zink Media, LLC.

## Pre-rolls and Studio

As the Owner, open **Media → Options → Pre-rolls** to import MP4 clips (H.264, up to 1080p and ten minutes), set each clip's age rating, and build sequences of fixed clips, random picks, trailers and pauses. Pre-rolls play before a new film or episode, never when you resume. **Studio** makes new clips from text, image, video and audio tracks, with keyframes, and exports MP4. It needs `ffmpeg` and `ffprobe` (the Docker image includes them). Exported clips and projects can be shared through the Community menu once the app is linked in **Settings → Join the community**.

## Active players

On a signed-in phone or browser, open **Media → Options → Active players**. You can also open it from **Settings → My account**. Each card names the device or Shared Screen, the Viewer and the current title. Only the account holder can open these controls.

Use the position slider or the 10-second buttons to seek. Play, pause, adjust volume, skip to the next item or stop the player from its card. The card updates as the player reports back. A stopped player disappears, as does a device that has been offline for 15 seconds.

![Two active players controlled from a phone](../images/web/web-active-players-en.png)

## Reading room

Every Owner can open **Reading room** from the sidebar, even before connecting a Torrent Client. In Settings, add a Library Folder for your ebooks and comics and choose the book content type. Open **Books** for EPUB and PDF, or **Comics** for CBZ and CBR. Choose a title to read it. When you reopen it on the same desktop or in the same browser, the reader remembers your page.

For M4B files or a book split into MP3 chapters, add a Library Folder of type **Audiobooks**. Open **Reading room → Audiobooks** and choose **Scan library** on the web or **Refresh library** on desktop. Use **Authors** to browse by author. When you return to a book you’ve started, open **Resume** on the web or **Continue** on desktop. Select the book to continue from its saved chapter and time.

![Audiobooks shelf showing the saved time and chapter for Voyage](../images/en/reading-room-audio.png)

## Keep or retire watched films and seasons

The Owner can connect a media server under **Settings → Connections → Media servers**. Test the connection and check which users TorrentLinker can see. Map the server’s library path to the folder that contains the same files in TorrentLinker.

In **Files → Cleanup**, choose a library and the accounts that must have watched a film or season. Set the minimum age, its starting point and the grace period. Review the listed items before that period ends. Choose **Keep** to exempt an item. A matching item that is still seeding waits for the configured sharing time or ratio. Items sent to the trash can be restored in **Files**.
