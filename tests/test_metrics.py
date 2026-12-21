import json
import unittest

from core.metrics import MetricsRecorder


class MetricsTests(unittest.TestCase):
    def test_records_machine_employee_and_stage_time_without_content(self):
        now = [100.0]

        def clock():
            return now[0]

        recorder = MetricsRecorder("run-1", clock=clock)
        recorder.begin_stage("scan")
        now[0] = 103.5
        recorder.end_stage()
        recorder.record_employee_seconds(12.0)
        recorder.increment("reviewed", 2)
        now[0] = 110.0
        result = recorder.finish()
        self.assertEqual((result.machine_seconds, result.employee_seconds), (10.0, 12.0))
        self.assertEqual(result.stages[0].seconds, 3.5)
        self.assertEqual(result.counts, {"reviewed": 2})
        self.assertNotIn("document", result.to_json())
        self.assertEqual(json.loads(result.to_json())["schema_version"], 1)

    def test_rejects_unclosed_stage_and_invalid_values(self):
        recorder = MetricsRecorder("run-1", clock=lambda: 1.0)
        recorder.begin_stage("scan")
        with self.assertRaises(ValueError):
            recorder.finish()
        with self.assertRaises(ValueError):
            recorder.record_employee_seconds(-1)
        with self.assertRaises(ValueError):
            recorder.increment("", 1)


if __name__ == "__main__":
    unittest.main()
