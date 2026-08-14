from datetime import date

from post_oncall import build_message, build_topic


def test_build_message_mentions_current_and_next():
    monday = date(2026, 8, 10)  # Ahmad's week; Hussein is next
    text = build_message(monday)

    assert "<!channel>" not in text
    assert "Week 33-2026" in text
    assert "This week: <@U0ACRNBP04R>" in text
    assert "Next week: Hussein Yassine" in text


def test_build_topic_names_current_person():
    monday = date(2026, 8, 10)
    assert build_topic(monday) == "On-call: Ahmad Abdel Sater"
