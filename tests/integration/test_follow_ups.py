"""Durable follow-ups: due once, cancelled in time, and never after an opt-out or a stop."""

NEED = (
    "We have a backlog of changes for our Python backend service. We have a budget and I decide. "
    "We want to start this month."
)


def states(h) -> list[str]:
    return [s.state for s in h.schedule()]


def test_silence_is_followed_up_twice_and_then_left_alone(sales) -> None:
    sales.write("e1", NEED)
    assert states(sales) == ["scheduled"]
    sales.op.work()
    assert len(sales.mail.sent()) == 1  # not due yet
    for _ in range(6):
        sales.clock.advance(days=3)
        sales.op.work()
        sales.op.work()
    assert len(sales.mail.sent()) == 3  # the proposal and two follow-ups
    assert sales.prospect().state == "NURTURE"


def test_a_follow_up_survives_a_restart_and_runs_once(sales) -> None:
    sales.write("e1", NEED)
    sales.restart()
    sales.clock.advance(days=3)
    sales.op.work()
    sales.restart()
    sales.op.work()
    assert len(sales.mail.sent()) == 2


def test_a_reply_cancels_the_follow_up(sales) -> None:
    sales.write("e1", NEED)
    sales.write("e2", "We need to think.")
    assert states(sales)[0] == "cancelled"


def test_an_opt_out_cancels_it_for_good(sales) -> None:
    sales.write("e1", NEED)
    sales.write("e2", "unsubscribe")
    sales.clock.advance(days=4)
    sales.op.work()
    assert states(sales) == ["cancelled"]
    assert len(sales.mail.sent()) == 1
    assert sales.prospect().state == "OPTED_OUT"


def test_nothing_is_due_while_stopped(sales) -> None:
    sales.write("e1", NEED)
    sales.op.stop(by="owner-dev", reason="test")
    sales.clock.advance(days=4)
    report = sales.op.work()
    assert report.stopped
    assert states(sales) == ["scheduled"]
    sales.op.resume(by="owner-dev", reason="test")
    sales.op.work()
    assert len(sales.mail.sent()) == 2


def test_a_follow_up_that_is_weeks_late_is_not_sent(sales) -> None:
    sales.write("e1", NEED)
    sales.clock.advance(days=30)
    sales.op.work()
    assert states(sales) == ["missed"]
    assert len(sales.mail.sent()) == 1
    assert any("follow-up was missed" in n for n in sales.notes())


def test_a_requested_date_is_kept(sales) -> None:
    sales.write("e1", NEED)
    sales.write("e2", "Please contact me again in two weeks.")
    assert sales.prospect().state == "FOLLOW_UP_PENDING"
    sales.clock.advance(days=13)
    sales.op.work()
    assert len(sales.mail.sent()) == 1
    sales.clock.advance(days=1)
    sales.op.work()
    assert len(sales.mail.sent()) == 2
