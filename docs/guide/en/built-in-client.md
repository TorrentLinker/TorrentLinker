# The built-in Torrent Client

*From beta.54*, TorrentLinker can download and share by itself, without qBittorrent or another program. Use it alone or beside your other clients.

It is included in the Docker image and in the Windows, Linux and macOS apps. On a Mac, it needs macOS 15 or later.

## Add it

1. Open **Settings → Connections → Clients** and choose **Add client**.
2. Under **Client type**, pick **TorrentLinker (built in)**. There is no address or password to enter.
3. Check the folders, then save.

![Settings of the built-in client](../images/en/built-in-client.png)

- **Use my download folders** sends each torrent to the folder of its category, or to the default folder. Untick it to send everything to a single folder.
- **Add torrents stopped** lets you start them yourself.
- The other options are folded below: files, connections, speed, queue, seeding limits, privacy. Each group shows what it is set to. **Advanced** has a search box.

Trackers see the name **TorrentLinker**. Some private trackers only accept certain clients: check their rules first.

## Open the port

Other members connect to you through the client's **Port**. While it is closed, you share less. It is picked at random when the client is set up, and you can change it.

- **At home**, open this port on your router, for TCP and UDP, towards this computer. **Open the port on the router by itself**, under **Connections**, does it if the router allows it.
- **With Docker**, publish the port too, for TCP and UDP. Replace 54321 with yours:

  ```yaml
  ports:
    - "54321:54321/tcp"
    - "54321:54321/udp"
  ```

**Test the port** checks that it is free on this machine. TorrentLinker asks no outside service: it says the port is open once a first member has connected through it.

## With a VPN or a proxy

Under **Settings → Connections → Network and VPN**, the line **Torrents of the built-in client** chooses the connection torrents take. It has to be a VPN or a SOCKS proxy; with any other kind, torrents stop. If the connection drops, they wait for it and never go out through your normal address.

Nobody can connect to you then: TorrentLinker connects to the others, and you share less. See [VPN and proxies](getting-started.md#vpn-and-proxies).

## Move your torrents to it

Your files stay where they are. Category, tags, ratio and seeding time are kept.

1. In **Torrents**, tick torrents of another client, or **All**, then choose **Transfer…**.
2. Choose the check. **Quick** looks at names, sizes and a few pieces; the rest is checked before it is sent. **Full** reads every file.
3. Choose **Move**. You can close the window: the move goes on, and resumes if TorrentLinker restarts.

![Moving torrents to the built-in client](../images/en/move-torrents.png)

Torrents move one by one. The old client forgets a torrent only once TorrentLinker is ready to share it, and never with its files. If a step fails, the torrent stays in the old client and resumes there.

Some stay where they are, and the window says why: an incomplete download, files TorrentLinker cannot find, or a missing `.torrent` file. Only qBittorrent gives its `.torrent` files; from another client, only the torrents whose `.torrent` TorrentLinker kept can move.

Start with a few torrents, and check that your tracker sees them seeding before you move the rest.

To send new downloads to the built-in client, choose **Make default** in **Settings → Connections → Clients**. Media keeps its library and your progress. An RSS subscription set to another client goes on using it.

## Close the window and keep sharing

This part is about the desktop app. While torrents are active, closing the window asks what to do: **Keep sharing** or **Quit**. Opening TorrentLinker again brings the window back.

Where your system shows it, an icon near the clock gives the speeds and lets you suspend everything, reduce the speed or quit. GNOME does not show it without an extension.

The client's settings also have **When I close the window** and **Start with the computer**, which goes on sharing without opening the window.

## Good to know

- **Missing files.** If a disk is not connected, its torrents stay stopped and nothing is downloaded again. Connect it, then resume them.
- **Damaged file.** A piece that no longer matches is never sent. The torrent stops and TorrentLinker tells you; resuming it downloads that piece.
- **Private trackers.** Their torrents never use DHT, PeX or the search on the home network.
- **Seeding limits.** There are none by default. If you set one, stay above the time your trackers ask for.
- **Remove client** only works once its list is empty: nothing else would share its torrents.
- **Stopping.** Give it time to save its list. With Docker, keep `stop_grace_period: 1m`, already in the Compose file we provide.
- **Going back to an older version.** A version before beta.54 cannot read settings that contain this client. Back them up before updating; see [Data and troubleshooting](data.md).
