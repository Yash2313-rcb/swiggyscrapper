import unittest

from swiggy_test import item_matches, matching_pattern


class SearchMatchingTests(unittest.TestCase):
    def test_phrase_matches_when_followed_by_combo_details(self):
        self.assertTrue(
            item_matches(
                "Gujrati Thali+Royal Rose Sooji Halwa (Veg Thali)",
                "Gujrati Thali",
                None,
            )
        )

    def test_phrase_does_not_match_inside_another_word(self):
        self.assertFalse(item_matches("Pancake", "cake", None))

    def test_custom_regex_overrides_normal_item_matching(self):
        pattern = matching_pattern("Pizza", r"thin\s*crust")
        self.assertTrue(item_matches("Thin Crust Margherita", "Pizza", pattern))
        self.assertFalse(item_matches("Pizza Margherita", "Pizza", pattern))


if __name__ == "__main__":
    unittest.main()
