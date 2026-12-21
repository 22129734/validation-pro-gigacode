import unittest

from core.incremental import compare_manifests
from core.models import Manifest, SourceFile


def manifest(path_hashes):
    return Manifest("case", "test/1", source_files=tuple(
        SourceFile("case", path, digest, "text/plain") for path, digest in path_hashes.items()
    ))


class IncrementalTests(unittest.TestCase):
    def test_detects_added_modified_removed_and_reuses_unchanged_decisions(self):
        previous = manifest({"same.txt": "a" * 64, "old.txt": "b" * 64, "changed.txt": "c" * 64})
        current = manifest({"same.txt": "a" * 64, "changed.txt": "d" * 64, "new.txt": "e" * 64})
        result = compare_manifests(previous, current, previous_parser_version="p1", parser_version="p1", previous_rule_version="r1", rule_version="r1", decisions_manifest_id=previous.id)
        statuses = {item.path: item.status for item in result.items}
        self.assertEqual(statuses, {"changed.txt": "MODIFIED", "new.txt": "ADDED", "old.txt": "REMOVED", "same.txt": "UNCHANGED"})
        self.assertFalse(result.decisions_reusable)

    def test_algorithm_change_invalidates_unchanged_inputs(self):
        previous = manifest({"same.txt": "a" * 64})
        result = compare_manifests(previous, previous, previous_parser_version="p1", parser_version="p2", previous_rule_version="r1", rule_version="r1", decisions_manifest_id=previous.id)
        self.assertEqual(result.items[0].status, "INVALIDATED")
        self.assertFalse(result.decisions_reusable)


if __name__ == "__main__":
    unittest.main()
