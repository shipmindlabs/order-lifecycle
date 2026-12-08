"""Failure modes: what a table, a policy and a machine refuse, and how they say it."""

import pytest

from order_lifecycle import (
    CHANGED_MIND,
    CUSTOMER,
    DAMAGED,
    DUPLICATE,
    NO_REASONS,
    OUT_OF_STOCK,
    SUPPORT,
    WAREHOUSE,
    CancellationPath,
    CancellationPolicy,
    CancellationReason,
    CannotCancel,
    Condition,
    ConditionNotMet,
    IllegalTransition,
    Machine,
    ReasonNotAccepted,
    RoleNotPermitted,
    State,
    Transition,
    TransitionTable,
    Trigger,
    UnknownName,
    flag,
)

NEW = State("new")
PAID = State("paid")
SHIPPED = State("shipped")
RETURNED = State("returned")
CANCELLED = State("cancelled", terminal=True)

PAY = Trigger("pay")
SHIP = Trigger("ship")
CANCEL = Trigger("cancel")
REJECT = Trigger("reject")
WRITE_OFF = Trigger("write off")

PAYMENT_CONFIRMED = flag(
    "payment_confirmed",
    name="payment confirmed",
    requires="the payment must be confirmed",
)


def test_two_rows_may_not_leave_one_state_on_one_trigger():
    with pytest.raises(ValueError) as refusal:
        TransitionTable((Transition(NEW, PAID, PAY), Transition(NEW, CANCELLED, PAY)))

    assert "duplicate transition" in str(refusal.value)


def test_nothing_may_be_declared_to_leave_a_terminal_state():
    with pytest.raises(ValueError) as refusal:
        Transition(CANCELLED, NEW, PAY)

    assert "terminal" in str(refusal.value)


def test_an_empty_table_declares_no_vocabulary():
    table = TransitionTable()

    assert len(table) == 0
    assert table.states == ()
    assert table.triggers == ()
    assert table.roles == frozenset()
    assert table.conditions == ()
    assert table.find(NEW, PAY) is None

    with pytest.raises(UnknownName) as refusal:
        table.state("new")

    assert refusal.value.known == ()
    assert refusal.value.field == ""
    assert str(refusal.value) == "unknown state 'new': the table declares no state"


def test_an_empty_table_has_nothing_to_get_wrong():
    audit = TransitionTable().audit(NEW)

    assert audit.ok
    assert audit.reachable == (NEW,)
    assert audit.unreachable == ()
    assert audit.dead_ends == ()


def test_a_cycle_is_walked_once():
    table = TransitionTable(
        (
            Transition(NEW, PAID, PAY),
            Transition(PAID, NEW, Trigger("amend")),
            Transition(PAID, PAID, Trigger("top up")),
        )
    )

    assert table.reachable(NEW) == (NEW, PAID)
    assert table.dead_ends() == ()
    assert table.audit(NEW).ok


def test_a_terminal_state_says_it_is_the_end():
    table = TransitionTable((Transition(NEW, CANCELLED, CANCEL, roles=CUSTOMER),))
    machine = Machine(table, CANCELLED)

    assert machine.allowed(role=CUSTOMER) == ()
    assert machine.can(CANCEL, role=CUSTOMER) is False

    with pytest.raises(IllegalTransition) as refusal:
        machine.apply(CANCEL, role=CUSTOMER)

    assert refusal.value.allowed == ()
    assert refusal.value.others == ()
    assert refusal.value.requirements == ()
    assert refusal.value.actor == "customer"
    assert "'cancelled' is a terminal state" in str(refusal.value)


def test_a_state_no_row_leaves_names_no_actor():
    table = TransitionTable((Transition(NEW, PAID, PAY, roles=CUSTOMER),))

    with pytest.raises(IllegalTransition) as refusal:
        Machine(table, PAID).apply(PAY)

    assert refusal.value.actor == "anyone"
    assert "nothing leaves 'paid'" in str(refusal.value)


def test_the_offer_names_what_the_other_rows_still_need():
    table = TransitionTable(
        (
            Transition(
                PAID, SHIPPED, SHIP, roles=WAREHOUSE, conditions=PAYMENT_CONFIRMED
            ),
            Transition(PAID, CANCELLED, CANCEL, roles={CUSTOMER, SUPPORT}),
        )
    )
    machine = Machine(table, PAID)

    with pytest.raises(IllegalTransition) as refusal:
        machine.apply(PAY, role=WAREHOUSE, context={})

    assert refusal.value.allowed == ()
    assert [row.trigger for row in refusal.value.others] == [SHIP, CANCEL]
    assert refusal.value.requirements == (
        "ship needs payment confirmed",
        "cancel needs customer or support",
    )
    assert "nothing here for warehouse" in str(refusal.value)

    with pytest.raises(IllegalTransition) as ready:
        machine.apply(PAY, role=WAREHOUSE, context={"payment_confirmed": True})

    assert [row.trigger for row in ready.value.allowed] == [SHIP]
    assert ready.value.requirements == ("cancel needs customer or support",)
    assert "for warehouse: ship" in str(ready.value)


def test_a_guarded_row_refuses_a_caller_without_a_role():
    row = Transition(PAID, SHIPPED, SHIP, roles=WAREHOUSE)

    with pytest.raises(RoleNotPermitted) as refusal:
        Machine(TransitionTable((row,)), PAID).apply(SHIP)

    assert refusal.value.role is None
    assert refusal.value.required_roles == frozenset({WAREHOUSE})
    assert "no role was supplied" in str(refusal.value)


def test_a_conditional_row_refuses_an_absent_context_before_any_predicate_runs():
    seen = []

    def in_stock(order):
        seen.append(order)
        return order["units"] > 0

    row = Transition(
        PAID,
        SHIPPED,
        SHIP,
        roles=WAREHOUSE,
        conditions=(
            PAYMENT_CONFIRMED,
            Condition("in stock", in_stock, "every line item must be in stock"),
        ),
    )
    machine = Machine(TransitionTable((row,)), PAID)

    assert machine.can(SHIP, role=WAREHOUSE) is False
    assert machine.allowed(role=WAREHOUSE) == ()

    with pytest.raises(ConditionNotMet) as refusal:
        machine.apply(SHIP, role=WAREHOUSE)

    assert refusal.value.unmet == row.conditions
    assert [result.detail for result in refusal.value.failures] == [
        "the payment must be confirmed",
        "every line item must be in stock",
    ]
    assert seen == []


def test_a_state_no_path_leaves_cannot_be_cancelled():
    policy = CancellationPolicy(
        (CancellationPath(PAID, CANCELLED, CANCEL, roles=CUSTOMER),)
    )
    table = policy.extend(TransitionTable((Transition(NEW, PAID, PAY, roles=CUSTOMER),)))

    assert policy.actors(NEW) == frozenset()

    with pytest.raises(CannotCancel) as refusal:
        policy.cancel(Machine(table, NEW), role=CUSTOMER)

    assert refusal.value.actors == frozenset()
    assert "no cancellation path leaves 'new'" in str(refusal.value)

    with pytest.raises(CannotCancel) as anonymous:
        policy.cancel(Machine(table, PAID))

    assert "a caller without a role cannot cancel" in str(anonymous.value)
    assert "here only customer may cancel" in str(anonymous.value)


def test_an_actor_with_two_ways_out_takes_the_first_unless_told_otherwise():
    policy = CancellationPolicy(
        (
            CancellationPath(
                PAID, CANCELLED, CANCEL, roles=SUPPORT, reasons=CHANGED_MIND
            ),
            CancellationPath(
                PAID, CANCELLED, REJECT, roles=SUPPORT, reasons=OUT_OF_STOCK
            ),
        )
    )

    assert policy.resolve(PAID, role=SUPPORT).trigger == CANCEL
    assert policy.resolve(PAID, role=SUPPORT, trigger=REJECT).trigger == REJECT

    with pytest.raises(CannotCancel):
        policy.resolve(PAID, role=SUPPORT, trigger=WRITE_OFF)


def test_a_path_may_not_collide_with_a_forward_row():
    core = TransitionTable((Transition(PAID, SHIPPED, SHIP, roles=WAREHOUSE),))
    policy = CancellationPolicy(
        (CancellationPath(PAID, CANCELLED, SHIP, roles=WAREHOUSE),)
    )

    with pytest.raises(ValueError) as refusal:
        policy.extend(core)

    assert "duplicate transition" in str(refusal.value)


def test_a_path_with_reasons_takes_only_those_and_matches_them_by_code():
    path = CancellationPath(
        PAID, CANCELLED, CANCEL, roles=CUSTOMER, reasons=(CHANGED_MIND, DUPLICATE)
    )

    assert path.codes == ("changed_mind", "duplicate")
    assert path.accept(" duplicate ") == DUPLICATE.sentence
    assert path.accept(CancellationReason("duplicate", "typed twice")) == (
        DUPLICATE.sentence
    )
    assert path.accepts(OUT_OF_STOCK) is False
    assert path.find("nonsense") is None
    assert path.find(None) is None

    with pytest.raises(ReasonNotAccepted) as missing:
        path.accept(None)

    assert missing.value.accepted == (CHANGED_MIND, DUPLICATE)
    assert "requires one of: changed_mind, duplicate" in str(missing.value)
    assert "no reason was given" in str(missing.value)

    with pytest.raises(ReasonNotAccepted) as wrong:
        path.accept("out_of_stock")

    assert "reason 'out_of_stock' is not one of them" in str(wrong.value)


def test_a_path_without_reasons_records_whatever_the_caller_wrote():
    path = CancellationPath(RETURNED, CANCELLED, WRITE_OFF, roles=WAREHOUSE)

    assert path.reasons == NO_REASONS
    assert path.accepts(None) is True
    assert path.accept() == ""
    assert path.accept("unsellable") == "unsellable"
    assert path.accept(DAMAGED) == DAMAGED.sentence
    assert path.outcome == "nothing follows"
    assert str(path) == "returned --write off--> cancelled [warehouse]"


def test_an_open_path_cancels_without_a_role():
    policy = CancellationPolicy((CancellationPath(NEW, CANCELLED, CANCEL),))
    table = policy.extend(TransitionTable((Transition(NEW, PAID, PAY, roles=CUSTOMER),)))

    machine = policy.cancel(Machine(table, NEW), reason="placed by mistake")

    assert machine.state == CANCELLED
    assert machine.history.last.actor == "anyone"
    assert machine.history.last.reason == "placed by mistake"


def test_a_follow_up_becomes_the_after_phase_of_the_row():
    def stop_picking(move):
        return None

    def refund(move):
        return None

    path = CancellationPath(
        PAID, CANCELLED, CANCEL, roles=CUSTOMER, before=stop_picking, follow_up=refund
    )
    row = path.transition

    assert [hook.name for hook in row.before] == ["stop picking"]
    assert [hook.name for hook in row.after] == ["refund"]
    assert row.roles == frozenset({CUSTOMER})
    assert path.outcome == "refund"
    assert str(path) == "paid --cancel--> cancelled [customer] -> refund"


def test_a_policy_reads_as_the_offer_it_makes():
    policy = CancellationPolicy(
        (
            CancellationPath(
                NEW,
                CANCELLED,
                CANCEL,
                roles=CUSTOMER,
                reasons=(CHANGED_MIND, DUPLICATE),
            ),
            CancellationPath(
                PAID,
                CANCELLED,
                REJECT,
                roles=WAREHOUSE,
                reasons=(DUPLICATE, OUT_OF_STOCK),
            ),
        )
    )

    assert len(policy) == 2
    assert [path.trigger for path in policy] == [CANCEL, REJECT]
    assert policy.reasons == (CHANGED_MIND, DUPLICATE, OUT_OF_STOCK)
    assert str(policy) == "\n".join(
        (
            "new --cancel--> cancelled [customer] (changed_mind, duplicate)",
            "paid --reject--> cancelled [warehouse] (duplicate, out_of_stock)",
        )
    )
