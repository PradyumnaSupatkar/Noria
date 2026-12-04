import unittest

from noria.audio.lease import _acquire


class CrossPlatformTests(unittest.TestCase):
    def test_non_windows_is_a_no_op(self):
        self.assertIsNone(_acquire("linux"))
