import pytest

def test_add():
    assert 1 + 2 == 3
    assert -1 + 1 == 0
    assert -1 + -1 == -2


def test_subtract():
    assert 3 - 2 == 1
    assert 2 - 3 == -1
    assert 0 - 0 == 0


def test_multiply():
    assert 2 * 3 == 6
    assert -2 * 3 == -6
    assert -2 * -3 == 6


def test_divide():
    assert 6 / 3 == 2
    assert 6 / -3 == -2
    assert -6 / -3 == 2
