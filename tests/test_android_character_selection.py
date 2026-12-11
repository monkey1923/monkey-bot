import pytest
from app.android_character_selection import CharacterSelection


def test_manage_more_than_48_characters():
    ids = [str(i) for i in range(120)]
    assert CharacterSelection().rotation_order(ids) == tuple(ids)


@pytest.mark.parametrize("target,existing,remaining", [(48, 12, 36), (120, 49, 71), (20, 80, 0), (None, 0, 0), (0, 12, 0)])
def test_creation_target(target, existing, remaining):
    assert CharacterSelection(creation_target=target).remaining_to_create(existing) == remaining


def test_lower_target_does_not_exclude_existing_characters():
    ids = [str(i) for i in range(80)]
    assert CharacterSelection(creation_target=20).rotation_order(ids) == tuple(ids)


def test_selected_characters_and_priority():
    selection = CharacterSelection(selected_ids=("a", "c"), priority_ids=("c", "b"))
    assert selection.rotation_order(["a", "b", "c", "a"]) == ("c", "a")


def test_empty_selection():
    assert CharacterSelection(selected_ids=()).rotation_order(["a"]) == ()


def test_invalid_target():
    with pytest.raises(ValueError):
        CharacterSelection(creation_target=-1)
