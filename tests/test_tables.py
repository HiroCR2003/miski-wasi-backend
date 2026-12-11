import unittest
from secrets import token_urlsafe

from app.services.tables import (
    MAIN_ZONE, QR_TOKEN_PATTERN, canonical_zone, code_key, distinct_zones, normalize_code, order_in_zone, range_codes,
    split_codes, table_name_key,
)


class TableRulesTest(unittest.TestCase):
    def test_legacy_zones_keep_their_location(self):
        self.assertEqual(canonical_zone("Mesas"), MAIN_ZONE)
        self.assertEqual(canonical_zone("Especiales"), MAIN_ZONE)
        self.assertEqual(canonical_zone("salón a"), "Zona A")
        self.assertEqual(canonical_zone("Terraza"), "Terraza")

    def test_assignments_deduplicate_old_and_current_zone_names(self):
        self.assertEqual(
            distinct_zones(["Especiales", "Mesas", "  Salón A ", "Zona A", "Terraza", ""]),
            [MAIN_ZONE, "Zona A", "Terraza"],
        )

    def test_positions_keep_legacy_special_tables_after_numbered_tables(self):
        rows = [
            {"zone": "Especiales", "code": "COOLER", "sortOrder": 1},
            {"zone": "Mesas", "code": "10", "sortOrder": 2},
            {"zone": "Mesas", "code": "2", "sortOrder": 2},
        ]
        self.assertEqual([row["code"] for row in sorted(rows, key=order_in_zone)], ["2", "10", "COOLER"])

    def test_name_key_ignores_spacing_case_and_unicode_composition(self):
        self.assertEqual(table_name_key("  Sala   Cafe\u0301 "), table_name_key("SALA CAFÉ"))
        self.assertNotEqual(table_name_key("Peña"), table_name_key("Pena"))
        self.assertIsNone(table_name_key(" "))

    def test_normalize_code_keeps_display_case_and_trims(self):
        self.assertEqual(normalize_code("  Tv1  "), "Tv1")
        self.assertEqual(normalize_code("123456789012"), "123456789012")
        self.assertEqual(code_key(" TV1 "), code_key("tv1"))
        self.assertEqual(code_key("Ñ1"), code_key("ñ1"))

    def test_reject_empty_or_overlong_code(self):
        for value in ("", "   ", "1234567890123"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                normalize_code(value)

    def test_generate_inclusive_range(self):
        self.assertEqual(range_codes(" A ", 2, 4), ["A2", "A3", "A4"])
        self.assertEqual(range_codes("", 7, 7), ["7"])
        self.assertEqual(len(range_codes("M", 2, 51)), 50)

    def test_reject_invalid_ranges_and_overlong_generated_codes(self):
        for args in (("A", 0, 3), ("A", 4, 3), ("A", 2, 52), ("X" * 11, 9, 10)):
            with self.subTest(args=args), self.assertRaises(ValueError):
                range_codes(*args)

    def test_skip_existing_and_repeated_codes_case_insensitively(self):
        existing = {"a2", "tv1"}
        available, skipped = split_codes(["A1", "A2", "A3", "a1", "TV1"], existing)
        self.assertEqual(available, ["A1", "A3"])
        self.assertEqual(skipped, ["A2", "a1", "TV1"])
        self.assertEqual(existing, {"a2", "tv1"})

    def test_only_url_safe_token_format_is_accepted(self):
        self.assertIsNotNone(QR_TOKEN_PATTERN.fullmatch(token_urlsafe(16)))
        for value in ("A" * 21, "A" * 23, "A" * 21 + "/", "A" * 22 + "\n"):
            with self.subTest(value=value):
                self.assertIsNone(QR_TOKEN_PATTERN.fullmatch(value))


if __name__ == "__main__":
    unittest.main()
