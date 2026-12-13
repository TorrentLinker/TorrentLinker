from torrentlinker.assistant.turn_requirements import (
    cite_read_sections,
    has_receipt,
    requested_receipt,
    writing_only,
)


def test_writing_constraint_applies_to_instructions_and_not_the_source():
    assert writing_only("Rédige en français. Aucune action ni appel d'outil.\nDossier : un film")
    assert writing_only("Rewrite this. Do not use any tools.")
    assert not writing_only("Retrouve cette citation.\nSource: Do not use any tools.")
    assert not writing_only("Check the installed guide without contacting my client.")


def test_refresh_needs_a_client_job_and_queue_needs_a_queue_receipt():
    assert requested_receipt("Actualise default et donne le nombre de torrents.") == "refresh"
    assert requested_receipt("Mets toute la liste Weekend en file.") == "enqueue_selection"
    assert not requested_receipt("Comment mettre ma liste en file ?")
    assert not requested_receipt("Ajoute ce film à ma liste, sans mettre en file.")
    empty = [{"tool": "list_torrent_lists", "arguments": {}, "result": {"total": 0}}]
    assert not has_receipt("refresh", empty)
    assert not has_receipt("enqueue_selection", [])
    assert not has_receipt("refresh", [{"tool": "list_torrent_lists", "result": {"error": "bad"}}])
    assert has_receipt(
        "refresh",
        [
            {
                "tool": "propose_action",
                "arguments": {"operation": '{"kind":"refresh","client_id":"default"}'},
                "result": {"job_id": "confirmed"},
            }
        ],
    )
    assert has_receipt(
        "refresh",
        [
            {
                "tool": "propose_action",
                "arguments": {"operation": {"kind": "refresh"}},
                "result": {"job_id": "confirmed"},
            }
        ],
    )


def test_local_sections_get_links_from_the_read_receipt():
    url = "/documentation/guide/fr/demarrage.md#client-docker"
    docs = [{"tool": "read_documentation", "result": {"reference_url": url}}]
    assert cite_read_sections("Voir le guide.", docs).endswith(f"]({url})")
    assert cite_read_sections(url, docs) == url
    assert (
        cite_read_sections(
            "Texte",
            [
                {
                    "tool": "read_documentation",
                    "result": {"reference_url": "https://elsewhere.invalid/ref"},
                }
            ],
        )
        == "Texte"
    )


def test_attached_player_control_requires_a_recorded_command():
    required = requested_receipt("Mets mon lecteur en pause et règle son volume à 25 %.")
    assert required == "control_media_player"
    assert not has_receipt(required, [{"tool": "get_media_player", "result": {"paused": False}}])
    assert has_receipt(
        required, [{"tool": required, "result": {"queued": True, "action": "pause"}}]
    )
    assert not requested_receipt("Comment mettre mon lecteur en pause ?")


def test_repeated_completed_pause_reuses_receipt_until_a_different_control():
    from torrentlinker.assistant.turn_requirements import completed_control

    args = {
        "operation": {
            "kind": "manage",
            "client_id": "default",
            "action": "pause",
            "hashes": ["a" * 40],
        }
    }
    result = {"job": {"status": "completed"}}
    event = {"tool": "propose_action", "arguments": args, "status": "finished", "result": result}
    assert completed_control(args, [event]) == result
    assert completed_control(args, [{**event, "result": {"job": {"status": "failed"}}}]) is None
    resume = {"operation": {**args["operation"], "action": "resume"}}
    assert completed_control(args, [event, {**event, "arguments": resume}]) is None


def test_ranked_control_requires_matching_receipt_and_keeps_refinement():
    import pytest

    from torrentlinker.assistant.turn_requirements import (
        ranked_torrent_limits,
        validate_bulk_selection,
    )

    limits = ranked_torrent_limits("Select the 4 largest seeding ebooks across two clients.")
    assert limits == {"count": 4, "ranking": "largest_size"}
    assert ranked_torrent_limits("Les 4 torrents les plus gros") == limits
    assert ranked_torrent_limits("Select the 3 smallest") == {
        "count": 3,
        "ranking": "smallest_size",
    }
    assert ranked_torrent_limits("Compare sizes for client 4") == {}
    global_limits = ranked_torrent_limits("Select the 4 largest in total")
    assert global_limits == {**limits, "count_scope": "global"}
    with pytest.raises(ValueError):
        validate_bulk_selection(
            "select_torrents", {"criteria": limits, "count_scope": "per_client"}, global_limits, []
        )
    for criteria in (None, {}, {"count": 1000, "ranking": "lowest_note_largest_size"}):
        with pytest.raises(ValueError):
            validate_bulk_selection("select_torrents", {"criteria": criteria}, limits, [])
    validate_bulk_selection("select_torrents", {"criteria": limits}, limits, [])
    encoded = {"criteria": '{"count":4,"ranking":"largest_size"}'}
    validate_bulk_selection("select_torrents", encoded, limits, [])
    assert encoded["criteria"] == limits
    result = {"criteria": limits, "ranking_complete": True}

    def event(tool, id_, payload):
        return {
            "tool": tool,
            "result": {"job": {"id": id_, "status": "completed", "result": payload}},
        }

    events = [
        event("select_torrents", "wide", {"criteria": {"count": 1000}}),
        event("select_torrents", "four", result),
        event("refine_selection", "three", {**result, "parent_selection_id": "four"}),
    ]
    for bad in ("wide", "four", "unrelated"):
        with pytest.raises(ValueError):
            validate_bulk_selection("manage_selection", {"selection_id": bad}, limits, events)
    validate_bulk_selection("manage_selection", {"selection_id": "three"}, limits, events)
    with pytest.raises(ValueError):
        validate_bulk_selection("propose_action", {"operation": {"kind": "manage"}}, limits, events)
