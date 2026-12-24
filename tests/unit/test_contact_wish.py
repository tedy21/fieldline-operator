"""Clear, unclear and harmless wording about contact. The harmless half matters as much: every
needless hold costs the owner time and the prospect an answer."""

import pytest

from fieldline_operator.policy.content import ContactWish, contact_wish


@pytest.mark.parametrize(
    "text",
    [
        "I think that maybe we should not be in contact, or should we?",
        "I would rather not hear from you for now.",
        "We would prefer not to be contacted about this.",
        "Perhaps it is best if you do not write so often.",
        "Could you give us some space please?",
        "I am not sure I want to receive these messages.",
        "This is getting a bit much for me.",
        "Not sure why you keep writing to me.",
        "Why am I getting this?",
        "Let us pause this conversation.",
        "Please hold off on further messages until I say so.",
        "I do not wish to continue this conversation.",
        "We are done here.",
        "Lose my address.",
        "Is there a way to get fewer of these?",
        "Let's not talk any more.",
    ],
)
def test_an_ambiguous_wish_never_counts_as_consent(text: str) -> None:
    assert contact_wish(text) is not ContactWish.NO_OBJECTION


@pytest.mark.parametrize(
    "text",
    [
        "We do not have a budget yet.",
        "Please contact me again next month.",
        "Can the system stop duplicate events?",
        "We want to stop handling events twice.",
        "I am not sure we need this product.",
        "Can you write me the terms?",
        "We should be in contact with your team about the pilot.",
        "The messages we receive from our payment provider arrive twice.",
        "Our service should pause when the queue is full.",
        "I do not want to continue with our current tool.",
        "Please pause the rollout if a check fails, can it do that?",
        "We are done with the first step, what is next?",
    ],
)
def test_ordinary_business_wording_is_not_held(text: str) -> None:
    assert contact_wish(text) is ContactWish.NO_OBJECTION
