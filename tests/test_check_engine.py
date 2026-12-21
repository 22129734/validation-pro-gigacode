import unittest

from core.check_engine import Rule, demonstration_rules, run_checks
from core.models import CheckStatus, Exception as CaseException, Manifest, SourceFile


class CheckEngineTests(unittest.TestCase):
    def test_demo_rules_keep_exceptions_in_review(self):
        source = SourceFile("case", "a.txt", "a" * 64, "text/plain")
        issue = CaseException("case", "REVIEW", "a.txt", "needs review", source_ids=(source.id,))
        results = run_checks(Manifest("case", "test/1", source_files=(source,), exceptions=(issue,)), demonstration_rules())
        statuses = {item["rule_id"]: item["status"] for item in results}
        self.assertEqual(statuses["source-files-present"], "PASS")
        self.assertEqual(statuses["exceptions-reviewed"], "REVIEW")
        self.assertEqual(statuses["assets-known"], "NOT_APPLICABLE")

    def test_rule_errors_become_unknown(self):
        rule = Rule("broken", "1", lambda manifest: True, lambda manifest: 99)
        result = run_checks(Manifest("case", "test/1"), (rule,))[0]
        self.assertEqual(result["status"], CheckStatus.UNKNOWN.value)


if __name__ == "__main__":
    unittest.main()
