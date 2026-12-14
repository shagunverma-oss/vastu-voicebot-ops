import datetime as dt

import pytest

from app.calendar.speech import is_speech_date, ordinal, speech_date, speech_date_list, to_date

D = dt.date


@pytest.mark.parametrize("n,expected", [
    (1, "1st"), (2, "2nd"), (3, "3rd"), (4, "4th"), (10, "10th"), (11, "11th"), (12, "12th"),
    (13, "13th"), (14, "14th"), (20, "20th"), (21, "21st"), (22, "22nd"), (23, "23rd"),
    (24, "24th"), (28, "28th"), (29, "29th"), (30, "30th"), (31, "31st"),
])
def test_ordinals(n, expected):
    assert ordinal(n) == expected


def test_plan_example():
    assert speech_date(D(2026, 12, 13)) == "13th December 2026"


@pytest.mark.parametrize("value", [
    D(2027, 1, 5), dt.datetime(2027, 1, 5, 14, 30), "2027-01-05", "2027-01-05 00:00:00",
    "05-01-2027", "05/01/2027", "5th January 2027", "5 January 2027", "5 Jan 2027",
    46392, 46392.0, "46392",
])
def test_input_formats(value):
    assert speech_date(value) == "5th January 2027"


def test_pandas_timestamp():
    pd = pytest.importorskip("pandas")
    assert speech_date(pd.Timestamp("2027-03-31")) == "31st March 2027"


@pytest.mark.parametrize("bad", [None, "", "not a date", 12, "2027-13-01", "31-02-2027"])
def test_rejects_bad_input(bad):
    with pytest.raises(ValueError):
        to_date(bad)


def test_month_ends():
    assert speech_date(D(2027, 2, 28)) == "28th February 2027"
    assert speech_date(D(2028, 2, 29)) == "29th February 2028"  # leap year
    assert speech_date(D(2027, 4, 30)) == "30th April 2027"
    assert speech_date(D(2027, 3, 31)) == "31st March 2027"


def test_without_year():
    assert speech_date(D(2026, 12, 22), with_year=False) == "22nd December"


def test_list_plan_example():
    assert speech_date_list([D(2026, 12, 8), D(2026, 12, 11)]) == "8th December and 11th December"


def test_list_empty_is_dash_never_blank():
    assert speech_date_list([]) == "-"


def test_list_single_and_three():
    assert speech_date_list(["2027-01-02"]) == "2nd January"
    assert speech_date_list(["2027-01-01", "2027-01-02", "2027-01-03"]) == "1st January, 2nd January and 3rd January"


def test_is_speech_date():
    assert is_speech_date("13th December 2026")
    assert not is_speech_date("2026-12-13")
    assert not is_speech_date("13 December 2026")  # missing ordinal suffix
    assert not is_speech_date("13rd December 2026")
