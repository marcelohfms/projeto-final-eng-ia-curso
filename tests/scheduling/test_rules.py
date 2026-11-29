import random
from datetime import date

import pytest

from app.scheduling.rules import (
    busy_intervals,
    day_slots,
    free_slots,
    is_valid_slot,
    pick_slots,
)
from tests.fakes import (
    MONDAY,
    at,
    event,
)


def test_day_slots_business_hours_in_one_hour_blocks():
    assert [s.hour for s in day_slots(MONDAY)] == list(range(9, 18))
    assert day_slots(date(2026, 12, 5)) == []  # sábado
    assert day_slots(date(2026, 12, 6)) == []  # domingo


@pytest.mark.parametrize(
    ("slot", "valid"),
    [
        (at(MONDAY, 9), True),
        (at(MONDAY, 17), True),
        (at(MONDAY, 18), False),
        (at(MONDAY, 8), False),
        (at(MONDAY, 10).replace(minute=30), False),
        (at(date(2026, 12, 5), 10), False),
    ],
)
def test_is_valid_slot(slot, valid):
    assert is_valid_slot(slot) is valid


def test_free_slots_respects_busy_and_lead_time():
    now = at(MONDAY, 9).replace(minute=30)
    busy = busy_intervals([event("a", at(MONDAY, 12))])
    hours = [s.hour for s in free_slots([MONDAY], busy, now)]
    assert hours == [11, 13, 14, 15, 16, 17]  # 10h fica a menos de 1h de agora; 12h ocupado


def test_busy_intervals_ignores_free_cancelled_and_self():
    events = [
        event("free", at(MONDAY, 9), transparency="transparent"),
        event("cancelled", at(MONDAY, 10), status="cancelled"),
        event("self", at(MONDAY, 11)),
        event("busy", at(MONDAY, 12)),
    ]
    assert busy_intervals(events, ignore_event_id="self") == [(at(MONDAY, 12), at(MONDAY, 13))]


def test_pick_slots_with_shift():
    free = day_slots(MONDAY)
    rng = random.Random(1)
    assert all(s.hour < 12 for s in pick_slots(free, "manha", rng))
    assert len(pick_slots(free, "manha", rng)) == 3
    assert all(s.hour >= 12 for s in pick_slots(free, "tarde", rng))
    assert len(pick_slots(free, "tarde", rng)) == 3


def test_pick_slots_without_preference_splits_2_1_or_1_2():
    free = day_slots(MONDAY)
    splits = set()
    for seed in range(50):
        chosen = pick_slots(free, None, random.Random(seed))
        assert len(chosen) == 3 and chosen == sorted(chosen)
        splits.add(sum(s.hour < 12 for s in chosen))
    assert splits == {1, 2}  # 1 ou 2 de manhã; as duas combinações aparecem


def test_pick_slots_fills_from_other_shift_when_one_is_short():
    free = [at(MONDAY, 9)] + [at(MONDAY, h) for h in range(12, 18)]  # só 1 horário de manhã
    for seed in range(20):
        chosen = pick_slots(free, None, random.Random(seed))
        assert len(chosen) == 3
        assert sum(s.hour < 12 for s in chosen) == 1


def test_pick_slots_returns_less_when_not_enough():
    assert pick_slots([at(MONDAY, 10)], "manha", random.Random(0)) == [at(MONDAY, 10)]
    assert pick_slots([at(MONDAY, 10)], "tarde", random.Random(0)) == []
