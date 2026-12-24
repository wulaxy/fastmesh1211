"""0.10.58: tray watchdog revives a silently-dead service."""
from fastmesh1211.control import ServiceWatchdog


def test_revives_after_consecutive_failures():
    wd = ServiceWatchdog(fail_threshold=3)
    assert wd.observe(False, 0) is False
    assert wd.observe(False, 5) is False
    assert wd.observe(False, 10) is True


def test_healthy_resets():
    wd = ServiceWatchdog(fail_threshold=3)
    wd.observe(False, 0)
    wd.observe(False, 5)
    assert wd.observe(True, 10) is False
    assert wd.observe(False, 15) is False


def test_manual_stop_never_revives():
    wd = ServiceWatchdog(fail_threshold=1)
    wd.set_expected(False)
    for t in range(0, 100, 5):
        assert wd.observe(False, t) is False


def test_backoff_between_attempts():
    wd = ServiceWatchdog(fail_threshold=1, backoffs=(30.0,))
    assert wd.observe(False, 0) is True
    assert wd.observe(False, 5) is False
    assert wd.observe(False, 31) is True


def test_gives_up_after_max_attempts():
    wd = ServiceWatchdog(fail_threshold=1, backoffs=(0.0,),
                         max_attempts=3, window=600)
    assert [wd.observe(False, t) for t in (0, 10, 20)] == [True] * 3
    assert wd.observe(False, 30) is False
    assert wd.gave_up is True
    # Manual start re-arms.
    wd.set_expected(True)
    assert wd.observe(False, 40) is True


def test_gave_up_retries_at_low_frequency():
    wd = ServiceWatchdog(fail_threshold=1, backoffs=(0.0,),
                         max_attempts=2, window=600,
                         retry_interval=300)
    assert [wd.observe(False, t) for t in (0, 10)] == [True] * 2
    assert wd.observe(False, 20) is False
    assert wd.gave_up is True
    assert wd.observe(False, 100) is False  # still cooling down
    assert wd.observe(False, 321) is True   # low-frequency retry
    assert wd.gave_up is False
