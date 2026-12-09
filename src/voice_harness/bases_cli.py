"""Use the same Bases reader as Monitor without starting a UI."""

import argparse
import json
from pathlib import Path
import sqlite3
import sys

from .bases_query import query
from .bases_store import BasesStore
from .bases_yaml import YAML_LIMIT
from .contracts import VoiceError


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd(), help="Harness checkout containing var/")
    commands = parser.add_subparsers(dest="command", required=True)
    status = commands.add_parser("status", help="List approved folders and index freshness")
    status.add_argument("folder", nargs="?")
    add = commands.add_parser("add-root", help="Approve a local folder for headless indexing")
    add.add_argument("directory")
    remove = commands.add_parser("remove-root", help="Remove a folder and its derived index")
    remove.add_argument("folder")
    read = commands.add_parser("query", help="Read structured results from a saved or inline Base")
    read.add_argument("folder", help="Approved folder ID from status")
    read.add_argument("base", nargs="?", help=".base path relative to the approved folder")
    view = read.add_mutually_exclusive_group()
    view.add_argument("--view", type=int, help="Zero-based view number")
    view.add_argument("--view-name", help="Saved view name")
    read.add_argument("--page", type=int, default=0, help="Zero-based page number")
    read.add_argument("--context", help="Approved-folder path to the note used by this")
    read.add_argument("--inline", action="store_true", help="Read Base YAML from standard input")
    read.add_argument("--search", default="", help="Search displayed properties")
    read.add_argument("--all", action="store_true", help="Return the complete result within the export limit")
    args = parser.parse_args(argv)
    store = BasesStore(args.root / "var")
    try:
        if args.command == "status":
            result = store.status(args.folder)
        elif args.command == "add-root":
            result = {"root": store.add(args.directory)}
        elif args.command == "remove-root":
            store.remove(args.folder)
            result = {}
        else:
            if bool(args.base) == args.inline or args.inline and not args.context:
                parser.error("Choose either a .base path or --inline with --context.")
            source = sys.stdin.buffer.read(YAML_LIMIT + 1).decode("utf-8-sig") if args.inline else None
            result = query(store, args.folder, args.base, view=args.view_name if args.view_name is not None else args.view or 0,
                           page=args.page, context=args.context, source=source, search=args.search, export=args.all)
    except (OSError, sqlite3.Error):
        parser.exit(1, "Could not read or update the local Bases index.\n")
    except VoiceError as exc:
        parser.exit(1, f"{exc}\n")
    except UnicodeError:
        parser.exit(1, "Use UTF-8 for inline Base definitions.\n")
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
