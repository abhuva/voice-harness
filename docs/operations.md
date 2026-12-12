---
kind: guide
scope: windows-voice
status: current
reviewed: 2026-12-02
---

# Setup and operation

## Windows bundle

The voice host looks for the Windows speech bundle in this repository's `var`,
then in the sibling `kindroid/var`. Use `-Assets` to choose another bundle root.

| Location below the bundle root | Required contents |
|---|---|
| `voice/runtime/` | Established Windows Python installation with PyQt6, NumPy, requests, sherpa-onnx, sounddevice and soundfile. |
| `voice/dictate/` | NICA Dictate's local recognizer adapter, model registry and installed ONNX models. |
| `pocket-tts/4.0.1/` | `voice-engine.exe`, tokenizer, model configurations, weights and voice profiles. Cloning also uses `voice-clone.exe`, `cloning.yaml` and `cloning.safetensors`. |

Restore or rebuild the bundle using the Kindroid tools checkout. An installed
Python package can also point at the bundle with
`voice-harness --headless --root <settings-directory> --assets <bundle-directory>`.
The portable interpreter, native binaries, models, and recordings are installed
separately. Voice hosts sharing a bundle share its process lock, recordings,
and clone presets, so stop the other voice host before taking over the bundle.
Set `KINDROID_AI_ID` and `KINDROID_API_KEY` in the harness host's `.env` for
Kindroid calls. [Reply profiles](#reply-profiles)

## Desktop window

Use the standard Windows controls to resize or maximize Monitor. Press **F11**
or click **Fullscreen** at the top right to enter fullscreen. Use either
control again to return to the previous window state. Click the sidebar
button at the top left to show or hide the panel launcher. The
sidebar runs from the top bar to the status bar and the workspace resizes
beside it. Click a group heading to expand or collapse it. Click an item to
open or focus its panel. **New Codex panel** can open more than one. The
sidebar stays open while you work and lives outside the dockable layout.

Use the workspace name in the bottom status bar to save or switch
[named layouts](#named-workspaces). The sidebar keeps its current state
when you switch layouts.
Monitor updates live readings in place so polling preserves the focused
control and visible panel.

### Sidebar navigation

Click **Open Navigation** in the top bar next to the sidebar toggle. The
Navigation panel shows the shared Sidebar and Dock on the left and the
module catalog on the right. The divider starts at 30% from the left in a
wide panel. Drag it with the mouse or focus it and use the Left and Right
arrow keys. Monitor remembers its position. Search names, descriptions, categories, or tags
and use **Category** to narrow the results. For example, searching
**microphone** finds **dB Meters**. Use **Open** to open or focus a panel.
The file editor entry opens **File Explorer**, where you can choose a
supported text file.

Use **New group** to create a group. Drag a module onto a group heading
to append a shortcut, or drop it above or below a shortcut to place it there.
You can also use **Add to group…** with the keyboard. The catalog stays
available as you add shortcuts, and you can add the same module more than once.

Drag shortcuts to move them within or between groups. Drag group names to
reorder the groups, and use the chevron to expand or collapse a group. Select a
shortcut or group name to open its actions. Use **Move up**, **Move down**, or
**Move to group…** to arrange shortcuts with the keyboard. **Rename…** sets a
label for that shortcut. **Use module name** restores its default label.
**Delete group** removes the group and all its shortcuts from the draft.

Use **Pin to Dock** in the catalog to add an icon shortcut to the center of
the status bar. A populated Dock fits within the same bar height as the top bar.
Each module has one Dock pin. In the **Dock** section of
Navigation, drag pins to reorder them or use **Move up** and **Move down**.
Choose **Change icon…** to select a local PNG, JPEG, or WebP image,
**Use module icon** to restore the default, or **Remove from Dock**.
Click a Dock icon to open or focus its module.

Click **Save navigation** to apply the Sidebar and Dock draft across
workspaces. The open sidebar refreshes once after a successful save, and
Monitor reads the saved sidebar each time you open it. **Discard changes**
restores the last loaded arrangement.
A failed save keeps the draft available. If another window saved a newer
arrangement, **Reload saved navigation** replaces the draft with that version.

These are the initial sidebar groups. New panels appear in the Navigation
catalog and can be added to your sidebar from there.

| Group | Views and controls |
|---|---|
| Chat | Kindroid Hannah, dB Meters, Profile, Sound Control, Local Model, Cloud Model |
| Voice | SST, TTS, Voice cloning |
| Hermes | Hermes Chat, Hermes Settings |
| Codex | New Codex panel, Session Manager, Agent Skills |
| Planning | Inbox, Tasks, Task Settings |
| Monitor | Nodes, Processes, Timeline, Log, Diagnostics, Routing, Settings, JevOS, File Explorer, Bases, Supernote, Web Viewer, Music Player |
| UI | Color Themes |
| Workspace | New group, Overview, Reset layout |

**Chat → Kindroid Hannah** contains the conversation and call controls. Your turns
are on the right, and replies and system messages are on the left. Use **Older
messages** to page back and **Latest messages** to return to the current turns.
Message bodies display Markdown headings, bold, italics, lists, quotes, and
code. Raw HTML is displayed as text. **Ctrl+Enter** sends a typed message.
Drag the grip at the top right of the message box up to make it taller or
down to make it shorter. You can also focus the grip and use the arrow keys.
Open **dB Meters** for microphone and output levels, **Profile** to select a
session or edit its profiles, and **Sound Control** for playback settings.
Open **Monitor → JevOS** to see the score heatmap.

## Web Viewer

Open **Monitor → Web Viewer**, or search for **Web Viewer** in Navigation
if you already customized the Sidebar. Start the website through its own
launcher. Enter its HTTP or HTTPS address on `127.0.0.1` or `localhost`
and choose **Go**. For example, the NICA workspace normally serves NICA
Fava at `http://127.0.0.1:4998/` and TOHU Fava at
`http://127.0.0.1:4999/`.

Use **Bookmarks** in the address bar to choose a saved site and open it in
the current panel. Use the **Bookmark** icon beside it to save, edit, or
remove a bookmark for the current address. Existing website links in the
Sidebar and Dock still open or focus a Web Viewer for their saved site.
Open Web Viewer again for another blank panel.

Click **−** in the panel header to hide the address bar and give its space to
the page. Click **+** to show the bar again. Monitor remembers the choice for
each viewer in the working layout.

Dock or group the panels and save the workspace as usual. **Reload** uses the
starting address. Closing a panel leaves the site's server running. Saved
sites are local to the checkout under
`var/monitor-websites.json`.

The offline `test_workspace.py` fixture opens a synthetic local site,
submits a form inside it, checks that an unapproved redirect is blocked,
opens a bookmark from the viewer, and restores that site with its address
bar hidden in a new Monitor window. The fixture also exercises saved Sidebar
and Dock links from earlier versions.

On 2026-12-07, an isolated Monitor window displayed both installed Fava
instances and navigated from Income Statement to Balance Sheet with GET
requests. For operator acceptance in your working layout, open the two
sites, arrange the panels, and reopen Monitor to check their placement.

[Web Viewer decision](adr/062-monitor-web-viewer.md)

## Music Player

Open **Monitor → Music Player** in the sidebar, or find it in Navigation under
**Modules**. Click **Add MP3s** and select one or several files in the Windows
file dialog. Use **Play** to start from the top, or click a track to start
there. The player advances in playlist order. Use **Pause** or **Stop** to
control playback and **×** to remove a track from the playlist.

The playlist is saved locally as references to the original files. Music uses
the system's default audio output. Playback continues when you close the
panel or quit Monitor. Reopen the Music Player to reconnect and control it.
Use **Stop** to end playback. The music service exits after about a minute
without requests once the player is stopped.

The offline fixtures exercise multi-file selection, playback controls, queue
advancement, and playlist recovery with simulated output. For physical
acceptance on Windows, add two MP3s and listen for the second to begin when
the first ends. Pause and resume, then quit Monitor while a track is playing.
Confirm that playback continues, reopen Monitor, and use **Stop** in the
Music Player. Check that the playlist stays saved.

[Music Player decision](adr/068-local-mp3-player.md)

## Bases

Open **Monitor → Bases** or find **Bases** in **Modules**. Choose **Add folder**
and approve a local folder that contains your Markdown and `.base` files.
The folder is the root for `file.path`, `file.folder`, and `file.inFolder()`.
The headless harness discovers files in subfolders when running. The panel
shows saved results with the harness stopped or during catch-up. Start the
harness to index a newly approved folder.

Select a Base and its saved table, list, cards, Kanban, or map view. Click a table column heading to sort, use
**Previous** and **Next** to page, or click a note to open it in the Monitor
editor. **Refresh view** reloads the table against the current index.
**Remove folder** clears the approval and derived entries from the local
Bases index.

Use **New base** in Bases or File Explorer to create a `.base` file. In
**View settings**, add, duplicate, rename, reorder, and delete views. Edit
the result limit, sort priorities, grouping, layout options, and the view's
filters there. Use the shared settings to edit filters for every view, define
formulas and custom summaries, or give properties display names. The filter
controls build conditions and the JSON fields accept nested filter groups and
other view settings. **Search results** matches displayed values across the
view. **Results** copies tab-separated values or saves a CSV of the search and
view.

A new Base includes all indexed files with supported types. Add a filter such
as `file.ext == "md"` for a notes-only view. **New note** can use a folder
constraint, tags, and simple property equalities from the view's filters.
When grouping by an editable note property or `file.folder`, Kanban columns
can create notes with that group's value and accept dragged cards. Drag a
column header to set its order. Manual group order controls visibility and
can include empty groups. Click the group label to collapse or expand it.

Choose row height in tables, markers and separators in lists, and size and
cover options in cards and Kanban. In a map view, choose the coordinates
property and optional icon and color properties. Coordinates can be a
latitude-longitude string, a two-item list, or a formula that returns either.
Configure the map center, zoom limits, height, and HTTPS background tiles in
**View settings**. MapLibre loads tile resources in its own frame. Use an
empty tile list to see pins without network requests for a map background.

In a table, open **Properties** and check or uncheck a property to show or
hide its column. Drag a heading to reorder columns or drag the thin divider
at its right edge to resize it. With a heading focused, **Alt+Left** and
**Alt+Right** move it. With a divider focused, **Left** and **Right** resize
it. Monitor saves visibility and order in the view's `order` and widths in
`columnSize` in the `.base` file. Hidden columns can still drive filters,
sorting, and grouping.

Double-click a note property cell, or focus it and press **Enter**, to edit
the source Markdown property. Use **Save** to commit, **Clear** to empty the
property, or **Escape** to cancel. Monitor uses the note's YAML type and can
infer the type of an empty cell from indexed values. Text, numbers, list
items, and tags offer suggestions from other uses of the same property
across the approved folder. Type to narrow the list, use **Up** or **Down**
and **Enter** to choose, or enter a new value. The harness picks up the
saved note for filters, groups, summaries, and suggestions when it next
indexes the file. If the property changed on disk while you were editing,
Monitor keeps your draft and lets you check the current value.
Click or focus a table cell and use the arrow keys to navigate. Shift-click
or Shift with the arrow keys extends the selection. Use Ctrl+C and Ctrl+V
for tab-separated cells, Backspace to clear editable cells, Ctrl+Z to undo,
and Ctrl+Shift+Z to redo. Undo applies only while the saved property revisions
still match.

Save a file such as `Projects.base` in the approved folder. File Explorer can
open it in the text editor.

```yaml
filters:
  and:
    - 'file.inFolder("Projects")'
    - 'file.hasTag("active")'
properties:
  note.owner:
    displayName: Owner
views:
  - type: table
    name: Active projects
    order:
      - file.name
      - note.owner
      - note.due
    sort:
      - property: note.due
        direction: ASC
```

The index uses YAML frontmatter, inline tags, and filesystem metadata. A note
without frontmatter has empty note properties. File fields include `name`,
`basename`, `path`, `folder`, `ext`, `size` in bytes, `mtime`, `ctime`, `tags`,
`properties`, `links`, `embeds`, `backlinks`, and the typed `file.file` value.
The table shows per-file frontmatter errors. Keep frontmatter and Base
definitions within 64 KiB, with unique text keys and ordinary YAML values.

Bases supports global and per-view filters, `and`, `or`, `not`, comparisons,
arithmetic, array literals, property indexing, and method chains. Formulas
can refer to other formulas. Date and time values support calendar arithmetic
such as `note.due + "1 week"` and formatting such as
`file.mtime.format("YYYY-MM-DD")`. Results expose dates as ISO values.
When the approved folder contains Obsidian property types in
`.obsidian/types.json`, the formula engine uses them when distinguishing
an assigned text property from a date. Refresh the view after changing that
configuration. Regular expressions such as `/draft/i.matches(note.title)`
have a time limit. List expressions accept `value` and `index` inside
`map()` and `filter()`, and also `acc` inside `reduce()`.

Monitor resolves `this.file` to the open Base file. Use **Use active note as
context** to follow the active editor instead. In Markdown preview,
`![[Projects.base]]` opens the first view and `![[Projects.base#Open]]` selects
the named view. A fenced `base` block queries inline YAML. **Insert new base**
creates and embeds a sibling definition from an approved note folder. Monitor
also renders Base embeds from Canvas file and text nodes in Canvas preview.
Embedded views use the host file for `this`. The CLI's `--context` option
supplies another file within the approved folder. Formula results can display
icons, images, and formatted HTML using supported elements and HTTP or HTTPS
links. The query engine reads linked data from the saved local index.
Monitor loads external formula images in the browser when shown.
Unsupported expressions and view features report an error.

Use `groupBy` to group by a file, note, or formula property. Built-in column
`summaries` such as `Sum`, `Average`, or `Filled` use the whole filtered,
limited result. Group summaries cover the entire group, including rows on
other pages. [Obsidian table settings](https://obsidian.md/help/bases/views/table)

`file.asLink("Label")` links to the current note. A YAML wikilink such as
`"[[Projects/Overview#Milestones|Overview]]"` can open a heading or block
from the table. Hover or focus a note link to preview it. HTTP and HTTPS links
open on click. `file("Projects/Overview")` and `note.project.asFile()` resolve
file objects. Use `note.project.asFile().properties.status` for a lookup or
`note.tasks.map(value.asFile().properties.hours).reduce(acc + value, 0)`
to roll up linked-note values. `file.hasLink()` tests for an outgoing
reference, and `file.hasProperty()` tests whether a property exists.
Links that resolve to the same file compare equal. Their original heading or
block is preserved for navigation. [Obsidian Bases functions](https://obsidian.md/help/bases/functions)

List and cards views can show a cover selected by `image`. Use a local image
path or wikilink, a hex color, or an HTTP or HTTPS image URL. A gallery with
`image: file.file` can include indexed raster attachments as rows. Covers
load as they scroll into view. Monitor applies JPEG orientation and decodes
one local raster preview at a time across all open Bases panels.
[Obsidian card image settings](https://obsidian.md/help/bases/views/cards)

`file.hasTag("active", "review")` matches either tag in the YAML `tags` list
or Markdown body. Matching ignores case and includes nested tags such as
`#active/urgent`. Inline scanning skips fenced code, same-line code spans,
comments, escaped hashtags, and link destinations. Use
`note.tags.contains("active")` to check the YAML list directly.
[Obsidian tag syntax](https://obsidian.md/help/tags)

`file.backlinks` lists other indexed notes that link to the current file.
Each source appears once. Use `file.backlinks.length` to count sources, or
`file.backlinks.map(value.basename)` to return their names. `file.links` lists
outgoing internal references in the body and the YAML properties.
`file.embeds` selects the embeds from those references. Qualified paths are
relative to the approved folder. Links beginning with `./` or `../` start
from the source note's folder. A bare name prefers a file in the source folder
and otherwise requires a unique match in the approved folder.
[Obsidian internal links](https://obsidian.md/help/links)

Windows change notifications update changed files. At startup and periodically,
the worker checks file metadata and verifies the frontmatter, inline tags, and
note links on Windows. It reuses unchanged YAML properties. Existing folders
backfill tags, backlinks, and outgoing links on the first check after an
upgrade. Queries on those fields become available once the old rows have
been checked. The harness gives
interactive work priority. When the harness is idle, each indexing batch needs
24 MiB for the job and 256 MiB of headroom. If Bases is waiting for RAM, the
status shows the live system RAM reading and the amount available to the job.
During a call, the active reservation includes known cold recognition needs
between turns when speech recognition is on demand.
Indexing resumes automatically when the batch fits. To check the system reading,
press **Ctrl+Shift+Esc** to open Windows Task Manager, then select
**Performance → Memory** and look at **Available**.
An interrupted or inaccessible folder retains its
saved rows until a successful check. Verified deletions in the rest of the
root are still applied.
The cache lives at `var/bases/index.sqlite3` and contains local paths, YAML
properties, derived tag names, internal links and embeds, and file metadata for
linked attachments and image galleries. The crawler skips
filesystem links, junctions, Obsidian metadata, Git metadata, and the harness
runtime directory.

The Windows headless launcher checks for PyYAML and regex in the speech bundle.
For an older bundle, it uses `uv` to install the dependencies under
`var/bases-runtime` in the selected state root. Monitor setup installs both
dependencies in the Monitor runtime.

With the Python package installed, `voice-harness-bases` exposes the same
query engine. It also runs as `python -m voice_harness.bases_cli` in an
environment that can import Voice Harness, PyYAML, and regex.

```powershell
voice-harness-bases status
voice-harness-bases query <folder-id> Projects.base --view 0 --page 0
voice-harness-bases query <folder-id> Projects.base --view-name "Open" --search "Review" --all
Get-Content -Raw .\inline-base.yaml | voice-harness-bases query <folder-id> --inline --context "Projects/Today.md"
```

Run `scripts/test.ps1 -Pattern test_bases.py` for offline index, formula,
linked-note, group order, custom summaries, map coordinates, and source edit fixtures. The embedded table fixtures in
`test_workspace.py` cover rendered formula values, block navigation, layout
changes, suggestions, and note edits. Open the same Markdown fixture with
named and inline embeds and verify that both resolve the host properties.
For installed
Windows acceptance, add a folder with synthetic notes, close Monitor with the
harness running, then edit and rename a note. Reopen Monitor and verify the
updated rows. Stop the harness and reopen the same Base to verify saved results.
Open the same fixture Base in Monitor and Obsidian. Change visibility, order,
and widths in Monitor, then reload the Base in Obsidian and check the view.
Edit a property in Monitor and verify the value in Obsidian.
Compare date arithmetic, list expressions, link fragments, and a linked-note
rollup in both apps. Edit the linked note and check the Monitor result after
the next index revision.
Measure cold indexing, warm reads, and concurrent voice behavior separately on
a representative folder.

## File Explorer

Open **Monitor → File Explorer** to browse the local checkout. Use the **Choose
folder** icon to browse another local folder. Monitor restores the chosen root
and each explorer pane's selected folder and expanded branches on restart.
The first visit shows the root while its listing loads. Later visits show
saved rows immediately and check them in the background. Folder tooltips show
when each folder was checked.

An icon with a dot marks a folder whose subfolders have yet to be checked. A
plus marks a folder with subfolders, and a plain icon marks a checked folder
with none. A dashed outline marks a saved result awaiting verification. Click
the icon to expand or collapse a branch. Click a folder name to list its direct
files below and prioritize a fresh check. Use **Refresh** to check the selected
folder again. If a check fails, the last saved rows stay visible with a status
message.

Use the **Create file** (+) icon at the top of the Files pane. Enter the full
filename, such as `hello.md` or `youm.csv`, then press Enter or click **Create
file**. Monitor creates an empty file with that exact name in the selected
folder and refreshes the list. Open the file separately when you are ready
to edit it. If the name is already in use, choose another in the same prompt.

A folder's direct file count appears after its background check or when you
open it. Use the page arrows for longer folder or file lists. Drag the divider
or focus it and use the arrow keys to resize the panes. Click a Markdown or
plain-text file, or focus it and press Enter, to open a dockable editor.
For other file types, double-click or press Enter to open the Windows app.

Monitor keeps the snapshot and navigation under the checkout's ignored `var`
directory. Discovery starts when the explorer first opens and checks the
selected folder, expanded branches, and visible folder rows. Opening or paging
through branches brings more of the tree into view for discovery.

### Code Graph

Open **Monitor → Code Graph**, enter `HEAD`, a local Git ref, or a commit SHA,
and choose **Index commit**. The first index reads committed Python files under
`src/voice_harness` and `tests` in the Monitor checkout. Subsequent commits
reuse parser results for unchanged Git blobs. The worker reports its stage and
supports cancellation until it starts publishing the snapshot. Closing the
panel leaves the build with Monitor. After a restart, the panel shows the
last build outcome or the stage and progress at which it was interrupted.

The **Modules** view draws the committed import graph on one canvas. Drag to
pan, scroll or use the zoom buttons, and choose **Fit** to see the full view.
Select an edge to list its source locations. **Find** gives keyboard access
to modules and symbols. Use **Another hop** to expand a focused graph.
The source excerpt shows the indexed commit and highlights the relevant line.
For a Python file in the Monitor checkout, select it in **File Explorer**
and choose **Show in code graph** to focus it in the selected snapshot.

**Findings** includes import cycles, direct imports across the checked core
boundary, and files the parser skipped or could not parse. **Caller candidates**
lists private functions with no indexed callers. Review candidates in context.
Dynamic dispatch, framework callbacks, and calls from outside the indexed
Python packages can be absent, and receiver-based inferred calls are labeled
separately. **Compare** reports Python file changes, added and removed local
imports, and new findings against another indexed commit.

For standalone indexing, run from the repository root in an environment with
Voice Harness installed:

```powershell
python -m voice_harness.code_graph HEAD
python -m voice_harness.code_graph --check HEAD
```

`--check` returns 1 for a direct core import violation when core coverage is
complete, and 2 when core coverage is incomplete or the check cannot run. The
index and its saved layouts live under the checkout's ignored
`var/code-graph` directory. Indexing reads local Git objects and excludes
staged changes, working-copy changes, and untracked files.
[Code Graph decision](adr/061-committed-code-graph.md)

Run `.\scripts\test.ps1 -Pattern test_code_graph.py` for the offline index
fixtures. The embedded panel journey is part of `test_workspace.py`.

### Edit Markdown and text

Markdown opens in source mode. Use the eye icon to switch between source and
a rendered preview of headings, emphasis, lists, quotes, code, and pipe
tables. The frontmatter icon shows or hides the leading YAML block in the
preview. Frontmatter starts hidden in the preview and is editable in source.
In the preview, relative Markdown links open text files in their own editor
panels. Heading links jump to the linked heading. Document and web links show
a viewer status.
Plain-text files open directly in the editor. The panel and tab show
**Unsaved changes**, **Saving…**, or **Saved**. Autosave runs after a short
pause in typing, and **Ctrl+S** saves immediately.

If another program changes a file before autosave, Monitor pauses saving
and keeps your edits in the panel. You can copy them before using
**Reload from disk**. Monitor windows serialize saves to the same file.
Coordinate concurrent edits in other applications, which can still race
the final replacement. Monitor also checks for pending edits when closing an
editor or exiting. File contents are saved to the original files, and
editor panels are temporary within the Monitor session.

The editor supports UTF-8 files up to 1 MiB, including common text and
source file extensions and names such as README and LICENSE.

## OCR a PDF or image

Open **OCR** in Monitor, choose a PDF or image, then select **Run OCR**.
On a customized sidebar, open **Navigation**, find **OCR** in the **Files**
category of **Modules**, and open it from there.

Monitor uses the Windows installation in `%LOCALAPPDATA%\DoclingV2` and
selects the installed Granite Docling V2 500M checkpoint explicitly. The
conversion runs offline and can run with the voice host stopped.
Monitor uses CUDA by default. On a PC with CPU PyTorch installed in the
Docling environment, put `cpu` in `%LOCALAPPDATA%\DoclingV2\device.txt`
to select the CPU. CPU conversion can take longer. Monitor checks for at
least 3 GiB of available system RAM before starting either mode. CUDA also
requires 4.5 GiB of available NVIDIA memory, including the voice reserve.
The status shows model loading, recognition, and export. Use **Cancel** to
stop the current run.

After conversion, use **Markdown**, **JSON**, or **HTML** to switch between
outputs. **HTML source** shows the generated file as text below its preview.
The full exports for the most recent run are saved under `var/ocr` in the
Monitor checkout. Large exports show the first 8 MiB in the panel. Copy
exports out of this folder if you want to keep them across OCR runs.
Closing Monitor during OCR ends the run and retains its interruption status.

### Run OCR on Office PC

From the laptop checkout, run `.\scripts\install-office-ocr.ps1`. The
installer uses the existing `office-pc` SSH alias and expects Docling to be
installed on Office PC. By default it uses the `Nextcloud` folder in each
Windows profile. To use different folders, pass `-Nextcloud` for the
laptop and `-OfficeNextcloud` for Office PC. Choose the corresponding synced
folders on both machines. Restart Monitor after setup.

Open **OCR**, choose a PDF or image from Nextcloud, and select **Run OCR on
Office PC**. Monitor compares the checksum of the selected file against the
copy on Office PC. If Nextcloud is still syncing, wait for both copies to
match and try again. Office PC applies its own model and memory checks.
Results appear in the same three export views. Office PC can return up to
256 MiB of exports per job. **Cancel** or a disconnected SSH session stops
the Office PC job.

The route is enabled for the checkout that contains `var/ocr-office.json`.
Move that file out of `var` and restart Monitor to restore local OCR.

### Verify OCR

The offline fixture in `test_workspace_ocr.py` opens the panel, exercises the
native picker, and checks cancellation, interruption recovery, and all three
output views with synthetic results. It also checks that HTML content stays inert.
The Office PC fixture exercises the synced-path and checksum checks and all
three exports using synthetic data.

For installed acceptance, run `.\scripts\test.ps1 -Pattern test_workspace_ocr.py
-LocalModels` with the Monitor runtime and the local Docling installation.
The installed fixture recognizes a synthetic image and scanned PDF through the
panel and checks the selected model and all three exports. To assess quality on
a representative scan, run it from the panel and compare the extracted text,
reading order, and tables with the source.

For Office PC acceptance, choose a synced synthetic scan on the laptop, run
it on Office PC, and check its text in all three views. The local memory check
applies only when running Docling on the same PC as Monitor.

## Import a Supernote notebook

The Windows Monitor launcher installs the notebook renderer during runtime
setup. Put your Nomad and Windows PC on the same trusted Wi-Fi. On the tablet,
return to Files after writing so the notebook is saved, then turn on **Browse &
Access** in the top menu.

1. Open **Monitor → Supernote**. If you use a custom sidebar, add **Supernote**
   from the Files category in **Navigation** while editing the sidebar.
2. Enter the private Wi-Fi IPv4 address or full Browse & Access URL shown on the
   tablet. Click **Browse**.
3. Choose a folder such as **Note/** and click **Open folder**. Select a `.note`
   file and click **Pull note**. Leave Browse & Access available until the
   download finishes. **Cancel** stops an active operation.
4. Read the page in Monitor and use the page buttons to move through the
   notebook. Expand **Recognized text** to copy handwriting the tablet already
   recognized. Real-Time Recognition notebooks store text after recognition
   completes. Ordinary notebooks can still be viewed as page images.
5. To pick up edits later, browse and pull the same file again. Monitor replaces
   the local copy after the new version renders successfully. An identical
   revision opens the existing import. Use **Imported notebooks** to reopen
   saved copies when the tablet is offline.

Monitor can import and view notebooks with the voice host stopped. The local
copies, page images, and recognized text are stored in the checkout's ignored
`var/supernote/inbox.sqlite3`. On Windows, Monitor restricts access to the
filesystem owner, administrators, and the system before using the inbox.
The current import limit is 64 MiB per notebook.
Ratta documents the tablet controls in [Browse & Access](https://support.supernote.com/en_US/wi-fi-transfer)
and [Handwriting Recognition](https://support.supernote.com/en_US/Tools-Features/handwriting-recognition).

### Verify Supernote imports

- **Offline fixtures.** After setup, run the two commands below from the
  checkout. The tests use a synthetic tablet listing and notebook and exercise
  authenticated requests and the Monitor panel.
- **Physical Nomad.** On the same Wi-Fi, create a disposable two-page Real-Time
  Recognition notebook. Let recognition finish, then save and pull it. Check
  both page images and recognized text. Change the second page and pull again.
  Close Browse & Access, restart Monitor, and reopen the saved copy. Compare
  the result with what you see on the tablet.

```powershell
.\scripts\test.ps1 -Python .\var\monitor-runtime\Scripts\python.exe -Pattern test_supernote.py
.\scripts\test.ps1 -Python .\var\monitor-runtime\Scripts\python.exe -Pattern test_workspace.py
```

## Hermes chat

Start the harness to use **Hermes → Hermes Chat**. It has one local text
conversation. **Send** starts a single
agent run and includes up to eight recent completed exchanges within a
24,000-character history budget. The **Run activity** pane shows tool names,
tool outcomes, and any progress commentary Hermes publishes. **Stop run**
requests cancellation. The run remains pending until Hermes reports its outcome.

On Windows, install the native Hermes Agent CLI at
`%LOCALAPPDATA%\hermes\bin\hermes.exe` before running
`.\scripts\start-hermes-local.ps1` to connect Hermes to the
installed `lfm3-local` model at `http://127.0.0.1:18770/v1`. The launcher
starts or reuses the loopback inference server and starts a dedicated Hermes
gateway on port 8642. It keeps the profile and its generated gateway key in
`var/hermes-local`, and the harness uses that key at the default origin.
Open **Hermes → Hermes Settings** and choose **Test connection**. The launcher
profile enables web search and page extraction, browser automation, file
operations, and persistent memory. The browser can use local Chromium.
Memory writes are staged for approval in the dedicated Hermes profile.

For a separately configured profile, select an approved provider and tools.
Enable the [Hermes API server][hermes-api] with
`API_SERVER_ENABLED=true`, bind it to `127.0.0.1`, set `API_SERVER_KEY` in its
local environment, and start that profile's gateway. In the Voice Harness local
`.env`, set `HERMES_API_KEY` to the same value. When the launcher profile is
present, use a different loopback port for the separate profile. Save that
origin in **Hermes → Hermes Settings**, then choose **Test connection**. **Send**
authorizes the run and the use of its supplied chat context by the configured
Hermes profile.

Voice Harness saves prompts, replies, and run receipts in the ignored
`var/hermes-chat.json` file. A private `var/hermes-run-receipt.json` records
the current run ID so it can be recovered if the transcript save fails.
One submission can be pending at a time. Closing Monitor leaves the host
tracking the run. Reopen **Hermes Chat** to see it, use **Check run** to refresh
its status, or **Stop run** to request cancellation.
If the run ID or outcome is unavailable, check Hermes before acknowledging the
uncertain result. Voice Harness keeps the original prompt in history.

The offline Hermes fixture covers connection checks, tool events, plain-text
replies, history continuation, and cancellation after window restart. Live
operator acceptance uses an authorized Hermes profile and a public prompt.
Confirm that tool activity appears, that the reply is still present after
reopening, and that a second run reports cancellation after **Stop run**.

[hermes-api]: https://hermes-agent.nousresearch.com/docs/user-guide/features/api-server

## Codex sessions

Install Python 3.11 or newer and a Codex CLI with the App Server v2 methods
used by this integration (developed against 0.172.0). Run `codex login` on
each machine under the Windows account that will run Codex there.
Opening a local Codex panel makes Monitor check the service and run
`.\scripts\start-codex.ps1` if needed. The service stays running after
Monitor closes and can run while the voice harness is stopped. If startup fails, use **Refresh hosts
and models** to retry. Monitor writes launcher output to
`var/codex-startup.log`. After updating, restart a local Codex service from an
earlier release so it can authenticate to Monitor.
The launcher looks for the native CLI on PATH and in
the current account's standard npm and Scoop Node.js installations, including
cached npx installations of Codex. The script accepts `-Python` and `-Codex`
for explicit executable paths. Use the same Windows account and Codex profile
for CLI sign-in and the service. Monitor displays sign-in status.

1. In Monitor's sidebar, open **Codex → New Codex panel**. Choose the machine, a
   root folder on that machine, a Codex model, reasoning effort, and access.
   On **This machine**, click **Browse folders…** to open the Windows folder
   picker. It starts at the Voice Harness repository root each time. On
   **Office PC**, choose a registered project from the list.
   Give the session an optional name to distinguish it from others using the
   same checkout. New sessions default to **High** reasoning when the model
   offers it and **Full access** when the machine allows it. Other models use
   their advertised default and machines that disallow Full access offer
   **Restricted**. Full access uses unsandboxed mode under the service account.
   Restricted uses Codex workspace-write with approval prompts. Complete any
   required Windows sandbox setup in the Codex CLI under the same account.
2. Click **Create session**. Enter sends, and Shift+Enter puts a line break in
   the message. Use **Send shortcut** to select Ctrl+Enter instead. Drag the
   upper-right grip up or down to resize the message box, or focus it and use
   the Up and Down arrow keys. Each session admits one active turn. Open
   another panel to run a different session.
   Click **+** below the message to attach up to four PNG, JPEG, or WebP
   images totaling up to 2 MiB. Remove any preview before sending. You can
   send images on their own or with text. Attachments go to the Codex service
   on the session's selected machine.
   Codex prompts and answers render headings, emphasis, lists, quotes, code,
   links, and tables. HTTP and HTTPS links open in your default browser.
   Use `[[docs/notes]]` or `[[docs/notes|Notes]]` to link to a Markdown file
   from the session's project directory. `[[Notes.v2]]` opens `Notes.v2.md`.
   Click a link to a supported text file in a local session to open it in
   Monitor's editor. File links in remote sessions point to that session's
   machine. A `#heading` link jumps within its message, and a heading fragment
   on a Markdown file link opens that heading in the editor preview.
   The status pill above the message box is green when the session is ready
   and yellow while Codex is running or waiting for approval. The tab shows
   a green dot for Ready and a yellow horizontal line while a turn is active.
   Sessions pointed at the same folder share its working tree. Use an
   [isolated task](#codex-tasks-in-isolated-worktrees) for parallel edits.
3. Use **Model**, **Reasoning effort**, and **Access** in the toolbar under
   the message box to choose settings for the next send. The session keeps
   the settings used for that send. Changing models updates the available
   reasoning efforts. Office PC offers **Full access** only when enabled on
   that host.
   The weekly bar shows the percentage left and time until reset for the
   Codex account signed in on the selected machine. Hover over the bar for
   the exact reset time. A dash means Codex has supplied no weekly value.
   The bar refreshes about once a minute. On a narrow panel, scroll the
   toolbar sideways to reach the remaining controls.
4. Use **Detail** below the message box to cycle between **Full**, **Simplified**,
   and **None**. **Full** is the default and shows activity titles and status.
   **Simplified** uses **Thinking** and **Tool call** for collapsed rows.
   Expand a row in either mode to see available reasoning summaries, command
   output, and file changes. **None** hides activity rows. Messages and approval
   prompts are visible in every mode. **Stop** interrupts the displayed turn.
   The pills above the conversation show the execution machine and a short
   folder label. Hover over or click the machine pill to see whether Codex
   runs locally or over Tailscale. Hover over or click the folder pill to see
   the full path and detected Git branch. For local sessions, use the button
   next to the folder pill to open the directory in Windows Explorer.
5. Close Monitor or switch layouts while a turn is running. To reconnect,
   open **Codex → Session Manager**, select the machine, then choose **Open**
   on the session.
   **Save workspace** also remembers each Codex panel's session and detail mode.
   Monitor shows up to eight recent turns and limits oversized activity details.
   Codex keeps the full conversations in its CLI profile.

A lost connection reconnects to the same session. If the service itself
stopped during a turn, reopen the saved session and check its outcome before
sending again. The service records interrupted submissions and never replays
a prompt automatically. Keep the service's session references and keys in
the ignored `var` directory private. [Codex runtime](codex-runtime.md)

### Agent Skills

Open **Codex → Agent Skills** in Monitor. If you use a custom sidebar, open
**Modules** and choose **Agent Skills**. Pick a machine and checkout to see the
skills Codex discovers there. You can choose the Monitor project, an Office PC
project registered with the Codex service, or a checkout from a saved session.

Filter the list on the left by name, description, or source. Select a skill to
see its status, location, `SKILL.md` metadata and instructions, and any Codex
interface or dependency metadata on the right. **Refresh** discovers skills
again. On this machine the list includes all scopes returned by Codex. The
Office PC list is limited to repository skills inside the authorized checkout.

Keep shared project skills in `.agents/skills/<name>/SKILL.md`. The YAML
frontmatter gives Codex the skill name and a description of when to use it.
Codex can choose a skill when a request matches that description, or you can
name it explicitly in a Codex prompt with `$<name>`. Commit the skill with the
project so new isolated worktrees based on that commit can discover it.
[Agent Skills specification](https://agentskills.io/specification)

### Codex tasks in isolated worktrees

Open two Codex panels and select the same Git project on the machine that
will run the tasks. Use the repository's top-level folder and give each
session a name. Click **Create task in an isolated worktree** in each panel.
The service needs Git on its PATH and an existing commit in the project.
On Office PC, select one of the registered project folders.

Hover over or click the **Worktree** pill above the transcript to see the
execution directory, task branch, full base commit ID, and source folder.
Each task starts with the tracked files from the selected
project's current commit. Uncommitted edits and local runtime files stay in
the source checkout. Every turn in the task uses the same worktree and branch.
If the checkout changes branches during a turn, **Stop** can still interrupt
it. Switch back to the task branch before reopening the session or sending
another prompt.

Closing Monitor retains the work. Choose the task in **Session Manager** to
reopen it and use the displayed worktree directory to inspect its status or
review and commit its changes. If setup is interrupted, select the saved task
and click **Complete worktree setup**. The service retries from the original
base and preserves any checkout that needs operator review.

Git gives each task its own checked-out files and staging area. Worktrees
share Git history and retain the session's configured Codex access mode.

### Manage Codex sessions and worktrees

Open **Codex → Session Manager**. It starts on **This machine**. Choose a
configured Office PC to browse and reopen sessions on that host. Favorites,
completion, archive, deletion, and worktree maintenance are available on
**This machine** for sessions created through its local Voice Harness service.
With a customized sidebar, open **Session Manager** from the new Codex panel
or add its shortcut from **Navigation**.

- In **Sessions**, search the name, folder, or branch. Filter by project or
  status and sort by last activity, creation date, or name. Favorites stay
  above the other matching sessions. **Open** focuses a matching Codex panel
  already in the workspace or opens a new one.
- **Mark done** records that you have finished reviewing the task. Sending a
  turn marks it open again. Use **Archive** to move a conversation into the
  **Archived** filter in Voice Harness, where you can open its history or
  **Restore** it.
- **Delete conversation** asks for confirmation before permanently deleting
  the Codex transcript and any spawned threads. It requires a Codex App Server
  that supports `thread/delete`. You can still review the checkout from
  **Worktrees**. If deletion is interrupted, **Resolve deletion** retries the
  confirmed operation.
- In **Worktrees**, review the checkout, branch, status, last activity, and
  estimated file size. Use **Open folder** to inspect a checkout in Windows
  Explorer. **Refresh** checks Git again. An unmatched entry is a path under
  the managed worktree directory with no known session record.
- Use **Remove worktree** for one eligible checkout or **Review cleanup** to
  preview eligible checkouts in the current filtered list. The service
  rechecks ownership, session activity, and Git state at removal time. A
  checkout must be clean, including untracked and ignored files, and either be
  at its original commit or have its tip in the source checkout's current
  `HEAD`. Git index flags that hide local changes require operator review.
  Worktree removal retains the task branch and exposes the conversation
  as read-only history. **Cancel remaining** lets the current removal settle
  and skips the rest of the batch. After an interrupted removal, refresh the
  inventory and review the displayed state before confirming again.

### Run Codex on Office PC

Use compatible Voice Harness checkouts on the laptop and Office PC. On Office
PC, create `var/codex-service.json` with the project folders to offer remotely.
The names appear in Monitor's project selector. Codex reads and edits the
Office PC checkout, so check out the desired branch there.

```json
{
  "roots": { "Voice Harness": "D:\\Github\\voice-harness" },
  "allow_full": false
}
```

On a fresh installation, start the service on Office PC before connecting
from the laptop.

```powershell
.\scripts\start-codex.ps1 -Remote
```

If Office PC also hosts the voice harness, you can give Codex a separate
Git worktree at the revision used by the laptop. Register that worktree in
`roots` and run its launcher with `-Root` pointing to the existing Office PC
installation. The launcher loads code from the worktree and keeps session
records, the project allowlist, and listener keys in the existing installation's
`var` directory.

```powershell
& 'D:\Github\voice-harness-codex\scripts\start-codex.ps1' -Root 'D:\Github\voice-harness' -Remote
```

If Monitor already started a local-only Codex service on Office PC, wait for
its active turns to finish. Close the local Codex panels so they leave the
service stopped during the switch. In PowerShell, look up the listener on
port 18773 and inspect the owning process.

```powershell
Get-NetTCPConnection -LocalAddress 127.0.0.1 -LocalPort 18773 -State Listen |
    Select-Object OwningProcess
Get-CimInstance Win32_Process -Filter 'ProcessId = <OwningProcess>' |
    Select-Object ProcessId, Name, CommandLine
```

Replace `<OwningProcess>` with the reported process ID. Confirm that the
command line runs `voice_harness.codex_service` for the expected installation.
Stop that process with `Stop-Process -Id <OwningProcess>`, then run the
remote launcher command for your checkout.

Publish the remote loopback listener on port 18774
through private Tailscale Serve on a free HTTPS port and grant the operator's
Tailnet devices access to that HTTPS port.
Set `allow_full` to `true` only if you intend to offer remote Full access to
holders of the remote key.

```powershell
# In a second terminal
tailscale serve --bg --https=8443 http://127.0.0.1:18774
```

On the laptop, create `var/codex-peers.json`. Use the HTTPS URL shown by
Tailscale Serve and transfer the contents of Office PC's
`var/codex-remote.key` into `key` using a private channel.

```json
{
  "office": {
    "name": "Office PC",
    "url": "https://office-pc.example.ts.net:8443",
    "key": "REPLACE_WITH_OFFICE_PC_REMOTE_KEY"
  }
}
```

Choose **Office PC** in the Codex panel. Use **Refresh hosts and models** if
the panel was already open when you added the peer. Select the registered
project and **Restricted** access. For live acceptance, ask Codex to report
the computer name, working directory, and Git branch in a disposable project.
Check those values against the Office PC checkout, then close and reopen the
panel during a turn to verify reconnection. [Offline Codex verification](codex-runtime.md#verification)

#### Run the service from Task Scheduler

For an Office PC managed over SSH, create an on-demand task named
**Voice Harness Codex Service**. Run it under the Windows account signed in
to Codex and select **Run only when user is logged on**. Use
`powershell.exe` as the action program and adapt these arguments to the
Office PC paths.

```text
-NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File "D:\Github\voice-harness-codex\scripts\start-codex.ps1" -Root "D:\Github\voice-harness" -Remote
```

Leave the task without a trigger for on-demand operation and clear **Stop the
task if it runs longer than**. After Office PC restarts, sign in and start
the task before opening a remote Codex panel.

```powershell
Start-ScheduledTask -TaskName 'Voice Harness Codex Service'
```

See [Codex App Server](https://learn.chatgpt.com/docs/app-server),
[Codex Windows sandbox setup](https://learn.chatgpt.com/docs/windows/windows-sandbox),
[Tailscale Serve](https://tailscale.com/docs/reference/tailscale-cli/serve), and
[Tailnet grants](https://tailscale.com/docs/features/access-control/grants).

## During a call

These controls describe the desktop call. See [Phone calls](#phone-calls) for
the handset's recovery and replay behavior.

- **Call** opens the microphone after preparing the saved TTS voice when
  unmuted and the recognizer when warm mode is selected. Speak after **Listening**.
  In dynamic mode, capture keeps up to two seconds of cleaned mic lead-in and
  continues recording while speech recognition loads. The microphone stays open
  until the call ends.
- While a hands-free call is listening for a new turn, the recognizer must find
  at least three words in one phrase. The SST chunk pause separates phrases
  and defaults to one second. A brief “yeah” or “mhm” alone stays out of the
  transcript. The mic keeps buffering during the check. Once a phrase qualifies,
  its opening words and the audio captured after it are available to dictation.
- **SST → Pause to finish (s)** sets how long the app waits after the last
  evidence of speech in an active hands-free turn. It defaults to four seconds.
  One recognized word with supporting audio, or a voiced sound such as a
  hesitation, can restart the pause. The app compares the audio with its
  recent level so steady background sound can be present during the pause.
  Uncertain activity near the deadline adds at most half a second for that
  pause. Local **Fluid Speech Pro** on **Vulkan** matches words to nearby audio
  using their timestamps. Text-only recognizers use the audio in the chunk.
  The mic keeps listening while recognition catches up and checks the end of
  the turn. Push-to-talk finishes on release.
- Live replies start with about 0.8 seconds of synthesized audio ready at
  the current playback speed. Short replies can play as soon as synthesis
  finishes. If playback catches up to synthesis, **Refilling reply audio**
  indicates that the host is waiting for about half a second of audio before
  resuming. A slow reply provider or synthesis worker can add time to either wait.
- Speak for about three seconds by default to interrupt a pending or playing
  reply. The detector measures the elapsed span of sustained speech, allowing
  gaps between words and brief microphone dropouts. If the overlap ends
  early while the provider is still replying, it is discarded. If the reply ends while
  you are still speaking, the captured audio becomes your next normal turn.
  When interrupted, the app drops queued speech and fades the current output.
  If the prior
  POST has no reply yet, the new draft stays local until the previous delivery
  is confirmed. If the earlier delivery fails or stays uncertain, the app keeps
  the draft in the window and stops. Review the request with the provider used
  for that turn before starting a new call.
- Hands-free dictation fills brief microphone gaps with silence, up to 100 ms
  of loss in a rolling second. The finish window counts received audio.
  A larger gap preserves a confirmed draft, marks it with `[...]`, and starts
  a fresh finish window. You can continue speaking in the same turn when
  audio returns. If the Windows capture device stops, the app reports the
  device error.
- Run `.\scripts\setup-barge-in.ps1` once for the portable Windows x64 CPython 3.13
  bundle. It installs the pinned WebRTC package into this checkout's ignored
  `var/` directory. With the package installed, local echo cancellation uses
  the actual audio sent to the speaker. Without it, interruption is available
  during silent reply waits and muted calls. The detector waits through recent
  speaker output. Use **SST → Interrupt Kindroid replies by speaking** to
  disable interruption if your audio setup triggers it unexpectedly. The label
  mentions Kindroid and the setting applies to all desktop reply profiles.
- Open **Chat → Sound Control** to adjust speed, EQ and mute. Speed and EQ
  affect playback as it runs. Mute applies to the next call. Click **Save playback
  settings** to persist those controls. Click **Save SST settings** in **SST**
  to apply recognizer and dictation changes to the next call.
- Opening a session shows its locally saved transcript. Opening the app or a
  session uses the session database for history.
- **Stop** cancels capture, remote waiting and queued playback. Recognition follows
  the selected residency mode after the call ends. A different recognition model
  or thread count takes effect when the next call loads the recognizer. A different TTS
  model, voice or temperature reloads synthesis. A preview also uses the synthesis
  slot. Host shutdown and foreground memory pressure can release idle models.
- During native recognition load or decode the status can remain **Stopping**
  until that operation returns. If delivery is unresolved, use **I checked
  delivery** after verifying the outcome with the provider used for that turn.

## Memory settings

In **SST**, **Load recognizer on demand and unload after silence** is enabled by
default. Recognition loads when you speak. **Unload after silence** defaults to
60 seconds from the last accepted speech frame. Unloading waits for any ongoing
decode to finish. The microphone and echo cancellation stay active during a call.
Cold recognition has priority over background scoring.

Clear the checkbox to load recognition when the next call starts and keep it
warm through pauses and between calls. App exit, a model or thread-count change,
and memory pressure from other foreground work can still release the cached
model. **Save SST settings** persists the choice and cancels the countdown on an
already warm recognizer. Saving dynamic mode starts a countdown for a cached
recognizer that has no deadline. **Speech needed to interrupt** sets the minimum
duration of sustained speech during a reply.

A call can start when Voice Harness is idle, even if a previous call measured
a larger working set than the currently available RAM. The harness still checks
estimates when it would run work concurrently.

Enable **SST → Wait for estimated RAM before starting speech work**
to require known memory estimates to fit before starting an operation.
When available RAM is the blocker, the wait status shows the estimate and
available RAM. Click **Stop** to change the setting while waiting, then click
**Save SST settings**. The tab shows the saved recognizer and device and flags
unsaved changes.

## Fluid Speech Pro on Vulkan

Run `.\scripts\setup-fluid-vulkan.ps1` once in PowerShell to install the pinned
Windows worker and Q8 model under `var/fluid-vulkan/`. The download is about
930 MiB and the script verifies both assets before publishing the installation.
The baseline speech bundle still supplies the Windows app runtime.
[Windows worker release](https://github.com/mudler/parakeet.cpp/releases/tag/v0.6.1) ·
[Fluid Speech Pro GGUF](https://huggingface.co/FluidVoice-Labs/fluid-speech-pro-gguf)

In **SST**, select **Fluid Speech Pro** as the recognizer and **GPU (Vulkan)**
under **Recognition device**. Choose **CPU** to use the existing Sherpa-ONNX
model. Click **Save SST settings** to apply the selection to the next call.
Fluid checks for 1,250 MiB of free VRAM on its selected NVIDIA adapter before
loading. A worker’s `-SttVulkanDevice` selects its Vulkan adapter, with `Vulkan0`
as the default.
With **Load recognizer on demand and unload after silence** cleared, the GPU
worker warms up before **Listening** and stays resident between matching calls.
In dynamic mode, the first utterance can wait while the worker warms up.

Open **Monitor → Models** to see the selected device, state and host working
set at load. NVIDIA telemetry in the Monitor shows free dedicated VRAM. On the
tested GTX 1050 Ti, the worker peaked near 980 MiB of VRAM and about 975 MiB of
host working set during cold load. These observations vary with the machine
and input. A GPU startup or decode failure appears in the call status. Select
**CPU** before calling again if the Vulkan device is unavailable.

## Reply profiles

### Sessions and prompts

1. In **Chat → Profile**, choose **New session** under **Session profiles** and
   name the conversation.
   Choose a saved model profile directly, or choose a prompt profile.
   Use **Prompt profiles** to save a named system prompt with a local or cloud model.
2. Select the conversation under **Saved session** and open **Chat → Kindroid Hannah**.
   Click **Send** for a typed
   turn, or **Call** for dictated turns and spoken replies. **Stop** ends the
   current generation, call, or playback. End the call to resume typing in the
   same session. **Play last reply** speaks the
   newest completed response again using the current TTS route and voice.
   In a Kindroid session, **Refresh history** reads messages from the configured
   Kin and adds them to the saved transcript. The first refresh looks back 24
   hours, and later refreshes continue from the saved position. If the panel
   reports more messages, wait at least 15 seconds before refreshing again.
   **Stop** cancels an active refresh. The panel reports how many messages it added.
3. Use **Change session profile** in **Profile** to apply different settings or the latest edits to a
   saved profile. Each session pins the effective model and prompt at creation
   or explicit change. Subsequent edits to reusable profiles apply when you
   choose them again. The first turn with different settings is labeled in history.

Local and compatible API requests include up to eight recent completed exchanges.
Compatible API requests use a 24,576-character history budget. Local requests
also apply the selected generation settings and the backend’s token window.
The transcript retains earlier and interrupted turns. When you select a compatible
cloud model, **Send** or **Call** authorizes use of the relevant recent conversation
at its configured endpoint.

### Cloud Model

**Kindroid** uses the host’s `KINDROID_API_KEY` and `KINDROID_AI_ID` by default.
Use **Chat → Cloud Model** to save profiles that reference other environment
variable names. Kindroid uses the configured persona and its provider-side
conversation. Two local sessions using the same AI ID continue that same
provider conversation. For a prompt profile referencing Kindroid, leave the
system prompt empty. The session pins the configured AI identity on first use.

The supplied **Gemini Fast** profile uses the OpenRouter chat completions URL
`https://openrouter.ai/api/v1/chat/completions` and model ID
`google/gemini-2.5-flash-lite`. Add `OPENROUTER_API_KEY` to the host’s local
`.env`. The form saves the variable name, model, temperature, reply token limit,
and streaming preference. Custom HTTPS endpoints use their own credential
variable. An HTTP loopback endpoint can use an empty credential field.
**Test in a new session** opens a test conversation. **Send** submits the prompt
to the configured provider. [OpenRouter chat API](https://openrouter.ai/docs/api/api-reference/chat/create-a-chat-completion)

If a cloud delivery is uncertain, check the configured provider conversation
and use **I checked delivery** on the desktop. The turn and its recovery record
survive restart. Phone calls over Tailscale can continue with a fresh turn after an issue.

### Session storage and backup

The harness stores model profiles, prompt profiles, and text transcripts in
`var/sessions.sqlite3` under its settings root. The first launch imports saved
legacy API reply profiles and turns their nonempty system prompts into prompt
profiles. The previously selected reply profile seeds the initial **Conversation**.
Kindroid history is saved locally when you use **Refresh history**. Raw audio stays
in the live audio path, with bounded handset replay during an active call.

Treat the session database and its WAL sidecar as private conversation data.
For a simple backup, stop the harness cleanly and copy `sessions.sqlite3` to private
storage. For a live backup use SQLite’s backup API. The existing
`var/state.sqlite3` holds runtime and delivery recovery records. Preserve it
alongside the session backup if you need recovery state. Restore while the host
is stopped. Keep credentials in the host’s `.env`.

The desktop and the phone use the one harness host’s database. Identical
Git checkouts on two machines have independent session databases. The host
must be running for the handset to resume a session. Approved Tailnet workers
receive bounded model requests through the existing routing contract.

## Text completion

In [Monitor](#monitor), open **Routing** and set **Text completion** to **This machine**, **Automatic**,
or a named approved worker, then click **Save routing**. Open **Chat → Local
Model** to see the saved destination and choose one of its advertised
models. **Automatic** looks for an available node with the selected model and
backend. The panel reports which node ran the prompt. **Save settings** stores
generation settings on the caller for this destination and model. You can also
edit the form and send a one-off request. Enter a profile name and click
**Save model profile** to reuse the selected model and settings in **Kindroid Hannah**.
Select **New local model profile** in the picker to save another. The test
prompt, system prompt, and output in this panel are for the playground. Save a
system prompt for conversations through **Profile → Prompt profiles**.
The panel uses the shared interactive
job slot, so finish the current call, preview, or generation before starting one.

The bundled setup advertises `lfm3-local` and `lfm3-abliterated` wherever their
assets are installed. Both use Vulkan and a 4,096-token context. The worker
starts the selected model on loopback and releases it when the job ends.
Changing the destination or model starts fresh conversation context.
The worker uses the Vulkan runner at
`var/jevos-vulkan/b12777/llama-server.exe`. It looks in `var/lfm3` for
`LFM3-1.7B-Q4_K_M.gguf` and the optional `LFM3-1.7B-abliterated-Q4_K_M.gguf`.
The latter is a [Q4_K_M GGUF conversion of OrcaRouter’s model](https://huggingface.co/adolan/LFM3-1.7B-abliterated-GGUF).

Edit the **System prompt** and **User prompt**, then click **Send** or press
**Ctrl+Enter**. Generation settings include streaming, temperature, output token
limit, top-p, top-k, repetition penalty, and seed. **Load file…** opens a UTF-8
Markdown or text file as the system prompt. Save edits in your editor,
then click **Reload file**. On supported llama.cpp servers, the module
counts the formatted prompt and checks it against the context limit before
generating.

**Prompt limit (characters)** and **Generation timeout (seconds)** are
editable per model and destination. Defaults are 16,384 characters and 180
seconds. The maximums are 524,288 characters and one hour. The generation
timer covers model prefill and reply generation. Model startup, token counting,
and retries for short Tailnet interruptions have separate bounded allowances.
Non-default prompt limits and generation deadlines require an updated worker.
Use **Save settings**
to keep a longer timeout for document or agent requests. The engine's token
window and the routed request's 8 MiB envelope also apply.

**Thinking mode** offers **Off**, **On**, and **Server default**. With
thinking on, choose a token limit and expand **Thinking** for the
trace. **Max output tokens** covers both thinking and the final response.
The output transcript and carried history contain the final response.

Clear **Include previous turns** to send each prompt independently. **Stop** cancels the current
generation. **Clear chat** also cancels a running generation and resets the
conversation, while **Clear prompts** empties the two text fields. The host
keeps the completion conversation in memory. The prompt fields belong to the
panel, so save reusable prompts in a file or prompt profile before closing it.

### Enable completion on a worker

Deploy a worker version that supports text completion and start it with
`completion` included in its `-Capability` list. The **Routing** inventory
shows whether a reachable worker advertises a model and whether this caller
has approval. If the worker is missing from the destination list, add
`"completion"` to that worker's `capabilities` in the caller's private
`var/node-peers.json`, or add the grant in `var/node-capabilities.json` using
`{"<enrolled-worker-uuid>": ["completion"]}`. Then reopen Voice Harness.
The additional grants file uses existing worker IDs and contains no credentials.
Managed inference ports stay on loopback. Model work travels through the
authenticated Tailnet worker. See [worker enrollment](#enroll-a-worker-on-the-tailnet).

### Discover installed models

**Routing** lists models discovered on this machine and each worker approved
for completion. It shows installed weights, models advertised by a registered
loopback server, and reasons an installed model is unavailable. The completion
dropdown lists the models with a supported execution path. Discovery reads
metadata and files without loading weights. The node refreshes the inventory
while running. A failed refresh marks the last completion catalogue stale and
retries automatically. Stale completion offers are skipped by automatic
placement. Speech and other discovery continue while completion refreshes.

Built-in locations include `var/lfm3`, `var/models`, and
`%LOCALAPPDATA%/VoiceHarness/pi-review`. The Pi installation supplies the
`bonsai-2.5-27b` completion offer when the pinned model and CUDA runner are
present. It uses a 32K context and the same GPU reservation as Pi review.
On Office PC, save **Office PC** as the text completion route, then select
`lfm3-local` or `bonsai-2.5-27b` in **Text completion**.

Add other locations in the execution node's `var/model-inventory.json`.
List each directory containing GGUF files. Paths can be absolute or relative
to the node's `var`. Use `gguf` to supply an installed runner and load profile
for a file. Use `endpoints` to discover served models from explicitly configured
loopback chat servers. Those servers must publish a `models` endpoint. Set
RAM and VRAM estimates for loading the model and handling a request.
An on-demand CUDA or Vulkan profile needs supported VRAM telemetry. CPU profiles
omit `vram_mib`. Use stable model IDs, distinct for each model on a backend.
Accelerated GGUF profiles can pin a `device` such as `Vulkan1` or `CUDA0`.
Use an explicit device when the runner lists multiple GPUs for that backend.
Managed runners check free VRAM on the selected adapter before loading.
`cpu_moe_layers` keeps the first N layers' expert weights in system RAM.
`ubatch_size` caps the physical batch size to control temporary GPU memory.
Set `auto_fit` to `false` to keep a manually measured split and `warmup` to
`false` to skip the runner's startup warmup.
For managed llama.cpp profiles, `kv_cache_type` sets both the key and value
cache types to `f16` or `q8_0`. Omit it to use the runner defaults.
`q8_0` requires flash attention. Set `flash_attention` to `"on"` or use
automatic detection on a compatible backend. For a Qwen4 CUDA test, use a build containing
the [sparse q8_0 decode change](https://github.com/ggml-org/llama.cpp/commit/9b2d800).
To compare cache types, use the same runner, GGUF, offload split, and long
prompt in both profiles. Measure prompt processing, generation speed, and
peak VRAM on the worker before increasing the configured context.
`zero_thinking_budget: false` allows templates such as Inkling's to use their
own zero-effort behavior when **Thinking mode** is **Off**.

```json
{
  "directories": ["D:/Models"],
  "endpoints": [
    {
      "endpoint": "http://127.0.0.1:8080/v1/chat/completions",
      "backend": "cpu",
      "ram_mib": 2048
    }
  ],
  "gguf": [
    {
      "id": "example-q4",
      "file": "D:/Models/example-q4.gguf",
      "runner": "D:/Runtimes/llama-server.exe",
      "backend": "cuda",
      "context": 8192,
      "ram_mib": 2048,
      "vram_mib": 4096
    }
  ]
}
```

Restart the voice host for local discovery or restart the execution worker
after editing its configuration. Changes at a configured endpoint can be
picked up by discovery refresh. `var/completion-endpoint.json` also supports
a single additional loopback server.

### Inkling 2 Mini on Office PC

Select `inkling-2-mini-iq4-nl` in **Chat → Local Model** with **Office PC** as
the saved route. The verified profile serves ggml-org's IQ4_NL GGUF through
llama.cpp b12845 on the RTX 5070 Ti. It uses a 4,096-token context, a
16-token microbatch, and keeps the first 16 layers' expert weights in system
RAM. The Office profile accepts text prompts. [GGUF release](https://huggingface.co/ggml-org/Inkling-2-Mini-GGUF)
· [llama.cpp release](https://github.com/ggml-org/llama.cpp/releases/tag/b12845)

The two long-context offers are `inkling-2-mini-llamacpp-32k` and
`inkling-2-mini-strata-32k`. Both use the same installed IQ4_NL file and a
32,768-token window. The former uses llama.cpp's Vulkan attention path. The
latter uses the Strata 0.2.23 HTTP server and its pinned 0.1.71 CUDA engine
with FP8 conversation memory. Each uses the same node reservation and stops
its private server at the end of the job. [Strata release](https://github.com/Niko1221/Strata/releases/tag/v0.2.23)

For long-document comparisons, use the same prompt and limits on both offers.
A 262,144-character limit, a 1,200-second generation timeout, and a
1,024-token output budget give both offers the same starting limits. Use
**Save settings** on each offer to keep them. Leave room for output in the
32,768-token window.

For a managed Strata profile, add a `gguf` entry using `engine: "strata"`,
`backend: "cuda"`, and the usual model, runner, context, and resource fields.
Set `strata_source` to the pinned Strata checkout root, `python` to its
isolated Python interpreter with the published runtime dependencies, and
set `vram_experts_gib` and `ram_experts_gib` for the measured GPU/host split.
For a GGUF, place the upstream `tokenizer.json` and `chat_template.jinja`
beside the model or in the runner's `tokenizers` folder.
The model and the Strata source stay on the execution node. The server
binds to loopback and runs with one slot and drafting disabled.

When pinning a Vulkan device for a Windows worker, list the devices from
the same Windows session that runs the worker. The Office PC scheduled
worker sees the RTX 5070 Ti as `Vulkan0`. An SSH process can see a different
order. The Office llama.cpp profile enables flash attention, uses a
16-token microbatch, and keeps the first 19 layers' experts in system RAM.
The Strata profile budgets 2.5 GiB of GPU memory and 12 GiB of host memory
for experts. Each budget is specific to this model and machine.

### SenseNova Loop 9B on Office PC

Save **Office PC** as the text completion route and select
`sensenova-loop-9b` in **Chat → Local Model**. This offer uses SenseNova's
5.8 GB Q4_K_M GGUF and a separate llama.cpp build from the publisher's
pinned fork. The Office profile uses Vulkan on the RTX 5070 Ti and a
32,768-token window. The worker starts the runner on loopback for each
request and uses the same GPU reservation as other managed completion offers.
[Official GGUF](https://huggingface.co/sensenova/SenseNova-Loop-9B-GGUF/commit/b489b15c1e359e6ad429566ab02067bc4b1b12b5)
· [Pinned runner source](https://github.com/OpenSenseNova/llama.cpp/commit/24ea7bb78410e0f0f7bbb362e37c60cd9ecfc761)

### Qwen4 Unbound on Office PC

Save **Office PC** as the text completion route and choose
`qwen4-35b-unbound-q4` in **Chat → Local Model**. The text-only trial uses
the two Q4_K_M shards from revision `496b767`, llama.cpp b13024 CUDA,
and a 4,096-token context. The Office worker starts the runner on loopback
for each request. The profile keeps the first 30 layers' experts in system
RAM and reserves 16,640 MiB of RAM and 8,704 MiB of VRAM before the voice
reserve. An Office PC smoke test generated English and German replies, and a
separate loopback worker test verified discovery and routed generation.
[Pinned GGUF files](https://huggingface.co/nokeepai/Qwen4-35B-A3B-Unbound-GGUF/tree/496b767611be779da7d9cf8b3e79a7e8ef3698fa)
· [llama.cpp b13024](https://github.com/ggml-org/llama.cpp/releases/tag/b13024)

### Headless completion

Use `Application.completion_routes()` and `completion_models(destination)` to
read the catalogue. `start_completion(destination, offer, request)` returns a
harness job. `CompletionRequest` and `GenerationSettings` are defined in
`voice_harness.completion`. The application publishes the selected destination,
budget, text and thinking updates, and a terminal `completion_finished` event.
`stop_completion()` cancels that job. The completion adapter also accepts an
explicit loopback endpoint directly through `voice_harness.completion.generate()`.

### LFM3 Playground

**Start LFM3 Playground.bat** opens the standalone local launcher with
the same generation engine. It accepts a manually entered loopback endpoint.
Its bundled router can keep one LFM3 model warm until the idle timeout.
Monitor's **Chat → Local Model** panel uses the approved-worker catalogue.

For persona tests, use these sections in the prompt file.

- **Identity and relationship** describes who is speaking and what connects them
  to the other person.
- **Tone and response rules** lists specific behaviors you can hear in a reply.
- **Backstory** keeps the facts that matter in most conversations.
- **Example exchanges** demonstrate the tone. Label them as examples.
- **Current context** records the active topic, recent corrections, and facts
  needed to answer the next message.
- **Recent chat excerpts** supplies a small relevant window. Label the speakers
  and treat quoted material as past dialogue. Keep the full archive available
  to retrieve relevant older excerpts.

Put the actual next message in **User prompt**. For comparisons, clear the
conversation or disable **Include previous turns**, hold the seed and prompt
steady, and change one setting at a time.

For another local llama.cpp endpoint, start it separately and run
`.\scripts\start-lfm3-playground.ps1 -SkipServer`. Set its loopback chat
completions URL and type its model ID into **Model**.

## Monitor

Double-click **Start Voice Harness.bat** or **Start Monitor.bat**,
or run `.\scripts\start.ps1 -Monitor`. The Trellis workspace opens in its own
Windows window using embedded Qt WebEngine and connects to the running host
under the same Windows account. When the Monitor runtime is missing or its
dependencies fail to load, the launcher runs setup automatically. Setup uses
`uv` on PATH and may download Python and packages on the first launch.
A linked Git worktree without its own runtime uses `var/monitor-runtime`
from the primary checkout. If the shared Qt or Supernote installation is
incomplete, the launcher prepares a separate runtime in the linked checkout.
An existing runtime with working Qt and Supernote receives PyYAML on its own
when Bases needs it. The Monitor window uses the linked checkout's code and
the selected state root. For an installed
Python package, install `voice-harness[monitor]` and run
`voice-harness-monitor --root <installation>` from that environment.
To start the headless host, open `Start Monitor.bat` and click the red
**Stopped** status in the top bar. The status shows **Starting…** until
Monitor connects. The green **Connected** status means Monitor can reach the
local harness. Click it and choose **Yes** to request graceful shutdown of a
headless host. A host running inside the legacy desktop stops when that
desktop closes.
If the host fails to connect within 30 seconds, Monitor cleans up the startup
and lets you retry by clicking **Start failed**.
You can also run `.\scripts\start.ps1 -Headless` in a separate terminal.
Explicit phone options on the Windows launcher start the host directly.
Closing Monitor leaves the host, calls, and background work running.
The host owns calls, transcripts, model work, and delivery recovery. In
**Chat → Kindroid Hannah**, use **Call**, **Stop**, and **I checked delivery**.
Reopen Monitor to reconnect to a call in progress.
Use `-Root <existing-installation>` when launching from a separate checkout
against an existing host's state. For manual runtime setup, run
`.\scripts\setup-monitor.ps1 -Root <installation>`.
`-ClassicMonitor` opens the classic view from the speech bundle.
**Settings → Open playback receiver** opens the phone receiver page in your
browser. [Monitor design](adr/029-standalone-monitor.md) · [Trellis workspace](adr/030-trellis-workspace.md) · [Windows embedding](adr/031-embedded-monitor-window.md)

On Windows, Monitor uses software compositing to avoid growing graphics
allocations on affected drivers. If resizing or maximizing still leaves a
black window, close Monitor and try
`.\scripts\start.ps1 -Monitor -SoftwareRendering`. With an installed package,
pass `--software-rendering` to `voice-harness-monitor`. This mode disables
Chromium GPU acceleration for that launch and can make animations slower.
[Monitor rendering decision](adr/031-embedded-monitor-window.md#workspace-compositing-on-windows)

Click the current theme in the top bar to cycle your selected palettes.
Use **UI → Color Themes** to manage the cycle. Use the sidebar's **Workspace**
group for **Overview** or **Reset layout**. Overview returns
to the full arrangement and lists open windows and groups you can jump to.
Drag a tab to dock, stack, or float it. Panels ease directly into their new
positions and sizes. Double-click a panel's tab bar to focus it, or press
**Esc** to step outward. Views show fewer details as
their visible size shrinks. Use **Focus view** on a compact view to expand it.

Choose **Workspace → New group** in the sidebar and give it a name. Drag an
existing panel by its tab bar into the empty group. Drop later panels at an
edge to split the space or on an inner tab bar to stack them. Resize and
rearrange the group's panels independently. Use **Jump to group** to focus it,
or drag its named header to a docking edge to move the whole group with its
internal layout.
To move a panel out, drag it to an outer panel or to the **Drop to move to the
outer workspace** target at the top. **Ungroup** in Overview moves the group's
layout back into the outer workspace. Moving a panel across the group boundary
reopens its views in the destination, so save pending settings edits before
moving it. **Reset layout** restores the default panels and clears groups in
the working layout.

### Named workspaces

Click the workspace name in the bottom status bar. Choose **Save workspace**
to update the current arrangement, or **Save workspace as…** to save it under
a new name. The saved arrangement includes panels, nested groups, and focus.
Click any workspace name to load its saved layout. Choose the current name
again to reset your working layout to the saved arrangement.

Monitor automatically keeps your working arrangement and zoom focus as you
rearrange panels. Closing and reopening Monitor resumes that working layout,
including when you close from the Workspace Map. Named layouts, including
**Default**, update through **Save workspace**. Loading a named layout
replaces the working arrangement. File editors opened from an individual
file stay scoped to the current Monitor session.

Monitor keeps the working layout, up to 24 named workspaces, and the saved map
in `var/workspace-layout.json`. If another Monitor window changes the active
workspace, autosave pauses and keeps the local layout visible. Choose a saved
workspace to continue. [Workspace persistence decision](adr/057-resume-monitor-layout.md)

### Desktop Tile and Minimap

**Desktop Tile** starts enabled and gives the workspace an open area without
a tab bar. Use **Desktop Tile** beside **Minimap** in the bottom-right corner
to hide or show it. New panels open as floating windows on the desktop.
Drag a window to any of the four desktop edges to dock it. A drop in the
open center keeps the window floating. You can still stack tabs on other
panels. Drag a docking divider to resize the desktop area. **Focus view**
frames the whole desktop for a compact floating panel, including when a minimap
selection shows only part of the desktop. If the whole desktop is already in
focus or Desktop Tile is hidden, the control enlarges the floating panel. With
Desktop Tile hidden, new windows float over the workspace.

Open the workspace name menu and choose **Choose wallpaper…** to set a local
PNG, JPEG, or WebP image on the desktop. Choose **Remove wallpaper** to return
to the theme background. The wallpaper stays fixed across the workspace
while you drag, dock, resize, or zoom panels. The working layout remembers
desktop visibility and wallpaper across restarts. Use **Save workspace** or
**Save workspace as…** to include those settings and the tile placement in
a named layout.

Hover a panel or its tab bar and hold **Shift** while scrolling the mouse
wheel. Scroll up to enlarge the text and controls or down to shrink them.
This also works over a site in **Web Viewer**. Each tab keeps its own content
size in the working layout.

Click **Minimap** in the bottom-right corner to show the current layout and
its viewport outline. The minimap shows colored panel outlines and a
wallpaper preview in the desktop area. Select a panel or the desktop preview
to jump to it. Drag between minimap tiles to preview and zoom to the
rectangle that encloses them. Docked panels, the **Desktop Tile**, and windows
floating on the desktop can define the rectangle. Panels that cross the
outline are visible up to its edge. Release over a gap to use the last tile
you crossed, or press **Esc** while dragging to cancel. Select **Fit** or
click the empty part of the minimap to frame the whole layout. Monitor
remembers the minimap setting and current view when you restart.
Use **Workspace Map** to open the collection of named layouts.

### Workspace Map

Click **Workspace Map** in the bottom status bar to see the entire map.
It starts fully zoomed out each time you open it. Zoom gestures stay within
the current workspace or map and zoom out as far as the full arrangement.
Each map tile shows a saved workspace and a diagram of its docked panels.

Drag a tile by its tab bar to dock, stack, or float it. Use the tile's button
or double-click its body to load that saved workspace. **Return to workspace**
restores the working arrangement and zoom focus you left.

Click **Save map** in the bottom status bar to keep your tile arrangement
across Monitor restarts. Calls and background work continue while you browse
the map. Apply any pending form edits before you leave a workspace.
[Workspace Map decision](adr/057-resume-monitor-layout.md)

### Color themes

Open **UI → Color Themes** and select a palette to preview it across
Monitor. Expand the color sections to customize individual colors. **Reset
colors** previews the preset defaults. Choose **Apply theme** to keep your
changes or **Cancel preview** to return to the applied theme.

Select **Include in the top-bar theme cycle** for each palette you want
to cycle through. Newly included palettes go at the end of the displayed
order. Dark and Light are included by default.

The applied theme, customized colors, and cycle list are shared by
all workspaces in this Monitor installation and saved in
`var/monitor-settings.json`.

### Processes

Open **Monitor → Processes** in the sidebar, or use **Open Navigation** and
search for **Processes**. The panel samples Voice Harness processes on this
machine while visible. Expand a service to see its child processes, PIDs, and
start times. Click **CPU**, **RAM**, or **Attributed VRAM** to sort groups.

- **Monitor**, **Voice host**, **Codex service**, and recognized standalone
  launchers can appear as separate groups. A running service remains visible
  when its workspace panels are closed.
- The **Voice host** includes model workers and shows shared models on the
  process that hosts them. The **Codex service** can show the session name,
  checkout, and turn state for running App Servers. Earlier services can
  appear with generic process labels.
- **RAM** is the process working set. Group totals can count shared pages
  more than once. Windows reports per-process dedicated GPU memory as
  **Attributed VRAM** and device-wide dedicated memory as **Adapter VRAM in
  use**. A dash marks an unavailable reading, including an incomplete set
  of adapter readings. An asterisk marks a partial group total.

The panel provides read-only observation. For Windows acceptance, check that
the panel lists Monitor and the Codex service while the voice host is stopped.
Expand the Codex group during a disposable turn and again after it completes.
The offline fixtures verify authorization, grouping, reused PIDs, and
unavailable readings. [ADR-065](adr/065-local-process-observation.md)

### Nodes and activity

**Nodes** shows the local host, Tailnet devices including offline
peers, and approved workers. For each machine reporting measurements, yellow
shows used CPU or GPU capacity and green shows the remainder. The bar includes
used, available, and total percentages. CPU also shows the logical processor
count. GPU lists adapters separately and shows used, available, and total VRAM
where measured. NVIDIA readings come from `nvidia-smi`. Windows WDDM provides
GPU utilization when NVIDIA readings are unavailable. The laptop requests
observations with the worker's authenticated status about every four seconds.
Workers sample hardware about every ten seconds and return the latest cached
reading. The Telemetry column distinguishes an unenrolled device, an unreachable
worker, a worker that needs an update, and one that is still sampling. Offline
workers and readings older than 30 seconds can show grey bars. Hover over the
telemetry status for the sample time.

The local Tailscale client lists the peers visible under its access policy. To
include devices outside that view, give the host process the
`VOICE_HARNESS_TAILNET` and `VOICE_HARNESS_TAILNET_TOKEN` environment variables
before launch. Use the tailnet identifier and a bearer credential with
`devices:core:read` access to the full inventory. The host refreshes that
inventory about once a minute. Inventory-only devices show their last seen
time when available and unknown live status. [Tailscale credential scopes](https://tailscale.com/docs/reference/trust-credentials)

**Routing** shows installed model offers and lets you save approved
destinations. **Settings** holds the phone gateway links, receiver launcher,
and playback destination. You can save the destination before starting the
gateway. The host applies changes for new work.

**Timeline** shows work from the host and compatible approved
workers. Bars run along a live time axis in lanes grouped by machine and module.
Choose a time range or filter to a machine, then click a bar for its details.
**Log** shows the retained stage history, newest first.
Open an entry to see the same stage, duration, outcome, model,
and originating IDs when available. Each process keeps a bounded stage history
in memory, so reopening Monitor can show work that ran while it was closed.
Remote stage and utilization readings require a worker that publishes them.
When Windows GPU counters fail, Nodes marks retained GPU utilization as stale
until a fresh collection succeeds. Diagnostics reports failed local hardware
samples and keeps the previous readings visible.

**Diagnostics** includes local host and Python CPU, available RAM,
loaded models, active modules, durable job claims, and call timings.
**Models** shows each model's device, state,
host RAM, CPU usage, GPU usage and dedicated VRAM. CPU is a percentage of the
machine's total CPU capacity. GPU shows the worker's busiest Windows GPU engine.
The CPU recognizer shares the Python process, so its CPU column shows **Shared**
and its host RAM is the working-set increase observed at load. An em dash marks
an unavailable reading. **Models** also shows the last cold SST load time and the
observed host working-set decrease at idle unload.
**Modules** shows activity for the built-in module list and active connectors
and scorers. **Jobs** shows recent durable claims and terminal outcomes.
**Call timings** keeps up to 100 turns from the running host.
The standalone playground has its own server and timing display.

| Interval | Start | End |
|---|---|---|
| Last speech → STT ready | End of the last detected speech frame | The full transcript is ready, including the configured finish pause |
| Send → first reply text | Submission of the one-shot POST to the selected provider | The first decoded reply text for that provider |
| First text → first audio | The first decoded reply text | Estimated DAC time of the first non-silent output frame |

A blank milestone appears as an em dash. Muted or interrupted turns can leave
the audio interval blank. The hardware readings are observations and the
configured CPU and memory figures for admission are estimates.

The workspace includes Trellis by Dan Fessler, version 0.3.0, with local
focus and layout fixes. Its browser assets are bundled for offline use.
The original license files are in
`src/voice_harness/workspace_web/vendor/`.
[Trellis project](https://github.com/DanFessler/trellis) · [License terms](https://github.com/DanFessler/trellis/blob/main/LICENSE.md)

Voice Harness uses Trellis under its personal, non-commercial terms. The
non-commercial license requires explicit licensing for use at companies with
more than one employee or developer. The commercial license uses organization
members for its tier threshold, while the license summary refers to developers.
Confirm the applicable tier with the rights holder if those counts differ.
[Non-commercial license](https://github.com/DanFessler/trellis/blob/main/LICENSE-NONCOMMERCIAL.md) · [Commercial license](https://github.com/DanFessler/trellis/blob/main/LICENSE-COMMERCIAL.md)

## Jevos

In **Monitor → Routing**, set **Jevos** to **This machine** to score locally.
Open **Monitor → JevOS**, choose a **Scoring device**, set the yes/no questions,
and click **Save Jevos settings**.
When a local scoring job is admitted, the app starts or reuses its loopback
worker.

- **CPU (OpenVINO)** uses the existing Jevos v5 INT8 installation. With no
  saved settings, the app detects and enables it if it finds the default folder
  at `<assets>/archive-models/jevos-v5-openvino-int8-v1`. To use a separate
  installation, choose the folder containing `jev.exe` (or `jev/jev.exe`) and
  `model/openvino_model.xml`. [Jevos v5 Windows and OpenVINO assets](https://github.com/feder-cr/jev/releases/tag/jevos-v5)
- **GPU (Vulkan)** uses the Jevos v5 Q8 GGUF on Windows x64 with a single NVIDIA
  adapter and working `nvidia-smi` VRAM readings. Run
  `.\scripts\setup-jevos-vulkan.ps1` from the repository once, then select
  **GPU (Vulkan)** and save. Setup verifies the model and runner and installs
  them under `var/jevos-vulkan/`. GPU scores can differ from CPU scores.
  If GPU initialization fails, check the status in **JevOS** or save the CPU device.

To turn scoring off, clear **Enable Jevos decision scoring** and click
**Save Jevos settings**. This applies during a call and persists across restarts.
The panel reports when local scoring stops and its model unloads. With
scoring off, the heatmap is hidden and Jevos collects no
conversation context. Your current call continues. When you re-enable scoring,
the heatmap shows saved scores and new samples start with three complete messages
received after re-enabling. You can save a different scoring device with Jevos off.
Your last saved CPU folder and questions are kept.

After an outgoing message is confirmed or the selected provider completes a reply, Jevos
can score the latest three complete messages with their full paragraph breaks.
Displayed history can supply context. If scoring waits for resources, the
newest pending snapshot replaces older waiting snapshots. The panel shows
waiting, loading, scoring, or the outcome. Foreground jobs take
priority. Jevos GPU scoring waits for dictation or the current reply to finish.
When speech preempts an active GPU score, Jevos queues the snapshot again
unless a newer one arrived. A dropped or empty utterance releases the speech
gate when capture returns to listening.
After a local score, the model can stay warm for up to 30 seconds between requests.
When memory blocks a local score, the status identifies host RAM or dedicated
VRAM and shows the estimated need and available budget for the job. The Monitor
shows system-wide free memory. Scoring can wait while speech models stay loaded.
The GPU worker has a 4,096-token context and reports an error if the full
evidence and question exceed it.

The **Scores** heatmap in **JevOS** shows questions vertically and sample time
horizontally. Scroll right for the newest samples. Each cell gives Jevos's
estimated probability of **yes**. Hover for the full question, timestamp,
score, and model. Changing a question preserves the wording of earlier samples.
SQLite retains 100 scored samples across launches. The scoring workflow keeps
its message snapshots in memory and feeds the heatmap. Replies continue through
the selected reply profile.

## Model routing

In Monitor, open **Routing** to see the detected host, installed models, and the readiness
of approved workers. **Nodes** shows Tailscale presence separately from worker
availability. Choose a location for **SST**, **TTS**, **Jevos**, and **Text
completion**, then click **Save routing**.

| Choice | Behavior |
|---|---|
| **This machine** | Use the host running Voice Harness. |
| A named worker | Use that worker for the selected model and device. An unreachable, busy, or incompatible worker reports a blocker. |
| **Automatic** | Select an approved compatible node with capacity. Prefer a warm model, then compare available memory and measured probe latency. |

Model and CPU or GPU choices come from Monitor's **Voice → SST**, **Voice → TTS**,
and **JevOS** panels.
For a named worker, the corresponding panel shows its installed model and device
combinations. **TTS** also shows the worker's voices, and **SST** allows a
thread count for the chosen route. Each panel saves a separate model choice for
**This machine**, **Automatic**, and each named worker. **Automatic** shows
choices from reachable approved nodes and matches the exact model, device,
and voice version where applicable. If a saved choice becomes unavailable,
open the matching panel and save an installed replacement.
Speech routes are
chosen at call start and stay fixed for that call. **Chat → Kindroid Hannah** displays
the nodes used. **Speak preview** also uses saved TTS placement with the model
and voice shown in its form. Jevos uses the placement saved for new scoring
work and records the selected worker in the heatmap.

For a named worker, expand **Worker SST defaults**, **Worker TTS defaults**,
or **Worker Jevos defaults** in the corresponding panel. Authorized clients
can change them with **Save worker defaults**.
The worker stores them in `var/worker-stt.json`, `var/worker-tts.json`, or
`var/worker-decision.json`. Select **Use worker default** and save the
module settings to follow them on new calls, previews, or Jevos scoring jobs.
Active calls keep their chosen speech settings. SST timing and keep-warm policy,
Jevos questions, and the **Enable Jevos decision scoring** switch stay with the
caller. Jevos can be disabled while its worker is offline.
If another client saved newer defaults, use **Reload worker defaults** before
editing again. Restart the worker after installing or replacing a model or
voice so it publishes the updated catalogue.

The call host keeps microphone capture, interruption, playback, and external
reply delivery. A remote recognizer receives bounded audio chunks. A remote
synthesizer receives short text segments and returns PCM for local playback.
The worker only receives the selected capability's input after reserving it.
Each synthesis job gets up to 240 seconds on the worker. After submission, the
host allows up to 270 seconds for execution and result retrieval. A single
result request has a 15-second deadline, and a failed read has a 30-second
recovery window within the overall host deadline. A **reading result** error
can therefore occur before the synthesis execution deadline.
Recognition and model warm-up jobs keep their 90-second worker limit.
SST respects the saved idle or keep-warm setting on its execution node.
Jevos stays warm after scoring. A worker keeps a healthy Jevos model through
brief reconnects and discards cancelled scoring results. Local speech work
can reclaim Jevos memory when needed.

**Nodes** and **Routing** keep the last verified worker status during a brief
probe failure and show that the check is being retried. An active model job
reconnects to the same worker and recovers its existing receipt. If the retry
window is exhausted, the operation status and previous-operation record identify
the module, worker, and failed stage.

The worker uses live free RAM and VRAM plus the remaining reserved estimates to
admit work. Before a model has a usable process measurement, the worker keeps
its full estimate. If native cleanup fails, the affected job ends and Routing
marks that capability failed. Restarting clears the failed state and subsequent
jobs use the worker's current memory readings. Other capabilities continue
when their resource checks pass.

### Enroll a worker on the tailnet

On the execution node, install the required local model bundle and use
`scripts/start-node-worker.ps1` with its Tailscale IPv4 address, the caller's
Tailscale IPv4 address, and a private key file containing 32 random bytes as
64 lowercase hexadecimal characters. The launcher enables SST, TTS, Jevos,
and text completion by default. Use `-Capability` to choose the enabled set.

```powershell
.\scripts\start-node-worker.ps1 -Bind <worker-tailscale-ipv4> -Client <caller-tailscale-ipv4> -KeyFile <private-key-file>
```

Allow TCP port `18771` on the worker's Tailscale interface from the approved
caller. Run the launcher independently of the administration session. On
Windows an interactive scheduled task at sign-in can keep the worker running
while the console is locked. The PowerShell launcher also accepts
`-CudaPython` for an installed Python executable matching the CUDA bundle and
`-SttVulkanDevice` to select the worker's Vulkan device when needed.
Use `-SstSettingsClient`, `-TtsSettingsClient`, or `-JevosSettingsClient` with
an approved caller's Tailscale IPv4 address to grant worker defaults editing
for that capability. The address must also be in
`-Client`. Approved callers can read defaults and use the models they
are configured to route.
Job submission, progress, results, and cancellation stay with the approved
caller address that reserved the job.

Copy the worker's ID from its local `var/node-id`. In the call host's ignored
`var/node-peers.json`, register the ID, display name, private URL, shared key,
and capabilities the node may receive. Reopen Voice Harness to load enrollment.
Routing chooses only from those registrations and the current machine.
Tailscale encrypts the connection, and the worker checks both the caller and
the key. [Tailscale encryption](https://tailscale.com/docs/concepts/tailscale-encryption)

```json
[
  {
    "id": "<worker node-id>",
    "name": "Office PC",
    "url": "http://<worker-tailscale-ipv4>:18771",
    "key": "<shared private worker key>",
    "capabilities": ["stt", "tts", "decision", "completion"]
  }
]
```

Keep this configuration outside Git. A remote worker uses its own local
model processes and capacity checks. Use SSH separately for deployments
and maintenance.

## Office Jevos

Set **Jevos** to **Office PC** in **Routing** and leave **Enable Jevos decision
scoring** checked in **Jevos**. Choose **CPU (OpenVINO)** or **GPU (Vulkan)**
from the offered installations. If the worker is busy or unreachable, the
newest eligible snapshot waits. The call continues and the heatmap displays
results after a score completes.

An earlier **Office only** preference maps to an approved worker named
**Office PC** if it is registered. Use **Routing** to review the migrated
choice or assign a different worker.

## Hannah Alarms

Use the separate **Hannah Alarms** Kindroid App to set, edit, delete, and list
scheduled alarms on a paired Android phone. Set or reschedule at least five
minutes ahead. The App reports a change as confirmed after the phone has saved
it. The phone rings locally and offers **Dismiss** when the alarm goes off.

Office PC hosts the narrow HTTPS bridge. The phone APK connects to its private
Tailscale Serve address. See [Hannah Alarms setup and verification](hannah-alarms.md)
for ports, credentials, permissions, and separate handset and live checks.

## Hannah Tasks

Open **Planning → Hannah Tasks** in Monitor. If you have customized the sidebar,
add **Hannah Tasks** through **Navigation**. The panel groups open items by
deadline and shows completed items below. Use **Add task**, **Edit**, **Done**,
and **Reopen** to manage the list. The list supports 250 open tasks and shows
the 50 most recently added completed tasks. Older completed tasks remain in the
database. A date without a time stays a calendar date.
Timed deadlines display in the Windows local time zone. The panel shows when
items are due. Reminders, calls, and other automatic actions are outside this
version.

By default Monitor uses `var/hannah-tasks.sqlite3` in its checkout. For an
always-on setup, keep one database on Office PC and configure Monitor to use its
private HTTPS listener. The task service runs with Monitor and the speech host
closed. Back up the database with your other private records.

### Connect from Kindroid Web

Kindroid Web invokes the cloud-hosted App. On Office PC, generate two different
random URL-safe tokens of 32–128 characters. Keep them under
`var/hannah-tasks-credentials` as `app.key` and `operator.key`, readable only
by the account running the service. Start it with the command below. For
unattended use, run the launcher from Task Scheduler at startup under that
account.

```powershell
.\scripts\start-hannah-tasks.ps1
.\scripts\publish-hannah-tasks.ps1
```

The first command binds the App listener to loopback port `8789` and the
operator listener to loopback port `8790`. Run the second in another terminal
on the same node. It configures public Tailscale Funnel on HTTPS port
`10000` and private Tailscale Serve on HTTPS port `9443`, stopping if either
port serves an unrelated route. Keep the existing private phone and Codex
routes on their assigned ports. [Tailscale Funnel](https://tailscale.com/docs/features/tailscale-funnel) ·
[Tailscale Serve](https://tailscale.com/docs/features/tailscale-serve)

In the laptop's Monitor checkout, save `var/hannah-tasks-remote.json` with
the private origin printed by the publish script and the operator token.
Protect this file as a local credential. Monitor reports a connection failure
if Office PC is unavailable.

```json
{
  "origin": "https://office-pc.example.ts.net:9443",
  "token": "REPLACE_WITH_THE_OPERATOR_TOKEN"
}
```

For the App, copy `integrations/kindroid/hannah-tasks` into its own Git
repository. In `kin.json`, replace `tasks.example.com` in both grants with
the Funnel hostname and port, for example `office-pc.example.ts.net:10000`.
On port 10000 the App uses Kindroid's `kin tcp` relay and verifies the Office PC
TLS certificate. It reads the direct-connection secret using `kin secret`
and sends it only to that HTTPS origin. Commit the two app files. With Kindroid's `kk_` key in
`KIN_TOKEN` and a short identifier such as `hannah-tasks` in `KIN_PROGRAM`, run
`node <path-to-kin.mjs> send .` from the App repository. Open **Apps → Waiting
for you** in Kindroid Web, review the grants, and supply the App token for
the `tasks-token` secret. Attach the App only to the intended Kin, with
one-on-one chat enabled. Keep keys and tokens out of the committed files.
If the App cannot confirm a write, check the task list in Monitor before
retrying. An App token rejection is reported separately from a network failure.
[Kindroid Apps](https://kindroid.ai/v2/docs/kindroid-apps/) ·
[Coding-tool guide](https://downloads.kinusercontent.com/workshop/GUIDE.md)

Run `scripts/test.ps1 -Pattern test_hannah_tasks.py` for the offline storage and
HTTP fixture, and `scripts/test.ps1 -Pattern test_workspace.py` for Monitor
authorization and panel acceptance. For separate live acceptance, obtain
Marc's explicit approval for a disposable conversation, the HTTPS destination,
and the intended writes and reads. In that conversation, save a synthetic task,
look it up by title, and mark it done. Verify each change in Monitor.

## Task planning

Open **Planning → Inbox** to edit `var/tasks/inbox.md`. Separate prose notes
with a blank line or use a top-level Markdown list. Indent extra lines and
paragraphs beneath a list item to keep them with that item. The editor saves to the actual UTF-8
file. Dock **Tasks** beside **Inbox** and use **Save workspace** to keep the
arrangement. If you have customized the sidebar, add **Inbox** and **Tasks**
through **Navigation**.

The headless host captures new entries after five seconds without a file
change. **Process inbox** flushes the open editor and captures immediately,
including while the host is stopped. Intake clears the processed text from
`inbox.md` after saving the tasks. The open Inbox refreshes from disk
when its editor has no unsaved changes. Intake recognizes repeated notes
while retrying a batch. You can enter the same note again after that batch
clears. Files moved during cleanup remain in `var/tasks/inbox-archive/` so an
edit from another editor stays recoverable. A new `inbox.md` saved during
cleanup stays in place for the next pass.

Use **Add task** in the Tasks toolbar to create a draft directly. Select a task
and use **Edit** or **Add note** to update it. **Delete task** removes the
selected task and its generated Markdown after confirmation. Its subtasks move
up one level and links from dependent tasks are removed. A ready task with a
removed unmet prerequisite or subtask moves to **Needs you** for review. A
running task must finish or stop before it can be deleted.

Select a task to read its original note, description, acceptance criteria, and
progress. Expand it in the list or follow the subtask links. Use **Prerequisite**
to add an existing task as a dependency. **Dependencies** and **Blocks** link
both ways. A task waits for its prerequisites to be accepted. Reopening a task
blocks its direct dependents that are waiting to run. Previously accepted work
retains its acceptance. A parent with
subtasks can be accepted once its children and prerequisites are done. The
**Needs you** filter includes results awaiting review and tasks that need an
operator decision. Use **Open Markdown** to view the generated document for a
task or subtask. Progress notes and results survive a restart and are available
under `var/tasks/documents/`.

### Enable planning and execution

Open **Planning → Task Settings** or the **Task Settings** button in Tasks.
You can dock this panel alongside Tasks and save its position with the workspace.
Use **Save settings** to apply changes. The planning model and automatic execution
are opt-in. Capture and task editing work before they are configured.

- **Planning model** lists model and backend pairs from this machine and approved
  text-completion workers such as Office PC. Start the harness to discover offers.
  Save a selection to let the harness route planning to an eligible node that
  advertises that exact offer. The selected node receives the original inbox
  note and the active planning prompt. A saved selection stays visible when its
  model is unavailable. Older typed settings keep their local scope until you
  save an offer from the dropdown. Choose **Off** to disable new planning runs.
  New inbox notes get a brief and, when needed, subtasks. Ideas that need more
  detail stay in Draft. **Plan with selected model** plans an eligible inbox
  task again from its original note.
- **Planning prompt** opens the selected Markdown file in Task Settings. Switch
  between source and rendered preview in the editor. The prompt library is
  `var/tasks/prompts/` and starts with `task-planning.md`. To add an alternative,
  put another UTF-8 `.md` file in that folder and click **Refresh prompt files**.
  Use `kind: prompt` and `scope: task-manager` in the YAML frontmatter between
  `---` lines. The model receives the body below the frontmatter.
  The editor autosaves to the file. **Use this prompt** activates the saved
  revision for future planning jobs. The active revision is shown beside the
  editor and recorded with each attempt.
- **Project name** and **Approved repository folder** scope execution to a
  project in Tasks and one absolute Git repository path. **Browse folders…**
  opens the Windows folder picker. Match the task's project to the configured
  name. Capture can retain other projects for manual tracking.
- For reports, choose the absolute path to the [Office review configuration](#office-pi-review)
  with **Browse files…** and list the exact approved committed files. A ready report uses those files
  at a specific commit. Use **Run Office review** for an individual task or enable automatic
  reports to run eligible tasks in priority order.
- A fix or feature can be run in a managed worktree using local Codex. **Run in Codex**
  authorizes submission of the brief and accepted prerequisite results for that
  attempt through the signed-in Codex account. Enable **Send ready fixes to
  Codex in isolated worktrees** to authorize eligible fixes under the same
  project rule. Features have a manual Run action. The background session uses
  restricted access, disables inherited integrations, and checks for available
  MCP servers before submitting the turn. Restart an older local Codex service
  if Tasks reports a protocol mismatch. Open the saved session to inspect
  activity and the worktree before integrating changes.

Each worker result is attached to the task. **Accept** confirms it and unlocks
dependents. **Stop** on a Codex task waits for the saved session to confirm the
turn has ended. A confirmed stop pauses the task. A result Codex had already
completed stays attached for review. An unconfirmed stop appears
under **Needs you** with a link to the session. If a host restart interrupts an
attempt, check the last progress note and any saved session before requesting
another run. Completed Codex results remain readable after worktree cleanup.
Changing a rule applies to jobs selected after the change. The headless host
keeps working while Monitor is closed.

### Task verification

Run `scripts/test.ps1 -Pattern test_tasks.py` for synthetic intake, inbox
cleanup and retry, task creation and removal, dependency, result, cancellation,
recovery, and prompt activation fixtures.
`test_completion.py` sends the active Markdown prompt body through an
approved synthetic worker that alone offers the selected model.
`test_workspace.py` checks the Inbox refresh and Tasks controls, settings,
native pickers, and prompt editing and activation in an embedded Monitor
fixture when WebEngine is installed.
`test_codex.py` exercises restricted background sessions using a
synthetic App Server. `test_review.py` exercises scoped report delivery with a
synthetic Office worker.

For live acceptance, use a disposable Git repository and synthetic inbox notes.
Check that an enrolled completion worker advertises an Office-only model in Task
Settings and produces a task from a synthetic note. Check that the folder and
configuration pickers fill their fields, and that saving retains the paths.
Edit a copy of the bundled prompt, activate it, and verify that the next
planning attempt records its filename and revision.
Check that an enrolled Office review worker
reports on the approved committed files, and that a signed-in Codex run leaves
its result in its isolated worktree. Check that accepting a prerequisite changes
the dependent task to Ready. Each worker needs its own installed runtime and
configuration.

## Office Pi review

Use `scripts/review.ps1` from the review client's checkout. Supply exact
repository-relative paths with forward slashes. `-Revision` defaults to `HEAD`.
The client reads up to 32 selected UTF-8 files from that commit, up to 96 KiB
per file and 384 KiB for the encoded request including its envelope. Specify
which documents and source files the reviewer should compare.

```powershell
.\scripts\review.ps1 -Status
.\scripts\review.ps1 -Task 'Compare the documented startup behavior with the source.' `
    -File README.md,src/voice_harness/__main__.py
```

Progress appears on stderr and a completed Markdown report appears on stdout.
Ctrl+C requests cancellation. The CLI prints the location of its local job and
artifact records. It uses a separate state directory so it can run alongside the
desktop process. An existing application can instead use `submit_review()` and
schedule `RemoteReview.worker()` through its own `Harness.run_next()` loop. The
`artifact.ready` event identifies the committed report.

### Installation and enrollment

On the CUDA-equipped Office host, run `scripts/install-pi-review.ps1`. The
installer verifies the published SHA-256 checksums for the PrismML runtime
archives and the 6.23 GB Bonsai 2.5 `PTQ1_0-mtp` model. It installs Pi 1.7.0
under `%LOCALAPPDATA%/VoiceHarness/pi-review`. Node.js 22.19 or newer and Python
3.11 or newer are required. Use a new private 64-character lowercase hex key and
a stable UUID for this worker. Store the key outside Git on the worker and the
approved caller. Configure both the Office bind address and the authorized
caller address using their Tailscale IPv4 addresses.

```powershell
.\scripts\start-pi-review-worker.ps1 -Bind <office-ip> -Client <caller-ip> -Node <uuid>
```

The launcher defaults to `worker.key` in the install directory. Allow TCP
18773 on Office from the approved peer only. Run the worker under a normal
user account independently of the SSH session, for example with a scheduled
task triggered at sign-in. The caller's ignored `var/pi-review/client.json`
holds `origin` (`http://<office-ip>:18773`), `node` (the same UUID), and
`key_file` (the caller's private key filename relative to that configuration).

The worker runs one review at a time with a four-minute deadline and a 32K
model context. It checks for at least 4,608 MiB available RAM and 11,136 MiB
free NVIDIA VRAM before loading, including 1,536 MiB of VRAM for voice work.
Pi review and accelerated completion share an OS reservation under the same
Windows account. Run both Office worker tasks under that account.
Speech uses its own reservations. The VRAM reserve is a check at model startup,
and speech and Pi can still compete while they load.
The review worker releases the model and Pi process when the job ends.
The Office job directory retains authenticated receipts and
reports. Handle both the local artifacts and Office reports as repository
data. Review copies held by the live process are removed on normal exit.

### Verify Office Pi review

The offline fixture exercises authentication, claims, reports, repeated
submissions, cancellation, and restart recovery. Run
`.\scripts\test.ps1 -Pattern test_review.py`.

For live acceptance, submit a small committed synthetic example containing a
known inconsistency. Verify that the result cites the expected files and
lines. Cancel a separate job during startup and verify that the worker
releases its slot and model.

## Phone calls

The phone supplies the microphone and plays the reply. The laptop runs the
call, uses the saved SST and TTS choices, and sends the turn through the saved
reply profile. The Android app and browser show the current call and its
messages. The laptop and phone share one call
slot, and either can end the phone call. Unmute playback in **Sound Control** on the host PC
to hear replies. In Monitor's **Settings** tab, choose **Smartphone** or
**Work PC default audio output** under **Play phone call replies on** and click
**Save playback destination**. The choice applies when the next phone call starts.
To use speakers, headphones, or a Bluetooth device on the PC, select it as the
default output in Windows. In hands-free mode with PC playback, wait until the
reply finishes before speaking so the phone microphone does not pick up the reply.

### Route replies to another device

1. On the laptop, open Monitor's **Settings**, choose the **Playback receiver host**,
   and click **Open playback receiver**. The settings also show a copyable link
   ending in `/listen` for the local gateway.
2. Enter a device name, such as **Laptop**. Click **Connect playback** and keep
   that browser page open. Access uses the device’s signed-in Tailscale user.
3. In Monitor, select that device under **Play phone call replies on** and save. Start
   the call from the phone. The phone records, the host processes the call,
   and the receiver plays the reply through its own default audio output.

If the receiver disconnects, the call stops. Reconnect the receiver or select
another output before starting a new call. In hands-free mode with remote playback,
wait for the reply to finish before speaking.

The offline fixture connects a receiver, sends a synthetic phone utterance, checks
that reply PCM arrives only at the receiver, and verifies cancellation on
disconnect. Physical acceptance uses a phone and laptop on the tailnet, with
the **Nodes** tab showing their connection state and the selected receiver playing a reply
during an approved disposable conversation.

### Connect the phone to the tailnet

1. Put the laptop and phone on your Tailscale network. Keep the laptop awake
   with Voice Harness running while using the phone.
2. Install the optional runtime once from the repository with
   `.\scripts\setup-phone.ps1`. This uses uv and CPython 3.13.
3. In an administrator PowerShell window, run `tailscale serve 8768`.
   Leave it running and copy the private HTTPS address it prints.
   [Tailscale Serve](https://tailscale.com/docs/features/tailscale-serve)
4. Restart Voice Harness from a regular PowerShell window with
   `.\scripts\start.ps1 -Phone -PhoneOrigin 'https://your-laptop.your-tailnet.ts.net'`.
   Copy the **Phone link** shown in Monitor's **Settings**. Both phone clients
   use the signed-in Tailscale user with access to that Serve address.

Restrict access to the Serve address to the users or devices that should be able
to open saved sessions, send a typed message, start calls, and connect playback
receivers. The gateway checks that the loopback connection came from the
installed Windows Tailscale service before accepting its login header. Use a
user-owned device for this connection. Funnel traffic
and tagged devices lack the required user login. [Tailscale Serve identity](https://tailscale.com/docs/features/tailscale-serve#identity-headers)

### Use Kindroid Hannah on Android

The app requires Android 12 or later. To build it locally, install JDK 17
and Android SDK platform 36, set `JAVA_HOME` and `ANDROID_HOME`, and run this
from the repository root.

```powershell
.\android\gradlew.bat -p android :app:assembleDebug :app:lintDebug
```

Install `android/app/build/outputs/apk/debug/app-debug.apk` on the phone.
With the phone connected to Tailscale, open **Kindroid Hannah**, tap **Host**,
and paste the **Phone link**. Choose a saved conversation. The phone shows the
selected model and can page back through saved messages.

- Use **Send** for a typed turn and **Stop** to cancel a typed turn started from
  the phone. If the response is lost, Hannah keeps the draft and checks the
  laptop's receipt. **Send** retries the same draft with the same submission
  ID. Use **Resolve pending send** after checking the shared conversation if
  you need to release that draft. Receipt-based sending requires an updated
  host alongside the updated Android app.
- Tap **Call** from the visible app and grant microphone access. Allow
  notifications to use **End call** from the notification. Speak at least three
  recognized words to begin a hands-free turn, then pause to send. Call audio
  can continue while the screen is locked or another app is open. Reopen
  Hannah or tap the notification to see the same call. Notification visibility
  on the lock screen follows Android settings.
- Use the Android volume buttons to adjust calls and replay. In **Audio**,
  enable **Use phone speaker** for loudspeaker playback, or let Android select
  the device. Hannah remembers the speaker setting and applies changes during
  playback. Update the voice host to remove the handset gain from both live
  calls and replay. Earlier Android builds can use the updated host.
- End the call to type or tap **Play last reply**. Android 1.2 and newer can
  replay original audio sent to a handset during a recent call, including a
  browser call using **Laptop’s selected session**, when both clients use the
  same Tailscale login. The host keeps recent clips in memory by login and
  conversation. Android uses the same output for calls and replay.
  The button is available when the last reply has a saved clip. A host restart
  clears the audio cache.
- If the network drops or Android takes audio focus away, open the saved
  conversation and start a fresh call when available. Resolve an unconfirmed
  delivery in Monitor after checking the provider.

### Browser phone calls

Open the **Phone link** in a browser connected to Tailscale.
Tap **Load saved sessions** to choose from the host’s 100 most recently
active sessions, or leave **Laptop’s selected session** selected. The phone
shows a bounded page of recent messages after the call starts. Choose a
mode, tap **Start call**, and grant microphone access. In
**Push to talk**, hold the talk button and release to submit. In
**Hands-free · WebRTC**, start each new turn with at least three recognized
words in one phrase, then pause to send. Hands-free uses the same finish
window and gap recovery as Windows. Speech that interrupts a reply follows
the interruption setting.
Use **End call** when finished.

During a call the fixed bar shows elapsed time, the current stage and any
delivery issue. Tap the issue for details. The conversation panel scrolls
independently. Tap a completed handset reply and choose **Replay** while the
call is listening. The host keeps up to 16 recent clips in memory for the
current call, within a 12 MiB total budget and a two-minute limit per clip.
Starting a new utterance with push-to-talk stops replay. Hands-free capture
pauses during replay. Use **Stop replay** to resume listening.

A failed send is marked **Not sent** or **Delivery unconfirmed**. The call
stays open and a later utterance starts a new turn. The host retains the
unconfirmed turn for desktop review. An earlier unresolved turn appears as
an issue on the phone and a phone call can still start.

To enable phone mode when starting the host from Monitor, save an ignored
`var/phone-launch.json` with an `origin` field containing the private HTTPS
address and an optional `iceAddress` field containing the host's Tailscale IPv4
address. To start the host without its phone gateway for one run, use
`.\scripts\start.ps1 -Headless -Phone:$false`.

Push-to-talk streams the reply over the same secure connection that carries
the phone controls. WebRTC uses the HTTPS connection for setup and a separate
UDP audio connection over Tailscale. The launcher discovers the laptop's
Tailscale IPv4 address when it can run `tailscale ip -4`. Supply
`-PhoneIceAddress` with that address if discovery is unavailable. WebRTC
requires the phone to reach the laptop on UDP through the tailnet and host
firewall. Push-to-talk also works when the network only allows HTTPS.

Hands-free capture can fill up to 100 ms of missing audio within a rolling
second. A larger gap keeps the confirmed draft, marks the missing audio with
`[...]`, and resumes capture as soon as the audio returns. Keep speaking if
you have more to say. The host waits for a new finish pause in received audio
before it sends the draft. If the mic stream stalls, the phone displays
**Waiting for microphone audio…** until it resumes. A hangup or a closed
connection leaves any unfinished draft unsent.

Keep the browser page in the foreground during phone calls. The page requests
a screen wake lock for the call to prevent automatic screen timeout and
releases it when the call ends. If you lock the phone or leave the page, Android
and the browser may suspend the microphone or connection. WebRTC
uses the phone browser's echo cancellation. Tap **Enable reply audio** if the
browser asks you to start playback. The laptop preserves unresolved send
claims when the connection drops and displays them for review on the desktop.
For a same-laptop test, launch with `-Phone` and open the loopback address in
Monitor's **Settings** directly from that PC.

### Host phone calls without opening the desktop

With the optional phone runtime installed and Tailscale Serve running, stop
any harness already using the installation and start the host in a console.

```powershell
.\scripts\start.ps1 -Phone -Headless -PhoneOrigin 'https://your-laptop.your-tailnet.ts.net'
```

Open the printed address on the phone while signed in to Tailscale. Open Monitor
independently to select a saved session, edit routing, or set the phone playback
destination. Press **Ctrl+C** in the host console to stop the service and wait
for active work to settle. Use **Chat → Kindroid Hannah** in Monitor to reconcile an
unconfirmed turn after checking the provider.

## TTS and voice cloning

Open **Voice** in the workspace sidebar for **SST**, **TTS**, and **Voice cloning**.
The three panels can be docked and grouped like other Monitor windows. A
running harness is required. Preview audio plays on the harness host's
output. Import opens the Windows file picker and the host copies the selected
files into its existing recording library.

1. In **Voice cloning**, click **Import audio files…** and select WAV, MP3, FLAC,
   or Ogg recordings of the same speaker. The import copies them into the bundle's
   `samples/` directory. Identical files with the same name reuse the existing copy.
   A different recording with the same name gets a numbered filename.
2. Check one to eight recordings and name the new preset. Set the start offset
   within each clip, the total reference duration (3–30 seconds), and the preset's
   default temperature. Use at least three seconds of audible speech across the
   clips. The worker divides the duration across the selected recordings.
3. Click **Clone and save new preset**. The panel reports clips prepared and then
   shows the encoding stage. Once complete, the recipe and voice state are stored
   together in the bundle's `presets/<id>/`. Use **Load clone settings** to start
   from an earlier recipe and create another version.
4. In **TTS**, choose a model and voice. English 18M REFL supports Alba, the
   original clone if present, and saved clones. English 7M REFL supports its
   own Alba voice. **Speak preview** synthesizes on the selected TTS route and
   plays on the host with the saved speed and EQ settings. Playback mute is
   controlled in **Chat → Sound Control**. **Save TTS settings**
   saves the model, voice, temperature, and device for future calls. The panel shows
   which choice is saved and flags unsaved changes.

**Cancel operation** cancels queued playback and encoding. An interrupted multi-file import
keeps completed recordings and reports the count. Interrupted encoding leaves
the last saved presets available and requires a new explicit submission.
Back up `samples/` and `presets/` privately to preserve references and saved voices.

### Pocket TTS on CUDA

Run `.\scripts\setup-pocket-cuda.ps1` once in PowerShell on an NVIDIA Windows
system with uv and Python 3.13. Setup downloads the isolated Python runtime
dependencies, including a roughly 2.7 GiB CUDA wheel. The CUDA worker uses the
existing 18M or 7M model, local voice preset, and audio settings. Voice cloning
continues to encode with the CPU worker. [Pocket TTS GPU notes](https://github.com/kyutai-labs/pocket-tts/blob/v4.0.1/README.md#running-on-gpu)

In **TTS**, pick **GPU (CUDA)** under **Synthesis device**. **Speak preview** uses
the selected device immediately. **Save TTS settings** saves the device and
voice for the next call. Pick **CPU** any time between jobs to use the native
playback worker. Switching devices replaces the resident TTS worker when the
next preview or audible call starts. Recognition keeps its own device selection.

## Silencio-2 expressive TTS

Run `.\scripts\setup-silencio.ps1` after installing the Pocket TTS Python
runtime. Choose **Silencio-2 English** in **TTS** for CPU or CUDA playback.
The model is English-only. Try `What a long day. [sigh]` or `[laugh] That was
unexpected.` in **Speak preview**. Supported sounds include `[gasp]`,
`[cough]`, and `[clear_throat]`. An emotion tag such as `<whisper>` applies
to the following text in that synthesis segment.

Saved clone recipes appear in the Silencio-2 voice list. Silencio-2 conditions
its own model from the recipe's original imported recordings on load.
Keep the source clips in the recordings library. An older clone that only has
a Pocket TTS state file can still be used with Pocket TTS 18M. Use source clips
to create a recipe for that voice if you want to select it in Silencio-2.

**Save TTS settings** selects Silencio-2 for subsequent calls. Expressive tags
are rendered when present in the supplied text. The reply connector's text is
passed to synthesis as supplied.

## Verification

The application dependencies are locked in `uv.lock`. On Windows or Linux
with Python 3.13 and uv, install the application with `uv sync --locked`. Run
the portable checks with the two commands below. They use fixture audio and
connectors.

```text
uv run --locked python -m unittest discover -s tests -p test_harness_contract.py -v
uv run --locked python -m unittest discover -s tests -p test_call.py -v
```

On the supported Windows speech bundle, use `.\scripts\test.ps1` for offline
tests. Use `-Pattern test_workspace.py -TimeoutSeconds 30` for targeted
Monitor adapter checks. To run the full suite within the per-process timeout,
run it in batches.

```powershell
.\scripts\test.ps1 -Pattern 'test_[a-m]*.py'
.\scripts\test.ps1 -Pattern 'test_[n-p]*.py'
.\scripts\test.ps1 -Pattern 'test_[q-z]*.py'
```

`-LocalModels` also loads the installed
multilingual recognizer, 18M Alba, the 18M clone encoder, 7M Alba, and Jevos if
its OpenVINO bundle is installed. It decodes
synthetic silence, builds a preset from a generated waveform, renders fixture
sentences to PCM, checks resident-process measurements, and scores synthetic chat messages. These checks use
temporary clone files and run without real audio devices or Kindroid.

Audio fixtures also exercise two seconds of pre-roll, capture during a cold load,
short overlaps, and sustained speech with brief microphone loss during a reply.
The desktop call fixture discards short idle phrases across chunk pauses and
keeps the audio buffered while the recognizer confirms a longer phrase.
Dictation fixtures exercise the editable pause, retain short follow-ups, and
wait for a delayed decode. A generated hum without recognized text keeps
an active Windows or WebRTC turn open over steady noise. Repeated words
reported on steady noise exercise the bounded grace period. Timed fixtures
also compare the end of the pause with quiet and above-threshold background audio.
The same generated input through the Windows and WebRTC adapters verifies
phrase confirmation across gaps, preservation of a confirmed draft, and
completion based on received audio time.
Recognition fixtures check expiry and reuse across calls in both residency modes.
Settings fixtures check module-specific saves, failed writes, migration from
version 1, and the saved model choices after a restart.
After Vulkan setup, run `.\scripts\test.ps1 -Pattern test_fluid_vulkan.py -LocalModels`
to verify GPU selection, silent PCM warm-up, decoding and worker exit offline.
After CUDA setup, run `.\scripts\test.ps1 -Pattern test_pocket_cuda.py -LocalModels`
to verify the resident CUDA worker with synthetic preview text.
The offline Jevos fixtures check cancellation of queued and active scoring,
RAM and VRAM admission, GPU scoring after speech preemption and microphone
dropout, warm-model unload, and saved choices across restarts.
After Jevos Vulkan setup, run
`.\scripts\test.ps1 -Pattern test_jevos_vulkan.py -LocalModels` to compare CPU
and GPU scores on synthetic messages. Check **Models** for the Jevos worker's
host working set and dedicated VRAM while it is warm.

Use `.\scripts\test.ps1 -Pattern test_llm.py` for the synthetic reply
fixture and `.\scripts\test.ps1 -Pattern test_node_placement.py` for private
worker authentication, all three model adapters, cancellation, automatic
placement, worker settings permissions and revision checks, and recovery after
lost reservation, submission, and result responses. For live worker
acceptance, run synthetic speak, transcribe, and
score jobs against the worker's Tailscale address. Check the call's route and
the completed score's worker name and backend. Select a voice from the
worker's TTS catalogue and check that a synthetic preview and call use it.

`test_lfm3_playground.py` covers prompt-file reload, token accounting, thinking
output, and model switching with a loopback fixture. `test_completion.py`
checks headless generation, discovery with and without a compatible runner,
Strata launch selection, extended deadlines, streaming, cancellation, and
exclusion across two processes sharing the GPU lock. On an enrolled worker,
send a short synthetic prompt and check the completion panel's selected node,
context accounting, and terminal state.

After phone runtime setup, run `.\scripts\test.ps1 -Pattern test_phone.py`.
The fixture checks the Serve login and browser origin, a single phone call, push-to-talk release, and
bidirectional WebRTC audio through a synthetic recognizer, connector, and
synthesizer. It also checks that disconnect releases the call and that listing
saved sessions requires an authenticated connection. Replay requires the
call’s login and replay key.

Run `.\scripts\test.ps1 -Pattern test_application.py` to exercise desktop
and phone calls through the shared controller without creating a window. The
fixture checks the shared slot, the selected receiver's disconnect, delivery
recovery, paged operator queries, and explicit scoring inputs.
Session fixtures cover handset receipt retries across restarts and recovery
between provider confirmation and delivery-claim cleanup. The harness contract
fixture checks that reply playback can fail after the connector completes.

Run `.\scripts\test.ps1 -Pattern test_monitor.py` for the local socket, the
headless launch, resource bars, settings commands, and reconnection during
synthetic work. Run `.\scripts\test.ps1 -Pattern test_monitor_launcher.py`
for Windows first-launch setup dispatch, interrupted runtime detection, and
linked worktree runtime selection. Run `.\scripts\test.ps1 -Pattern test_workspace.py` for the
workspace adapter, its local access checks, one-use recording selections,
headless lifecycle commands, settings forwarding, and saving, switching, and
resuming layouts while the host stays active. Explorer fixtures check the local root
boundary, folder navigation, background discovery, paging, pane arrangement,
exact-name file creation, and the file-open handoff. Editor fixtures check
Markdown and plain-text editing, autosave, conflicts with external changes,
concurrent Monitor saves, and saving on close.
The embedded fixtures check panel geometry and view identity across window
resizes and confirm that icon-only panes skip layout writes during wheel zoom.
They cover Shift+wheel content zoom in grouped tabs and Web Viewer, including
restoration of the saved tab size. Workspace Map fixtures check that zoom stays
within the current surface, the map opens at its overview, and closing from it
saves the working layout and focus.
Sidebar fixtures cover older saved layouts, the top-bar Navigation button,
repeated shortcuts, catalog search and panel launching, drag-and-drop ordering,
keyboard controls, save failure and retry, and request timing during sidebar
toggles and workspace switches. For visible Windows acceptance, open
Navigation with the sidebar closed. Drag the same module into the preview
twice, rename one shortcut, and move it to another group. Save, switch
workspaces, and restart Monitor.
Check that both shortcuts still open the module, and that removing one leaves
the other shortcut and the module catalog entry available.

For visible Windows workspace acceptance, save a named layout. Move or resize
a panel, focus a group, and close Monitor with the map open. Reopen Monitor
to check that the edits and focus return. Load the same named workspace to
recover its saved arrangement. Zoom out to the full workspace, then use
**Workspace Map**. Zoom in on a tile, return to the workspace, and open the
map again to check that it fits the entire arrangement.

Desktop fixtures cover image imports with synthetic raster files, migration of
a saved Desktop Tile panel, floating launches, desktop visibility and fixed wallpaper,
smooth reversal of the minimap camera, and resizing Navigation with a mouse
and keyboard.
For visible Windows acceptance, choose a test wallpaper and save the workspace.
Open a panel from the Dock. Drag it across the desktop center and dock it at
each desktop edge. Pause over the edge and release. Confirm the layout
settles into the previewed sizes, the wallpaper stays in place, and the
desktop remains visible beside docked panels.
Check the thumbnail and panel colors in **Minimap**. Click a panel to focus it,
then drag between two panels and compare the resulting view with the selection
outline. Repeat and release over a gap. Use **Fit** to return, then toggle
**Desktop Tile** off and on.
Drag the Navigation divider, pin two modules, and give one a test icon.
Save navigation, switch workspaces, and restart Monitor. Check the desktop,
Dock images and order, minimap visibility, and divider position.

For visible Windows acceptance, choose a disposable folder and resize the
explorer panes. Create `hello.md` with the plus icon in the Files pane and
check that it appears in the list while the current view stays open. Open
a test file in its associated app. Edit a Markdown or plain-text file, wait
for **Saved**, and reopen it to check the saved text. Change the file in
another app while it is open in Monitor, then edit
it in Monitor and check that autosave pauses and preserves both the draft
and the on-disk change. Resolve the conflict, make another edit, and close
Monitor before autosave runs. Reopen the file to check the final edit.

Resize and maximize Monitor on the affected display with GPU and software
rendering in separate launches. For installed-worker acceptance, use Monitor
to check an approved worker's readings and activity with synthetic input.
Close Monitor while the work runs, reopen it, and inspect the stages in the
timeline.

Use `.\scripts\test.ps1 -Pattern test_codex.py` for startup, concurrent sessions,
approvals, cancellation, remote authorization, turn settings, and allowance.
The native Monitor fixture requires the dedicated Qt WebEngine environment
and checks the composer controls, allowance, transcript detail modes, Markdown
tables and links, and
approvals against a synthetic App Server. [Codex verification](codex-runtime.md#verification)

Run `.\scripts\test.ps1 -Pattern test_sessions.py` for legacy profile import,
settings snapshots, transcript paging, and delivery recovery. A synthetic
local model answers a typed turn, then resumes through phone dictation after
the app restarts. The provider fixture tests Kindroid credential references and
uncertain sends. History fixtures check request spacing, cursor reuse, overlap
with local turns, and paging after restart. For operator acceptance, save a local model and prompt profile,
send a test message, restart, and continue the same session by voice. Use
**Play last reply** and check that the saved transcript includes both input modes.

With explicit approval and a disposable Kin, open its session in **Kindroid Hannah**
and use **Refresh history**. Check that existing Kindroid messages appear and that
refreshing again after the wait shows any newer messages once.

Physical acceptance requires a normal Windows desktop with the intended microphone
and output device. With explicit approval and a disposable Kin, choose a session
with that Kin configured. While the call is listening, make incidental sounds or
say “yeah” and wait through a finish pause. Check that the call stays open without
a new transcript or send. Speak a phrase of at least three words, pause
mid-sentence, say “mhhh,” pause again, then continue. Time the pauses so
each is shorter than the setting and the two together exceed it. Check that
the whole sentence arrives as one message. Repeat with steady background
noise, then stop speaking and check that the call submits once around the
configured pause after your final speech. Try a different **Pause to finish**
value on the next call and compare how long you can pause mid-thought.
Repeat the start and finish checks in a hands-free handset call.
Use two planned utterances
to test interruption of an in-flight reply. Check that the second starts with
its first words, playback fades promptly, and both utterances are delivered at
most once. Compare headphones and speakers and check that speaker-only playback
does not trigger a new turn. Offline tests use generated and mocked audio.

For live Vulkan acceptance, use an approved disposable conversation. Observe
**GPU (Vulkan)** in the Monitor, speak a phrase of at least three words, verify the transcript
and reply, and click **Stop**. Switch back to CPU before the next call and verify
that the old GPU worker releases its VRAM. Check the chosen residency mode after Stop.

Offline CUDA preview acceptance uses generated speech and a fixture playback
sink. For live CUDA playback acceptance, use an approved disposable conversation.
Verify **GPU (CUDA)** in the Monitor, hear a complete reply, and check that an
interruption cancels stale playback. Switch to CPU and check the next reply.

For live Jevos GPU acceptance, use an approved disposable conversation. Enable
Jevos with **GPU (Vulkan)** and save, complete enough messages to generate a sample,
and check its model label in the heatmap. Turn Jevos off and save during the call.
Check that the worker disappears from **Models** and the call can continue.

The offline phone fixture checks mobile gateway authorization, transcript
paging, typed job ownership, original-audio replay over receive-only WebRTC,
unchanged PCM levels before encoding, and two-way WebRTC. Run
`.\scripts\test.ps1 -Pattern test_phone.py` and
`.\scripts\test.ps1 -Pattern test_sessions.py` with the phone runtime installed.
Run `.\scripts\test.ps1 -Pattern test_speaker.py` for prefill at different
playback speeds, delayed synthesis during playback, short replies, and
interruption while the queue is full.
Build and lint the Android client with the Gradle wrapper.

For Android device acceptance, select a disposable local-model conversation.
Start a hands-free call, lock the screen while listening, speak a turn, and
listen for a reply while the screen stays off. Switch apps during a second
reply, then return to Hannah and check the same call and transcript. End the
call from its notification. Repeat on Wi-Fi and mobile data, and verify
playback on the handset speaker and a headset. Try typed send, Stop, paging,
and **Play last reply** after the call.
For reply buffering, listen to a reply with a short opening sentence and a
longer continuation. Interrupt a later reply during **Buffering reply audio**
or **Refilling reply audio** and check that the old reply does not resume.
Compare the same completed reply in **Play last reply** if you hear artifacts
during the call.

For live Kindroid phone acceptance, use an approved disposable conversation. Place one
call in each mode from the phone on Wi-Fi and mobile data. Check phone capture,
streamed playback, stop, and disconnect behavior. Test speaking over a reply
in WebRTC with the handset speaker and headphones. Check the laptop delivery
guard if the network is intentionally cut during a send.
