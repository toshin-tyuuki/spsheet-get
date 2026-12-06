import copy
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from spsheet_get import compact, show
from test_review_output import real_structure_output


def run_show(document, *argv, raw=None):
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "x.json"
        path.write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = show.main([str(path), *argv])
    return code, out.getvalue(), err.getvalue()


class OverviewTest(unittest.TestCase):
    def test_overview_is_added_after_the_title_and_counts_what_the_sheet_holds(self):
        spreadsheet = compact.to_v2(real_structure_output())["spreadsheets"][0]
        keys = list(spreadsheet)
        self.assertEqual(keys[keys.index("title") + 1], "overview")
        first, second = spreadsheet["overview"]
        self.assertEqual((first["sheet"], first["rows"], first["cols"]), ("名簿", 3, 3))
        self.assertEqual((first["formula_groups"], first["formula_cells"], first["error_cells"]), (3, 4, 0))
        self.assertEqual(first["refers_to"], ["評価_山田"])
        self.assertEqual(first["imports"], 1)
        self.assertEqual(second["formula_cells"], 1)
        self.assertNotIn("refers_to", second)

    def test_flags_for_dynamic_and_unparsed_cells(self):
        item = compact.overview_item({"name": "S", "dynamic_references": ["A1", "A2"], "formula_analysis_issues": [{"cell": "B1"}]})
        self.assertEqual((item["dynamic_cells"], item["unparsed_cells"]), (2, 1))


class ShowCommandTest(unittest.TestCase):
    def setUp(self):
        self.document = real_structure_output()

    def test_without_a_sheet_it_prints_a_short_overview(self):
        code, out, err = run_show(self.document)
        self.assertEqual((code, err), (0, ""))
        self.assertIn("シート 2 枚", out)
        self.assertIn("名簿", out)
        self.assertIn("--sheet", out)
        self.assertNotIn("サンプル太郎", out)  # no formula text in the overview

    def test_a_sheet_is_printed_as_readable_text(self):
        code, out, err = run_show(self.document, "--sheet", "名簿")
        self.assertEqual((code, err), (0, ""))
        for expected in ("# 名簿（3行×3列）", "## 数式（3 種類，4 セル）", 'A1:A2 ×2  =IF(A2="サンプル太郎","要面談","")',
                         "## 参照先", "'評価_山田'  ← B2", "## 入力規則", "ONE_OF_LIST", '"合格" | "不合格"', "## 条件付き書式", "TEXT_EQ"):
            self.assertIn(expected, out)
        self.assertNotIn("VLOOKUP", out)  # the other sheet is not included

    def test_errors_show_the_omission_summary(self):
        document = copy.deepcopy(self.document)
        ranges = [f"G{row}" for row in range(1, 120, 2)]
        document["spreadsheets"][0]["sheets"][1]["errors"] = [{"type": "N_A", "count": len(ranges), "ranges": ranges}]
        _, out, _ = run_show(document, "--sheet", "評価_山田")
        self.assertIn("N_A 60 セル", out)
        self.assertIn("省略", out)
        self.assertIn('"G": 60', out)

    def test_json_output_for_a_sheet_is_valid_json_per_sheet(self):
        code, out, _ = run_show(self.document, "--sheet", "評価_山田", "--json")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["name"], "評価_山田")

    def test_several_sheets_as_json_form_one_valid_array(self):
        code, out, _ = run_show(self.document, "--sheet", "名簿", "--sheet", "評価_山田", "--json")
        self.assertEqual(code, 0)
        self.assertEqual([sheet["name"] for sheet in json.loads(out)], ["名簿", "評価_山田"])

    def test_unknown_sheet_and_non_default_files_are_refused(self):
        code, out, err = run_show(self.document, "--sheet", "山田の秘密")
        self.assertEqual((code, out), (2, ""))
        self.assertNotIn("山田の秘密", err)
        with_headers = copy.deepcopy(self.document)
        with_headers["spreadsheets"][0]["headers"] = [{"sheet": "名簿", "cell": "A1", "value": "氏名"}]
        code, out, err = run_show(with_headers)
        self.assertEqual((code, out), (1, ""))
        self.assertIn("既定出力ではない", err)
        self.assertNotIn("氏名", err)

    def test_unknown_sheet_keys_are_not_dropped_from_the_text(self):
        document = copy.deepcopy(self.document)
        document["spreadsheets"][0]["sheets"][0]["comments"] = ["メモ"]
        code, _, _ = run_show(document)
        self.assertEqual(code, 1)  # an unknown field makes the file non-default, so it is not shown at all


if __name__ == "__main__":
    unittest.main()
