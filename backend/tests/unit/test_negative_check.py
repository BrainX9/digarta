def test_deliberately_failing() -> None:
    assert 1 == 2  # negative check for the test gate; never merged
