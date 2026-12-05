"""Editable Markdown sources and snapshots for task planning."""

from dataclasses import dataclass
from pathlib import Path
import re

from .contracts import VoiceError
from .workspace_documents import DocumentVersion
from .workspace_explorer import local_file, path_parts


DEFAULT_PROMPT = Path(__file__).with_name("prompts") / "task-planning.md"


@dataclass(frozen=True)
class PlanningPrompt:
    name: str
    revision: str
    body: str


def seed_prompt(directory):
    directory.mkdir(exist_ok=True)
    if directory.resolve() != directory:
        raise VoiceError("Keep planning prompts in the local task prompt folder.")
    path = directory / DEFAULT_PROMPT.name
    if not path.exists():
        data = DEFAULT_PROMPT.read_bytes()
        try:
            with path.open("xb") as file:
                file.write(data)
        except FileExistsError:
            pass


def prompt_path(directory, name):
    parts = path_parts([name])
    if Path(name).suffix.lower() != ".md":
        raise VoiceError("Choose a Markdown planning prompt.")
    return local_file(directory, parts)


def read_prompt(path):
    document = DocumentVersion.read(path)
    opening, _, remainder = document.text.partition("\n")
    header, separator, body = remainder.partition("\n---\n")
    markers = sorted(re.findall(r"^(kind|scope):[ \t]*(.*)$", header, flags=re.MULTILINE))
    markers = [(key, value.partition("#")[0].strip()) for key, value in markers]
    if opening != "---" or not separator or markers != [("kind", "prompt"), ("scope", "task-manager")]:
        raise VoiceError("Set kind: prompt and scope: task-manager in the prompt’s YAML frontmatter.")
    if not body.strip():
        raise VoiceError("Write a planning prompt below the YAML frontmatter.")
    return PlanningPrompt(path.name, document.revision, body)
