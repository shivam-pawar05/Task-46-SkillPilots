"""Unit tests - run:  python test_hint_library.py"""
import unittest
import hint_library as h


def rules(sql):
    return [r[0] for r in h.advise(sql)[1]]


class HintTests(unittest.TestCase):
    def test_parse_join_and_filter(self):
        info = h.parse_sql("SELECT * FROM employees e JOIN departments d ON e.department_id = d.department_id WHERE d.location_id = 1700")
        self.assertEqual([t["alias"] for t in info["tables"]], ["E", "D"])
        self.assertEqual(len(info["joins"]), 1)
        self.assertEqual(info["filters"][0]["column"], "D.LOCATION_ID")

    def test_single_table_index(self):
        self.assertEqual(rules("SELECT * FROM employees e WHERE e.employee_id = 100"), ["INDEX_SELECTIVE_FILTER"])

    def test_leading_wildcard(self):
        self.assertIn("FULL_LEADING_WILDCARD", rules("SELECT * FROM customers c WHERE c.last_name LIKE '%son'"))

    def test_function_on_column(self):
        self.assertIn("FULL_FUNCTION_ON_COLUMN", rules("SELECT * FROM employees e WHERE UPPER(e.last_name)='KING'"))

    def test_small_large_join(self):
        sql = "SELECT * FROM employees e JOIN departments d ON e.department_id=d.department_id"
        self.assertEqual(rules(sql), ["NL_SMALL_DRIVES_LARGE"])
        self.assertIn("LEADING(D) USE_NL(E)", h.advise(sql)[2])

    def test_large_large_hash(self):
        sql = "SELECT * FROM orders o, order_items i WHERE o.order_id = i.order_id"
        self.assertEqual(rules(sql), ["HASH_JOIN_LARGE"])

    def test_cartesian_warning(self):
        self.assertIn("CARTESIAN_WARNING", rules("SELECT * FROM employees e, departments d"))

    def test_existing_hint_not_duplicated(self):
        out = h.advise("SELECT /*+ INDEX(e) */ * FROM employees e WHERE e.employee_id = 1")[2]
        self.assertEqual(out.upper().count("INDEX(E)"), 1)

    def test_non_select_untouched(self):
        self.assertEqual(rules("DELETE FROM employees WHERE employee_id = 1"), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
