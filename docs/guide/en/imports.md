# Import an existing library

As the Owner, open **Settings → Connections → Imports** and select the application you are moving. Use its address as seen by TorrentLinker. In Docker, enter the service name and port if both containers share a network. For example, a Radarr service named `radarr` is usually reachable at `http://radarr:7878`.

## Sonarr, Radarr, Lidarr and Whisparr

1. Enter the source address and API key, select **Test**, then **Save connection**. Whisparr appears when adult content is enabled.
2. Select **Preview import**. Expand a library root to see the local path and the evidence used to match it. Expand the counts to see which records are ready, skipped or in conflict. **Download full report** saves the complete preview as JSON.
3. Review the quality profiles before importing. Radarr and Sonarr show the quality, cutoff and custom format rules TorrentLinker can translate. Lidarr shows the required or preferred audio format and the album types in its metadata profiles.
4. Choose when TorrentLinker should take over. **Wait until Radarr stops** is the default for Radarr, with the equivalent option for each source. You can import now and stop the old application when you are ready. Its imported follows stay on hold in the meantime. To hand over immediately, choose **Disable Radarr’s clients now** and review the list of clients before confirming.
5. Select **Import**. You can close the sheet and return to it with **See the import**. Under **Downloads in progress adopted**, **Follow** identifies an associated follow. **Auto** marks a matched download scheduled for automatic filing after takeover. A missing Usenet download means TorrentLinker could not find the job in a connected client.

After takeover, **Roll back the import** shows which records and settings TorrentLinker can undo. It keeps records you subsequently edited and lists them after rollback. Downloads already running continue, and files already moved stay in place.

![Radarr dry run in French with the ready, skipped and conflicting records and takeover controls](../images/radarr-import-preview-fr.png)

In this example, the root is still marked unverified. Expand the root to check its mapping before confirming.

### Retire Sonarr or Radarr

Back up the source configuration and database. Keep the download client running. If you chose to wait for the source to stop, disable its automatic restart, stop its service and reopen the import in TorrentLinker. Check the takeover status and the library of an imported follow. Open an adopted download in the client and verify its path still points to the same files.

Once a download arrives in the intended library, you can uninstall the old application or remove its container. Keep its configuration backup, download folders and libraries. In a shared Compose project, remove only the Sonarr or Radarr service. To switch back, review **Roll back the import** and check which source download clients need enabling before restarting the old scheduler.

## Readarr, Mylar3 and Kapowarr

![Readarr connection and offline import fields](../images/en/import-readarr.png)

Choose **Readarr** for books or **Mylar3 / Kapowarr** for comics. A connected application supplies its inventory and root folders. If it is offline, enter the library folders, one per line, or provide the configuration folder or file. The path must be accessible to TorrentLinker. Readarr reads its database, Mylar3 reads `config.ini` and Kapowarr reads `kapowarr.db`.

Select **Import**. The result lists registered folders, folders already known, paths that could not be matched and the number of books or comics found. For a live source it also shows the follows created and the reasons some entries were skipped. These folder imports finish without a rollback step.

## Seerr and Ombi

On a web server with member accounts enabled, choose **Seerr / Ombi → Import from Seerr / Ombi**. Select the source type, enter its address and API key, then select **Read**. TorrentLinker uses the key for this import. It reads no media server passwords or tokens.

Select the users to invite, check the weekly request limits and choose how long their links should last. Leave **Import pending requests** checked to bring over those requests as well. Seerr quotas become weekly limits. Ombi imports film requests and supplies no quota. After importing, copy each one-use link to its recipient. The result lists the outcome of each pending request. Running the import again picks up new records.

## Connections used after migration

- **Usenet** connects SABnzbd with its API key or NZBGet with its username and password. Test the connection, choose a send category, and map the completed-download path if the client and TorrentLinker see different paths.
- **Subtitles** on the web server sets preferred languages, provider order and automatic searches for new downloads. OpenSubtitles and Subdl require API keys. Podnapisi needs no key, and Gestdown serves series. The optional OpenSubtitles account is under **Advanced**.
- **Media servers** on the web server connects Jellyfin or Plex so cleanup rules can read watched status. Enter a Jellyfin API key or Plex token and match the server’s folders with TorrentLinker’s. **Test** shows which users the credential can read.
- **Metadata** holds the ComicVine key for comic series. With adult content enabled, it also holds StashDB and TPDB keys for adult titles.
- **Music** on the web server completes your albums with MusicBrainz and, with an optional token, Discogs. See [Complete your albums](media.md#complete-your-albums).
- **Indexers → Edit → IRC announces (optional)** configures a tracker’s announce channel. Enter the server, nick and channel, plus the invite command or key if required. The status shows whether TorrentLinker joined. An announcement prompts matching follows and RSS rules to check the release under their usual limits. If the Indexer has yet to list the release, TorrentLinker checks up to three more times while IRC remains enabled.
