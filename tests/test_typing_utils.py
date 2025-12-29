import unittest

from core.typing_utils import to_float, to_int, to_bool, NumericParseError


class TestTypingUtils(unittest.TestCase):
    def test_to_float_comma(self):
        self.assertAlmostEqual(to_float("123,45", "equity"), 123.45)

    def test_to_float_spaces(self):
        self.assertAlmostEqual(to_float("1 234.5", "equity"), 1234.5)

    def test_to_int_allows_dot_zero(self):
        self.assertEqual(to_int("10.0", "positions"), 10)

    def test_to_bool_strings(self):
        self.assertTrue(to_bool("yes", "can_trade"))
        self.assertFalse(to_bool("no", "can_trade"))

    def test_to_bool_invalid(self):
        with self.assertRaises(NumericParseError):
            to_bool("maybe", "can_trade")


if __name__ == "__main__":
    unittest.main()
