# Obsidian Bases compatibility

Baseline compared against Voice Harness `5666a77` and the public Obsidian Help
on 2026-12-10. An approved local folder corresponds to an Obsidian vault.

| Documented behavior | Baseline in Voice Harness | Gap |
| --- | --- | --- |
| [Base files and embeds](https://obsidian.md/help/bases/create-base) | Reads saved YAML `.base` files, opens them in the text editor | Create bases from the panel and Explorer, named or default file embeds, inline `base` fences, note and Canvas embedding context |
| [Query scope and syntax](https://obsidian.md/help/bases/syntax) | Scoped local index, YAML properties, file fields, typed formulas and global and view filters | Include supported attachments by default, select a view by name, apply sidebar active-file context, honor manual group order, custom summaries |
| [Functions](https://obsidian.md/help/bases/functions) | Implements the documented global and type-method families, including link lookups, list expressions and bounded regex | Check JavaScript edge behavior, Moment formatting coverage, custom-summary `values` helpers, and Obsidian link comparisons |
| [Views and toolbar](https://obsidian.md/help/bases/views) | View switcher, saved sort/filter/group execution, table column controls, read-only cards and list results | Create, rename, delete, reorder and configure views, edit saved filters, sorts, groups and formulas, collapse groups, search visible properties, limit/copy/export, create matching notes |
| [Table](https://obsidian.md/help/bases/views/table) | Sortable rows, saved column widths and order, transactional typed cell edits, built-in summaries | Row heights, summary editor and custom summaries, cell selection and keyboard navigation, clipboard edits, clear selection, undo/redo |
| [Cards](https://obsidian.md/help/bases/views/cards) | Cards, cover images, size, aspect ratio and fit | Verify saved setting names and offer the view settings and property controls in Monitor |
| [List](https://obsidian.md/help/bases/views/list) | Lists, columns, and nested properties | Bullet, numbered and unmarked lists, configurable property separator, primary property ordering |
| [Kanban](https://obsidian.md/help/bases/views/kanban) | Unsupported | Columns from groups, width/covers, card moves, file-folder moves, per-column note creation and column ordering |
| [Map](https://obsidian.md/help/bases/views/map) | Unsupported | Interactive coordinate pins with colors and icons, configurable height/center/zoom, raster/vector/TileJSON backgrounds |

Plugin-provided layouts and functions have no fixed behavior in Obsidian Help.
Compatibility with the documented first-party Map layout is tracked above.

## Implementation and verification

The shared query engine now accepts named, inline and saved views, uses
the embedded document for context, indexes supported file types, and
returns search results, manual groups, custom summaries and map markers.
Monitor can edit view and Base settings, create and embed Bases, export
results, edit or move Kanban cards, and use the table grid for clipboard
edits and undo. See the [operator guide](operations.md#bases) for the controls.

Fixture coverage includes named and inline Markdown embeds, host
properties, note creation and Kanban moves, source revision checks,
custom summaries, keyboard and clipboard edits, and the Map frame. An
isolated Chromium run rendered a WebGL map, opened a synthetic pin's note,
and loaded a public map style. Installed Obsidian round-trip checks and
individual tile provider compatibility remain separate acceptance work.

Monitor has its own view-settings UI and limits result size, expression
work and supported HTML. New-note defaults recognize folder, tag and
simple equality conditions. A note can start outside a view when a complex
filter requires other properties. Canvas preview displays embedded Bases
as content and leaves spatial Canvas editing to a Canvas application.
