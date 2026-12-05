"""Human-reviewed selection of values from Google Sheets.

A desktop screen on which a person looks at sheet cells and chooses which
values may be handed to an AI. The person pastes a spreadsheet ID or URL, picks
a sheet from the list, and clicks or drags cells on a grid. Nothing is saved
until the person confirms the exact list of values on a final screen.
"""

from __future__ import annotations

import argparse
import json
import math
import queue
import re
import threading
import tkinter as tk
import tkinter.font as tkfont
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

import gspread

from . import structure

MAX_CELLS = 200
MAX_COLUMN = 18_278
FIELDS = (
    "sheets(properties(title),data(startRow,startColumn,rowData(values("
    "userEnteredValue(stringValue,numberValue,boolValue,formulaValue),"
    "effectiveValue(stringValue,numberValue,boolValue,errorValue(type)),formattedValue))))"
)
SHEET_FIELDS = "sheets(properties(title,hidden,sheetType,gridProperties(rowCount,columnCount)))"
CELL = re.compile(r"^\$?([A-Z]{1,3})\$?([1-9][0-9]*)$")
MASK_LABEL = "〈仮名{}〉"
SOURCE_LABELS = {
    "formula": "数式の計算結果",
    "input": "直接入力",
    "calculated": "計算結果（配列等）",
    "blank": "空欄",
}


@dataclass(frozen=True)
class CellRange:
    sheet: str
    first_row: int
    first_col: int
    last_row: int
    last_col: int

    @property
    def size(self) -> int:
        return (self.last_row - self.first_row + 1) * (self.last_col - self.first_col + 1)

    @property
    def a1(self) -> str:
        quoted_sheet = self.sheet.replace("'", "''")
        return f"'{quoted_sheet}'!{self.cells_a1}"

    @property
    def cells_a1(self) -> str:
        return f"{cell(self.first_row, self.first_col)}:{cell(self.last_row, self.last_col)}"


@dataclass(frozen=True)
class Candidate:
    sheet: str
    cell: str
    source: str
    value_type: str
    value: str | float | bool | None
    display_value: str
    error_type: str | None = None

    @property
    def selectable(self) -> bool:
        return self.value_type in ("string", "number", "boolean")


@dataclass(frozen=True)
class SheetInfo:
    title: str
    rows: int = 0
    cols: int = 0
    hidden: bool = False
    has_grid: bool = True


def column_number(label: str) -> int:
    value = 0
    for char in label:
        value = value * 26 + ord(char) - ord("A") + 1
    return value


def column_label(value: int) -> str:
    label = ""
    while value:
        value, remainder = divmod(value - 1, 26)
        label = chr(65 + remainder) + label
    return label


def cell(row: int, col: int) -> str:
    return f"{column_label(col)}{row}"


def split_cell(a1: str) -> tuple[int, int]:
    match = CELL.fullmatch(a1)
    if match is None:
        raise ValueError("A1形式のセルではない")
    return int(match.group(2)), column_number(match.group(1))


def parse_range(value: str) -> CellRange:
    """Parse one explicit sheet-qualified A1 cell or rectangular range."""
    if "!" not in value:
        raise ValueError("範囲にはシート名と ! を含める")
    sheet_part, cells_part = value.rsplit("!", 1)
    if sheet_part.startswith("'") and sheet_part.endswith("'"):
        inner = sheet_part[1:-1]
        if not inner or "'" in inner.replace("''", ""):
            raise ValueError("シート名の引用符が不正")
        sheet = inner.replace("''", "'")
    elif re.fullmatch(r"[A-Za-z0-9_.]+", sheet_part):
        sheet = sheet_part
    else:
        raise ValueError("空白や記号を含むシート名は一重引用符で囲む")

    parts = cells_part.split(":")
    if len(parts) not in (1, 2):
        raise ValueError("範囲は単一セルか矩形範囲を指定")
    first = CELL.fullmatch(parts[0])
    last = CELL.fullmatch(parts[-1])
    if first is None or last is None:
        raise ValueError("開始・終了セルをA1形式で明示")
    first_col, first_row = column_number(first.group(1)), int(first.group(2))
    last_col, last_row = column_number(last.group(1)), int(last.group(2))
    if max(first_col, last_col) > MAX_COLUMN:
        raise ValueError("列番号がGoogle Sheetsの上限外")
    if last_row < first_row or last_col < first_col:
        raise ValueError("終了セルは開始セル以降に指定")
    result = CellRange(sheet, first_row, first_col, last_row, last_col)
    if result.size > MAX_CELLS:
        raise ValueError(f"範囲は{MAX_CELLS}セル以下にする")
    return result


def typed_value(value: dict) -> tuple[str, str | float | bool | None]:
    for key, type_name in (
        ("stringValue", "string"),
        ("numberValue", "number"),
        ("boolValue", "boolean"),
    ):
        if key in value:
            item = value[key]
            if type_name == "number" and not math.isfinite(item):
                return "unsupported", None
            return type_name, item
    return "blank", None


def candidates_from_response(response: dict, requested: CellRange) -> list[Candidate]:
    candidates = []
    for sheet in response.get("sheets", []):
        title = sheet.get("properties", {}).get("title")
        if title != requested.sheet:
            continue
        for block in sheet.get("data", []):
            row0, col0 = block.get("startRow", 0), block.get("startColumn", 0)
            for row_offset, row_data in enumerate(block.get("rowData", [])):
                row = row0 + row_offset + 1
                for col_offset, data in enumerate(row_data.get("values", [])):
                    col = col0 + col_offset + 1
                    if not (requested.first_row <= row <= requested.last_row and requested.first_col <= col <= requested.last_col):
                        continue
                    entered = data.get("userEnteredValue", {})
                    effective = data.get("effectiveValue", {})
                    error = effective.get("errorValue")
                    if "formulaValue" in entered:
                        source = "formula"
                    elif entered:
                        source = "input"
                    elif effective:
                        source = "calculated"
                    else:
                        source = "blank"
                    if error:
                        value_type, value, error_type = "error", None, error.get("type", "ERROR_TYPE_UNSPECIFIED")
                    else:
                        value_type, value = typed_value(effective)
                        error_type = None
                        if value_type == "blank" and entered and "formulaValue" not in entered:
                            value_type, value = typed_value(entered)
                    display = data.get("formattedValue", "")
                    if not isinstance(display, str):
                        display = str(display)
                    candidates.append(
                        Candidate(title, cell(row, col), source, value_type, value, display, error_type)
                    )
    return candidates


def fetch_candidates(client, spreadsheet_id: str, requested: CellRange) -> list[Candidate]:
    response = client.http_client.fetch_sheet_metadata(
        spreadsheet_id,
        params={"ranges": requested.a1, "includeGridData": True, "fields": FIELDS},
    )
    return candidates_from_response(response, requested)


def approved_payload(spreadsheet_id: str, candidates: list[Candidate], selected: list[bool]) -> dict:
    cells = []
    for candidate, approved in zip(candidates, selected, strict=True):
        if approved and candidate.selectable:
            cells.append({
                "sheet": candidate.sheet,
                "cell": candidate.cell,
                "source": candidate.source,
                "value_type": candidate.value_type,
                "value": candidate.value,
                "display_value": candidate.display_value,
            })
    return {"spreadsheet_id": spreadsheet_id, "cells": cells}


def fetch_sheet_names(client, spreadsheet_id: str) -> list[str]:
    response = client.http_client.fetch_sheet_metadata(
        spreadsheet_id,
        params={"fields": "sheets(properties(title))"},
    )
    return [
        item["properties"]["title"]
        for item in response.get("sheets", [])
        if isinstance(item.get("properties", {}).get("title"), str)
    ]


def fetch_sheets(client, spreadsheet_id: str) -> list[SheetInfo]:
    """List sheets in tab order, with the grid size used to pick a first view."""
    response = client.http_client.fetch_sheet_metadata(spreadsheet_id, params={"fields": SHEET_FIELDS})
    sheets = []
    for item in response.get("sheets", []):
        props = item.get("properties", {})
        title = props.get("title")
        if not isinstance(title, str):
            continue
        grid = props.get("gridProperties") or {}
        sheets.append(SheetInfo(
            title=title,
            rows=int(grid.get("rowCount", 0)),
            cols=int(grid.get("columnCount", 0)),
            hidden=bool(props.get("hidden", False)),
            has_grid=props.get("sheetType", "GRID") == "GRID" and bool(grid),
        ))
    return sheets


def extract_spreadsheet_id(text: str) -> str | None:
    """Accept a bare spreadsheet ID or a spreadsheet URL."""
    text = text.strip()
    match = structure.URL_ID.search(text)
    if match:
        return match.group(0)
    return text if structure.ID.fullmatch(text) else None


def default_range(sheet: SheetInfo) -> CellRange:
    """First screen of a sheet: up to 10 columns, as many top rows as fit in the cell limit."""
    cols = max(1, min(sheet.cols or 10, 10))
    rows = max(1, min(sheet.rows or MAX_CELLS, MAX_CELLS // cols))
    return CellRange(sheet.title, 1, 1, rows, cols)


def header_range(sheet: SheetInfo) -> CellRange:
    """The first row, as wide as the cell limit allows."""
    return CellRange(sheet.title, 1, 1, 1, max(1, min(sheet.cols or 26, MAX_CELLS)))


def page_range(requested: CellRange, direction: int, sheet: SheetInfo | None) -> CellRange | None:
    """The neighbouring block of rows with the same height, or None at the sheet edge."""
    height = requested.last_row - requested.first_row + 1
    first = max(1, requested.first_row + direction * height)
    if first == requested.first_row:
        return None
    if sheet is not None and sheet.rows and first > sheet.rows:
        return None
    last = first + height - 1
    if sheet is not None and sheet.rows:
        last = min(last, sheet.rows)
    return CellRange(requested.sheet, first, requested.first_col, last, requested.last_col)


def page_columns(requested: CellRange, direction: int, sheet: SheetInfo | None) -> CellRange | None:
    """The neighbouring block of columns with the same width, or None at the sheet edge."""
    width = requested.last_col - requested.first_col + 1
    limit = min(sheet.cols, MAX_COLUMN) if sheet is not None and sheet.cols else MAX_COLUMN
    first = max(1, requested.first_col + direction * width)
    if first == requested.first_col or first > limit:
        return None
    return replace(requested, first_col=first, last_col=min(first + width - 1, limit))


MAX_SUGGESTIONS = 12
MAX_REASON = 200


@dataclass(frozen=True)
class Suggestion:
    """What the AI proposes on the command line. It only pre-fills the screen: the person loads,
    selects and saves."""

    spreadsheet_id: str | None = None
    ranges: tuple[CellRange, ...] = ()
    reason: str = ""
    save_as: Path | None = None


def build_parser(prog=None) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=prog,
        description="Open the review screen for choosing cell values to share. "
                    "The options only pre-fill suggestions; the person loads, selects and saves.",
    )
    parser.add_argument("--id", dest="spreadsheet_id", metavar="ID_OR_URL",
                        help="spreadsheet ID or URL to pre-fill (nothing is loaded until the person presses the button)")
    parser.add_argument("--suggest", action="append", default=[], metavar="RANGE",
                        help="range to offer as a button, e.g. \"'Sheet1'!A1:D1\" (repeatable)")
    parser.add_argument("--reason", default="", help=f"why these ranges are needed, shown to the person ({MAX_REASON} characters)")
    parser.add_argument("--save-as", metavar="PATH",
                        help="folder and file name offered in the save dialog (the person still chooses)")
    return parser


def suggestion_from_args(parser: argparse.ArgumentParser, args: argparse.Namespace) -> Suggestion:
    spreadsheet_id = None
    if args.spreadsheet_id is not None:
        spreadsheet_id = extract_spreadsheet_id(args.spreadsheet_id)
        if spreadsheet_id is None:
            parser.error("--id: IDまたはURLの形式が不正")
    if len(args.suggest) > MAX_SUGGESTIONS:
        parser.error(f"--suggest は{MAX_SUGGESTIONS}個まで")
    ranges = []
    for text in args.suggest:
        try:
            ranges.append(parse_range(text))
        except ValueError as exc:
            parser.error(f"--suggest {text!r}: {exc}")
    reason = re.sub(r"\s+", " ", args.reason).strip()
    if len(reason) > MAX_REASON:
        parser.error(f"--reason は{MAX_REASON}文字まで")
    return Suggestion(spreadsheet_id, tuple(ranges), reason, Path(args.save_as) if args.save_as else None)


def describe_error(exc: Exception) -> str:
    """A short, actionable message that never echoes the response body or URL."""
    if isinstance(exc, FileNotFoundError):
        return "サービスアカウントの鍵ファイルが見つからない．README の認証手順を確認する"
    status = structure.grid_error_status(exc)
    if status == 403:
        return "アクセスが拒否された．サービスアカウントへの閲覧者共有と Sheets API の有効化を確認する"
    if status == 404:
        return "スプレッドシートが見つからない．IDまたはURLを確認する"
    if status == 429:
        return "リクエストが多すぎる．少し待ってから再試行する"
    if structure.is_grid_timeout(exc):
        return "通信がタイムアウトした．再試行する"
    if isinstance(status, int) and not isinstance(status, bool) and 500 <= status <= 599:
        return f"Google側のエラー（HTTP {status}）．時間をおいて再試行する"
    return f"読み込めなかった（{type(exc).__name__}）"


def one_line(text: str, limit: int) -> str:
    flat = re.sub(r"[\r\n\t]+", " ", str(text))
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"


def stored_text(candidate: Candidate) -> str:
    if not candidate.selectable:
        return "—"
    return json.dumps(candidate.value, ensure_ascii=False, allow_nan=False)


def candidate_details(candidate: Candidate) -> str:
    lines = [
        f"セル: {candidate.sheet}!{candidate.cell}",
        f"種類: {SOURCE_LABELS[candidate.source]} / {candidate.value_type}",
        f"表示値: {candidate.display_value}",
        f"保存値: {stored_text(candidate)}",
    ]
    if candidate.error_type is not None:
        lines.append(f"エラー種別: {candidate.error_type}")
    return "\n".join(lines)


class SelectionStore:
    """What the person has seen (per cell) and what they have chosen to hand over.

    Chosen cells are kept as the snapshot the person saw, so the saved JSON is
    exactly what was on screen when they clicked. String cells may be chosen
    "masked": they are saved as a pseudonym such as 〈仮名1〉, the same string
    always getting the same pseudonym, so joins and comparisons still work.
    Pseudonyms are one-way: no mapping is stored anywhere.
    """

    def __init__(self) -> None:
        self.spreadsheet_id: str | None = None
        self.sheet_order: list[str] = []
        self._cells: dict[tuple[str, int, int], Candidate] = {}
        self._selected: dict[tuple[str, int, int], Candidate] = {}
        self._masked: set[tuple[str, int, int]] = set()

    def reset(self, spreadsheet_id: str, sheet_titles: list[str]) -> None:
        self.spreadsheet_id = spreadsheet_id
        self.sheet_order = list(sheet_titles)
        self._cells.clear()
        self._selected.clear()
        self._masked.clear()

    @staticmethod
    def key(candidate: Candidate) -> tuple[str, int, int]:
        row, col = split_cell(candidate.cell)
        return candidate.sheet, row, col

    def update(self, requested: CellRange, candidates: list[Candidate]) -> int:
        """Replace what is known about a range; return how many chosen cells no longer match."""
        inside = [
            key for key in self._cells
            if key[0] == requested.sheet
            and requested.first_row <= key[1] <= requested.last_row
            and requested.first_col <= key[2] <= requested.last_col
        ]
        for key in inside:
            del self._cells[key]
        for candidate in candidates:
            self._cells[self.key(candidate)] = candidate
        dropped = 0
        touched = set(inside) | set(map(self.key, candidates))
        for key in [k for k in self._selected if k in touched]:
            old, new = self._selected[key], self._cells.get(key)
            if new is None or not new.selectable or (new.value_type, new.value) != (old.value_type, old.value):
                del self._selected[key]
                self._masked.discard(key)
                dropped += 1
        return dropped

    def get(self, sheet: str, row: int, col: int) -> Candidate | None:
        return self._cells.get((sheet, row, col))

    def is_selected(self, key: tuple[str, int, int]) -> bool:
        return key in self._selected

    def is_masked(self, key: tuple[str, int, int]) -> bool:
        return key in self._masked

    def set_selected(self, keys, state: bool, masked: bool = False) -> int:
        """Choose or release cells. `masked` applies to newly chosen string cells only."""
        changed = 0
        for key in keys:
            candidate = self._cells.get(key)
            if candidate is None or not candidate.selectable:
                continue
            if state and key not in self._selected:
                self._selected[key] = candidate
                if masked and candidate.value_type == "string":
                    self._masked.add(key)
                changed += 1
            elif not state and key in self._selected:
                del self._selected[key]
                self._masked.discard(key)
                changed += 1
        return changed

    def restore(self, key: tuple[str, int, int], selected: bool, masked: bool) -> None:
        """Put one cell back to an earlier (chosen, masked) state, e.g. when a drag shrinks."""
        self.set_selected([key], False)
        if selected:
            self.set_selected([key], True, masked)

    def clear(self) -> None:
        self._selected.clear()
        self._masked.clear()

    @property
    def count(self) -> int:
        return len(self._selected)

    @property
    def masked_count(self) -> int:
        return len(self._masked)

    def count_for(self, sheet: str) -> int:
        return sum(1 for key in self._selected if key[0] == sheet)

    @property
    def sheet_count(self) -> int:
        return len({key[0] for key in self._selected})

    def selected_keys(self) -> frozenset:
        return frozenset((key, key in self._masked) for key in self._selected)

    def selected_candidates(self) -> list[Candidate]:
        """Exactly what would be saved: sheet order, then row, then column, with masking applied."""
        def order(key):
            sheet = key[0]
            index = self.sheet_order.index(sheet) if sheet in self.sheet_order else len(self.sheet_order)
            return index, key[1], key[2]

        pseudonyms: dict[str, str] = {}
        result = []
        for key in sorted(self._selected, key=order):
            candidate = self._selected[key]
            if key in self._masked:
                label = pseudonyms.setdefault(str(candidate.value), MASK_LABEL.format(len(pseudonyms) + 1))
                candidate = replace(candidate, value=label, display_value=label)
            result.append(candidate)
        return result

    def payload(self) -> dict:
        candidates = self.selected_candidates()
        return approved_payload(self.spreadsheet_id or "", candidates, [True] * len(candidates))


def write_payload(destination: str | Path, payload: dict) -> None:
    """Write the approved JSON, refusing to overwrite an existing file."""
    with open(destination, "x", encoding="utf-8", newline="\n") as output:
        json.dump(payload, output, ensure_ascii=False, indent=2, allow_nan=False)
        output.write("\n")


def follow_up_command(spreadsheet_id: str, saved: Path) -> str:
    result = saved.with_name(f"structure-{saved.name}")
    return (
        f'uv run --locked --no-sync spsheet-get structure {spreadsheet_id} '
        f'--reviewed-cells "{saved}" -o "{result}"'
    )


class ImmediateWorker:
    """Runs work synchronously. Used by tests, where there is no event loop."""

    def submit(self, work, done) -> None:
        try:
            result = work()
        except Exception as exc:
            done(None, exc)
        else:
            done(result, None)


class ThreadWorker:
    """Runs blocking network calls off the UI thread and delivers results on it."""

    def __init__(self, root: tk.Misc) -> None:
        self.root = root
        self.results: queue.Queue = queue.Queue()
        self.lock = threading.Lock()
        self.root.after(40, self._poll)

    def submit(self, work, done) -> None:
        def run():
            try:
                with self.lock:
                    result = work()
            except Exception as exc:
                self.results.put((done, None, exc))
            else:
                self.results.put((done, result, None))

        threading.Thread(target=run, daemon=True).start()

    def _poll(self) -> None:
        try:
            while True:
                done, result, exc = self.results.get_nowait()
                done(result, exc)
        except queue.Empty:
            pass
        except tk.TclError:
            return
        try:
            self.root.after(40, self._poll)
        except tk.TclError:
            pass


HEAD_BG, BORDER = "#eceff3", "#c9ced6"
SELECTED_BG, SELECTED_FG = "#d6e8ff", "#0b3d91"
DISABLED_BG, DISABLED_FG = "#f4f4f4", "#8a8a8a"
ERROR_BG, ERROR_FG = "#fdecec", "#a4262c"
MASKED_BG, MASKED_FG = "#ffefc2", "#7a4b00"
FOCUS = "#1a73e8"


class GridView(ttk.Frame):
    """A spreadsheet-like grid: click or drag cells, click a header to take a whole row or column."""

    def __init__(self, master, get_cell, is_selected, is_masked, on_toggle, on_restore, on_focus, on_edge=None):
        super().__init__(master)
        self.get_cell, self.is_selected, self.is_masked = get_cell, is_selected, is_masked
        self.on_toggle, self.on_restore, self.on_focus = on_toggle, on_restore, on_focus
        self._fitted: dict[tuple[str, int], str] = {}
        self.on_edge = on_edge  # called with (d_row, d_col) when the person scrolls or moves past the shown range
        self.font = tkfont.nametofont("TkDefaultFont")
        self.cell_w = max(96, self.font.measure("0") * 14)
        self.cell_h = self.font.metrics("linespace") + 10
        self.head_h = self.cell_h
        self.head_w = self.font.measure("0") * 4 + 20
        self.range: CellRange | None = None
        self.focus_pos: tuple[int, int] | None = None
        self.anchor: tuple[int, int] | None = None
        self.paint_state: bool | None = None
        self.drag_prev: dict[tuple[str, int, int], tuple[bool, bool]] = {}

        self.corner = tk.Canvas(self, height=self.head_h, highlightthickness=0, bg=HEAD_BG)
        self.cols = tk.Canvas(self, height=self.head_h, highlightthickness=0, bg=HEAD_BG)
        self.rows = tk.Canvas(self, width=self.head_w, highlightthickness=0, bg=HEAD_BG)
        self.body = tk.Canvas(self, highlightthickness=1, highlightbackground=BORDER,
                              highlightcolor=FOCUS, bg="white", takefocus=True)
        self.vbar = ttk.Scrollbar(self, orient="vertical", command=self.body.yview)
        self.hbar = ttk.Scrollbar(self, orient="horizontal", command=self.body.xview)
        self.body.configure(xscrollcommand=self._xscroll, yscrollcommand=self._yscroll)
        self.corner.grid(row=0, column=0, sticky="nsew")
        self.cols.grid(row=0, column=1, sticky="ew")
        self.rows.grid(row=1, column=0, sticky="ns")
        self.body.grid(row=1, column=1, sticky="nsew")
        self.vbar.grid(row=1, column=2, sticky="ns")
        self.hbar.grid(row=2, column=1, sticky="ew")
        self.columnconfigure(1, weight=1)
        self.rowconfigure(1, weight=1)

        self.corner.bind("<Button-1>", lambda _e: self._toggle_all(self._all_keys()))
        self.body.bind("<Button-1>", self._press)
        self.body.bind("<B1-Motion>", self._motion)
        self.body.bind("<ButtonRelease-1>", self._release)
        self.body.bind("<Motion>", self._hover)
        for name, step in (("Left", (0, -1)), ("Right", (0, 1)), ("Up", (-1, 0)), ("Down", (1, 0))):
            self.body.bind(f"<{name}>", lambda _e, s=step: self._move(*s))
        self.body.bind("<space>", lambda _e: self.toggle_focused() or "break")
        self.body.bind("<Control-a>", lambda _e: self._toggle_all(self._all_keys()) or "break")
        self.body.bind("<MouseWheel>", lambda e: self._wheel(e, False))
        self.body.bind("<Shift-MouseWheel>", lambda e: self._wheel(e, True))
        self.body.bind("<Next>", lambda _e: self._edge(1, 0) or "break")
        self.body.bind("<Prior>", lambda _e: self._edge(-1, 0) or "break")
        self.body.bind("<Shift-Next>", lambda _e: self._edge(0, 1) or "break")
        self.body.bind("<Shift-Prior>", lambda _e: self._edge(0, -1) or "break")
        self.body.bind("<Configure>", lambda _e: self.render())
        self.show_message("スプレッドシートのIDまたはURLを貼り付ける")

    # --- scrolling -------------------------------------------------------
    def _xscroll(self, first, last):
        self.hbar.set(first, last)
        self.cols.xview_moveto(first)

    def _yscroll(self, first, last):
        self.vbar.set(first, last)
        self.rows.yview_moveto(first)

    def _edge(self, d_row: int, d_col: int) -> bool:
        if self.range is None or self.on_edge is None:
            return False
        self.on_edge(d_row, d_col)
        return True

    def _wheel(self, event, horizontal: bool) -> None:
        """Scroll inside the shown range; at its end, keep going into the neighbouring rows or columns."""
        step = 1 if event.delta < 0 else -1
        first, last = (self.body.xview() if horizontal else self.body.yview())
        if (step > 0 and last >= 1.0) or (step < 0 and first <= 0.0):
            self._edge(0, step) if horizontal else self._edge(step, 0)
        elif horizontal:
            self.body.xview_scroll(step, "units")
        else:
            self.body.yview_scroll(step, "units")

    # --- content ---------------------------------------------------------
    def show_message(self, text: str) -> None:
        self.range = None
        self.focus_pos = None
        for canvas in (self.corner, self.cols, self.rows, self.body):
            canvas.delete("all")
        self.corner.configure(width=self.head_w)
        self.body.configure(scrollregion=(0, 0, 1, 1))
        self.body.create_text(24, 24, text=text, anchor="nw", fill="#666666", font=self.font, tags="message")

    def set_range(self, requested: CellRange, from_end: tuple[bool, bool] = (False, False)) -> None:
        """Show a range. `from_end` starts at the bottom / right, for a person who scrolled backwards."""
        self.range = requested
        self.head_w = self.font.measure("0") * max(2, len(str(requested.last_row))) + 24
        self.corner.configure(width=self.head_w)
        self.rows.configure(width=self.head_w)
        ncols = requested.last_col - requested.first_col + 1
        nrows = requested.last_row - requested.first_row + 1
        self.body.configure(scrollregion=(0, 0, ncols * self.cell_w, nrows * self.cell_h))
        self.cols.configure(scrollregion=(0, 0, ncols * self.cell_w, self.head_h))
        self.rows.configure(scrollregion=(0, 0, self.head_w, nrows * self.cell_h))
        self.body.xview_moveto(1 if from_end[1] else 0)
        self.body.yview_moveto(1 if from_end[0] else 0)
        self.focus_pos = (requested.last_row if from_end[0] else requested.first_row,
                          requested.last_col if from_end[1] else requested.first_col)
        self._draw_headers()
        self.render()

    def _draw_headers(self) -> None:
        r = self.range
        self.corner.delete("all")
        self.cols.delete("all")
        self.rows.delete("all")
        self.corner.create_rectangle(0, 0, self.head_w, self.head_h, fill=HEAD_BG, outline=BORDER)
        self.corner.create_text(self.head_w / 2, self.head_h / 2, text="全", fill="#555555", font=self.font)
        for col in range(r.first_col, r.last_col + 1):
            x = (col - r.first_col) * self.cell_w
            self.cols.create_rectangle(x, 0, x + self.cell_w, self.head_h, fill=HEAD_BG, outline=BORDER, tags=f"c{col}")
            self.cols.create_text(x + self.cell_w / 2, self.head_h / 2, text=column_label(col),
                                  fill="#333333", font=self.font, tags=f"c{col}")
            self.cols.tag_bind(f"c{col}", "<Button-1>", lambda _e, c=col: self._toggle_all(self._column_keys(c)))
        for row in range(r.first_row, r.last_row + 1):
            y = (row - r.first_row) * self.cell_h
            self.rows.create_rectangle(0, y, self.head_w, y + self.cell_h, fill=HEAD_BG, outline=BORDER, tags=f"r{row}")
            self.rows.create_text(self.head_w / 2, y + self.cell_h / 2, text=str(row),
                                  fill="#333333", font=self.font, tags=f"r{row}")
            self.rows.tag_bind(f"r{row}", "<Button-1>", lambda _e, rw=row: self._toggle_all(self._row_keys(rw)))

    def _fit(self, text: str, width: int) -> str:
        key = (text, width)
        fitted = self._fitted.get(key)
        if fitted is None:
            if len(self._fitted) > 5000:  # re-rendering a selection repeats the same cells; bound the memory
                self._fitted.clear()
            fitted = self._fitted[key] = self._fit_uncached(text, width)
        return fitted

    def _fit_uncached(self, text: str, width: int) -> str:
        text = re.sub(r"[\r\n\t]+", " ", text)
        if self.font.measure(text) <= width:
            return text
        low, high = 0, len(text)
        while low < high:
            mid = (low + high + 1) // 2
            if self.font.measure(text[:mid] + "…") <= width:
                low = mid
            else:
                high = mid - 1
        return text[:low] + "…"

    def render(self) -> None:
        r = self.range
        if r is None:
            return
        self.body.delete("cell")
        pad = 6
        for row in range(r.first_row, r.last_row + 1):
            for col in range(r.first_col, r.last_col + 1):
                x = (col - r.first_col) * self.cell_w
                y = (row - r.first_row) * self.cell_h
                candidate = self.get_cell(r.sheet, row, col)
                selected = self.is_selected((r.sheet, row, col))
                fill, fg, text, anchor = "white", "#222222", "", "w"
                tx = x + pad
                if candidate is not None:
                    text = candidate.display_value
                    if candidate.value_type == "number":
                        anchor, tx = "e", x + self.cell_w - pad
                    if candidate.value_type == "error":
                        fill, fg, text = ERROR_BG, ERROR_FG, candidate.display_value or "エラー"
                    elif not candidate.selectable:
                        fill, fg = DISABLED_BG, DISABLED_FG
                else:
                    fill = DISABLED_BG
                if selected:
                    masked = self.is_masked((r.sheet, row, col))
                    fill, fg = (MASKED_BG, MASKED_FG) if masked else (SELECTED_BG, SELECTED_FG)
                    text = ("◐ " if masked else "✓ ") + text
                    anchor, tx = "w", x + pad
                self.body.create_rectangle(x, y, x + self.cell_w, y + self.cell_h, fill=fill, outline=BORDER, tags="cell")
                if text:
                    self.body.create_text(tx, y + self.cell_h / 2, text=self._fit(text, self.cell_w - 2 * pad),
                                          anchor=anchor, fill=fg, font=self.font, tags="cell")
        if self.focus_pos is not None:
            frow, fcol = self.focus_pos
            x = (fcol - r.first_col) * self.cell_w
            y = (frow - r.first_row) * self.cell_h
            self.body.create_rectangle(x + 1, y + 1, x + self.cell_w - 1, y + self.cell_h - 1,
                                       outline=FOCUS, width=2, tags="cell")

    # --- keys of cells that can be chosen ---------------------------------
    def _selectable(self, row: int, col: int):
        candidate = self.get_cell(self.range.sheet, row, col)
        return (self.range.sheet, row, col) if candidate is not None and candidate.selectable else None

    def _keys(self, rows, cols):
        keys = []
        for row in rows:
            for col in cols:
                key = self._selectable(row, col)
                if key is not None:
                    keys.append(key)
        return keys

    def _all_keys(self):
        r = self.range
        return [] if r is None else self._keys(range(r.first_row, r.last_row + 1), range(r.first_col, r.last_col + 1))

    def _column_keys(self, col):
        r = self.range
        return self._keys(range(r.first_row, r.last_row + 1), [col])

    def _row_keys(self, row):
        r = self.range
        return self._keys([row], range(r.first_col, r.last_col + 1))

    def _toggle_all(self, keys) -> str:
        if keys:
            self.on_toggle(keys, not all(self.is_selected(k) for k in keys))
        return "break"

    def select_visible(self, state: bool) -> None:
        keys = self._all_keys()
        if keys:
            self.on_toggle(keys, state)

    # --- mouse and keyboard ----------------------------------------------
    def _pos(self, event):
        r = self.range
        if r is None:
            return None
        col = r.first_col + int(self.body.canvasx(event.x) // self.cell_w)
        row = r.first_row + int(self.body.canvasy(event.y) // self.cell_h)
        if not (r.first_row <= row <= r.last_row and r.first_col <= col <= r.last_col):
            return None
        return row, col

    def _set_focus(self, pos) -> None:
        self.focus_pos = pos
        self.on_focus(self.range.sheet, *pos, self.get_cell(self.range.sheet, *pos))

    def _press(self, event) -> None:
        self.body.focus_set()
        pos = self._pos(event)
        if pos is None:
            return
        self.drag_prev = {}
        if getattr(event, "state", 0) & 0x1 and self.focus_pos is not None:
            # Shift+click: take the rectangle from the previously clicked cell, so a long range needs no dragging
            self.anchor, self.paint_state = self.focus_pos, True
            self._paint(self.anchor, pos)
            self._set_focus(pos)
            return
        self.anchor = pos
        key = self._selectable(*pos)
        self.paint_state = None if key is None else not self.is_selected(key)
        self._set_focus(pos)
        if self.paint_state is None:
            self.render()
        else:
            self._paint(pos, pos)

    def _motion(self, event) -> None:
        pos = self._pos(event)
        if pos is None or self.anchor is None or pos == self.focus_pos:
            return  # still in the same cell: nothing to repaint
        if self.paint_state is not None:
            self._paint(self.anchor, pos)
        self._set_focus(pos)

    def _release(self, _event) -> None:
        self.anchor = None
        self.paint_state = None
        self.drag_prev = {}

    def _hover(self, event) -> None:
        if self.anchor is None:
            pos = self._pos(event)
            if pos is not None:
                self.on_focus(self.range.sheet, *pos, self.get_cell(self.range.sheet, *pos))

    def _paint(self, first, last) -> None:
        rows = range(min(first[0], last[0]), max(first[0], last[0]) + 1)
        cols = range(min(first[1], last[1]), max(first[1], last[1]) + 1)
        keys = self._keys(rows, cols)
        inside = set(keys)
        for key, (was_selected, was_masked) in list(self.drag_prev.items()):
            if key not in inside:
                self.on_restore(key, was_selected, was_masked)
                del self.drag_prev[key]
        for key in keys:
            self.drag_prev.setdefault(key, (self.is_selected(key), self.is_masked(key)))
        self.on_toggle(keys, bool(self.paint_state))

    def toggle_focused(self) -> bool:
        if self.range is None or self.focus_pos is None:
            return False
        key = self._selectable(*self.focus_pos)
        if key is not None:
            self.on_toggle([key], not self.is_selected(key))
        return True

    def _move(self, d_row: int, d_col: int) -> str:
        r = self.range
        if r is None or self.focus_pos is None:
            return "break"
        row = min(max(self.focus_pos[0] + d_row, r.first_row), r.last_row)
        col = min(max(self.focus_pos[1] + d_col, r.first_col), r.last_col)
        if (row, col) == self.focus_pos:
            self._edge(d_row, d_col)  # already at the edge of the shown range: go on into the next rows or columns
            return "break"
        self._set_focus((row, col))
        self._see(row, col)
        self.render()
        return "break"

    def _see(self, row: int, col: int) -> None:
        r = self.range
        total_w = (r.last_col - r.first_col + 1) * self.cell_w
        total_h = (r.last_row - r.first_row + 1) * self.cell_h
        x0, y0 = (col - r.first_col) * self.cell_w, (row - r.first_row) * self.cell_h
        left, top = self.body.canvasx(0), self.body.canvasy(0)
        width, height = self.body.winfo_width(), self.body.winfo_height()
        if x0 < left:
            self.body.xview_moveto(x0 / total_w)
        elif x0 + self.cell_w > left + width:
            self.body.xview_moveto((x0 + self.cell_w - width) / total_w)
        if y0 < top:
            self.body.yview_moveto(y0 / total_h)
        elif y0 + self.cell_h > top + height:
            self.body.yview_moveto((y0 + self.cell_h - height) / total_h)


class ConfirmDialog(tk.Toplevel):
    """Final check: the exact values that will be written to the JSON handed to the AI."""

    def __init__(self, parent, candidates: list[Candidate], masked_count: int = 0):
        super().__init__(parent)
        self.title("AIへ渡す値の最終確認")
        self.transient(parent)
        self.result = False
        self.candidates = candidates
        self.geometry("860x560")
        self.minsize(640, 420)

        frame = ttk.Frame(self, padding=14)
        frame.pack(fill="both", expand=True)
        buttons = ttk.Frame(frame)
        buttons.pack(side="bottom", fill="x", pady=(10, 0))
        ttk.Button(buttons, text="保存先を選んで保存", command=self._accept).pack(side="right")
        ttk.Button(buttons, text="戻って選び直す", command=self._cancel).pack(side="right", padx=8)
        ttk.Label(
            frame, wraplength=800, justify="left",
            text=(f"次の {len(candidates)} 件の値が，AIへ渡すJSONに含まれる．"
                  + (f"うち {masked_count} 件は〈仮名n〉に置き換え済みで，元の値は保存されない．" if masked_count else "")
                  + "内容を確認してから保存する．"),
        ).pack(side="top", anchor="w", pady=(0, 8))
        details = ttk.LabelFrame(frame, text="選択行の全文", padding=6)
        details.pack(side="bottom", fill="x", pady=(8, 0))
        self.details = tk.Text(details, height=5, wrap="char", state="disabled")
        self.details.pack(fill="x")
        table_frame = ttk.Frame(frame)
        table_frame.pack(side="top", fill="both", expand=True)
        columns = ("sheet", "cell", "type", "value")
        self.table = ttk.Treeview(table_frame, columns=columns, show="headings", selectmode="browse")
        for key, label, width in (("sheet", "シート", 160), ("cell", "セル", 70), ("type", "型", 80), ("value", "保存される値", 480)):
            self.table.heading(key, text=label)
            self.table.column(key, width=width, minwidth=60, stretch=key == "value")
        scrollbar = ttk.Scrollbar(table_frame, orient="vertical", command=self.table.yview)
        self.table.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        self.table.pack(side="left", fill="both", expand=True)
        for index, candidate in enumerate(candidates):
            self.table.insert("", "end", iid=str(index), values=(
                candidate.sheet, candidate.cell, candidate.value_type, one_line(stored_text(candidate), 200)))
        self.table.bind("<<TreeviewSelect>>", self._show_details)
        self.protocol("WM_DELETE_WINDOW", self._cancel)
        self.bind("<Escape>", lambda _e: self._cancel())
        self.grab_set()

    def _show_details(self, _event=None) -> None:
        selected = self.table.selection()
        self.details.configure(state="normal")
        self.details.delete("1.0", "end")
        if selected:
            self.details.insert("1.0", candidate_details(self.candidates[int(selected[0])]))
        self.details.configure(state="disabled")

    def _accept(self) -> None:
        self.result = True
        self.destroy()

    def _cancel(self) -> None:
        self.result = False
        self.destroy()

    def show(self) -> bool:
        self.wait_window(self)
        return self.result


class CommandDialog(tk.Toplevel):
    """After saving: where the file is and the command that merges it into the structure output."""

    def __init__(self, parent, saved: Path, count: int, command: str):
        super().__init__(parent)
        self.title("保存した")
        self.transient(parent)
        self.geometry("820x260")
        self.minsize(560, 220)
        frame = ttk.Frame(self, padding=14)
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, wraplength=760, justify="left",
                  text=f"{count} 件を保存した．\n{saved}\n\n構造出力と合わせるには，プロジェクトのフォルダで次を実行する．").pack(anchor="w")
        text = tk.Text(frame, height=4, wrap="char")
        text.insert("1.0", command)
        text.configure(state="disabled")
        text.pack(fill="x", pady=8)
        buttons = ttk.Frame(frame)
        buttons.pack(fill="x")
        ttk.Button(buttons, text="閉じる", command=self.destroy).pack(side="right")
        ttk.Button(buttons, text="コマンドをコピー", command=lambda: self._copy(command)).pack(side="right", padx=8)
        self.bind("<Escape>", lambda _e: self.destroy())

    def _copy(self, command: str) -> None:
        self.clipboard_clear()
        self.clipboard_append(command)


class CellReview:
    def __init__(self, root: tk.Tk, client_factory=None, worker=None, suggestion: Suggestion | None = None):
        self.root = root
        self.suggestion = suggestion or Suggestion()
        self.loading = False
        self.pending_end = (False, False)
        self.client_factory = client_factory or (lambda: gspread.service_account(scopes=[structure.READONLY]))
        self.client = None
        self.worker = worker or ThreadWorker(root)
        self.store = SelectionStore()
        self.sheets: list[SheetInfo] = []
        self.current: SheetInfo | None = None
        self.current_range: CellRange | None = None
        self.request_id = 0
        self.saved_keys: frozenset = frozenset()
        self._badges: tuple = ()
        self.id_text = tk.StringVar()
        self.range_text = tk.StringVar()
        self.status = tk.StringVar(value="スプレッドシートのIDまたはURLを貼り付けて Enter を押す")
        self.count_text = tk.StringVar(value="選択中 0 件")
        self.mask_mode = tk.BooleanVar(value=False)
        self.detail_text = tk.StringVar(value="")
        self._build()

    # --- layout ----------------------------------------------------------
    def _build(self) -> None:
        root = self.root
        root.title("スプレッドシートのセル確認")
        width = min(1240, max(900, root.winfo_screenwidth() - 80))
        height = min(780, max(560, root.winfo_screenheight() - 120))
        root.geometry(f"{width}x{height}")
        root.minsize(860, 540)
        style = ttk.Style(root)
        if "clam" in style.theme_names():
            style.theme_use("clam")
        style.configure("Hint.TLabel", foreground="#555555")
        style.configure("Status.TLabel", foreground="#333333")
        style.configure("Treeview", rowheight=26)

        outer = ttk.Frame(root, padding=(14, 10))
        outer.pack(fill="both", expand=True)

        top = ttk.Frame(outer)
        top.pack(side="top", fill="x")
        ttk.Label(top, text="スプレッドシートのIDまたはURL").pack(side="left", padx=(0, 10))
        self.id_entry = ttk.Entry(top, textvariable=self.id_text)
        self.id_entry.pack(side="left", fill="x", expand=True)
        self.load_button = ttk.Button(top, text="読み込む", command=self.on_id_submit)
        self.load_button.pack(side="left", padx=(10, 0))
        self.hint = ttk.Label(
            outer, style="Hint.TLabel", justify="left",
            text="表示した値はこのPCで見るだけである．AIへ渡る値は，選んで保存したセルに限る．",
        )
        self.hint.pack(side="top", fill="x", pady=(6, 8))
        outer.bind("<Configure>", lambda e: self.hint.configure(wraplength=max(300, e.width - 40)))
        self._build_suggestions(outer)

        # The footer is packed before the body so a short window can never squeeze it out.
        footer = ttk.Frame(outer)
        footer.pack(side="bottom", fill="x", pady=(8, 0))
        ttk.Label(footer, textvariable=self.count_text, font=("", 10, "bold")).pack(side="left")
        self.save_button = ttk.Button(footer, text="保存…", command=self.save, state="disabled")
        self.save_button.pack(side="right")
        ttk.Button(footer, text="選択をすべて解除", command=self.clear_all).pack(side="right", padx=8)
        ttk.Label(footer, textvariable=self.status, style="Status.TLabel").pack(side="left", padx=(16, 8), fill="x", expand=True)

        body = ttk.PanedWindow(outer, orient="horizontal")
        body.pack(side="top", fill="both", expand=True)
        left = ttk.Frame(body)
        ttk.Label(left, text="シート").pack(anchor="w", pady=(0, 4))
        list_frame = ttk.Frame(left)
        list_frame.pack(fill="both", expand=True)
        self.sheet_list = tk.Listbox(list_frame, width=26, exportselection=False, activestyle="none",
                                     borderwidth=1, relief="solid", highlightthickness=0)
        list_scroll = ttk.Scrollbar(list_frame, orient="vertical", command=self.sheet_list.yview)
        self.sheet_list.configure(yscrollcommand=list_scroll.set)
        list_scroll.pack(side="right", fill="y")
        self.sheet_list.pack(side="left", fill="both", expand=True)
        self.sheet_list.bind("<<ListboxSelect>>", self.on_sheet_click)
        body.add(left, weight=0)

        right = ttk.Frame(body)
        bar = ttk.Frame(right)
        bar.pack(side="top", fill="x", pady=(0, 6))
        ttk.Label(bar, text="範囲").pack(side="left")
        self.range_entry = ttk.Entry(bar, textvariable=self.range_text, width=14)
        self.range_entry.pack(side="left", padx=(6, 4))
        self.range_entry.bind("<Return>", lambda _e: self.on_range_submit())
        ttk.Button(bar, text="表示", command=self.on_range_submit).pack(side="left")
        ttk.Button(bar, text="▲ 前の行", command=lambda: self.page(-1)).pack(side="left", padx=(12, 2))
        ttk.Button(bar, text="次の行 ▼", command=lambda: self.page(1)).pack(side="left")
        ttk.Button(bar, text="◀ 左の列", command=lambda: self.page(-1, columns=True)).pack(side="left", padx=(8, 2))
        ttk.Button(bar, text="右の列 ▶", command=lambda: self.page(1, columns=True)).pack(side="left")
        ttk.Button(bar, text="見出し行", command=self.show_header).pack(side="left", padx=(12, 0))
        mode = ttk.Frame(right)
        mode.pack(side="top", fill="x", pady=(0, 6))
        ttk.Checkbutton(
            mode, variable=self.mask_mode,
            text="文字列を仮名にして取り込む（名前・ID用．チェック中に選んだ文字列セルが対象）",
        ).pack(side="left")
        ttk.Button(mode, text="表示中を解除", command=lambda: self.grid.select_visible(False)).pack(side="right")
        ttk.Button(mode, text="表示中を全選択", command=lambda: self.grid.select_visible(True)).pack(side="right", padx=(0, 6))
        usage = ttk.Label(right, style="Hint.TLabel", justify="left", text=(
            f"クリック・ドラッグでセルを選ぶ（Shiftを押しながらクリックすると，前に触れたセルからの範囲を選ぶ）．"
            f"行番号・列の見出しで行・列ごと選ぶ．矢印キーとスペースでも操作できる．"
            f"ホイール・PageUp/PageDown・矢印キーで端まで進むと，続きの行が読み込まれる（Shiftを加えると列）．"
            f"◐ は仮名化して保存するセルで，同じ文字列は同じ〈仮名n〉になる（元の値は保存されない）．"
            f"空欄とエラーは取り込めない．1回の表示は最大{MAX_CELLS}セル．"
        ))
        usage.pack(side="bottom", fill="x", pady=(6, 0))
        detail = ttk.Label(right, textvariable=self.detail_text, style="Status.TLabel", justify="left")
        detail.pack(side="bottom", fill="x", pady=(6, 0))
        right.bind("<Configure>", lambda e: [w.configure(wraplength=max(240, e.width - 12)) for w in (usage, detail)])
        self.grid = GridView(right, self.store.get, self.store.is_selected, self.store.is_masked,
                             self.on_toggle, self.on_restore, self.on_focus_cell, self.on_edge)
        self.grid.pack(side="top", fill="both", expand=True)
        body.add(right, weight=1)

        self.id_entry.bind("<Return>", lambda _e: self.on_id_submit())
        self.id_entry.bind("<<Paste>>", lambda _e: self.root.after(60, self.on_id_submit))
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        if self.suggestion.spreadsheet_id:
            self.id_text.set(self.suggestion.spreadsheet_id)
            self.status.set("提案されたIDが入っている．「読み込む」を押すと，シート一覧と最初の提案範囲が表示される")
            self.load_button.focus_set()
        else:
            self.id_entry.focus_set()

    def _build_suggestions(self, parent) -> None:
        """The AI's proposal: a note and one button per range. Choosing a button only shows that range."""
        s = self.suggestion
        if not (s.reason or s.ranges):
            return
        frame = ttk.LabelFrame(parent, text="AIからの提案（表示するだけで，選択や保存は行われない）", padding=(8, 4))
        frame.pack(side="top", fill="x", pady=(0, 8))
        if s.reason:
            ttk.Label(frame, text=s.reason, wraplength=900, justify="left").pack(anchor="w")
        if s.ranges:
            row = ttk.Frame(frame)
            row.pack(anchor="w", fill="x", pady=(4, 0))
            ttk.Label(row, text="見る範囲:").pack(side="left", padx=(0, 6))
            for requested in s.ranges:
                ttk.Button(row, text=f"{requested.sheet}  {requested.cells_a1}",
                           command=lambda r=requested: self.show_suggested(r)).pack(side="left", padx=(0, 6))

    def show_suggested(self, requested: CellRange) -> None:
        if not self.sheets:
            self.status.set("先にスプレッドシートを読み込む")
            return
        sheet = next((s for s in self.sheets if s.title == requested.sheet and s.has_grid), None)
        if sheet is None:
            self.status.set(f"提案のシート「{requested.sheet}」がこのスプレッドシートにない")
            return
        changed = self.current is None or self.current.title != sheet.title
        self.current = sheet
        if changed:
            self.refresh_sheet_list(force=True)
        self.load_range(requested)

    # --- loading ---------------------------------------------------------
    def _client(self):
        if self.client is None:
            self.client = self.client_factory()
        return self.client

    def _next_request(self) -> int:
        self.request_id += 1
        return self.request_id

    def _busy(self, message: str) -> None:
        self.status.set(message)
        self.root.configure(cursor="watch")

    def _idle(self, message: str) -> None:
        self.status.set(message)
        self.root.configure(cursor="")

    def on_id_submit(self) -> None:
        text = self.id_text.get()
        spreadsheet_id = extract_spreadsheet_id(text)
        if spreadsheet_id is None:
            if text.strip():
                self.status.set("IDまたはURLの形式を確認する（URLは /spreadsheets/d/ を含むもの）")
            return
        if spreadsheet_id == self.store.spreadsheet_id and self.sheets:
            self.id_text.set(spreadsheet_id)
            return
        if self.store.count and not messagebox.askokcancel(
            "確認", f"別のスプレッドシートを読み込むと，選択中の {self.store.count} 件は破棄される．続けるか？", parent=self.root,
        ):
            return
        self.id_text.set(spreadsheet_id)
        token = self._next_request()
        self._busy("シート一覧を読み込み中…")
        self.worker.submit(
            lambda: fetch_sheets(self._client(), spreadsheet_id),
            lambda result, exc: self._sheets_loaded(token, spreadsheet_id, result, exc),
        )

    def _sheets_loaded(self, token: int, spreadsheet_id: str, sheets, exc) -> None:
        if token != self.request_id:
            return
        self.loading = False
        if exc is not None:
            self._idle(describe_error(exc))
            return
        self.store.reset(spreadsheet_id, [sheet.title for sheet in sheets])
        self.sheets = sheets
        self.current = None
        self.current_range = None
        self.saved_keys = frozenset()
        self.detail_text.set("")
        self.grid.show_message("シートを選ぶと，最初の範囲が表示される")
        self.refresh_sheet_list(force=True)
        self.refresh_selection()
        first = next((i for i, sheet in enumerate(sheets) if sheet.has_grid and not sheet.hidden),
                     next((i for i, sheet in enumerate(sheets) if sheet.has_grid), None))
        if first is None:
            self._idle("セルを持つシートがない")
            return
        self._idle(f"{len(sheets)} シートを読み込んだ")
        suggested = next((r for r in self.suggestion.ranges
                          if any(s.title == r.sheet and s.has_grid for s in sheets)), None)
        if suggested is not None:
            self.show_suggested(suggested)
            return
        self.sheet_list.selection_set(first)
        self.select_sheet(first)

    def on_sheet_click(self, _event=None) -> None:
        selection = self.sheet_list.curselection()
        if selection:
            self.select_sheet(selection[0])

    def select_sheet(self, index: int) -> None:
        sheet = self.sheets[index]
        if not sheet.has_grid:
            self.status.set("このシートはセルを持たない（グラフ等）ため表示できない")
            self.refresh_sheet_list(force=True)
            return
        if self.current is not None and sheet.title == self.current.title:
            return
        self.current = sheet
        self.load_range(default_range(sheet))

    def show_header(self) -> None:
        if self.current is not None:
            self.load_range(header_range(self.current))

    def page(self, direction: int, columns: bool = False) -> None:
        if self.current_range is None or self.loading:
            return
        target = (page_columns if columns else page_range)(self.current_range, direction, self.current)
        if target is None:
            self.status.set("これ以上，その方向に" + ("列がない" if columns else "行がない"))
            return
        self.pending_end = (direction < 0 and not columns, direction < 0 and columns)
        self.load_range(target)

    def on_edge(self, d_row: int, d_col: int) -> None:
        """The grid was scrolled or moved past its end: show the neighbouring rows or columns."""
        if d_row:
            self.page(d_row)
        elif d_col:
            self.page(d_col, columns=True)

    def on_range_submit(self) -> None:
        if self.current is None:
            self.status.set("先にシートを選ぶ")
            return
        text = self.range_text.get().strip()
        if "!" in text:
            self.status.set("範囲にはA1形式だけを入力する（例: A1:D10）")
            return
        try:
            requested = parse_range(f"'{self.current.title.replace(chr(39), chr(39) * 2)}'!{text}")
        except ValueError as exc:
            self.status.set(str(exc))
            return
        self.load_range(requested)

    def load_range(self, requested: CellRange) -> None:
        spreadsheet_id = self.store.spreadsheet_id
        if spreadsheet_id is None:
            return
        token = self._next_request()
        self.loading = True
        self.range_text.set(requested.cells_a1)
        self._busy(f"{requested.sheet} の {requested.cells_a1} を読み込み中…")
        self.worker.submit(
            lambda: fetch_candidates(self._client(), spreadsheet_id, requested),
            lambda result, exc: self._range_loaded(token, requested, result, exc),
        )

    def _range_loaded(self, token: int, requested: CellRange, candidates, exc) -> None:
        if token != self.request_id:
            return
        self.loading = False
        from_end, self.pending_end = self.pending_end, (False, False)
        if exc is not None:
            self._idle(describe_error(exc))
            return
        dropped = self.store.update(requested, candidates)
        self.current_range = requested
        self.grid.set_range(requested, from_end)
        self.detail_text.set("")
        self.refresh_selection()
        message = f"{requested.sheet} の {requested.cells_a1} を表示中"
        if dropped:
            message += f"．シート側で値が変わった {dropped} 件の選択を解除した"
        self._idle(message)

    # --- selection -------------------------------------------------------
    def on_toggle(self, keys, state: bool) -> None:
        self.store.set_selected(keys, state, masked=self.mask_mode.get())
        self.refresh_selection()

    def on_restore(self, key, selected: bool, masked: bool) -> None:
        self.store.restore(key, selected, masked)
        self.refresh_selection()

    def on_focus_cell(self, sheet: str, row: int, col: int, candidate: Candidate | None) -> None:
        name = f"{sheet}!{cell(row, col)}"
        if candidate is None or candidate.value_type == "blank":
            self.detail_text.set(f"{name} ｜ 空欄（取り込めない）")
        elif candidate.value_type == "error":
            self.detail_text.set(f"{name} ｜ エラー: {candidate.error_type}（取り込めない）")
        elif not candidate.selectable:
            self.detail_text.set(f"{name} ｜ 取り込めない値")
        else:
            self.detail_text.set(
                f"{name} ｜ {SOURCE_LABELS[candidate.source]} ｜ {candidate.value_type} ｜ "
                f"保存値: {one_line(stored_text(candidate), 160)}"
            )

    def refresh_selection(self) -> None:
        count = self.store.count
        detail = []
        if count:
            detail.append(f"{self.store.sheet_count} シート")
            if self.store.masked_count:
                detail.append(f"うち仮名化 {self.store.masked_count}")
        self.count_text.set(f"選択中 {count} 件" + (f"（{'，'.join(detail)}）" if detail else ""))
        self.save_button.configure(state="normal" if count else "disabled")
        self.refresh_sheet_list()
        self.grid.render()

    def refresh_sheet_list(self, force: bool = False) -> None:
        badges = tuple(self.store.count_for(sheet.title) for sheet in self.sheets)
        if not force and badges == self._badges:
            return
        self._badges = badges
        self.sheet_list.delete(0, "end")
        for index, sheet in enumerate(self.sheets):
            label = sheet.title + ("（非表示）" if sheet.hidden else "") + (f"   ✓{badges[index]}" if badges[index] else "")
            self.sheet_list.insert("end", label)
            if not sheet.has_grid:
                self.sheet_list.itemconfig(index, fg="#999999")
        if self.current is not None:
            for index, sheet in enumerate(self.sheets):
                if sheet.title == self.current.title:
                    self.sheet_list.selection_set(index)
                    self.sheet_list.see(index)

    def clear_all(self) -> None:
        if self.store.count and messagebox.askokcancel(
            "確認", f"選択中の {self.store.count} 件をすべて解除するか？", parent=self.root,
        ):
            self.store.clear()
            self.refresh_selection()

    # --- saving ----------------------------------------------------------
    def confirm_values(self, candidates: list[Candidate]) -> bool:
        return ConfirmDialog(self.root, candidates, self.store.masked_count).show()

    def choose_destination(self) -> str:
        output = Path.cwd() / "output"
        try:
            output.mkdir(exist_ok=True)
        except OSError:
            output = Path.cwd()
        name = f"reviewed-cells-{datetime.now():%Y%m%d-%H%M%S}.json"
        suggested = self.suggestion.save_as
        if suggested is not None:
            # a suggestion only fills in the dialog: the folder must already exist, and the person can change both
            if suggested.parent.is_dir():
                output = suggested.parent
            name = suggested.name or name
        return filedialog.asksaveasfilename(
            parent=self.root,
            title="承認済みセルJSONの保存先",
            initialdir=str(output),
            initialfile=name,
            defaultextension=".json",
            filetypes=[("JSON", "*.json")],
        )

    def save(self) -> None:
        if self.store.spreadsheet_id is None or not self.store.count:
            self.status.set("保存するセルを選択する")
            return
        candidates = self.store.selected_candidates()
        if not self.confirm_values(candidates):
            return
        destination = self.choose_destination()
        if not destination:
            return
        payload = self.store.payload()
        try:
            write_payload(destination, payload)
        except FileExistsError:
            self.status.set("同名ファイルが既にあるため保存しなかった．別の名前を使う")
            return
        except OSError as exc:
            self.status.set(f"保存失敗（{type(exc).__name__}）")
            return
        self.saved_keys = self.store.selected_keys()
        saved = Path(destination)
        self.status.set(f"承認した {len(payload['cells'])} 件を保存した: {saved}")
        CommandDialog(self.root, saved, len(payload["cells"]), follow_up_command(self.store.spreadsheet_id, saved))

    def on_close(self) -> None:
        if self.store.count and self.store.selected_keys() != self.saved_keys and not messagebox.askokcancel(
            "確認", f"選択中の {self.store.count} 件はまだ保存されていない．閉じるか？", parent=self.root,
        ):
            return
        self.root.destroy()


def main(argv=None, prog=None) -> None:
    parser = build_parser(prog)
    suggestion = suggestion_from_args(parser, parser.parse_args(argv))
    root = tk.Tk()
    CellReview(root, suggestion=suggestion)
    root.mainloop()


if __name__ == "__main__":
    main()
