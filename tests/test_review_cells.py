import json
import math
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock


from spsheet_get.review_cells import (
    CellRange,
    Candidate,
    CellReview,
    approved_payload,
    candidate_details,
    candidates_from_response,
    fetch_sheet_names,
    parse_range,
    typed_value,
)


class CellReviewTest(unittest.TestCase):
    def test_parse_explicit_range_and_quote_sheet(self):
        parsed = parse_range("'A!B O''Brien'!$B$2:D4")
        self.assertEqual(parsed, CellRange("A!B O'Brien", 2, 2, 4, 4))
        self.assertEqual(parsed.a1, "'A!B O''Brien'!B2:D4")

    def test_reject_unbounded_oversized_and_reversed_ranges(self):
        for value in ("Sheet1!A:A", "Sheet1!1:2", "Sheet1!A1:B201", "Sheet1!B2:A1"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                parse_range(value)

    def test_preserve_scalar_types_and_show_source_without_formula_text(self):
        requested = parse_range("'明細'!A1:C2")
        response = {
            "sheets": [
                {
                    "properties": {"title": "明細"},
                    "data": [
                        {
                            "startRow": 0,
                            "startColumn": 0,
                            "rowData": [
                                {
                                    "values": [
                                        {
                                            "userEnteredValue": {"formulaValue": "=秘密文字列"},
                                            "effectiveValue": {"numberValue": 12.345},
                                            "formattedValue": "12.35",
                                        },
                                        {
                                            "userEnteredValue": {"numberValue": 12},
                                            "effectiveValue": {"numberValue": 12},
                                            "formattedValue": "12.0",
                                        },
                                        {
                                            "userEnteredValue": {"boolValue": True},
                                            "effectiveValue": {"boolValue": True},
                                            "formattedValue": "TRUE",
                                        },
                                    ]
                                },
                                {
                                    "values": [
                                        {
                                            "effectiveValue": {"errorValue": {"type": "REF", "message": "sensitive"}},
                                            "formattedValue": "#REF!",
                                        },
                                        {},
                                    ]
                                },
                            ],
                        }
                    ],
                }
            ]
        }
        candidates = candidates_from_response(response, requested)
        self.assertEqual([(item.value_type, item.value, item.source) for item in candidates[:3]], [
            ("number", 12.345, "formula"),
            ("number", 12, "input"),
            ("boolean", True, "input"),
        ])
        self.assertEqual(candidates[3].value_type, "error")
        self.assertFalse(candidates[3].selectable)
        self.assertEqual(candidates[0].display_value, "12.35")
        self.assertEqual(candidates[0].value, 12.345)
        self.assertEqual(candidates[4].value_type, "blank")
        self.assertNotIn("秘密文字列", str(candidates))
        self.assertNotIn("sensitive", str(candidates))

    def test_payload_keeps_types_and_contains_only_selected_values(self):
        candidates = [
            Candidate("明細", "A1", "formula", "string", "承認", "承認"),
            Candidate("明細", "B1", "input", "number", 3.5, "3.5"),
            Candidate("明細", "C1", "input", "boolean", True, "TRUE"),
        ]
        payload = approved_payload("sheet-id", candidates, [True, False, True])
        self.assertEqual(payload, {
            "spreadsheet_id": "sheet-id",
            "cells": [
                {
                    "sheet": "明細", "cell": "A1", "source": "formula",
                    "value_type": "string", "value": "承認", "display_value": "承認",
                },
                {
                    "sheet": "明細", "cell": "C1", "source": "input",
                    "value_type": "boolean", "value": True, "display_value": "TRUE",
                },
            ],
        })
        self.assertIs(type(payload["cells"][1]["value"]), bool)

    def test_non_finite_number_is_not_selectable(self):
        self.assertEqual(typed_value({"numberValue": math.inf}), ("unsupported", None))


class ReviewIdentityTest(unittest.TestCase):
    def test_save_uses_id_from_preview_when_entry_changes(self):
        first_id = "abcdefghijklmnopqrstuv"
        changed_id = "zyxwvutsrqponmlkjihgfe"
        candidate = Candidate("明細", "A1", "input", "string", "value", "value")

        class Var:
            def __init__(self, value):
                self.value = value

            def get(self):
                return self.value

            def set(self, value):
                self.value = value

        with tempfile.TemporaryDirectory() as directory:
            destination = str(Path(directory) / "approved.json")
            review = object.__new__(CellReview)
            review.root = SimpleNamespace(update_idletasks=lambda: None)
            review.spreadsheet_id = Var(first_id)
            review.a1_range = Var("A1:A1")
            review.status = Var("")
            review.candidates = []
            review.selections = []
            review.requested_ranges = []
            review.client = object()
            review.loaded_spreadsheet_id = None
            review.sheets_spreadsheet_id = first_id
            review.sheet_names = ["明細"]
            review.sheet_name = Var("明細")
            review.save_button = SimpleNamespace(configure=lambda **_kwargs: None)
            review.preview_button = SimpleNamespace(configure=lambda **_kwargs: None)
            review.clear_candidates = lambda: setattr(review, "candidates", [])
            review.render_candidates = lambda _start=0: None
            with mock.patch("spsheet_get.review_cells.fetch_candidates", return_value=[candidate]):
                review.preview()

            review.spreadsheet_id.set(changed_id)
            review.selections = [Var(True)]
            with mock.patch("spsheet_get.review_cells.filedialog.asksaveasfilename", return_value=destination):
                review.save()

            self.assertEqual(json.loads(Path(destination).read_text(encoding="utf-8"))["spreadsheet_id"], first_id)

if __name__ == "__main__":
    unittest.main()








class SheetListTest(unittest.TestCase):
    def test_fetch_sheet_names_requests_titles_only(self):
        response = {"sheets": [
            {"properties": {"title": "入力"}},
            {"properties": {"title": "集計"}},
        ]}
        client = SimpleNamespace(http_client=SimpleNamespace(fetch_sheet_metadata=mock.Mock(return_value=response)))
        self.assertEqual(fetch_sheet_names(client, "sheet-id"), ["入力", "集計"])
        client.http_client.fetch_sheet_metadata.assert_called_once_with(
            "sheet-id", params={"fields": "sheets(properties(title))"}
        )


class ReviewDetailTest(unittest.TestCase):
    def test_full_display_and_saved_values_are_available_in_scroll_text(self):
        display = "表示値 " + ("長い表示" * 100)
        saved = "保存値 " + ("長い保存" * 100)
        candidate = Candidate("明細", "A1", "input", "string", saved, display)
        detail = candidate_details(candidate)
        self.assertIn(display, detail)
        self.assertIn(json.dumps(saved, ensure_ascii=False), detail)

    def test_keyboard_toggle_updates_approval_and_keeps_row_selected(self):
        class Table:
            def __init__(self):
                self.current_focus = "0"
                self.values = {}
                self.selected = ()

            def focus(self, *items):
                if items:
                    self.current_focus = items[0]
                return self.current_focus

            def set(self, item, column, value):
                self.values[(item, column)] = value

            def selection_set(self, item):
                self.selected = (item,)

        class Details:
            def __init__(self):
                self.value = ""

            def configure(self, **_kwargs):
                pass

            def delete(self, *_args):
                self.value = ""

            def insert(self, _index, value):
                self.value = value

        review = object.__new__(CellReview)
        review.candidates = [Candidate("明細", "A1", "input", "string", "値", "表示")]
        review.selections = [False]
        review.table = Table()
        review.details_text = Details()
        review.toggle_focused_approval()
        self.assertEqual(review.selections, [True])
        self.assertEqual(review.table.selected, ("0",))
        self.assertEqual(review.table.values[("0", "approve")], "☑")
        self.assertIn("保存値: \"値\"", review.details_text.value)


class MultiRangeSelectionTest(unittest.TestCase):
    def test_overlapping_ranges_are_detected_only_on_same_sheet(self):
        first = CellRange("A", 1, 1, 2, 3)
        self.assertTrue(CellReview.ranges_overlap(first, CellRange("A", 2, 3, 4, 4)))
        self.assertFalse(CellReview.ranges_overlap(first, CellRange("A", 3, 1, 4, 3)))
        self.assertFalse(CellReview.ranges_overlap(first, CellRange("B", 1, 1, 2, 3)))

    def test_select_all_and_clear_selection_preserve_unselectable_rows(self):
        class Table:
            def __init__(self):
                self.values = {}

            def set(self, row, column, value):
                self.values[(row, column)] = value

        review = object.__new__(CellReview)
        review.candidates = [
            Candidate("A", "A1", "input", "string", "x", "x"),
            Candidate("A", "A2", "blank", "blank", None, ""),
            Candidate("B", "C1", "formula", "number", 2, "2"),
        ]
        review.selections = [False, False, False]
        review.table = Table()
        review.select_all()
        self.assertEqual(review.selections, [True, False, True])
        self.assertEqual(review.table.values[("0", "approve")], "☑")
        review.clear_selection()
        self.assertEqual(review.selections, [False, False, False])
        self.assertEqual(review.table.values[("1", "approve")], "—")

    def test_add_ranges_select_and_save_across_sheets(self):
        class Var:
            def __init__(self, value):
                self.value = value

            def get(self):
                return self.value

            def set(self, value):
                self.value = value

        class Button:
            def configure(self, **_kwargs):
                pass

        class Root:
            def update_idletasks(self):
                pass

        class Table:
            def __init__(self):
                self.rows = {}

            def insert(self, _parent, _index, iid, values, tags):
                self.rows[iid] = values

            def set(self, iid, column, value):
                row = list(self.rows[iid])
                row[0] = value
                self.rows[iid] = tuple(row)

        spreadsheet_id = "abcdefghijklmnopqrstuv"
        review = object.__new__(CellReview)
        review.spreadsheet_id = Var(spreadsheet_id)
        review.a1_range = Var("A1:A1")
        review.sheet_name = Var("入力")
        review.sheet_names = ["入力", "集計"]
        review.sheets_spreadsheet_id = spreadsheet_id
        review.loaded_spreadsheet_id = None
        review.requested_ranges = []
        review.candidates = []
        review.selections = []
        review.status = Var("")
        review.root = Root()
        review.client = object()
        review.preview_button = Button()
        review.save_button = Button()
        review.table = Table()
        first = Candidate("入力", "A1", "input", "string", "見出し", "見出し")
        second = Candidate("集計", "A1", "formula", "number", 12, "12")
        destination = str(Path(tempfile.mkdtemp()) / "approved.json")

        with mock.patch("spsheet_get.review_cells.fetch_candidates", side_effect=[[first], [second]]) as fetch:
            review.preview()
            review.sheet_name.set("集計")
            review.preview()
            review.sheet_name.set("入力")
            review.preview()
            self.assertEqual(fetch.call_count, 2)
        self.assertEqual(len(review.candidates), 2)
        self.assertEqual(len(review.selections), 2)
        self.assertEqual(review.table.rows["0"][1], "入力")
        self.assertEqual(review.table.rows["1"][1], "集計")

        review.select_all()
        with mock.patch("spsheet_get.review_cells.filedialog.asksaveasfilename", return_value=destination):
            review.save()
        saved = json.loads(Path(destination).read_text(encoding="utf-8"))
        self.assertEqual([item["sheet"] for item in saved["cells"]], ["入力", "集計"])
