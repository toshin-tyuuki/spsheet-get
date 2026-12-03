"""Read-only extraction of structure and error types, without ordinary cell values."""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import defaultdict, deque
from datetime import datetime, timezone

import gspread

from .formula import dependencies, normalize_formula

READONLY = "https://www.googleapis.com/auth/spreadsheets.readonly"
META_FIELDS = "properties(title),namedRanges(name,range),sheets(properties(sheetId,title,index,hidden,sheetType,gridProperties(rowCount,columnCount,frozenRowCount,frozenColumnCount)),conditionalFormats)"
GRID_FIELDS = "sheets(data(startRow,startColumn,rowData(values(userEnteredValue(formulaValue),effectiveValue(errorValue(type)),dataValidation(condition(type,values(userEnteredValue,relativeDate)),strict,showCustomUi)))))"
HEADER_FIELDS = "sheets(properties(title),data(startRow,startColumn,rowData(values(userEnteredValue(stringValue),effectiveValue(stringValue)))))"
ID = re.compile(r"^[a-zA-Z0-9_-]{20,}$")
URL_ID = re.compile(r"(?<=/spreadsheets/d/)[a-zA-Z0-9_-]{20,}")


def column(index: int) -> str:
    result = ""
    while index:
        index, digit = divmod(index - 1, 26)
        result = chr(65 + digit) + result
    return result


def cell(row: int, col: int) -> str:
    return f"{column(col)}{row}"


def ranges(cells: list[tuple[int, int]]) -> list[str]:
    """Compress contiguous cells vertically, without implying other cells are populated."""
    by_col = defaultdict(list)
    for row, col in cells:
        by_col[col].append(row)
    result = []
    for col, rows in sorted(by_col.items()):
        rows = sorted(set(rows))
        start = end = rows[0]
        for row in rows[1:]:
            if row == end + 1:
                end = row
            else:
                result.append(cell(start, col) if start == end else f"{cell(start, col)}:{cell(end, col)}")
                start = end = row
        result.append(cell(start, col) if start == end else f"{cell(start, col)}:{cell(end, col)}")
    return result


def mask_settings(value, unmask: bool):
    """Mask entered settings, except formulas; preserve structural fields and formats."""
    if isinstance(value, list):
        return [mask_settings(item, unmask) for item in value]
    if isinstance(value, dict):
        return {
            key: ("<masked>" if not unmask and key in ("inputMessage", "userEnteredValue")
                  and isinstance(item, str) and not item.startswith("=") else mask_settings(item, unmask))
            for key, item in value.items()
        }
    return value


def setting_formulas(value):
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "userEnteredValue" and isinstance(item, str) and item.startswith("="):
                yield item
            else:
                yield from setting_formulas(item)
    elif isinstance(value, list):
        for item in value:
            yield from setting_formulas(item)


def fetch(client, spreadsheet_id: str, fields: str, a1_range: str | None = None):
    params = {"fields": fields}
    if a1_range is not None:
        params["ranges"] = a1_range
    return client.http_client.fetch_sheet_metadata(spreadsheet_id, params=params)


def formula_groups(sheet, rows):
    grouped = {}
    links = []
    dynamic = []
    issues = []
    for row, col, formula in rows:
        key = normalize_formula(formula, row, col)
        group = grouped.setdefault(key, {"formula": formula, "normalized": key, "cells": []})
        group["cells"].append((row, col))
        dep = dependencies(formula)
        for ref in dep.get("sheets", []):
            links.append((ref, row, col))
        for item in dep.get("imports", []):
            links.append((item, row, col))
        if dep.get("dynamic"):
            dynamic.append(cell(row, col))
        if dep.get("unparsed") or dep.get("parse_warnings"):
            issues.append({"cell": cell(row, col), "unparsed": bool(dep.get("unparsed")), "warnings": dep.get("parse_warnings", [])})
    sheet["formulas"] = [
        {"formula": item["formula"], "normalized": item["normalized"],
         "count": len(item["cells"]), "ranges": ranges(item["cells"])}
        for item in grouped.values()
    ]
    sheet["formula_analysis_issues"] = issues
    return links, dynamic


def inspect_one(client, spreadsheet_id, args):
    meta = fetch(client, spreadsheet_id, META_FIELDS)
    result = {"spreadsheet_id": spreadsheet_id, "title": meta.get("properties", {}).get("title"),
              "named_ranges": meta.get("namedRanges", []), "sheets": []}
    imports = set()
    for info in meta.get("sheets", []):
        props = info["properties"]
        grid = props.get("gridProperties", {})
        sheet = {"properties": props, "conditional_formats": mask_settings(info.get("conditionalFormats", []), args.include_setting_values),
                 "data_validations": [], "dependencies": [], "dynamic_references": []}
        rows = []
        validations = {}
        errors = defaultdict(list)
        setting_deps = []

        def record_setting_deps(rule, location):
            for formula in setting_formulas(rule):
                dep = dependencies(formula)
                setting_deps.append({"location": location, "dependencies": dep})
                for item in dep.get("imports", []):
                    if isinstance(item, dict) and item.get("spreadsheet_id"):
                        imports.add(item["spreadsheet_id"])

        for i, rule in enumerate(info.get("conditionalFormats", [])):
            record_setting_deps(rule, {"conditional_format_index": i})
        title = props["title"].replace("'", "''")
        for first in range(1, grid.get("rowCount", 0) + 1, args.chunk_rows):
            last = min(first + args.chunk_rows - 1, grid["rowCount"])
            payload = fetch(client, spreadsheet_id, GRID_FIELDS, f"'{title}'!{first}:{last}")
            for block_sheet in payload.get("sheets", []):
                for block in block_sheet.get("data", []):
                    row0 = block.get("startRow", 0)
                    col0 = block.get("startColumn", 0)
                    for y, row_data in enumerate(block.get("rowData", []), row0 + 1):
                        for x, data in enumerate(row_data.get("values", []), col0 + 1):
                            formula = data.get("userEnteredValue", {}).get("formulaValue")
                            if formula is not None:
                                rows.append((y, x, formula))
                            if "errorValue" in data.get("effectiveValue", {}):
                                error = data["effectiveValue"]["errorValue"]
                                errors[error.get("type", "ERROR_TYPE_UNSPECIFIED")].append((y, x))
                            if "dataValidation" in data:
                                key = json.dumps(data["dataValidation"], ensure_ascii=False, sort_keys=True)
                                rule = mask_settings(data["dataValidation"], args.include_setting_values)
                                validations.setdefault(key, {"rule": rule, "cells": []})["cells"].append((y, x))
        if not grid:
            sheet["grid_extraction"] = "not available for this sheet type"
        links, dynamic = formula_groups(sheet, rows)
        sheet["errors"] = [{"type": typ, "count": len(cells), "ranges": ranges(cells)} for typ, cells in sorted(errors.items())]
        sheet["data_validations"] = [{"rule": x["rule"], "ranges": ranges(x["cells"])} for x in validations.values()]
        for key, item in validations.items():
            record_setting_deps(json.loads(key), {"validation_ranges": ranges(item["cells"])})
        sheet["setting_dependencies"] = setting_deps
        references = {}
        for ref, row, col in links:
            key = json.dumps(ref, sort_keys=True, ensure_ascii=False)
            references.setdefault(key, {"reference": ref, "cells": []})["cells"].append((row, col))
        sheet["dependencies"] = [{"reference": item["reference"], "ranges": ranges(item["cells"])} for item in references.values()]
        sheet["dynamic_references"] = dynamic
        for ref, _, _ in links:
            if isinstance(ref, dict) and ref.get("spreadsheet_id"):
                imports.add(ref["spreadsheet_id"])
        result["sheets"].append(sheet)
    if args.header:
        result["headers"] = []
        for a1 in args.header:
            response = fetch(client, spreadsheet_id, HEADER_FIELDS, a1)
            for sh in response.get("sheets", []):
                for block in sh.get("data", []):
                    for y, row_data in enumerate(block.get("rowData", []), block.get("startRow", 0) + 1):
                        for x, data in enumerate(row_data.get("values", []), block.get("startColumn", 0) + 1):
                            v = data.get("effectiveValue", {}).get("stringValue", data.get("userEnteredValue", {}).get("stringValue"))
                            if v is not None:
                                result["headers"].append({"sheet": sh.get("properties", {}).get("title"), "cell": cell(y, x), "value": v})
    return result, imports


def mask_ids(result):
    text = json.dumps(result, ensure_ascii=False)
    found = set(URL_ID.findall(text))
    found.update(s["spreadsheet_id"] for s in result["spreadsheets"])
    found.update(result["unfollowed_import_ids"])
    found.update(item["spreadsheet_id"] for item in result.get("failed_imports", []))
    replacements = {value: f"<spreadsheet-{i}>" for i, value in enumerate(sorted(found), 1)}

    def replace(value):
        if isinstance(value, str):
            for old, new in replacements.items():
                value = value.replace(old, new)
            return value
        if isinstance(value, list):
            return [replace(item) for item in value]
        if isinstance(value, dict):
            return {key: replace(item) for key, item in value.items()}
        return value

    return replace(result)


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Extract spreadsheet structure without fetching ordinary cell data.")
    parser.add_argument("spreadsheet_id")
    parser.add_argument("--header", action="append", default=[], help="Explicit A1 header range, for the root spreadsheet only")
    parser.add_argument("--follow-id", action="append", default=[], help="Explicitly authorize following this IMPORTRANGE ID (repeatable)")
    parser.add_argument("--chunk-rows", type=int, default=500, help="Rows per read-only API request")
    parser.add_argument("--include-setting-values", action="store_true", help="Include literal input/format rule values")
    parser.add_argument("--mask-ids", action="store_true", help="Mask spreadsheet IDs in output")
    args = parser.parse_args()
    if args.chunk_rows < 1 or any(not ID.fullmatch(i) for i in [args.spreadsheet_id, *args.follow_id]):
        parser.error("spreadsheet IDs or chunk size are invalid")
    client = gspread.service_account(scopes=[READONLY])
    pending = deque([args.spreadsheet_id])
    allowed = set(args.follow_id)
    visited = set()
    result = {"extracted_at_utc": datetime.now(timezone.utc).isoformat(), "spreadsheets": [], "unfollowed_import_ids": []}
    while pending:
        spreadsheet_id = pending.popleft()
        if spreadsheet_id in visited:
            continue
        visited.add(spreadsheet_id)
        try:
            data, imports = inspect_one(client, spreadsheet_id, args)
        except Exception as exc:
            if spreadsheet_id == args.spreadsheet_id:
                raise
            result.setdefault("failed_imports", []).append({"spreadsheet_id": spreadsheet_id, "error": type(exc).__name__})
            continue
        result["spreadsheets"].append(data)
        pending.extend(sorted((imports & allowed) - visited))
        result["unfollowed_import_ids"].extend(sorted(imports - allowed - visited))
        args.header = []
    result["unfollowed_import_ids"] = sorted(set(result["unfollowed_import_ids"]) - visited)
    if args.mask_ids:
        result = mask_ids(result)
    json.dump(result, sys.stdout, ensure_ascii=False, indent=2)
    print()


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"Extraction failed: {type(exc).__name__}", file=sys.stderr)
        sys.exit(1)
