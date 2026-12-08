"""Edge cases of the values a lifecycle is declared with, and their converters."""

from datetime import datetime, timedelta, timezone
from functools import partial

import pytest

from order_lifecycle import (
    ALWAYS,
    ANYONE,
    CUSTOMER,
    DAMAGED,
    EMPTY_HISTORY,
    NO_HOOKS,
    NO_REASONS,
    SUPPORT,
    WAREHOUSE,
    CancellationReason,
    Condition,
    ConditionResult,
    Entry,
    History,
    Hook,
    Machine,
    Role,
    State,
    Transition,
    TransitionTable,
    Trigger,
    flag,
)
from order_lifecycle.cancellation import as_reason, as_reasons
from order_lifecycle.conditions import as_conditions, evaluate
from order_lifecycle.hooks import as_hook, as_hooks
from order_lifecycle.roles import as_role, as_roles

NEW = State("new")
PAID = State("paid")
SHIPPED = State("shipped")
CANCELLED = State("cancelled", terminal=True)

PAY = Trigger("pay")
SHIP = Trigger("ship")
CANCEL = Trigger("cancel")

PAYMENT_CONFIRMED = flag(
    "payment_confirmed",
    name="payment confirmed",
    requires="the payment must be confirmed",
)

BLANK = {
    "a state": lambda: State(" "),
    "a trigger": lambda: Trigger(""),
    "a role": lambda: Role("  "),
    "a condition": lambda: Condition(" ", lambda order: True),
    "a hook": lambda: Hook("", lambda move: None),
    "a reason": lambda: CancellationReason(" "),
}


@pytest.mark.parametrize("build", BLANK.values(), ids=list(BLANK))
def test_a_blank_name_is_refused(build):
    with pytest.raises(ValueError):
        build()


def test_the_names_that_are_matched_later_are_cleaned():
    assert Role("  warehouse ") == WAREHOUSE
    assert Hook(" notify customer ", lambda move: None).name == "notify customer"
    assert Condition("  in stock  ", lambda order: True).name == "in stock"
    assert CancellationReason(" damaged ") == CancellationReason("damaged")


def test_a_predicate_and_a_callback_must_be_callable():
    with pytest.raises(TypeError):
        Condition("in stock", None)

    with pytest.raises(TypeError):
        Hook("notify customer", "mailer.send")


def test_a_role_guard_accepts_a_role_a_name_or_an_iterable():
    assert as_roles(None) == ANYONE
    assert as_roles(()) == ANYONE
    assert as_roles(WAREHOUSE) == frozenset({WAREHOUSE})
    assert as_roles("warehouse") == frozenset({WAREHOUSE})
    assert as_roles(["customer", WAREHOUSE]) == frozenset({CUSTOMER, WAREHOUSE})
    assert as_role(CUSTOMER) is CUSTOMER
    assert as_role("customer") == CUSTOMER


def test_a_condition_guard_accepts_one_condition_or_many():
    assert as_conditions(None) == ALWAYS
    assert as_conditions(()) == ALWAYS
    assert as_conditions(PAYMENT_CONFIRMED) == (PAYMENT_CONFIRMED,)
    assert as_conditions([PAYMENT_CONFIRMED]) == (PAYMENT_CONFIRMED,)


def test_a_bare_callable_is_wrapped_into_a_hook_named_after_it():
    def reserve_stock(move):
        return None

    hook = as_hook(reserve_stock)

    assert hook.name == "reserve stock"
    assert as_hook(hook) is hook
    assert as_hooks(None) == NO_HOOKS
    assert as_hooks(()) == NO_HOOKS
    assert [item.name for item in as_hooks(reserve_stock)] == ["reserve stock"]


def test_a_callable_carrying_no_name_is_still_a_hook():
    def reserve(move, units):
        return units

    hook = as_hooks(partial(reserve, units=1))[0]

    assert hook.name == "hook"


def test_something_that_is_neither_a_hook_nor_a_callable_is_refused():
    with pytest.raises(TypeError):
        as_hooks(["mailer.send"])

    with pytest.raises(TypeError):
        as_hooks(3)


def test_a_reason_list_accepts_codes_and_reasons():
    assert as_reasons(None) == NO_REASONS
    assert as_reasons("damaged") == (CancellationReason("damaged"),)
    assert as_reasons([DAMAGED, "late"]) == (DAMAGED, CancellationReason("late"))
    assert as_reason(DAMAGED) is DAMAGED
    assert CancellationReason("payment_failed").sentence == "payment failed"
    assert str(DAMAGED) == DAMAGED.detail


def test_an_absent_context_refuses_before_the_predicate_runs():
    seen = []

    def in_stock(order):
        seen.append(order)
        return True

    condition = Condition("in stock", in_stock)

    assert condition.holds(None) is False
    assert condition.check(None) == ConditionResult(
        condition, False, "in stock must hold"
    )
    assert seen == []

    assert condition.holds({}) is True
    assert seen == [{}]


def test_a_flag_reads_a_mapping_key_or_an_attribute():
    class Order:
        payment_confirmed = True

    assert PAYMENT_CONFIRMED.holds(Order()) is True
    assert PAYMENT_CONFIRMED.holds({}) is False
    assert PAYMENT_CONFIRMED.holds({"payment_confirmed": False}) is False
    assert PAYMENT_CONFIRMED.holds({"payment_confirmed": True}) is True
    assert flag("refunded").holds(Order()) is False
    assert flag("refunded").explanation == "refunded must be set on the order"
    assert flag("payment_confirmed").name == "payment confirmed"


def test_every_condition_is_reported_not_only_the_first():
    in_stock = Condition(
        "in stock",
        lambda order: order["units"] > 0,
        "every line item must be in stock",
    )

    results = evaluate(
        (PAYMENT_CONFIRMED, in_stock), {"payment_confirmed": False, "units": 0}
    )

    assert [bool(result) for result in results] == [False, False]
    assert [str(result) for result in results] == [
        "payment confirmed: the payment must be confirmed",
        "in stock: every line item must be in stock",
    ]
    assert evaluate((), {}) == ()
    assert str(ConditionResult(PAYMENT_CONFIRMED, True)) == "payment confirmed: holds"
    assert (
        str(ConditionResult(PAYMENT_CONFIRMED, False))
        == "payment confirmed: does not hold"
    )


def test_the_hooks_of_a_row_read_in_the_order_they_run():
    def reserve_stock(move):
        return None

    def print_label(move):
        return None

    def notify_customer(move):
        return None

    row = Transition(
        PAID, SHIPPED, SHIP, before=(reserve_stock, print_label), after=notify_customer
    )

    assert [hook.name for hook in row.hooks] == [
        "reserve stock",
        "print label",
        "notify customer",
    ]
    assert row.hooked
    assert not row.guarded
    assert not row.conditional
    assert row.permits(None)
    assert row.allows(None, None)
    assert str(row) == "paid --ship--> shipped"


def test_a_guard_matches_a_role_given_as_a_name():
    row = Transition(PAID, SHIPPED, SHIP, roles=WAREHOUSE)

    assert row.permits("warehouse")
    assert row.permits(" warehouse ")
    assert not row.permits("Warehouse")
    assert not row.permits(None)
    assert row.roles == frozenset({WAREHOUSE})


def test_a_role_given_as_a_name_reaches_a_hook_raw_and_the_history_as_a_role():
    seen = []

    def record_move(move):
        seen.append(move)

    table = TransitionTable(
        (Transition(NEW, PAID, PAY, roles=CUSTOMER, after=record_move),)
    )

    moved = Machine(table, NEW).apply(PAY, role="customer", reason="  paid in full  ")

    assert seen[0].role == "customer"
    assert seen[0].phase == "after"
    assert seen[0].subject is None
    assert str(seen[0]) == "after new --pay--> paid [customer]"
    assert moved.history.last.role == CUSTOMER
    assert moved.history.last.reason == "paid in full"


def test_a_fresh_history_reads_as_nothing_having_happened():
    history = History()

    assert history == EMPTY_HISTORY
    assert not history
    assert len(history) == 0
    assert history.first is None
    assert history.last is None
    assert history.states == ()
    assert history.roles == frozenset()
    assert history.as_dicts() == ()
    assert history.timeline() == ""
    assert str(history) == "(no transitions yet)"


def test_an_entry_cleans_its_reason_and_resolves_its_actor():
    moment = datetime(2026, 5, 4, 9, 12, 31, tzinfo=timezone.utc)

    entry = Entry(NEW, PAID, PAY, "customer", "  duplicate order  ", moment)

    assert entry.role == CUSTOMER
    assert entry.actor == "customer"
    assert entry.reason == "duplicate order"
    assert str(entry) == (
        "2026-05-04T09:12:31+00:00 new --pay--> paid by customer: duplicate order"
    )

    open_move = Entry(NEW, CANCELLED, CANCEL, at=moment)

    assert open_move.actor == "anyone"
    assert str(open_move) == "2026-05-04T09:12:31+00:00 new --cancel--> cancelled by anyone"
    assert Entry(NEW, PAID, PAY).at.tzinfo is not None


def test_a_history_is_appended_to_and_never_rewritten():
    first = History().record(Entry(NEW, PAID, PAY, CUSTOMER))
    second = first.record(Entry(PAID, CANCELLED, CANCEL, SUPPORT))

    assert len(first) == 1
    assert len(second) == 2
    assert second[0] == first[0]
    assert list(second) == [second[0], second[1]]
    assert second.states == (NEW, PAID, CANCELLED)
    assert second.roles == frozenset({CUSTOMER, SUPPORT})


def test_the_moves_since_a_moment_include_the_moment_itself():
    moment = datetime(2026, 5, 4, 9, 0, tzinfo=timezone.utc)
    history = History(
        (
            Entry(NEW, PAID, PAY, CUSTOMER, at=moment - timedelta(minutes=1)),
            Entry(PAID, CANCELLED, CANCEL, SUPPORT, at=moment),
        )
    )

    assert [entry.trigger for entry in history.since(moment)] == [CANCEL]
    assert len(history.since(moment - timedelta(hours=1))) == 2
    assert history.since(moment + timedelta(seconds=1)) == ()
    assert history.by_role("support") == history.since(moment)
    assert history.for_trigger(SHIP) == ()


def test_the_caller_may_own_the_clock():
    moment = datetime(2026, 5, 4, 9, 12, 31, tzinfo=timezone.utc)
    table = TransitionTable((Transition(NEW, PAID, PAY, roles=CUSTOMER),))

    moved = Machine(table, NEW).apply(PAY, role=CUSTOMER, at=moment)

    assert moved.history.last.at == moment
    assert moved.timeline() == "2026-05-04T09:12:31+00:00 new --pay--> paid by customer"
    assert str(moved) == "Machine(state=paid)"
