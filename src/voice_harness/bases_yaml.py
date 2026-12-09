"""Read bounded YAML documents and Markdown frontmatter as data."""

from datetime import date
from functools import lru_cache
import json
import re

from .contracts import VoiceError
from .local_files import local_file


YAML_LIMIT = 64 * 1024


def property_types(directory):
    try:
        with local_file(directory, (".obsidian", "types.json")).open("rb") as stream:
            data = stream.read(128 * 1024 + 1)
        if len(data) <= 128 * 1024:
            result = json.loads(data).get("types")
            return {key: value for key, value in result.items() if isinstance(value, str)}
    except (AttributeError, OSError, RecursionError, ValueError, VoiceError):
        pass
    return {}


@lru_cache(maxsize=1)
def loader():
    try:
        import yaml
    except ImportError:
        raise VoiceError("Install PyYAML in this runtime to use Bases.") from None

    class Loader(yaml.SafeLoader):
        def compose_node(self, parent, index):
            if self.check_event(yaml.AliasEvent):
                raise ValueError("YAML aliases are unsupported.")
            return super().compose_node(parent, index)

        def construct_mapping(self, node, deep=False):
            mapping = super().construct_mapping(node, deep)
            if len(mapping) != len(node.value) or any(type(key) is not str for key in mapping):
                raise ValueError("Use unique text keys in YAML.")
            return mapping

    # Obsidian note properties treat text such as "on" and "yes" as strings.
    Loader.yaml_implicit_resolvers = {
        char: [(tag, pattern) for tag, pattern in rules if tag != "tag:yaml.org,2002:bool"]
        for char, rules in yaml.SafeLoader.yaml_implicit_resolvers.items()
    }
    Loader.add_implicit_resolver("tag:yaml.org,2002:bool", re.compile(r"^(?:true|false)$", re.I), "tTfF")
    return yaml, Loader


def _encode(value):
    if isinstance(value, date):
        return value.isoformat()
    raise TypeError


def mapping(data, label):
    yaml, safe_loader = loader()
    try:
        value = yaml.load(data.decode("utf-8-sig"), Loader=safe_loader)
        if value is None:
            return {}
        if not isinstance(value, dict):
            raise ValueError
        # Validate nested values and normalize dates without custom YAML objects.
        encoded = json.dumps(value, default=_encode, ensure_ascii=False, allow_nan=False)
        return json.loads(encoded.encode("utf-8"))
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        line = f" at YAML line {mark.line + 1}" if mark else ""
        raise VoiceError(f"{label} has invalid YAML{line}.") from None
    except (ValueError, TypeError, RecursionError, OverflowError):
        raise VoiceError(f"{label} needs a YAML mapping with unique text keys and supported values.") from None


def frontmatter_source(stream):
    start = stream.tell()
    if stream.readline(16).removeprefix(b"\xef\xbb\xbf").rstrip(b"\r\n") != b"---":
        stream.seek(start)
        return b""
    data = bytearray()
    while len(data) <= YAML_LIMIT:
        line = stream.readline(YAML_LIMIT + 1 - len(data))
        if line.rstrip(b"\r\n") == b"---":
            return bytes(data)
        if not line:
            break
        data.extend(line)
    raise VoiceError("Frontmatter needs a closing delimiter within 64 KiB.")


def base_source(stream):
    data = stream.read(YAML_LIMIT + 1)
    if len(data) > YAML_LIMIT:
        raise VoiceError("A .base definition must fit within 64 KiB.")
    return data


def frontmatter(stream):
    return mapping(frontmatter_source(stream), "Frontmatter")


def base_yaml(stream):
    return mapping(base_source(stream), "Base definition")
