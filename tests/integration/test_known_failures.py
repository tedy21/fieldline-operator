"""Failures we know and have not fixed. Each test says what should happen. `strict` makes the suite
fail on the day one of them starts to pass, so that the documents are corrected with it."""

import pytest

from fieldline_operator.policy.content import ContactWish, contact_wish


@pytest.mark.xfail(strict=True, reason="h04: 'that' is not linked to the question it answers")
def test_a_short_yes_answers_the_question_that_was_asked(sales) -> None:
    """Found on the held-out set, so no rule was tuned to it. The wording here is our own."""
    sales.write(
        "evt-1",
        "We have many agreed changes for our Python backend service that nobody has time to ship. "
        "We want to buy help this month and I decide.",
    )
    assert "budget" in sales.mail.sent()[-1]["body"].lower()  # it asked
    sales.write("evt-2", "Yes, that was approved last week.")
    assert sales.prospect().state == "SOLUTION_PROPOSED"


@pytest.mark.parametrize(
    "text",
    [
        "Maybe skip me next time.",
        "I would like a break from these mails.",
        "You write quite a lot, don't you?",
    ],
)
@pytest.mark.xfail(strict=True, reason="a list of phrases cannot know every indirect wish")
def test_a_very_indirect_wish_is_held(text: str) -> None:
    assert contact_wish(text) is not ContactWish.NO_OBJECTION
