import unittest
from unittest.mock import Mock, patch

from scoop_python import _descriptors
from scoop_python._wire import Reader, word


class TimerTest(unittest.TestCase):
    def test_coarse_loop_time_cannot_expire_a_timer_or_spin(self):
        loop = Mock()
        loop.time.return_value = 10.0
        ready = Mock()
        when = _descriptors.deadline(Reader(word(1) + word(10_000)), 0)
        with patch.object(_descriptors, "time") as clock:
            # Only 10 us remain after waiting for the host to process the request.
            clock.monotonic_ns.return_value = 1_000_000_000
            _descriptors.call_at(loop, when, ready)
            first, fire = loop.call_at.call_args.args
            self.assertAlmostEqual(first, 10.00001)

            # The host ticks ahead of the monotonic deadline.
            loop.time.return_value = 10.001
            fire()
            ready.assert_not_called()
            retry, fire = loop.call_at.call_args.args
            self.assertGreaterEqual(retry, loop.time() + 0.001)
            clock.monotonic_ns.return_value = when
            fire()
            ready.assert_called_once_with()
            self.assertEqual(loop.call_at.call_count, 2)

    def test_cancel_after_early_wakeup_stops_the_new_handle(self):
        loop = Mock()
        loop.time.return_value = 10.0
        first, retry = Mock(), Mock()
        loop.call_at.side_effect = [first, retry]
        with patch.object(_descriptors, "time") as clock:
            clock.monotonic_ns.return_value = 0
            cancel = _descriptors.call_at(loop, 10_000, self.fail)
            _, fire = loop.call_at.call_args.args
            fire()
            cancel()
            retry.cancel.assert_called_once_with()
