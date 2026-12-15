"""Tamper checks at both ends of the queue."""

from unittest import TestCase

from sweep_home.protocol import (
    build_result,
    oss,
    sample_result,
    sample_task,
    validate_result,
    validate_task,
)


class PacketTests(TestCase):
    def test_valid_packet_and_unverified_result(self):
        task = sample_task()
        result = sample_result()
        validate_task(task)
        validate_result(task, result)
        self.assertEqual(
            oss.check_diff(task, result["proposal"]["unified_diff"])["status"], "matches_snapshot"
        )
        self.assertEqual(result["validation_status"], "not_run")
        self.assertEqual(result["proposal"]["validation_commands"], [])

    def test_content_and_issue_metadata_are_bound(self):
        task = sample_task()
        for change in (
            {"base_sha": "1" * 40},
            {"repository": "other/project"},
            {"objective": "unrelated"},
            {"provider_url": "https://example.org"},
            {"files": []},
            {"schema_version": True},
        ):
            with self.assertRaises(ValueError):
                validate_task({**task, **change})
        task["files"][0]["content"] += "more"
        task["id"] = oss.task_id(task)
        with self.assertRaises(ValueError):
            validate_task(task)

    def test_untrusted_claims_and_extra_fields_are_rejected(self):
        task = sample_task()
        result = sample_result()
        for key, value in (
            ("task_id", "a" * 24),
            ("base_sha", "b" * 40),
            ("validation_status", "passed"),
            ("new", True),
        ):
            with self.assertRaises(ValueError):
                validate_result(task, {**result, key: value})
        for key, value in (
            ("validation_commands", ["anything"]),
            ("score", 1),
            ("unified_diff", result["proposal"]["unified_diff"].replace("-    return", "-    yield")),
        ):
            with self.assertRaises(ValueError):
                validate_result(task, {**result, "proposal": {**result["proposal"], key: value}})

    def test_replacement_must_be_unique_and_in_scope(self):
        edit = {
            "path": "pages.py",
            "before": "items",
            "after": "count",
            "summary": "Use count",
            "risks": [],
        }
        for change in (
            {},
            {"before": "absent"},
            {"path": "../pages.py"},
            {"path": "missing.py"},
            {"after": "\x00"},
        ):
            with self.assertRaises(ValueError):
                build_result(sample_task(), {**edit, **change})

    def test_disabled_repositories_and_overlong_tasks_stop_locally(self):
        for change in (
            {"license": "NOASSERTION"},
            {"hints": ["has_pull_requests: false"]},
            {"objective": "a" * 131073},
        ):
            task = {**sample_task(), **change}
            task["id"] = oss.task_id(task)
            with self.assertRaises(ValueError):
                validate_task(task)
