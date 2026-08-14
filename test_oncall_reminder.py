from datetime import date, timedelta

import pytest

from oncall_reminder import build_message, get_next_monday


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


def test_build_message_includes_week_marker_with_year():
    monday = date(2026, 8, 17)
    sunday = monday + timedelta(days=6)
    text = build_message(monday, sunday)
    assert "Week 34-2026" in text
