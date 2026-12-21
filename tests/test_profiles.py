import unittest

from core.profiles import get_profile, profile_coverage


class ProfileTests(unittest.TestCase):
    def test_profiles_have_explicit_fields_and_nonproduction_coverage(self):
        for profile_id in ("REAL_ESTATE", "LAND", "EQUIPMENT", "SPECIAL_VEHICLE"):
            profile = get_profile(profile_id)
            self.assertTrue(profile.fields)
            self.assertEqual(profile.coverage, "SCHEMA_ONLY")

    def test_profile_lookup_is_case_insensitive_and_unknown_is_rejected(self):
        self.assertEqual(get_profile("land").profile_id, "LAND")
        with self.assertRaises(ValueError):
            get_profile("UNKNOWN")
        self.assertEqual(len(profile_coverage()), 4)


if __name__ == "__main__":
    unittest.main()
