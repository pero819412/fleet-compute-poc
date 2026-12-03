import json
import unittest

from update_check import check_for_update, is_newer, parse_version

DUMMY_URL = "https://example.invalid/version.json"
PAGE_URL = "https://dental-ai-tools.booth.pm/"


def fetch_returning(body):
    def fetch(url):
        assert url == DUMMY_URL
        return body

    return fetch


def fetch_raising(error):
    def fetch(url):
        raise error

    return fetch


class CheckForUpdateTests(unittest.TestCase):
    def test_newer_version_returns_info(self):
        body = json.dumps({"version": "2.2.0", "url": PAGE_URL})
        result = check_for_update("2.1.0", fetch_returning(body), DUMMY_URL)
        self.assertEqual(result, {"version": "2.2.0", "url": PAGE_URL})

    def test_same_version_returns_none(self):
        body = json.dumps({"version": "2.1.0", "url": PAGE_URL})
        self.assertIsNone(check_for_update("2.1.0", fetch_returning(body), DUMMY_URL))

    def test_older_version_returns_none(self):
        body = json.dumps({"version": "2.0.0", "url": PAGE_URL})
        self.assertIsNone(check_for_update("2.1.0", fetch_returning(body), DUMMY_URL))

    def test_invalid_json_returns_none_without_exception(self):
        self.assertIsNone(check_for_update("2.1.0", fetch_returning("not json {"), DUMMY_URL))

    def test_fetch_failure_returns_none_without_exception(self):
        fetch = fetch_raising(OSError("network unreachable"))
        self.assertIsNone(check_for_update("2.1.0", fetch, DUMMY_URL))

    def test_missing_fields_return_none(self):
        self.assertIsNone(
            check_for_update("2.1.0", fetch_returning(json.dumps({"version": "9.9.9"})), DUMMY_URL)
        )
        self.assertIsNone(
            check_for_update("2.1.0", fetch_returning(json.dumps({"url": PAGE_URL})), DUMMY_URL)
        )
        self.assertIsNone(
            check_for_update("2.1.0", fetch_returning(json.dumps(["2.2.0"])), DUMMY_URL)
        )

    def test_invalid_remote_version_returns_none(self):
        body = json.dumps({"version": "abc", "url": PAGE_URL})
        self.assertIsNone(check_for_update("2.1.0", fetch_returning(body), DUMMY_URL))


class VersionComparisonTests(unittest.TestCase):
    def test_parse_version(self):
        self.assertEqual(parse_version("2.1.0"), (2, 1, 0))
        self.assertEqual(parse_version("v2.1"), (2, 1))
        self.assertIsNone(parse_version(""))
        self.assertIsNone(parse_version("2.x.0"))
        self.assertIsNone(parse_version(None))

    def test_is_newer(self):
        self.assertTrue(is_newer("2.1.1", "2.1.0"))
        self.assertTrue(is_newer("2.2", "2.1.9"))
        self.assertTrue(is_newer("3.0.0", "2.9.9"))
        self.assertFalse(is_newer("2.1.0", "2.1.0"))
        self.assertFalse(is_newer("2.1", "2.1.0"))
        self.assertFalse(is_newer("2.0.9", "2.1.0"))


if __name__ == "__main__":
    unittest.main()
