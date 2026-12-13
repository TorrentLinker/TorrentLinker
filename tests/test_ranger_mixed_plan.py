"""Ranger's mixed-client preview validates the native move before either client acts."""

import pytest

from tests.test_ranger import DUNE
from tests.test_ranger_mixed import MixedRelease
from torrentlinker.domain import PathMapping
from torrentlinker.paths import MappedStorageClient, PathMapper
from torrentlinker.transmission import TransmissionApi


@pytest.fixture
def case(tmp_path):
    return MixedRelease(tmp_path)


def plan(case):
    world = case.world
    return world.board.plan(
        {
            "from": str(world.old / DUNE),
            "to": str(world.films),
            "prov": str(world.old),
            "kind": "film",
        }
    )


def assert_refused(case, reason):
    assert reason in plan(case)["error"]
    preview = case.world.board.summary([str(case.world.old)])
    assert any(reason in item["reason"] for item in preview["blocked"])
    assert case.native.state["calls"] == []


@pytest.mark.parametrize("native_first", [True, False])
def test_native_moves_regardless_of_client_order(case, native_first):
    if not native_first:
        case.clients["native"] = case.clients.pop("native")
    result = plan(case)
    primary = result["native_primary"]
    assert primary["client_id"] == "native" and primary["save_path"] == str(case.world.old)
    [follower] = result["link_clients"]
    assert follower["client_id"] == "secondary" and follower["link_root"] == str(case.links)
    assert primary["files"] == follower["files"]
    preview = case.world.board.summary([str(case.world.old)])
    assert (preview["nblocked"], preview["torrents"], preview["liens"]) == (0, 2, 3)


def test_secondary_requires_its_own_link_folder(case):
    case.world.board.link_root_of = lambda _: ""
    assert_refused(case, "Dossier de liens requis")


def test_native_must_own_all_selected_files(case):
    (case.world.old / DUNE / "unregistered.nfo").write_text("keep this")
    assert_refused(case, "own all files")


def test_an_occupied_intermediate_directory_blocks_the_move(case):
    intermediate = case.world.films / DUNE
    intermediate.mkdir()
    foreign = intermediate / "original.nfo"
    foreign.write_text("existing data")
    assert_refused(case, "would overlap")
    assert foreign.read_text() == "existing data"


def test_transmission_cannot_change_registered_parent_directories(case):
    case.native.rename_within_parent_only = TransmissionApi.rename_within_parent_only
    mapper = PathMapper([PathMapping(str(case.world.root), "/client")])
    case.clients["native"] = MappedStorageClient(case.native, mapper)
    assert_refused(case, "cannot relocate files within a torrent")


def test_two_native_clients_cannot_both_move_the_same_data(case):
    case.clients["another-native"] = case.clients["native"]
    assert_refused(case, "several clients")


@pytest.mark.parametrize("with_native_mover", [True, False])
def test_locate_only_follower_keeps_names_through_restart_and_undo(tmp_path, with_native_mover):
    from tests.test_ranger_link_transaction import LinkedRelease, Registration

    case = MixedRelease(tmp_path) if with_native_mover else LinkedRelease(tmp_path, classic=False)
    # This adapter exposes separate native-move and locate-only RPCs. A physical
    # move by the follower would remove data still owned by another registration.
    raw = case.raw
    raw.locate_existing = lambda key, path: Registration.repoint(raw, key, path)
    raw.repoint = None

    def unexpected_move(*args):
        pytest.fail("The follower tried to move shared bytes")

    raw.set_location = unexpected_move
    mapper = PathMapper([PathMapping(str(case.world.root), "/client")])
    mapped = MappedStorageClient(raw, mapper)
    if with_native_mover:
        case.clients["secondary"] = mapped
    else:
        case.client = mapped
    case.enqueue()
    case.completed()
    operation = case.world.tasks.snapshot()[0]["items"][0]["operation"]
    case.worker()
    case.world.tasks.undo_operation(operation, "owner")
    assert raw.state["running"] and raw.state["checked"] == raw.original
    assert raw.files_at(raw.original) == raw.expected
