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
