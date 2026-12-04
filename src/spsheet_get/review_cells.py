"""Human-reviewed selection of values from an explicit Google Sheets range."""

from __future__ import annotations

import json
import math
import re
import tkinter as tk
from dataclasses import dataclass
from tkinter import filedialog, ttk

import gspread

from . import structure

MAX_CELLS = 200
MAX_COLUMN = 18_278
FIELDS = (
    "sheets(properties(title),data(startRow,startColumn,rowData(values("
    "userEnteredValue(stringValue,numberValue,boolValue,formulaValue),"
    "effectiveValue(stringValue,numberValue,boolValue,errorValue(type)),formattedValue))))"
)
CELL = re.compile(r"^\$?([A-Z]{1,3})\$?([1-9][0-9]*)$")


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
        return f"'{quoted_sheet}'!{cell(self.first_row, self.first_col)}:{cell(self.last_row, self.last_col)}"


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
            item = {
                "sheet": candidate.sheet,
                "cell": candidate.cell,
                "source": candidate.source,
                "value_type": candidate.value_type,
                "value": candidate.value,
                "display_value": candidate.display_value,
            }
            if candidate.error_type is not None:
                item["error_type"] = candidate.error_type
            cells.append(item)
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


def candidate_details(candidate: Candidate) -> str:
    source = {
        "formula": "数式の計算結果",
        "input": "直接入力",
        "calculated": "計算結果（配列等）",
        "blank": "空欄",
    }[candidate.source]
    stored = json.dumps(candidate.value, ensure_ascii=False, allow_nan=False) if candidate.selectable else "—"
    lines = [
        f"セル: {candidate.sheet}!{candidate.cell}",
        f"種類: {source} / {candidate.value_type}",
        f"表示値: {candidate.display_value}",
        f"保存値: {stored}",
    ]
    if candidate.error_type is not None:
        lines.append(f"エラー種別: {candidate.error_type}")
    return "\n".join(lines)


class CellReview:
    def __init__(self, root: tk.Tk):
        self.root = root
        root.title("スプレッドシートのセル確認")
        root.geometry("1100x720")
        root.minsize(760, 480)
        self.spreadsheet_id = tk.StringVar()
        self.a1_range = tk.StringVar(value="A1:D10")
        self.status = tk.StringVar(value="スプレッドシートIDを入力し，シート一覧を読み込む")
        self.candidates: list[Candidate] = []
        self.selections: list[bool] = []
        self.requested_ranges: list[CellRange] = []
        self.sheet_names: list[str] = []
        self.client = None
        self.sheets_spreadsheet_id: str | None = None
        self.loaded_spreadsheet_id: str | None = None

        style = ttk.Style(root)
        if "clam" in style.theme_names():
            style.theme_use("clam")
        style.configure("Title.TLabel", font=("Segoe UI", 15, "bold"))
        style.configure("Hint.TLabel", foreground="#555555")
        style.configure("Treeview", rowheight=28)

        outer = ttk.Frame(root, padding=18)
        outer.pack(fill="both", expand=True)
        ttk.Label(outer, text="確認するセルを選ぶ", style="Title.TLabel").pack(anchor="w")
        ttk.Label(
            outer,
            text="シートと範囲を指定して追加し，必要なセルをまとめて保存する．1範囲は最大200セル．表示した値はこのPCに取得され，選択値はAIへ渡すJSONに含まれる．",
            style="Hint.TLabel",
            wraplength=1000,
        ).pack(anchor="w", pady=(4, 14))

        source = ttk.LabelFrame(outer, text="対象", padding=12)
        source.pack(fill="x")
        ttk.Label(source, text="スプレッドシートID").grid(row=0, column=0, sticky="w", padx=(0, 10), pady=4)
        self.id_entry = ttk.Entry(source, textvariable=self.spreadsheet_id)
        self.id_entry.grid(row=0, column=1, sticky="ew", pady=4)
        self.sheets_button = ttk.Button(source, text="シート一覧を読み込む", command=self.load_sheets)
        self.sheets_button.grid(row=0, column=2, padx=(10, 0), pady=4)
        ttk.Label(source, text="シート名").grid(row=1, column=0, sticky="w", padx=(0, 10), pady=4)
        self.sheet_name = tk.StringVar()
        self.sheet_picker = ttk.Combobox(source, textvariable=self.sheet_name, state="readonly", width=36)
        self.sheet_picker.grid(row=1, column=1, sticky="w", pady=4)
        ttk.Label(source, text="セル範囲").grid(row=2, column=0, sticky="w", padx=(0, 10), pady=4)
        self.range_entry = ttk.Entry(source, textvariable=self.a1_range, width=28)
        self.range_entry.grid(row=2, column=1, sticky="w", pady=4)
        ttk.Label(source, text="例: A1:D10", style="Hint.TLabel").grid(row=2, column=2, sticky="w", padx=(10, 0), pady=4)
        self.preview_button = ttk.Button(source, text="範囲を追加", command=self.preview, state="disabled")
        self.preview_button.grid(row=0, column=3, rowspan=3, padx=(14, 0), pady=4, sticky="ns")
        source.columnconfigure(1, weight=1)

        review = ttk.LabelFrame(outer, text="内容の確認", padding=8)
        review.pack(fill="both", expand=True, pady=(14, 10))
        controls = ttk.Frame(review)
        controls.pack(fill="x", pady=(0, 8))
        ttk.Label(
            controls,
            text="左端をクリックして選択する．行・列をまとめて扱う場合は対象範囲を指定する．",
            style="Hint.TLabel",
        ).pack(side="left", padx=4)
        ttk.Button(controls, text="表示中を全選択", command=self.select_all).pack(side="right", padx=(6, 0))
        ttk.Button(controls, text="全解除", command=self.clear_selection).pack(side="right")
        columns = ("approve", "sheet", "cell", "source", "type", "display", "stored")
        self.table = ttk.Treeview(review, columns=columns, show="headings", selectmode="browse")
        for key, label, width, anchor in (
            ("approve", "取込", 55, "center"),
            ("sheet", "シート", 150, "w"),
            ("cell", "セル", 90, "center"),
            ("source", "種類", 130, "w"),
            ("type", "値の型", 90, "center"),
            ("display", "シート上の表示", 280, "w"),
            ("stored", "保存される値", 360, "w"),
        ):
            self.table.heading(key, text=label)
            self.table.column(key, width=width, minwidth=55, anchor=anchor, stretch=key in ("display", "stored"))
        self.table.tag_configure("odd", background="#f5f7fa")
        self.table.tag_configure("disabled", foreground="#888888")
        table_frame = ttk.Frame(review)
        table_frame.pack(fill="both", expand=True)
        self.table.pack(in_=table_frame, side="left", fill="both", expand=True)
        scrollbar = ttk.Scrollbar(review, orient="vertical", command=self.table.yview)
        scrollbar.pack(in_=table_frame, side="right", fill="y")
        self.table.configure(yscrollcommand=scrollbar.set)
        self.table.bind("<Button-1>", self.toggle_approval)
        self.table.bind("<<TreeviewSelect>>", self.show_selected_details)
        self.table.bind("<space>", self.toggle_focused_approval)
        self.table.bind("<Return>", self.toggle_focused_approval)

        details = ttk.LabelFrame(outer, text="選択行の全文", padding=8)
        details.pack(fill="x", pady=(0, 10))
        self.details_text = tk.Text(details, height=6, wrap="char", state="disabled")
        details_scrollbar = ttk.Scrollbar(details, orient="vertical", command=self.details_text.yview)
        self.details_text.configure(yscrollcommand=details_scrollbar.set)
        self.details_text.pack(side="left", fill="both", expand=True)
        details_scrollbar.pack(side="right", fill="y")

        footer = ttk.Frame(outer)
        footer.pack(fill="x")
        ttk.Label(footer, textvariable=self.status, wraplength=700).pack(side="left", fill="x", expand=True)
        self.save_button = ttk.Button(footer, text="選択したセルを保存", command=self.save, state="disabled")
        self.save_button.pack(side="right")
        root.protocol("WM_DELETE_WINDOW", root.destroy)
        self.spreadsheet_id.trace_add("write", self.invalidate_source)

    def clear_candidates(self):
        self.candidates = []
        self.selections = []
        self.requested_ranges = []
        for item in self.table.get_children():
            self.table.delete(item)
        self.save_button.configure(state="disabled")
        self.table.selection_remove(self.table.selection())
        self.table.focus("")
        self.set_details("")

    def set_details(self, value: str):
        self.details_text.configure(state="normal")
        self.details_text.delete("1.0", "end")
        self.details_text.insert("1.0", value)
        self.details_text.configure(state="disabled")

    def show_selected_details(self, _event=None):
        selected = self.table.selection()
        self.set_details(candidate_details(self.candidates[int(selected[0])]) if selected else "")

    def toggle_candidate(self, index: int):
        if not self.candidates[index].selectable:
            return
        self.selections[index] = not self.selections[index]
        item = str(index)
        self.table.set(item, "approve", "☑" if self.selections[index] else "☐")
        self.table.selection_set(item)
        self.table.focus(item)
        self.set_details(candidate_details(self.candidates[index]))

    def toggle_focused_approval(self, _event=None):
        item = self.table.focus()
        if item:
            self.toggle_candidate(int(item))
        return "break"

    def invalidate_source(self, *_args):
        self.sheets_spreadsheet_id = None
        self.sheet_names = []
        self.sheet_picker.configure(values=())
        self.sheet_name.set("")
        self.preview_button.configure(state="disabled")
        self.loaded_spreadsheet_id = None
        self.clear_candidates()
        self.status.set("IDが変更されたため，再度シート一覧を読み込む")

    def load_sheets(self):
        spreadsheet_id = self.spreadsheet_id.get().strip()
        if not structure.ID.fullmatch(spreadsheet_id):
            self.status.set("スプレッドシートIDの形式を確認する")
            return
        self.sheets_button.configure(state="disabled")
        self.status.set("シート一覧を読み込み中…")
        self.root.update_idletasks()
        try:
            if self.client is None:
                self.client = gspread.service_account(scopes=[structure.READONLY])
            self.sheet_names = fetch_sheet_names(self.client, spreadsheet_id)
        except Exception as exc:
            self.sheets_button.configure(state="normal")
            self.status.set(f"シート一覧を読み込めなかった（{type(exc).__name__}）")
            return
        self.sheets_button.configure(state="normal")
        self.sheets_spreadsheet_id = spreadsheet_id
        self.sheet_picker.configure(values=self.sheet_names)
        self.sheet_name.set(self.sheet_names[0] if self.sheet_names else "")
        self.preview_button.configure(state="normal" if self.sheet_names else "disabled")
        self.status.set(f"{len(self.sheet_names)} シートを読み込んだ．対象シートと範囲を指定する")

    def requested_range(self) -> CellRange:
        if self.sheet_name.get() not in self.sheet_names:
            raise ValueError("シート名を一覧から選択する")
        if "!" in self.a1_range.get():
            raise ValueError("セル範囲にはA1形式だけを入力する（例: A1:D10）")
        sheet = self.sheet_name.get().replace("'", "''")
        return parse_range(f"'{sheet}'!{self.a1_range.get().strip()}")

    def preview(self):
        spreadsheet_id = self.spreadsheet_id.get().strip()
        try:
            if not structure.ID.fullmatch(spreadsheet_id):
                raise ValueError("スプレッドシートIDの形式が不正")
            if spreadsheet_id != self.sheets_spreadsheet_id:
                raise ValueError("先にこのIDのシート一覧を読み込む")
            requested = self.requested_range()
            if any(self.ranges_overlap(requested, previous) for previous in self.requested_ranges):
                raise ValueError("このシートと範囲は既に追加済み")
        except ValueError as exc:
            self.status.set(str(exc))
            return

        self.preview_button.configure(state="disabled")
        self.status.set("指定範囲を読み込み中…")
        self.root.update_idletasks()
        try:
            added = fetch_candidates(self.client, spreadsheet_id, requested)
            self.candidates.extend(added)
            self.selections.extend(False for _ in added)
            self.requested_ranges.append(requested)
            self.loaded_spreadsheet_id = spreadsheet_id
        except Exception as exc:
            self.preview_button.configure(state="normal")
            self.status.set(f"範囲を読み込めなかった（{type(exc).__name__}）")
            return
        self.preview_button.configure(state="normal")
        self.render_candidates(len(self.candidates) - len(added))
        self.save_button.configure(state="normal" if any(item.selectable for item in self.candidates) else "disabled")
        self.status.set(f"{len(self.candidates)} セルを表示中（{len(self.requested_ranges)} 範囲）．保存するセルを選ぶ")

    @staticmethod
    def ranges_overlap(first: CellRange, second: CellRange) -> bool:
        return (
            first.sheet == second.sheet
            and first.first_row <= second.last_row and second.first_row <= first.last_row
            and first.first_col <= second.last_col and second.first_col <= first.last_col
        )

    def select_all(self):
        for index, candidate in enumerate(self.candidates):
            if candidate.selectable:
                self.selections[index] = True
                self.table.set(str(index), "approve", "☑")

    def clear_selection(self):
        for index in range(len(self.selections)):
            self.selections[index] = False
            self.table.set(str(index), "approve", "☐" if self.candidates[index].selectable else "—")

    def render_candidates(self, start=0):
        source_labels = {
            "formula": "数式の計算結果",
            "input": "直接入力",
            "calculated": "計算結果（配列等）",
            "blank": "空欄",
        }
        for index in range(start, len(self.candidates)):
            candidate = self.candidates[index]
            stored = json.dumps(candidate.value, ensure_ascii=False, allow_nan=False) if candidate.selectable else "—"
            values = (
                "☐" if candidate.selectable else "—",
                candidate.sheet,
                candidate.cell,
                source_labels[candidate.source],
                candidate.value_type if candidate.value_type != "error" else f"エラー: {candidate.error_type}",
                candidate.display_value,
                stored,
            )
            tags = ("odd",) if index % 2 else ()
            if not candidate.selectable:
                tags = (*tags, "disabled")
            self.table.insert("", "end", iid=str(index), values=values, tags=tags)

    def toggle_approval(self, event):
        if self.table.identify_column(event.x) != "#1":
            return
        item = self.table.identify_row(event.y)
        if not item:
            return
        self.table.selection_set(item)
        self.table.focus(item)
        self.toggle_candidate(int(item))
        return "break"

    def save(self):
        selected = self.selections
        if self.loaded_spreadsheet_id is None:
            self.status.set("先に範囲を表示する")
            return
        if not any(selected):
            self.status.set("保存するセルを選択する")
            return
        destination = filedialog.asksaveasfilename(
            parent=self.root,
            title="承認済みセルJSONの保存先",
            defaultextension=".json",
            filetypes=[("JSON", "*.json")],
        )
        if not destination:
            return
        payload = approved_payload(self.loaded_spreadsheet_id, self.candidates, selected)
        try:
            with open(destination, "x", encoding="utf-8", newline="\n") as output:
                json.dump(payload, output, ensure_ascii=False, indent=2, allow_nan=False)
                output.write("\n")
        except FileExistsError:
            self.status.set("同名ファイルが既にあるため保存しなかった")
        except OSError as exc:
            self.status.set(f"保存失敗（{type(exc).__name__}）")
        else:
            self.status.set(f"承認した {len(payload['cells'])} 件を保存した")

def main() -> None:
    root = tk.Tk()
    CellReview(root)
    root.mainloop()


if __name__ == "__main__":
    main()






