"""What leaves the app is cleaned on the server: secrets removed, paths shortened (ADR-0038)."""

import pytest

from torrentlinker.journal_clean import clean, flat, label

PASSKEY = "9f8e7d6c5b4a39281706f5e4d3c2b1a0"
APIKEY = "0a1b2c3d4e5f60718293a4b5c6d7e8f9"


def cleaned(text, **kwargs):
    return flat(clean(text, **kwargs))


def removed(text, secret, **kwargs):
    out = cleaned(text, **kwargs)
    assert secret not in out, out
    return out


def test_a_c411_announce_url_loses_its_passkey_in_the_path_or_the_query():
    for url in (
        f"https://tracker.c411.org/announce/{PASSKEY}",
        f"https://tracker.c411.org/{PASSKEY}/announce",
        f"https://tracker.c411.org/announce?passkey={PASSKEY}",
        f"https://tracker.c411.org/announce?x=1&pid={PASSKEY}&y=2",
    ):
        out = removed(f"announce failed for {url} (timeout)", PASSKEY)
        assert "«passkey retiré»" in out and "tracker.c411.org" in out and "(timeout)" in out


def test_a_torznab_api_key_goes_whatever_its_spelling():
    for text in (
        f"GET https://idx.example/api/torznab?t=search&apikey={APIKEY}&q=Mashle",
        f"GET https://idx.example/api?api_key={APIKEY}",
        f"header X-Api-Key: {APIKEY}",
        f'{{"apiKey": "{APIKEY}"}}',
    ):
        assert "«clé retirée»" in removed(text, APIKEY)
    assert cleaned("x?t=search&apikey=" + APIKEY + "&q=Mashle") == (
        "x?t=search&apikey=«clé retirée»&q=Mashle"
    )


def test_passwords_in_a_query_json_a_flag_or_quotes_go():
    for text in (
        "username=admin&password=hunter2xyz&x=1",
        'login {"username": "admin", "password": "hunter2xyz"}',
        "qbittorrent --password hunter2xyz --port 8080",
        "Login failed for admin with password 'hunter2xyz'",
        "proxy password: hunter2xyz",
    ):
        assert "«mot de passe retiré»" in removed(text, "hunter2xyz")


def test_bearer_tokens_cookies_and_session_ids_go():
    jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTYifQ.SflKxwRJSMeKKF2QT4fwpM"
    for text, secret in (
        (f"Authorization: Bearer {jwt}", jwt),
        ("sent Bearer abcDEF123456ghiJKL to the server", "abcDEF123456ghiJKL"),
        ("Cookie: SID=abcdef123456; other=1", "abcdef123456"),
        ("set tl_session=ZZZZZZ999999 for owner", "ZZZZZZ999999"),
        (f"id_token={jwt}", jwt),
        ("access_token=ghp_abcdefghijklmnop123456", "ghp_abcdefghijklmnop123456"),
    ):
        assert "«jeton retiré»" in removed(text, secret)


def test_url_credentials_email_and_known_secrets_go():
    assert "«identifiants retirés»@box" in removed("ftp://lea:pw123456@box/share", "pw123456")
    assert "«e-mail retiré»" in removed("mail lea.martin+tl@example.co.uk failed", "lea.martin")
    out = removed(
        "the server used S3cretValue99 to sign in", "S3cretValue99", secrets=["S3cretValue99"]
    )
    assert "«secret retiré»" in out
    assert (
        cleaned("tiny abc stays", secrets=["abc"]) == "tiny abc stays"
    )  # too short to be a secret


@pytest.mark.parametrize(
    "address",
    [
        "192.168.1.50",
        "10.0.0.7",
        "203.0.113.9",
        "2001:db8::1",
        "fe80::1%eth0",
        "::1",
        "2001:0db8:85a3:0000:0000:8a2e:0370:7334",
    ],
)
def test_ip_addresses_go_whatever_the_family(address):
    out = removed(f"peer {address} refused", address)
    assert "«IP retirée»" in out
    assert "peer" in out and "refused" in out


def test_ip_with_port_and_brackets_and_ipv4_mapped_leave_nothing_behind():
    assert cleaned("http://192.168.0.50:8080/api") == "http://«IP retirée»:8080/api"
    assert "«IP retirée»" in removed("connect [2001:db8::7]:443", "2001:db8::7")
    assert "10.0.0.7" not in cleaned("mapped ::ffff:10.0.0.7 ok")


def test_times_versions_and_routes_are_not_taken_for_addresses_or_paths():
    line = (
        "16:58:06 WARNING GET /api/media/items/792ed answered in 9.2 s v0.20.0 build 10.0.19045.1"
    )
    assert cleaned(line) == line
    assert cleaned("see https://host.tld/a/b/c") == "see https://host.tld/a/b/c"
    assert cleaned("Class::method failed") == "Class::method failed"


def test_windows_and_posix_paths_keep_only_their_file_name():
    release = "Doctor.Who.2005.S03.MULTI.VFI.1080p.BluRay.x265-TARDiS.mkv"
    out = removed(f"read C:\\Users\\Alex\\Videos\\Series\\{release} ok", "Alex")
    assert out == f"read «chemin raccourci»\\{release} ok"
    out = removed("scan /home/alex/Films/Mashle/S01E01.mkv done", "alex")
    assert out == "scan «chemin raccourci»/S01E01.mkv done"
    assert "«chemin raccourci»" in removed("share \\\\nas\\media\\films\\x.mkv", "nas")
    assert "«chemin raccourci»/y.nfo" in removed("open ~/Downloads/torrents/y.nfo", "Downloads")
    assert cleaned("only /data here") == "only /data here"  # a single name is no path


def test_a_removed_value_is_never_carried_by_its_segment():
    segments = clean(f"apikey={APIKEY} password=hunter2xyz admin@example.com 192.168.1.5")
    assert {s["t"] for s in segments} == {"text", "rep"}
    assert APIKEY not in repr(segments) and "hunter2xyz" not in repr(segments)
    assert all(set(s) <= {"t", "v", "key"} for s in segments)


def test_titles_stay_readable_but_flagged_and_can_be_removed():
    release = "Invincible.2021.S03.MULTi.VF2.1080p.WEB.EAC3.5.1.H265-FW"
    segments = clean(f"Release proposed: {release} for Mashle (2023)", titles=["Mashle", "Zorro"])
    titles = [s["v"] for s in segments if s["t"] == "title"]
    assert titles == [release, "Mashle (2023)"]
    assert flat(segments) == f"Release proposed: {release} for Mashle (2023)"
    assert flat(segments, no_titles=True) == "Release proposed: «titre retiré» for «titre retiré»"
    assert label("title", "en") == "«title removed»"


def test_english_markers():
    assert cleaned("apikey=" + APIKEY, language="en") == "apikey=«key removed»"
    assert flat(clean("a@b.co", language="en")) == "«e-mail removed»"


def test_a_bare_passkey_goes_but_an_info_hash_and_a_route_id_stay():
    assert "«passkey retiré»" in removed(f"my passkey is {PASSKEY}, help", PASSKEY)
    info_hash = "a" * 40
    assert cleaned(f"torrent {info_hash} added") == f"torrent {info_hash} added"
    route = f"GET /api/media/items/{PASSKEY} answered in 9.2 s"
    assert cleaned(route) == route
