import unittest

from calc import mean


class MeanTests(unittest.TestCase):
    def test_mixed_zero(self):
        self.assertEqual(mean([0, 2, 4]), 2)

    def test_nonzero(self):
        self.assertEqual(mean([2, 4]), 3)

    def test_all_zero(self):
        self.assertEqual(mean([0, 0]), 0)

    def test_empty(self):
        with self.assertRaises(ValueError):
            mean([])


if __name__ == '__main__':
    unittest.main()
