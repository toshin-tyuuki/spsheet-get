import json
import math
import os
import tempfile
import tkinter as tk
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from spsheet_get import review_cells as rc
from spsheet_get.review_cells import (
    Candidate,
    CellRange,
    CellReview,
    ImmediateWorker,
    SelectionStore,
    SheetInfo,
    approved_payload,
    candidate_details,
    candidates_from_response,
    default_range,
    describe_error,
    extract_spreadsheet_id,
    fetch_sheet_names,
    fetch_sheets,
    follow_up_command,
    header_range,
    page_range,
    parse_range,
    typed_value,
    write_payload,
)

SID = "abcdefghijklmnopqrstuvwxyz0123456789ABCD"


class CellReviewTest(unittest.TestCase):
    def test_parse_explicit_range_and_quote_sheet(self):
        parsed = parse_range("'A!B O''Brien'!$B$2:D4")
        self.assertEqual(parsed, CellRange("A!B O'Brien", 2, 2, 4, 4))
        self.assertEqual(parsed.a1, "'A!B O''Brien'!B2:D4")
        self.assertEqual(parsed.cells_a1, "B2:D4")

    def test_reject_unbounded_oversized_and_reversed_ranges(self):
        for value in ("Sheet1!A:A", "Sheet1!1:2", "Sheet1!A1:B201", "Sheet1!B2:A1"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                parse_range(value)

    def test_preserve_scalar_types_and_show_source_without_formula_text(self):
        requested = parse_range("'明細'!A1:C2")
        response = {
            "sheets": [{
                "properties": {"title": "明細"},
                "data": [{
                    "startRow": 0,
                    "startColumn": 0,
                    "rowData": [
                        {"values": [
                            {"userEnteredValue": {"formulaValue": "=秘密文字列"},
                             "effectiveValue": {"numberValue": 12.345}, "formattedValue": "12.35"},
                            {"userEnteredValue": {"numberValue": 12},
                             "effectiveValue": {"numberValue": 12}, "formattedValue": "12.0"},
                            {"userEnteredValue": {"boolValue": True},
                             "effectiveValue": {"boolValue": True}, "formattedValue": "TRUE"},
                        ]},
                        {"values": [
                            {"effectiveValue": {"errorValue": {"type": "REF", "message": "sensitive"}},
                             "formattedValue": "#REF!"},
                            {},
                        ]},
                    ],
                }],
            }]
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
                {"sheet": "明細", "cell": "A1", "source": "formula",
                 "value_type": "string", "value": "承認", "display_value": "承認"},
                {"sheet": "明細", "cell": "C1", "source": "input",
                 "value_type": "boolean", "value": True, "display_value": "TRUE"},
            ],
        })
        self.assertIs(type(payload["cells"][1]["value"]), bool)

    def test_non_finite_number_is_not_selectable(self):
        self.assertEqual(typed_value({"numberValue": math.inf}), ("unsupported", None))

    def test_full_display_and_saved_values_are_available_in_details(self):
        display = "表示値 " + ("長い表示" * 100)
        saved = "保存値 " + ("長い保存" * 100)
        detail = candidate_details(Candidate("明細", "A1", "input", "string", saved, display))
        self.assertIn(display, detail)
        self.assertIn(json.dumps(saved, ensure_ascii=False), detail)


class SheetListTest(unittest.TestCase):
    def test_fetch_sheet_names_requests_titles_only(self):
        response = {"sheets": [{"properties": {"title": "入力"}}, {"properties": {"title": "集計"}}]}
        client = SimpleNamespace(http_client=SimpleNamespace(fetch_sheet_metadata=mock.Mock(return_value=response)))
        self.assertEqual(fetch_sheet_names(client, "sheet-id"), ["入力", "集計"])
        client.http_client.fetch_sheet_metadata.assert_called_once_with(
            "sheet-id", params={"fields": "sheets(properties(title))"}
        )

    def test_fetch_sheets_reads_grid_size_hidden_and_non_grid_sheets(self):
        response = {"sheets": [
            {"properties": {"title": "名簿", "sheetType": "GRID", "gridProperties": {"rowCount": 1000, "columnCount": 26}}},
            {"properties": {"title": "旧", "hidden": True, "gridProperties": {"rowCount": 5, "columnCount": 3}}},
            {"properties": {"title": "グラフ", "sheetType": "OBJECT"}},
        ]}
        client = SimpleNamespace(http_client=SimpleNamespace(fetch_sheet_metadata=mock.Mock(return_value=response)))
        self.assertEqual(fetch_sheets(client, "sheet-id"), [
            SheetInfo("名簿", 1000, 26, False, True),
            SheetInfo("旧", 5, 3, True, True),
            SheetInfo("グラフ", 0, 0, False, False),
        ])
        params = client.http_client.fetch_sheet_metadata.call_args.kwargs["params"]
        self.assertNotIn("data", params["fields"])


class PureHelperTest(unittest.TestCase):
    def test_spreadsheet_id_accepts_bare_id_and_url_only(self):
        self.assertEqual(extract_spreadsheet_id(f"  {SID}\n"), SID)
        self.assertEqual(extract_spreadsheet_id(f"https://docs.google.com/spreadsheets/d/{SID}/edit#gid=0"), SID)
        for text in ("", "short", "https://example.com/", "https://docs.google.com/spreadsheets/u/0/"):
            with self.subTest(text=text):
                self.assertIsNone(extract_spreadsheet_id(text))

    def test_first_view_fits_the_cell_limit_and_the_sheet(self):
        wide = default_range(SheetInfo("S", 1000, 26))
        self.assertEqual((wide.first_row, wide.first_col, wide.last_row, wide.last_col), (1, 1, 20, 10))
        self.assertLessEqual(wide.size, rc.MAX_CELLS)
        narrow = default_range(SheetInfo("S", 1000, 3))
        self.assertEqual((narrow.last_row, narrow.last_col), (66, 3))
        small = default_range(SheetInfo("S", 4, 2))
        self.assertEqual((small.last_row, small.last_col), (4, 2))
        self.assertEqual(header_range(SheetInfo("S", 100, 26)).cells_a1, "A1:Z1")
        self.assertLessEqual(header_range(SheetInfo("S", 100, 5000)).size, rc.MAX_CELLS)

    def test_paging_moves_by_the_visible_height_and_stops_at_the_edges(self):
        sheet = SheetInfo("S", 50, 26)
        first = CellRange("S", 1, 1, 20, 10)
        second = page_range(first, 1, sheet)
        self.assertEqual((second.first_row, second.last_row), (21, 40))
        third = page_range(second, 1, sheet)
        self.assertEqual((third.first_row, third.last_row), (41, 50))
        self.assertIsNone(page_range(third, 1, sheet))
        self.assertIsNone(page_range(first, -1, sheet))
        self.assertEqual(page_range(second, -1, sheet), first)

    def test_column_paging_moves_by_the_visible_width_and_stops_at_the_edges(self):
        sheet = SheetInfo("S", 50, 26)
        first = CellRange("S", 1, 1, 20, 10)
        second = rc.page_columns(first, 1, sheet)
        self.assertEqual((second.first_col, second.last_col, second.first_row, second.last_row), (11, 20, 1, 20))
        third = rc.page_columns(second, 1, sheet)
        self.assertEqual((third.first_col, third.last_col), (21, 26))
        self.assertIsNone(rc.page_columns(third, 1, sheet))
        self.assertIsNone(rc.page_columns(first, -1, sheet))
        self.assertEqual(rc.page_columns(second, -1, sheet), first)

    def test_launch_arguments_become_a_suggestion_and_bad_ones_are_refused(self):
        parser = rc.build_parser("x")
        args = parser.parse_args(["--id", f"https://docs.google.com/spreadsheets/d/{SID}/edit", "--suggest", "'名簿'!A1:D1",
                                  "--suggest", "'評価'!B2:C3", "--reason", "列の意味を\n確認する", "--save-as", "output/r.json"])
        suggestion = rc.suggestion_from_args(parser, args)
        self.assertEqual(suggestion.spreadsheet_id, SID)
        self.assertEqual([r.cells_a1 for r in suggestion.ranges], ["A1:D1", "B2:C3"])
        self.assertEqual(suggestion.reason, "列の意味を 確認する")
        self.assertEqual(suggestion.save_as, Path("output/r.json"))
        self.assertEqual(rc.suggestion_from_args(parser, parser.parse_args([])), rc.Suggestion())
        for bad in (["--id", "nope"], ["--suggest", "A1:B2"], ["--suggest", "S!A1:Z999"],
                    ["--reason", "あ" * (rc.MAX_REASON + 1)], ["--suggest", "S!A1"] * (rc.MAX_SUGGESTIONS + 1)):
            with self.subTest(bad=bad), mock.patch("sys.stderr"), self.assertRaises(SystemExit):
                rc.suggestion_from_args(parser, parser.parse_args(bad))

    def test_error_messages_are_actionable_and_do_not_echo_response_bodies(self):
        def api_error(status, body="秘密の本文 https://sheets.example/secret"):
            exc = RuntimeError(body)
            exc.response = SimpleNamespace(status_code=status, text=body)
            return exc

        self.assertIn("共有", describe_error(api_error(403)))
        self.assertIn("見つからない", describe_error(api_error(404)))
        self.assertIn("待って", describe_error(api_error(429)))
        self.assertIn("HTTP 503", describe_error(api_error(503)))
        self.assertIn("鍵", describe_error(FileNotFoundError("C:/secret/key.json")))
        self.assertIn("タイムアウト", describe_error(TimeoutError("x")))
        for status in (403, 404, 429, 503):
            message = describe_error(api_error(status))
            self.assertNotIn("秘密", message)
            self.assertNotIn("secret", message)
        self.assertNotIn("key.json", describe_error(FileNotFoundError("C:/secret/key.json")))

    def test_write_payload_never_overwrites_and_command_quotes_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            destination = Path(directory) / "reviewed.json"
            write_payload(destination, {"spreadsheet_id": SID, "cells": []})
            with self.assertRaises(FileExistsError):
                write_payload(destination, {"spreadsheet_id": SID, "cells": [1]})
            self.assertEqual(json.loads(destination.read_text(encoding="utf-8"))["cells"], [])
            command = follow_up_command(SID, destination)
            self.assertIn("spsheet-get structure", command)
            self.assertIn(f'--reviewed-cells "{destination}"', command)
            self.assertIn(f'-o "{destination.with_name("structure-reviewed.json")}"', command)


def string(sheet, a1, value):
    return Candidate(sheet, a1, "input", "string", value, value)


def number(sheet, a1, value):
    return Candidate(sheet, a1, "input", "number", value, str(value))


class SelectionStoreTest(unittest.TestCase):
    def make(self):
        store = SelectionStore()
        store.reset(SID, ["名簿", "評価"])
        store.update(CellRange("評価", 1, 1, 2, 2), [number("評価", "A1", 80), string("評価", "B1", "山田")])
        store.update(CellRange("名簿", 1, 1, 2, 2), [string("名簿", "B2", "山田"), string("名簿", "A1", "氏名"),
                                                   Candidate("名簿", "A2", "blank", "blank", None, "")])
        return store

    def test_only_cells_that_were_shown_and_can_be_taken_are_selectable(self):
        store = self.make()
        changed = store.set_selected([("名簿", 1, 1), ("名簿", 2, 1), ("名簿", 9, 9), ("評価", 1, 1)], True)
        self.assertEqual(changed, 2)  # blank and never-shown cells are ignored
        self.assertEqual(store.count, 2)
        self.assertEqual(store.sheet_count, 2)
        self.assertEqual(store.count_for("名簿"), 1)

    def test_payload_orders_by_sheet_tab_then_row_then_column_and_uses_the_loaded_id(self):
        store = self.make()
        store.set_selected([("評価", 1, 1), ("名簿", 2, 2), ("名簿", 1, 1)], True)
        payload = store.payload()
        self.assertEqual(payload["spreadsheet_id"], SID)
        self.assertEqual([(c["sheet"], c["cell"]) for c in payload["cells"]],
                         [("名簿", "A1"), ("名簿", "B2"), ("評価", "A1")])

    def test_reloading_a_range_drops_choices_whose_value_changed(self):
        store = self.make()
        store.set_selected([("名簿", 1, 1), ("名簿", 2, 2)], True)
        dropped = store.update(CellRange("名簿", 1, 1, 2, 2),
                               [string("名簿", "A1", "氏名"), string("名簿", "B2", "別人")])
        self.assertEqual(dropped, 1)
        self.assertTrue(store.is_selected(("名簿", 1, 1)))
        self.assertFalse(store.is_selected(("名簿", 2, 2)))

    def test_masked_strings_get_stable_pseudonyms_and_numbers_stay_readable(self):
        store = self.make()
        store.set_selected([("名簿", 1, 1)], True)                                   # header, kept as is
        store.set_selected([("名簿", 2, 2), ("評価", 1, 2)], True, masked=True)      # same name in two sheets
        store.set_selected([("評価", 1, 1)], True, masked=True)                       # number: masking does not apply
        cells = {(c["sheet"], c["cell"]): c for c in store.payload()["cells"]}
        self.assertEqual(cells[("名簿", "A1")]["value"], "氏名")
        self.assertEqual(cells[("名簿", "B2")]["value"], "〈仮名1〉")
        self.assertEqual(cells[("評価", "B1")]["value"], "〈仮名1〉")
        self.assertEqual(cells[("名簿", "B2")]["display_value"], "〈仮名1〉")
        self.assertEqual(cells[("評価", "A1")]["value"], 80)
        self.assertNotIn("山田", json.dumps(store.payload(), ensure_ascii=False))
        self.assertEqual(store.masked_count, 2)

    def test_pseudonyms_differ_per_string_and_never_leak_through_the_shown_list(self):
        store = SelectionStore()
        store.reset(SID, ["S"])
        store.update(CellRange("S", 1, 1, 3, 1), [string("S", "A1", "甲"), string("S", "A2", "乙"), string("S", "A3", "甲")])
        store.set_selected([("S", 1, 1), ("S", 2, 1), ("S", 3, 1)], True, masked=True)
        self.assertEqual([c.value for c in store.selected_candidates()], ["〈仮名1〉", "〈仮名2〉", "〈仮名1〉"])
        # the cached snapshot (what is on screen for the person) is untouched
        self.assertEqual(store.get("S", 1, 1).value, "甲")

    def test_releasing_a_cell_clears_its_mask_and_restore_puts_back_both_flags(self):
        store = self.make()
        key = ("名簿", 2, 2)
        store.set_selected([key], True, masked=True)
        store.restore(key, True, False)
        self.assertTrue(store.is_selected(key))
        self.assertFalse(store.is_masked(key))
        store.restore(key, False, False)
        self.assertFalse(store.is_selected(key))
        store.set_selected([key], True, masked=True)
        store.set_selected([key], False)
        self.assertFalse(store.is_masked(key))

    def test_reset_for_another_spreadsheet_forgets_everything(self):
        store = self.make()
        store.set_selected([("名簿", 1, 1)], True, masked=True)
        store.reset("z" * 30, ["他"])
        self.assertEqual((store.count, store.masked_count), (0, 0))
        self.assertIsNone(store.get("名簿", 1, 1))


def fake_client(sheets, log):
    """A Sheets client double: sheet list for metadata calls, synthetic cells for range calls."""

    def fetch(spreadsheet_id, params):
        log.append((spreadsheet_id, params))
        if "ranges" not in params:
            return {"sheets": [{"properties": {"title": s.title, "sheetType": "GRID",
                                               "gridProperties": {"rowCount": s.rows, "columnCount": s.cols}}}
                               for s in sheets]}
        requested = parse_range(params["ranges"])
        rows = []
        for r in range(requested.first_row, requested.last_row + 1):
            values = []
            for c in range(requested.first_col, requested.last_col + 1):
                if r == 1:
                    values.append({"userEnteredValue": {"stringValue": f"見出し{c}"},
                                   "effectiveValue": {"stringValue": f"見出し{c}"}, "formattedValue": f"見出し{c}"})
                elif c == 1:
                    values.append({"userEnteredValue": {"stringValue": f"サンプル{r}"},
                                   "effectiveValue": {"stringValue": f"サンプル{r}"}, "formattedValue": f"サンプル{r}"})
                elif c == 2:
                    values.append({"userEnteredValue": {"numberValue": 10 * r},
                                   "effectiveValue": {"numberValue": 10 * r}, "formattedValue": str(10 * r)})
                else:
                    values.append({})
            rows.append({"values": values})
        return {"sheets": [{"properties": {"title": requested.sheet},
                            "data": [{"startRow": requested.first_row - 1, "startColumn": requested.first_col - 1,
                                      "rowData": rows}]}]}

    return SimpleNamespace(http_client=SimpleNamespace(fetch_sheet_metadata=fetch))


class ScreenTest(unittest.TestCase):
    """Drives the real Tk screen with synthetic data; skipped where no display is available."""

    @classmethod
    def setUpClass(cls):
        # Starting Tk is slow, so one root is shared and each test builds a fresh screen on it.
        if os.environ.get("SPSHEET_SKIP_GUI_TESTS"):
            raise unittest.SkipTest("SPSHEET_SKIP_GUI_TESTS is set")
        try:
            cls.shared_root = tk.Tk()
        except tk.TclError:
            raise unittest.SkipTest("no display")

    @classmethod
    def tearDownClass(cls):
        cls.shared_root.destroy()

    def setUp(self):
        self.root = self.shared_root
        for child in self.root.winfo_children():
            child.destroy()
        self.root.update()
        self.log = []
        sheets = [SheetInfo("名簿", 100, 26), SheetInfo("評価", 30, 5)]
        self.app = CellReview(self.root, client_factory=lambda: fake_client(sheets, self.log), worker=ImmediateWorker())
        self.root.update()

    def load(self):
        self.app.id_text.set(f"https://docs.google.com/spreadsheets/d/{SID}/edit")
        self.app.on_id_submit()
        self.root.update()

    def click(self, row, col):
        grid, r = self.app.grid, self.app.grid.range
        event = SimpleNamespace(x=(col - r.first_col) * grid.cell_w + 5, y=(row - r.first_row) * grid.cell_h + 5)
        grid._press(event)
        grid._release(event)

    def test_pasting_a_url_lists_sheets_and_shows_the_first_one_without_further_input(self):
        self.load()
        self.assertEqual(self.app.id_text.get(), SID)
        self.assertEqual(self.app.sheet_list.size(), 2)
        self.assertEqual(self.app.current.title, "名簿")
        self.assertEqual(self.app.grid.range, CellRange("名簿", 1, 1, 20, 10))
        self.assertEqual(self.app.range_text.get(), "A1:J20")
        ranges = [params["ranges"] for _id, params in self.log if "ranges" in params]
        self.assertEqual(ranges, ["'名簿'!A1:J20"])

    def test_bad_id_and_failures_are_reported_without_loading(self):
        self.app.id_text.set("not an id")
        self.app.on_id_submit()
        self.assertIn("形式", self.app.status.get())
        self.assertEqual(self.log, [])

    def test_click_drag_and_header_selection_then_switching_sheets_keeps_choices(self):
        self.load()
        self.click(1, 1)
        self.assertEqual(self.app.store.count, 1)
        self.click(1, 1)                                # clicking again releases
        self.assertEqual(self.app.store.count, 0)
        grid = self.app.grid
        grid._toggle_all(grid._column_keys(2))          # whole column B: 19 numbers + the header string
        self.assertEqual(self.app.store.count, 20)
        grid._toggle_all(grid._row_keys(1))             # header row: only the 10 string cells in row 1 that exist
        self.assertGreater(self.app.store.count, 20)
        self.app.store.clear()
        self.app.refresh_selection()

        self.click(2, 2)
        self.app.select_sheet(1)
        self.root.update()
        self.assertEqual(self.app.current.title, "評価")
        self.assertEqual(self.app.grid.range, CellRange("評価", 1, 1, 30, 5))
        self.click(1, 1)
        self.assertEqual(self.app.store.sheet_count, 2)
        self.assertIn("✓1", self.app.sheet_list.get(0))
        self.assertIn("選択中 2 件", self.app.count_text.get())

    def test_dragging_paints_a_rectangle_and_shrinking_restores_cells(self):
        self.load()
        grid, r = self.app.grid, self.app.grid.range
        at = lambda row, col: SimpleNamespace(x=(col - 1) * grid.cell_w + 5, y=(row - 1) * grid.cell_h + 5)
        grid._press(at(2, 1))
        grid._motion(at(4, 2))
        self.assertEqual(self.app.store.count, 6)       # 3 rows x (name, number)
        grid._motion(at(3, 1))
        self.assertEqual(self.app.store.count, 2)       # shrinking gives cells back
        grid._release(at(3, 1))
        self.assertEqual(self.app.store.count, 2)

    def test_mask_mode_marks_new_string_cells_and_the_saved_file_has_pseudonyms(self):
        self.load()
        self.click(1, 1)                                 # header kept as is
        self.app.mask_mode.set(True)
        self.click(2, 1)                                 # a name, masked
        self.click(2, 2)                                 # a score: masking does not apply to numbers
        self.assertEqual(self.app.store.masked_count, 1)
        self.assertIn("仮名化 1", self.app.count_text.get())
        with tempfile.TemporaryDirectory() as directory:
            destination = str(Path(directory) / "reviewed.json")
            with mock.patch.object(CellReview, "confirm_values", return_value=True) as confirm, \
                 mock.patch.object(CellReview, "choose_destination", return_value=destination), \
                 mock.patch.object(rc, "CommandDialog") as command_dialog:
                self.app.save()
            shown = confirm.call_args.args[0]
            self.assertEqual([c.value for c in shown], ["見出し1", "〈仮名1〉", 20])
            saved = json.loads(Path(destination).read_text(encoding="utf-8"))
            self.assertEqual(saved["spreadsheet_id"], SID)
            self.assertEqual([c["value"] for c in saved["cells"]], ["見出し1", "〈仮名1〉", 20])
            self.assertNotIn("サンプル2", json.dumps(saved, ensure_ascii=False))
            command_dialog.assert_called_once()

    def test_declining_the_final_confirmation_writes_nothing(self):
        self.load()
        self.click(1, 1)
        with mock.patch.object(CellReview, "confirm_values", return_value=False), \
             mock.patch.object(CellReview, "choose_destination") as choose:
            self.app.save()
        choose.assert_not_called()

    def test_loading_another_spreadsheet_asks_before_discarding_choices(self):
        self.load()
        self.click(1, 1)
        self.app.id_text.set("z" * 30)
        with mock.patch.object(rc.messagebox, "askokcancel", return_value=False) as ask:
            self.app.on_id_submit()
        ask.assert_called_once()
        self.assertEqual(self.app.store.count, 1)
        self.assertEqual(self.app.store.spreadsheet_id, SID)

    def make_suggested(self, suggestion):
        for child in self.root.winfo_children():
            child.destroy()
        self.log.clear()
        sheets = [SheetInfo("名簿", 100, 26), SheetInfo("評価", 30, 5)]
        self.app = CellReview(self.root, client_factory=lambda: fake_client(sheets, self.log),
                              worker=ImmediateWorker(), suggestion=suggestion)
        self.root.update()

    def test_a_suggestion_prefills_but_loads_and_selects_nothing_until_the_person_acts(self):
        self.make_suggested(rc.Suggestion(SID, (parse_range("'評価'!B2:C3"), parse_range("'名簿'!A1:B2")), "点数を確認する"))
        self.assertEqual(self.app.id_text.get(), SID)
        self.assertEqual(self.log, [])                               # nothing fetched yet
        self.app.show_suggested(parse_range("'名簿'!A1:B2"))
        self.assertIn("先に", self.app.status.get())
        self.assertEqual(self.log, [])
        self.app.on_id_submit()                                      # the person presses "読み込む"
        self.root.update()
        self.assertEqual(self.app.current.title, "評価")             # the first suggested range, not the default one
        self.assertEqual(self.app.grid.range, CellRange("評価", 2, 2, 3, 3))
        self.assertEqual(self.app.store.count, 0)                    # no auto-selection
        self.assertEqual(self.app.sheet_list.curselection(), (1,))
        self.app.show_suggested(parse_range("'名簿'!A1:B2"))         # a suggestion button for another sheet
        self.assertEqual((self.app.current.title, self.app.sheet_list.curselection()), ("名簿", (0,)))
        self.assertEqual(self.app.store.count, 0)
        self.app.show_suggested(parse_range("'無い'!A1:B2"))
        self.assertIn("ない", self.app.status.get())
        self.assertEqual(self.app.current.title, "名簿")

    def test_scrolling_or_moving_past_the_end_loads_the_neighbouring_rows_and_columns(self):
        self.load()
        grid = self.app.grid
        with mock.patch.object(grid.body, "yview", return_value=(0.0, 1.0)):
            grid._wheel(SimpleNamespace(delta=-120), False)          # wheel down at the bottom
        self.assertEqual(grid.range, CellRange("名簿", 21, 1, 40, 10))
        with mock.patch.object(grid.body, "yview", return_value=(0.0, 1.0)):
            grid._wheel(SimpleNamespace(delta=120), False)           # wheel up at the top: back, ending at the bottom
        self.assertEqual(grid.range, CellRange("名簿", 1, 1, 20, 10))
        self.assertEqual(grid.focus_pos, (20, 1))
        grid.focus_pos = (20, 10)
        grid._move(0, 1)                                             # arrow right at the last column
        self.assertEqual(grid.range, CellRange("名簿", 1, 11, 20, 20))
        grid._edge(0, -1)
        self.assertEqual(grid.range.first_col, 1)
        self.app.loading = True                                      # a load in flight: no second request
        before = len(self.log)
        grid._edge(1, 0)
        self.assertEqual(len(self.log), before)

    def test_shift_click_takes_the_rectangle_from_the_previous_click(self):
        self.load()
        self.click(2, 1)
        grid = self.app.grid
        grid._press(SimpleNamespace(x=1 * grid.cell_w + 5, y=3 * grid.cell_h + 5, state=1))   # B4 with Shift
        grid._release(None)
        self.assertEqual(self.app.store.count, 6)                    # A2:B4, each a name and a number

    def test_the_save_dialog_starts_where_the_suggestion_says_but_only_in_an_existing_folder(self):
        with tempfile.TemporaryDirectory() as directory:
            self.make_suggested(rc.Suggestion(save_as=Path(directory) / "mine.json"))
            with mock.patch.object(rc.filedialog, "asksaveasfilename", return_value="") as ask:
                self.app.choose_destination()
            self.assertEqual((ask.call_args.kwargs["initialdir"], ask.call_args.kwargs["initialfile"]),
                             (directory, "mine.json"))
            self.make_suggested(rc.Suggestion(save_as=Path(directory) / "missing" / "mine.json"))
            with mock.patch.object(rc.filedialog, "asksaveasfilename", return_value="") as ask:
                self.app.choose_destination()
            self.assertNotEqual(ask.call_args.kwargs["initialdir"], str(Path(directory) / "missing"))

    def test_footer_with_the_save_button_stays_visible_at_the_minimum_window_size(self):
        self.load()
        width, height = self.root.minsize()
        self.root.geometry(f"{width}x{height}")
        self.root.update()
        self.click(1, 1)
        self.root.update()
        button = self.app.save_button
        bottom = button.winfo_rooty() - self.root.winfo_rooty() + button.winfo_height()
        self.assertTrue(button.winfo_viewable())
        self.assertGreater(button.winfo_height(), 10)
        self.assertLessEqual(bottom, self.root.winfo_height())
        self.assertGreater(self.app.grid.body.winfo_height(), 100)


if __name__ == "__main__":
    unittest.main()
