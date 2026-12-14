"""L3 checks the actual namespace and inode of each episode in the library."""

from tests.release_episode_files import episode_links


def test_a_copy_or_an_episode_linked_into_the_wrong_root_is_not_organised(tmp_path):
    download = tmp_path / "complete" / "Example"
    kids, main = tmp_path / "Kids TV", tmp_path / "TV"
    for folder in (download, kids, main):
        folder.mkdir(parents=True)
    file = download / "episode.mkv"
    file.write_bytes(b"synthetic film")
    (kids / file.name).write_bytes(file.read_bytes())
    wrong = main / file.name
    wrong.hardlink_to(file)
    releases = {"kids": {"name": "Example", "files": [file.name]}}
    assert not episode_links(tmp_path, releases, {"kids": kids}, (main, kids))
    (kids / file.name).unlink()
    right = kids / "organised episode.mkv"
    right.hardlink_to(file)
    assert not episode_links(tmp_path, releases, {"kids": kids}, (main, kids))
    wrong.unlink()
    assert episode_links(tmp_path, releases, {"kids": kids}, (main, kids)) == {"kids": [right]}
