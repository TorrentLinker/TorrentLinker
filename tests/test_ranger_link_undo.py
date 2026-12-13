import pytest

from tests.test_ranger_link_transaction import LinkedRelease, storage_device
from torrentlinker import file_move_undo
from torrentlinker.file_storage import StorageError


@pytest.mark.parametrize("classic", [True, False])
@pytest.mark.parametrize("same_disk", [True, False])
def test_restart_and_retry(tmp_path, monkeypatch, classic, same_disk):
    case = LinkedRelease(tmp_path, classic)
    storage_device(monkeypatch, case, same_disk)
    case.enqueue()
    case.completed()
    operation = case.world.tasks.snapshot()[0]["items"][0]["operation"]
    layout = case.raw.local(case.raw.state["path"])
    case.worker()
    undo = case.world.tasks.undo_operation
    with pytest.raises(StorageError, match="may not touch"):
        undo(operation, "member", lambda p: p.suffix != ".srt")
    real = file_move_undo.verify_at

    def fail_once(*args, **kw):
        monkeypatch.setattr(file_move_undo, "verify_at", real)
        raise StorageError("fixture recheck")

    monkeypatch.setattr(file_move_undo, "verify_at", fail_once)
    with pytest.raises(StorageError, match="fixture recheck") as exc:
        undo(operation, "owner")
    assert "Recovery needs attention" not in str(exc.value)
    assert case.raw.files_at(case.raw.state["path"]) == case.raw.expected
    assert case.raw.state["running"] and layout.exists()
    case.worker()
    case.world.tasks.undo_operation(operation, "owner")
    assert case.raw.state["path"] == case.raw.original and case.raw.state["running"]
    assert case.raw.files_at(case.raw.original) == case.raw.expected
    assert not layout.exists()
