import unittest

from spsheet_get import formula


class FormulaParserTest(unittest.TestCase):
    def test_incomplete_expression_is_not_grouped(self):
        self.assertTrue(formula.dependencies("=SUM(A1+)")["unparsed"])
        self.assertNotEqual(formula.normalize_formula("=SUM(A1+)", 1, 1), formula.normalize_formula("=SUM(A1+)", 2, 1))
        self.assertFalse(formula.dependencies('=IF(A1<>"",A1,0)')["unparsed"])
        self.assertFalse(formula.dependencies("=IFERROR('Data#REF! X'!A1,#VALUE!)")["unparsed"])

    def test_relative_and_absolute_references(self):
        self.assertEqual(
            formula.normalize_formula("=SUM(A1,$B2,C$3,$D$4)", 2, 3),
            "=SUM(R[-1]C[-2],R[0]C2,R3C[0],R4C4)",
        )

    def test_ranges_and_open_ranges(self):
        self.assertEqual(
            formula.normalize_formula("=SUM(A:A,$A:$B,3:3,$3:$4)", 5, 4),
            "=SUM(C[-3]:C[-3],C1:C2,R[-2]:R[-2],R3:R4)",
        )
        self.assertEqual(
            formula.normalize_formula("=SUM(A1:B)", 2, 3),
            formula.normalize_formula("=SUM(A2:B)", 3, 3),
        )

    def test_strings_and_quoted_sheet_names(self):
        source = '=IF(A2="x""y",\'集計 表\'!$B3+SUM(C$4,$D$5),"Sheet1!A1")'
        result = formula.normalize_formula(source, 2, 3)
        self.assertIn("'集計 表'!R[1]C2", result)
        self.assertIn('"x""y"', result)
        self.assertIn('"Sheet1!A1"', result)
        self.assertEqual(formula.dependencies("='O''Brien'!A1")['sheets'], ["O'Brien"])

    def test_sheet_names_japanese_and_named_ranges(self):
        deps = formula.dependencies("=合格者!A1+売上合計+LET(rate,0.1,rate*B2)")
        self.assertEqual(deps["sheets"], ["合格者"])
        self.assertFalse(deps["unparsed"])
        normalized = formula.normalize_formula("=売上合計+LET(rate,0.1,rate*B2)", 2, 2)
        self.assertIn("売上合計", normalized)
        self.assertIn("LET", normalized)
        self.assertIn("R[0]C[0]", normalized)

    def test_functions_and_numeric_literals_are_not_references(self):
        deps = formula.dependencies("=ARRAYFORMULA(IF(A1>1E10,LOG10(B2),0.25))")
        self.assertEqual(deps["sheets"], [])
        self.assertFalse(deps["unparsed"])
        self.assertEqual(
            formula.normalize_formula("=ARRAYFORMULA(IF(A1>1E10,LOG10(B2),0.25))", 1, 1),
            "=ARRAYFORMULA(IF(R[0]C[0]>1E10,LOG10(R[1]C[1]),0.25))",
        )

    def test_error_literals_are_not_sheet_names(self):
        formula_text = "=IFERROR(Sheet1!A1,#REF!)+#VALUE!+#DIV/0!+#N/A+#NAME?+#NUM!+#NULL!+#ERROR!+#LOADING..."
        deps = formula.dependencies(formula_text)
        self.assertEqual(deps["sheets"], ["Sheet1"])
        self.assertFalse(deps["unparsed"])
        self.assertEqual(formula.dependencies("='#VALUE'!A1")["sheets"], ["#VALUE"])
        self.assertEqual(formula.dependencies("='#VALUE! archive'!A1")["sheets"], ["#VALUE! archive"])
        unknown = formula.dependencies("=IFERROR(A1,#SPILL!)+Sheet2!B3")
        self.assertEqual(unknown["sheets"], ["Sheet2"])
        self.assertTrue(unknown["unparsed"])

    def test_unknown_or_malformed_syntax_is_unparsed_and_not_groupable(self):
        a = formula.normalize_formula("=A1+#SPILL!", 2, 2)
        b = formula.normalize_formula("=A1+#SPILL!", 3, 2)
        self.assertNotEqual(a, b)
        self.assertTrue(a.startswith("UNPARSED@R2C2:"))
        dep = formula.dependencies("=IF(A1,\"unterminated)")
        self.assertTrue(dep["unparsed"])
        self.assertIn("unbalanced_double_quote", dep["parse_warnings"])
        self.assertNotIn("unterminated", str(dep))
        bracketed = formula.normalize_formula("=External[Book]A1", 2, 2)
        self.assertTrue(bracketed.startswith("UNPARSED@R2C2:"))

    def test_importrange_and_dynamic_functions_keep_contract(self):
        sid = "abcdefghijklmnopqrstuvwxyz1234"
        deps = formula.dependencies(f'=IMPORTRANGE("{sid}","Data!A1:B2")+INDIRECT(C1)+OFFSET(D1,0,0)')
        self.assertEqual(deps["imports"], [{"spreadsheet_id": sid, "resolved": True}])
        self.assertTrue(deps["dynamic"])
        self.assertEqual(deps["dynamic_references"], ["INDIRECT", "OFFSET"])
        self.assertEqual(deps["unresolved_importrange_count"], 0)
        self.assertFalse(deps["unparsed"])


if __name__ == "__main__":
    unittest.main()


