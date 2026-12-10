import { display } from "./bases_render.js";
import { tabularText } from "./bases_controls.js";

function readTable(text) {
  const rows = [[]];
  let cell = "", quoted = false;
  for (let index = 0; index < text.length; index++) {
    const character = text[index];
    if (quoted) {
      if (character !== '"') cell += character;
      else if (text[index + 1] === '"') { cell += '"'; index++; }
      else quoted = false;
    } else if (character === '"' && !cell) quoted = true;
    else if (character === "\t") { rows.at(-1).push(cell); cell = ""; }
    else if (character === "\n" || character === "\r") {
      if (character === "\r" && text[index + 1] === "\n") index++;
      rows.at(-1).push(cell);
      cell = "";
      if (index + 1 < text.length) rows.push([]);
      else return rows;
    } else cell += character;
  }
  rows.at(-1).push(cell);
  return rows;
}

export function baseGrid(table, { signal, change, ready, report, edit }) {
  let anchor, cursor, selection, previousRows;
  const cells = new WeakMap();
  const undo = [], redo = [];
  const rows = () => [...table.querySelectorAll("tbody tr[data-base-path]")];
  const at = (row, column) => rows()[row]?.cells[column];
  const address = cell => [rows().indexOf(cell.parentNode), cell.cellIndex];
  const metadata = cell => cells.get(cell);

  function draw() {
    const [top, right, bottom, left] = selection ?? [];
    rows().forEach((row, r) => [...row.cells].forEach((cell, c) => {
      const current = metadata(cell)?.key === cursor;
      cell.tabIndex = current || !cursor && !r && !c ? 0 : -1;
      cell.toggleAttribute("data-base-selected", r >= top && r <= bottom && c >= left && c <= right);
    }));
  }

  function focus(cell, extend = false, focusCell = true) {
    if (!metadata(cell)) return;
    cursor = metadata(cell).key;
    const [row, column] = address(cell);
    if (!extend || !anchor || rows()[anchor[0]]?.dataset.baseGroup !== cell.parentNode.dataset.baseGroup)
      anchor = [row, column];
    selection = [Math.min(anchor[0], row), Math.max(anchor[1], column),
      Math.max(anchor[0], row), Math.min(anchor[1], column)];
    draw();
    if (focusCell) cell.focus();
  }

  function selected() {
    if (!selection) return [];
    const [top, right, bottom, left] = selection;
    return rows().slice(top, bottom + 1).map(row => [...row.cells].slice(left, right + 1));
  }

  function record(results) {
    const edits = results.map(({ path, property, revision, previous, value, present, previouslyPresent }) =>
      previous === value && present === previouslyPresent ? null :
        { path, property, revision, value: previous, remove: !previouslyPresent }).filter(Boolean);
    if (edits.length) {
      undo.push(edits);
      if (undo.length > 32) undo.shift();
      redo.length = 0;
    }
  }

  async function apply(edits, history) {
    if (!edits.length || !ready()) return;
    if (edits.length > 256) { report("Choose up to 256 editable cells."); return; }
    try {
      const { applied, error } = await change(edits);
      if (history) {
        const [from, to] = history;
        const index = new Set(applied.map(item => JSON.stringify([item.path, item.property])));
        const remaining = from.pop().filter(item => !index.has(JSON.stringify([item.path, item.property])));
        if (remaining.length) from.push(remaining);
        to.push(applied.map(item => ({ path: item.path, property: item.property, value: item.previous,
          revision: item.revision, remove: !item.previouslyPresent })));
      } else record(applied);
      if (error) report(`${applied.length} cells saved. ${error}`);
    } catch (error) {
      report(error.message);
    }
  }

  table.addEventListener("click", event => {
    const cell = event.target.closest("td");
    if (ready() && cell && metadata(cell)) {
      if (event.shiftKey) event.preventDefault();
      focus(cell, event.shiftKey, event.shiftKey || !event.target.closest("button, a"));
    }
  }, { signal, capture: true });

  table.addEventListener("keydown", event => {
    const cell = event.target.closest("td");
    if (!cell || !metadata(cell) || !ready() || event.target !== cell || event.isComposing) return;
    const [row, column] = address(cell);
    const withControl = event.ctrlKey || event.metaKey;
    const key = event.key.toLowerCase();
    if (!selection) focus(cell, false, false);
    let target;
    const positions = rows();
    const group = positions.map((line, index) => line.dataset.baseGroup === cell.parentNode.dataset.baseGroup ? index : -1)
      .filter(index => index >= 0);
    const first = group[0], last = group.at(-1), end = cell.parentNode.cells.length - 1;
    const edge = withControl && event.shiftKey;
    switch (key) {
      case "arrowleft": target = at(row, edge ? 0 : column - 1); break;
      case "arrowright": target = at(row, edge ? end : column + 1); break;
      case "arrowup": target = at(edge ? first : row - 1, column); break;
      case "arrowdown": target = at(edge ? last : row + 1, column); break;
      case "home": target = at(row, 0); break;
      case "end": target = at(row, end); break;
      case "pageup": target = at(Math.max(0, row - 12), column); break;
      case "pagedown": target = at(Math.min(positions.length - 1, row + 12), column); break;
      case "tab":
        target = event.shiftKey ? at(row, column - 1) ?? at(row - 1, end) : at(row, column + 1) ?? at(row + 1, 0);
        if (!target) return;
        break;
      case "escape": selection = undefined; anchor = undefined; draw(); break;
      case "a":
        if (!withControl) return;
        selection = [first, end, last, 0]; draw(); break;
      case " ":
        if (withControl) selection = [first, column, last, column];
        else if (event.shiftKey) selection = [row, end, row, 0];
        else return;
        draw(); break;
      case "z":
        if (!withControl) return;
        {
          const history = event.shiftKey ? [redo, undo] : [undo, redo];
          if (history[0].length) void apply(history[0].at(-1), history);
        }
        break;
      case "backspace":
      case "delete":
        void apply(selected().flat().map(metadata).filter(item => item?.property)
          .map(({ path, property }) => ({ path, property, value: null })));
        break;
      case "enter":
        if (!metadata(cell).property) return;
        void edit(cell, metadata(cell), apply);
        break;
      default: return;
    }
    event.preventDefault();
    if (target) focus(target, event.shiftKey && key !== "tab");
  }, { signal });

  table.addEventListener("copy", event => {
    if (!selection || !ready()) return;
    const values = selected().map(row => row.map(cell => {
      const value = metadata(cell)?.value;
      return Array.isArray(value) ? JSON.stringify(value) : display(value);
    }));
    const text = tabularText({ columns: [], rows: values.map(row => ({ values: row })) }, "\t", false).replace(/^\r\n/, "");
    event.clipboardData.setData("text/plain", text);
    event.preventDefault();
  }, { signal });

  table.addEventListener("paste", event => {
    if (!selection || !ready()) return;
    const [top, , , left] = selection;
    const text = event.clipboardData.getData("text/plain");
    event.preventDefault();
    if (text.length > 64 * 1024) { report("Paste up to 64 KiB of cell values."); return; }
    const positions = rows();
    const values = readTable(text);
    const edits = [];
    for (let r = 0; r < values.length && top + r < positions.length; r++) {
      const cells = positions[top + r].cells;
      for (let c = 0; c < values[r].length && left + c < cells.length; c++) {
        const item = metadata(cells[left + c]);
        if (!item?.property) continue;
        if (edits.length === 256) { report("Choose up to 256 editable cells."); return; }
        edits.push({ path: item.path, property: item.property, text: values[r][c] });
      }
    }
    void apply(edits);
  }, { signal });

  return {
    cell(cell, data) { cells.set(cell, { ...data, key: JSON.stringify([data.path, data.column]) }); },
    rendered(restoreFocus) {
      const current = rows();
      const keys = JSON.stringify([current.map(row => row.dataset.basePath),
        [...(current[0]?.cells ?? [])].map(cell => metadata(cell)?.column)]);
      const active = cursor && current.flatMap(row => [...row.cells]).find(cell => metadata(cell)?.key === cursor);
      if (!active) { anchor = cursor = selection = undefined; }
      else if (keys !== previousRows) focus(active, false, false);
      draw();
      if (active && restoreFocus) active.focus({ preventScroll: true });
      previousRows = keys;
    },
    record,
    reset() { anchor = cursor = selection = previousRows = undefined; undo.length = redo.length = 0; },
  };
}
