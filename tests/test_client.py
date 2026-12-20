import unittest
from unittest.mock import patch

from avs import StudioClient

JOB = "a" * 32


class ClientTests(unittest.TestCase):
    def setUp(self):
        self.clock = self.enterContext(patch("avs.client.time"))
        self.connect = self.enterContext(patch("avs.client.http.client.HTTPConnection"))
        self.response = self.connect.return_value.getresponse.return_value
        self.response.status = 200

    def test_wait_limits_socket_timeout_and_stops_at_deadline(self):
        self.clock.monotonic.side_effect = [0, 0, 0.05, 0.125]
        self.response.read.return_value = b'{"state":"running"}'
        with self.assertRaises(TimeoutError):
            StudioClient().wait(JOB, timeout=0.125)
        self.connect.assert_called_once_with("127.0.0.1", 17946, timeout=0.125)
        self.clock.sleep.assert_called_once_with(0.075)

    def test_late_result_does_not_override_deadline(self):
        self.clock.monotonic.side_effect = [0, 0, 1.1]
        self.response.read.return_value = b'{"state":"succeeded"}'
        with self.assertRaises(TimeoutError):
            StudioClient(timeout=None).wait(JOB, timeout=1)
        self.connect.assert_called_once_with("127.0.0.1", 17946, timeout=1)

    def test_wait_preserves_shorter_client_timeout(self):
        self.clock.monotonic.side_effect = [0, 0, 0.1]
        self.response.read.return_value = b'{"state":"succeeded"}'
        self.assertEqual(StudioClient(timeout=1).wait(JOB, timeout=10)["state"], "succeeded")
        self.connect.assert_called_once_with("127.0.0.1", 17946, timeout=1)
