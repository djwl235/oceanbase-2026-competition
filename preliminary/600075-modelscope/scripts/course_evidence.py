"""Read and verify course evidence from the team's actual HTTP search service."""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

MAX_RESPONSE_BYTES = 1024 * 1024
_IDENTITY = re.compile(r"[0-9a-f]{64}")


class CourseServiceError(Exception):
    """A service, transport, or citation-integrity failure."""


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, message, headers, newurl):
        return None


def _string(value: object, name: str, maximum: int) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > maximum or "\x00" in value:
        raise ValueError(f"{name} must be a nonempty string of at most {maximum} characters")
    return value


class CourseEvidenceClient:
    def __init__(self, base_url: str | None = None, *, timeout: float = 15.0) -> None:
        address = (base_url or os.environ.get("COURSE_SEARCH_URL", "http://127.0.0.1:8766")).rstrip("/")
        parsed = urlsplit(address)
        if (parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password
                or parsed.query or parsed.fragment or parsed.path not in {"", "/"}):
            raise ValueError("COURSE_SEARCH_URL must be an HTTP(S) origin without credentials or extra URL components")
        if parsed.scheme == "http" and parsed.hostname not in {"127.0.0.1", "localhost", "::1"}:
            raise ValueError("unencrypted HTTP is supported only for a local course service")
        if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or not 0 < timeout <= 120:
            raise ValueError("timeout must be in (0,120] seconds")
        self.base_url = address
        self.timeout = timeout
        self._opener = build_opener(_NoRedirect())

    def _get(self, path: str, params: dict[str, object] | None = None) -> dict[str, Any]:
        url = self.base_url + path + ("?" + urlencode(params) if params else "")
        request = Request(url, headers={"Accept": "application/json"}, method="GET")
        try:
            with self._opener.open(request, timeout=self.timeout) as response:
                raw = response.read(MAX_RESPONSE_BYTES + 1)
        except HTTPError as error:
            # The URL includes the user's query; do not echo it or arbitrary server text.
            status = error.code
            error.close()
            raise CourseServiceError(f"course service returned HTTP {status}") from None
        except (URLError, TimeoutError, OSError):
            raise CourseServiceError("course service is unavailable") from None
        if len(raw) > MAX_RESPONSE_BYTES:
            raise CourseServiceError("course service response exceeds 1 MiB")
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeError, ValueError):
            raise CourseServiceError("course service returned invalid JSON") from None
        if not isinstance(payload, dict):
            raise CourseServiceError("course service returned an invalid response object")
        return payload

    def health(self) -> dict[str, Any]:
        value = self._get("/health")
        if value.get("ok") is not True or value.get("storage") != "seekdb":
            raise CourseServiceError("course service does not report a healthy seekdb connection")
        return value

    def search(self, query: str, *, course: str | None = None, topk: int = 5) -> dict[str, Any]:
        _string(query, "query", 512)
        if len(query.split()) > 8:
            raise ValueError("query accepts at most 8 whitespace-separated terms")
        if type(topk) is not int or not 1 <= topk <= 50:
            raise ValueError("topk must be an integer in 1..50")
        params: dict[str, object] = {"q": query, "topk": topk}
        if course is not None:
            params["course"] = _string(course, "course", 128)
        result = self._get("/search", params)
        hits = result.get("items")
        if not isinstance(hits, list) or len(hits) > topk:
            raise CourseServiceError("invalid search result list")
        verified, observed = [], set()
        for hit in hits:
            if not isinstance(hit, dict):
                raise CourseServiceError("invalid search result record")
            identity = hit.get("evidence_id")
            if not isinstance(identity, str) or not _IDENTITY.fullmatch(identity) or identity in observed:
                raise CourseServiceError("invalid or duplicate evidence identity")
            if hit.get("citation") != f"course:{identity}":
                raise CourseServiceError("search citation does not match its evidence identity")
            evidence = self._get(f"/evidence/{identity}")
            for field in ("evidence_id", "doc_id", "revision", "chunk_no", "title", "course"):
                if field not in hit or evidence.get(field) != hit[field]:
                    raise CourseServiceError("evidence changed or does not match the search result")
            if (not isinstance(evidence.get("content"), str) or not isinstance(evidence.get("revision"), str)
                    or not _IDENTITY.fullmatch(evidence["revision"]) or type(evidence.get("chunk_no")) is not int
                    or evidence["chunk_no"] < 0):
                raise CourseServiceError("invalid full evidence record")
            observed.add(identity)
            verified.append({**evidence, "citation": f"course:{identity}"})
        return {"query": query, "course": course, "items": verified, "source": "seekdb-http-service"}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--service", help="HTTP(S) origin; defaults to COURSE_SEARCH_URL")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("health")
    search = sub.add_parser("search")
    search.add_argument("query")
    search.add_argument("--course")
    search.add_argument("--topk", type=int, default=5)
    args = parser.parse_args(argv)
    try:
        client = CourseEvidenceClient(args.service)
        result = client.health() if args.command == "health" else client.search(
            args.query, course=args.course, topk=args.topk
        )
    except (ValueError, CourseServiceError) as error:
        print(json.dumps({"error": str(error)}, ensure_ascii=False), file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
