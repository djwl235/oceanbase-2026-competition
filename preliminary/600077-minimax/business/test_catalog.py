import unittest

from catalog import search_courses

RECORDS = [
    {"id": "db-1", "course_code": "DB", "text": "事务 Atomic commit"},
    {"id": "net-1", "course_code": "NET", "text": "事务 across network"},
    {"id": "db-2", "course_code": "DB", "text": "literal 100%_ evidence"},
]


class CourseSearchTests(unittest.TestCase):
    def test_course_filter_uses_exact_code(self):
        self.assertEqual([row["id"] for row in search_courses(RECORDS, "事务", "DB")], ["db-1"])

    def test_course_filter_unknown_code_is_empty(self):
        self.assertEqual(search_courses(RECORDS, "事务", "UNKNOWN"), [])

    def test_without_filter_preserves_input_order(self):
        self.assertEqual([row["id"] for row in search_courses(RECORDS, "事务")], ["db-1", "net-1"])

    def test_keyword_is_literal_and_case_insensitive(self):
        self.assertEqual([row["id"] for row in search_courses(RECORDS, "%_")], ["db-2"])
        self.assertEqual([row["id"] for row in search_courses(RECORDS, "ATOMIC")], ["db-1"])

    def test_empty_query_is_rejected(self):
        with self.assertRaises(ValueError):
            search_courses(RECORDS, " ")


if __name__ == "__main__":
    unittest.main()
