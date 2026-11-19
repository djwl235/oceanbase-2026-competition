"""Course evidence search baseline: course_code filtering is the pending task."""


def search_courses(records, query, course_code=None):
    if not isinstance(query, str) or not query.strip():
        raise ValueError("query must be nonempty")
    # Baseline preserves literal keyword matching and input order.
    return [record for record in records if query.casefold() in record["text"].casefold()]
