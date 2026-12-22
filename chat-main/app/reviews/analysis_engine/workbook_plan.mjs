// Record the existing report layout without materializing an XLSX in JavaScript.
// The Python writer bounds style ranges to actual rows and writes the final file.
import fs from "node:fs/promises";

function formatProxy(sheet, address, keys = []) {
  return new Proxy({}, {
    get(_target, key) { return formatProxy(sheet, address, [...keys, key]); },
    set(_target, key, value) {
      sheet.operations.push({ kind: "format", address, keys: [...keys, key], value });
      return true;
    },
  });
}

function sheet(name) {
  const result = {
    name, operations: [], showGridLines: false, frozenRows: 0,
    mergeCells(address) { this.operations.push({ kind: "merge", address }); },
    getRange(address) {
      const operations = this.operations;
      return {
        set values(value) { operations.push({ kind: "values", address, value }); },
        set formulas(value) { operations.push({ kind: "formulas", address, value }); },
        get format() { return formatProxy(result, address); },
        set format(value) { operations.push({ kind: "format", address, keys: [], value }); },
        setNumberFormat(value) { operations.push({ kind: "format", address, keys: ["numberFormat"], value }); },
      };
    },
  };
  result.freezePanes = { freezeRows(count) { result.frozenRows = count; } };
  result.tables = { add(address, _headers, name) {
    const table = { kind: "table", address, name };
    result.operations.push(table);
    return table;
  } };
  return result;
}

export const Workbook = { create() {
  const items = [];
  return {
    worksheets: { items, add(name) { const value = sheet(name); items.push(value); return value; } },
    async inspect() { return { ndjson: JSON.stringify({ kind: "notice", message: "Layout recorded; final XLSX is validated by the Python worker." }) }; },
  };
} };

export const SpreadsheetFile = { async exportXlsx(workbook) {
  return { async save(destination) {
    await fs.writeFile(destination, JSON.stringify({ version: 1, sheets: workbook.worksheets.items }));
  } };
} };
