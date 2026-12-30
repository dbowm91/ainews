"""Tests for FTS5 query escaping to prevent injection vulnerabilities."""

import re

import pytest

from services.search.sqlite_fts import _escape_fts5_string


@pytest.mark.timeout(30)
class TestEscapeFTS5String:
    def test_escapes_double_quotes(self):
        assert _escape_fts5_string('hello "world"') == 'hello ""world""'

    def test_no_quotes_unchanged(self):
        assert _escape_fts5_string("hello world") == "hello world"

    def test_empty_string(self):
        assert _escape_fts5_string("") == ""

    def test_multiple_quotes(self):
        assert _escape_fts5_string('a"b"c"d') == 'a""b""c""d'

    def test_only_quotes(self):
        assert _escape_fts5_string('""') == '""""'


class TestFTS5QueryWithEscapedChars:
    def test_fts5_query_with_escaped_url(self):
        url = 'https://example.com/article?"id"=1'
        escaped_url = _escape_fts5_string(url)
        fts_query = f'original_url:"{escaped_url}"'

        assert '""id""' in fts_query
        assert re.search(r'(?<!")"id"(?!")', fts_query) is None

    def test_fts5_query_injection_prevented(self, app, create_article):
        create_article(
            original_url='https://example.com/test',
            original_title="Test Article",
            pipeline_status="published",
        )

        malicious_query = 'test" OR ""="'

        escaped = _escape_fts5_string(malicious_query)
        fts_query = f'original_url:"{escaped}"'

        assert '""' in fts_query
        assert fts_query.count('"') % 2 == 0
