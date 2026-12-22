import unittest
from sales import summarize_csv

class SalesTests(unittest.TestCase):
    def test_sample(self):
        self.assertEqual(summarize_csv('orders.csv'), {'Alice': '0.30', 'Bob': '2.35'})

if __name__ == '__main__':
    unittest.main()
