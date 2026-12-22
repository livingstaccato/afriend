"""`afriend export`'s `reported_models` keeps unknown apart from none
(review r015 B2 c-0004): a friend with any executed row that predates the
field is unknown (null), not "named none" ([]) and not a partial list."""

from afriend.reviewexport import _friend

OLD = {"round": 1, "status": "ok"}
NONE = {"round": 2, "status": "ok", "reported_model": None, "reported_model_unavailable": "x"}
NAMED = {
    "round": 2,
    "status": "ok",
    "reported_model": {"models": ["gpt-6-astra"], "source": "stdout: model", "mixed": False},
}
SKIPPED = {"round": 3, "status": "skipped: token budget: provider fake"}


def _models(*rows):
    return _friend("codex · ops", "codex", "ops", {}, list(rows))["reported_models"]


def test_an_old_row_beside_an_explicit_none_is_unknown():
    assert _models(OLD, NONE) is None


def test_an_old_row_beside_a_named_model_is_unknown_not_partial():
    assert _models(OLD, NAMED) is None


def test_every_row_recorded_gives_the_names_or_an_empty_list():
    assert _models(NAMED) == ["gpt-6-astra"]
    assert _models(NONE) == []


def test_a_round_the_friend_was_skipped_in_is_not_an_unknown():
    assert _models(NAMED, SKIPPED) == ["gpt-6-astra"]
    assert _models(NONE, SKIPPED) == []
    assert _models(SKIPPED) is None
