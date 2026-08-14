from datetime import date

import pytest

from oncall_reminder import get_next_monday


@pytest.mark.parametrize(
    "today, expected",
    [
        (date(2026, 8, 10), date(2026, 8, 17)),  # Monday -> the following Monday
        (date(2026, 8, 11), date(2026, 8, 17)),  # Tuesday -> upcoming Monday
        (date(2026, 8, 16), date(2026, 8, 17)),  # Sunday -> next-day Monday
    ],
)
def test_get_next_monday(today, expected):
    result = get_next_monday(today)
    assert result == expected
    assert result.weekday() == 0
