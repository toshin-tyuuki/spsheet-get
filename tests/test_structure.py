import argparse
import io
import json
import sys
from unittest import mock
import unittest

from spsheet_get import structure as s
from spsheet_get import formula


class FakeHTTP:
    def __init__(self):
        self.calls = []

    def fetch_sheet_metadata(self, spreadsheet_id, params):
        self.calls.append(params)
        fields = params["fields"]
        if fields == s.META_FIELDS:
            return {"properties": {"title": "対象"}, "sheets": [{"properties": {"sheetId": 1, "title": "明細", "gridProperties": {"rowCount": 2, "columnCount": 2}}, "conditionalFormats": []}]}
        if fields == s.GRID_FIELDS:
            return {"sheets": [{"data": [{"rowData": [
                {"values": [{"userEnteredValue": {"formulaValue": "=B1+1"}, "effectiveValue": {"errorValue": {"type": "REF"}}}, {"dataValidation": {"condition": {"values": [{"userEnteredValue": "非公開"}]}}}]},
                {"values": [{"userEnteredValue": {"formulaValue": "=B2+1"}}, {"effectiveValue": {"errorValue": {"type": "N_A"}}}]},
            ]}]}]}
        if fields == s.HEADER_FIELDS:
            return {"sheets": [{"properties": {"title": "明細"}, "data": [{"startRow": 1, "rowData": [{"values": [{"effectiveValue": {"stringValue": "見出し"}}]}]}]}]}
        raise AssertionError(fields)


class StructureTest(unittest.TestCase):
    def test_formula_only_fields_and_grouping(self):
        http = FakeHTTP()
        client = type("Client", (), {"http_client": http})()
        args = argparse.Namespace(chunk_rows=500, include_setting_values=False, header=[])
        result, _ = s.inspect_one(client, "abcdefghijklmnopqrstuv", args)
        group = result["sheets"][0]["formulas"][0]
        self.assertEqual(group["count"], 2)
        self.assertEqual(group["ranges"], ["A1:A2"])
        self.assertNotIn("非公開", str(result))
        self.assertTrue(all("formattedValue" not in c["fields"] for c in http.calls))
        self.assertIn("effectiveValue(errorValue(type))", http.calls[1]["fields"])
        self.assertNotIn("message", http.calls[1]["fields"])
        self.assertNotIn("numberValue", http.calls[1]["fields"])
        self.assertNotIn("stringValue", http.calls[1]["fields"])
        self.assertEqual(result["sheets"][0]["errors"], [{"type": "N_A", "count": 1, "ranges": ["B2"]}, {"type": "REF", "count": 1, "ranges": ["A1"]}])
        self.assertIn("userEnteredValue(formulaValue)", http.calls[1]["fields"])

    def test_open_ended_ranges_and_import_url(self):
        self.assertEqual(formula.normalize_formula("=SUM(A1:B)", 2, 3), formula.normalize_formula("=SUM(A2:B)", 3, 3))
        url = "https://docs.google.com/spreadsheets/d/abcdefghijklmnopqrstuvwxyz1234?x=1"
        self.assertEqual(formula.dependencies(f'=IMPORTRANGE("{url}","A1")')["imports"][0]["spreadsheet_id"], "abcdefghijklmnopqrstuvwxyz1234")
        self.assertEqual(formula.normalize_formula('=IF(A1="B2",LOG10(B1),0)', 1, 1), '=IF(R[0]C[0]="B2",LOG10(R[0]C[1]),0)')

    def test_explicit_formula_header(self):
        http = FakeHTTP()
        client = type("Client", (), {"http_client": http})()
        args = argparse.Namespace(chunk_rows=500, include_setting_values=False, header=["'明細'!A2:A2"])
        result, _ = s.inspect_one(client, "abcdefghijklmnopqrstuv", args)
        self.assertEqual(result["headers"], [{"sheet": "明細", "cell": "A2", "value": "見出し"}])
        self.assertIn("effectiveValue(stringValue)", http.calls[-1]["fields"])
        self.assertTrue(all("effectiveValue(stringValue)" not in call["fields"] for call in http.calls[:-1]))

    def test_broken_reference_not_sheet(self):
        self.assertEqual(formula.dependencies('=IFERROR(Sheet1!A1,#REF!)')["sheets"], ["Sheet1"])
        self.assertEqual(formula.dependencies("='#REF'!A1")["sheets"], ["#REF"])

    def test_main_writes_utf8_when_console_is_cp932(self):
        raw = io.BytesIO()
        output = io.TextIOWrapper(raw, encoding="cp932", write_through=True)
        client = type("Client", (), {"http_client": FakeHTTP()})()
        with mock.patch.object(sys, "stdout", output), mock.patch.object(sys, "argv", ["structure", "abcdefghijklmnopqrstuv"]), mock.patch.object(s.gspread, "service_account", return_value=client):
            s.main()
        self.assertEqual(json.loads(raw.getvalue().decode("utf-8"))["spreadsheets"][0]["title"], "対象")

    def test_unparsed_formula_is_reported(self):
        sheet = {}
        with mock.patch.object(s, "dependencies", return_value={"sheets": [], "imports": [], "dynamic": False, "unparsed": True, "parse_warnings": ["unsupported_reference_syntax"]}):
            s.formula_groups(sheet, [(1, 1, "=X")])
        self.assertEqual(sheet["formula_analysis_issues"], [{"cell": "A1", "unparsed": True, "warnings": ["unsupported_reference_syntax"]}])

    def test_id_mask(self):
        sid = "abcdefghijklmnopqrstuv"
        result = {"spreadsheets": [{"spreadsheet_id": sid, "formula": '=IMPORTRANGE("https://docs.google.com/spreadsheets/d/' + sid + '","X!A1")'}], "unfollowed_import_ids": []}
        masked = str(s.mask_ids(result))
        self.assertNotIn(sid, masked)
        self.assertIn("<spreadsheet-1>", masked)

    def test_distinct_validation_rules_stay_distinct_after_masking(self):
        http = FakeHTTP()
        original = http.fetch_sheet_metadata
        def fetch(spreadsheet_id, params):
            result = original(spreadsheet_id, params)
            if params["fields"] == s.GRID_FIELDS:
                result["sheets"][0]["data"][0]["rowData"][1]["values"].append(
                    {"dataValidation": {"condition": {"values": [{"userEnteredValue": "別の値"}]}}})
            return result
        http.fetch_sheet_metadata = fetch
        client = type("Client", (), {"http_client": http})()
        args = argparse.Namespace(chunk_rows=500, include_setting_values=False, header=[])
        result, _ = s.inspect_one(client, "abcdefghijklmnopqrstuv", args)
        self.assertEqual(len(result["sheets"][0]["data_validations"]), 2)
        self.assertNotIn("別の値", str(result))

    def test_settings_formula_references_are_traversed(self):
        rules = {"booleanRule": {"condition": {"values": [{"userEnteredValue": "=Sheet2!A1"}, {"userEnteredValue": "private"}]}}}
        self.assertEqual(list(s.setting_formulas(rules)), ["=Sheet2!A1"])


if __name__ == "__main__":
    unittest.main()
