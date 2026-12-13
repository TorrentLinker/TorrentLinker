# Link into the library

ADR-0029 rejected a library of hardlinks beside the torrents' own tree (the TRaSH layout): every film would exist under two names, and a release replacing the film would drop the hardlink silently. Sonarr and Radarr build exactly that layout, so users who migrate (#275) arrive with it, and TorrentLinker counted their hardlinked library files as Orphans because Seeded was decided by path.

A file that shares its device and inode with a file of an Indexer torrent is now Seeded, labelled "seeded through a hard link". Ranger and Auto treat two names of one file as one file, never as two versions to trash one of.

**Link into the library** is a switch, off by default, ticked by an Import when the source had hardlinks on (ADR-0036). On the same disk, a finished download is hardlinked into its library and the torrent stays where it is. On another disk it is moved through the client (ADR-0029 rule 2), never copied, so space is never doubled. Replace, Fin du partage and the Corbeille act on every name of a pair, which answers ADR-0029's objection: a replaced film leaves no stray name behind. Moving through the client stays the default for everyone else and remains available to manage space by disk.

## Considered Options

- **Copy when the library is on another disk, as Sonarr and Radarr do**: rejected; it doubles the space, and the Owner manages space by disk.
- **Collapse every imported pair into one name**: rejected as a default; users who keep a media server pointed at the library expect the layout they had.
- **A choice per library**: rejected for now; same disk link, other disk move covers the cases raised.

## Consequences

This amends ADR-0029. Reconciliation compares inodes as well as paths. The Corbeille remembers every name of a pair it trashes and restores them together.
