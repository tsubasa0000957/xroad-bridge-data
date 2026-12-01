import unittest

from scripts.investigations import fetch_bridges as target


class MunicipalityScopeWarningsTest(unittest.TestCase):
    def test_warns_about_blank_municipality_codes_for_any_city(self):
        warnings = target.municipality_scope_warnings("112348")

        self.assertEqual(len(warnings), 1)
        self.assertIn("市区町村コードが空", warnings[0])

    def test_warns_about_ward_codes_for_designated_city(self):
        warnings = target.municipality_scope_warnings("431001")

        self.assertEqual(len(warnings), 2)
        self.assertIn("政令市", warnings[1])
        self.assertIn("都道府県単位", warnings[1])

    def test_does_not_treat_ward_code_as_designated_city(self):
        warnings = target.municipality_scope_warnings("431044")

        self.assertEqual(len(warnings), 1)

    def test_designated_city_codes_have_valid_check_digits(self):
        for code in target.DESIGNATED_CITY_CODES:
            with self.subTest(code=code):
                self.assertEqual(target.validate_municipality_code(code), code)


if __name__ == "__main__":
    unittest.main()
