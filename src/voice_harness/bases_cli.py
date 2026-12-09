"""Use the same Bases reader as Monitor without starting a UI."""

import argparse
import json
from pathlib import Path
import sqlite3
import sys

from .bases_query import query
from .bases_store import BasesStore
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
    read = commands.add_parser("query", help="Read one page from a Base table")
    read.add_argument("folder", help="Approved folder ID from status")
    read.add_argument("base", help=".base path relative to the approved folder")
    read.add_argument("--view", type=int, default=0, help="Zero-based view number")
    read.add_argument("--page", type=int, default=0, help="Zero-based page number")
    read.add_argument("--context", help="Approved-folder path to the note used by this")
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
            result = query(store, args.folder, args.base, view=args.view, page=args.page, context=args.context)
    except (OSError, sqlite3.Error):
        parser.exit(1, "Could not read or update the local Bases index.\n")
    except VoiceError as exc:
        parser.exit(1, f"{exc}\n")
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
