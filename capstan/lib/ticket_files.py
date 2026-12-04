"""Read ticket documents from a directory for `tickets.build_plan`."""

from pathlib import Path
import re

import yaml


TICKET_FILE = re.compile(r"^\d+-.+\.md$")
FRONTMATTER_FENCE = "---"


class TicketFileError(ValueError):
    pass


class UniqueKeyLoader(yaml.SafeLoader):
    """SafeLoader that refuses repeated keys.

    PyYAML keeps the last value, so a second `blockers: []` would silently erase
    a real blocker and make the ticket look available.
    """

    def construct_mapping(self, node, deep=False):
        seen = set()
        for key_node, _ in node.value:
            key = self.construct_object(key_node, deep=deep)
            if key in seen:
                raise yaml.constructor.ConstructorError(
                    None, None, f"repeated key {key!r}", key_node.start_mark)
            seen.add(key)
        return super().construct_mapping(node, deep)


def is_fence(line):
    # Only a fence at column zero counts; an indented `---` belongs to a value.
    return line.rstrip() == FRONTMATTER_FENCE


def split_frontmatter(text, file):
    lines = text.splitlines()
    if not lines or not is_fence(lines[0]):
        raise TicketFileError(f"{file}: no YAML frontmatter")
    for index in range(1, len(lines)):
        if is_fence(lines[index]):
            return "\n".join(lines[1:index]), lines[index + 1:]
    raise TicketFileError(f"{file}: frontmatter is never closed")


def first_heading(body_lines):
    for line in body_lines:
        if line.startswith("# "):
            return line[2:].strip()
    return ""


def read_documents(directory):
    """`(file, title, frontmatter)` per ticket, plus errors for unreadable files."""
    documents, errors = [], []
    for path in sorted(Path(directory).iterdir()):
        if not TICKET_FILE.match(path.name):
            continue
        try:
            raw, body = split_frontmatter(path.read_text(), path.name)
            frontmatter = yaml.load(raw, Loader=UniqueKeyLoader)
        except TicketFileError as error:
            errors.append(str(error))
            continue
        except yaml.YAMLError as error:
            errors.append(f"{path.name}: {error}")
            continue
        if not isinstance(frontmatter, dict):
            errors.append(f"{path.name}: frontmatter isn't a mapping")
            continue
        documents.append((path.name, first_heading(body), frontmatter))
    return documents, errors
