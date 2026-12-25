import base64
import runpy
import sqlite3
from pathlib import Path
from unittest.mock import Mock

import pytest

from tests.test_send import release
from torrentlinker.config import Settings
from torrentlinker.domain import PathMapping
from torrentlinker.torrent_meta import read_torrent

LAUNCHER = Path(__file__).resolve().parents[1] / "deploy/wireguard/qbittorrent/open-webui.py"
pytestmark = pytest.mark.skipif(
    not LAUNCHER.exists(), reason="the qBittorrent launcher is kept outside the repository"
)


@pytest.mark.parametrize("source", ["file", "magnet", "base32"])
def test_desktop_add_uses_mapped_music_folder_only_for_catalogued_music(tmp_path, source):
    add = runpy.run_path(str(LAUNCHER))["add_argument"]
    data = release(tmp_path, "A release")
    infohash = read_torrent(data).infohash
    descriptor = tmp_path / "From Search.torrent"
    descriptor.write_bytes(data)
    argument = descriptor.as_uri()
    if source != "file":
        value = (
            base64.b32encode(bytes.fromhex(infohash)).decode() if source == "base32" else infohash
        )
        argument = f"magnet:?xt=urn:btih:{value}"

    folder = tmp_path / "music"
    folder.mkdir()
    settings = Settings()
    settings.download_folders.by_category[3010] = str(folder)
    settings.path_mappings = [PathMapping(str(folder), "/client/music")]
    catalogue = tmp_path / "catalogue.sqlite"
    client = Mock()
    client.torrents_add.return_value = "Ok."
    with sqlite3.connect(catalogue) as db:
        db.execute("CREATE TABLE catalogue (tracker TEXT, infohash TEXT, category INT)")
        db.execute("INSERT INTO catalogue VALUES ('c411', ?, 3010)", (infohash,))
    add(client, argument, settings, catalogue)
    payload = {"torrent_files": data} if source == "file" else {"urls": argument}
    client.torrents_add.assert_called_once_with(
        **payload,
        save_path="/client/music",
        use_auto_torrent_management=False,
        use_download_path=False,
    )
    folder.rmdir()
    with pytest.raises(ValueError, match="music download folder"):
        add(client, argument, settings, catalogue)
    assert client.torrents_add.call_count == 1
    with sqlite3.connect(catalogue) as db:
        db.execute("UPDATE catalogue SET category=2030")
    add(client, argument, settings, catalogue)
    client.torrents_add.assert_called_with(**payload)
