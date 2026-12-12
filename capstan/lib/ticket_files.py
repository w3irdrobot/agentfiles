"""Read and edit ticket documents in a directory for `tickets.build_plan`."""

from pathlib import Path
import re

import yaml


# A ticket file is `<id>-<slug>.md`; the id is alphanumeric with dashes (D-007).
TICKET_FILE = re.compile(r"^[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*-.+\.md$")
FRONTMATTER_FENCE = "---"
# A frontmatter key at the top level; indented lines belong to a value.
FRONTMATTER_KEY = re.compile(r"^([A-Za-z0-9_-]+):(?:\s|$)")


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


def frontmatter_bounds(lines, file):
    """The index of the fence that closes a document's frontmatter block."""
    if not lines or not is_fence(lines[0]):
        raise TicketFileError(f"{file}: no YAML frontmatter")
    for index in range(1, len(lines)):
        if is_fence(lines[index]):
            return index
    raise TicketFileError(f"{file}: frontmatter is never closed")


def split_frontmatter(text, file):
    lines = text.splitlines()
    end = frontmatter_bounds(lines, file)
    return "\n".join(lines[1:end]), lines[end + 1:]


def parse_frontmatter(text, file):
    """A ticket's frontmatter mapping and body lines; every problem is a TicketFileError."""
    raw, body = split_frontmatter(text, file)
    try:
        frontmatter = yaml.load(raw, Loader=UniqueKeyLoader)
    except yaml.YAMLError as error:
        raise TicketFileError(f"{file}: {error}") from None
    if not isinstance(frontmatter, dict):
        raise TicketFileError(f"{file}: frontmatter isn't a mapping")
    return frontmatter, body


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
            frontmatter, body = parse_frontmatter(path.read_text(), path.name)
        except TicketFileError as error:
            errors.append(str(error))
            continue
        documents.append((path.name, first_heading(body), frontmatter))
    return documents, errors


def ticket_path(directory, ticket_id):
    """The one file whose frontmatter id is `ticket_id`, or an error naming the problem.

    The caller checks the ID's shape; a valid one can't hold glob characters.
    """
    matches = tickets_with_id(directory, ticket_id)
    if not matches:
        raise TicketFileError(f"no ticket {ticket_id} in {directory}")
    if len(matches) > 1:
        names = ", ".join(path.name for path in matches)
        raise TicketFileError(f"ticket {ticket_id} matches several files: {names}")
    return matches[0]


def tickets_with_id(directory, ticket_id):
    """Every file whose frontmatter id is `ticket_id`.

    The file's name only narrows the search: `ENG-142-fix-thing.md` can
    belong to ticket `ENG-142-fix` while `ENG-142-fix.md` belongs to
    `ENG-142`, so the id inside the file decides. A file too broken to
    parse has no id to match; the plan reports it separately.
    """
    matches = []
    for path in sorted(Path(directory).glob(f"{ticket_id}-*.md")):
        try:
            frontmatter, _ = parse_frontmatter(path.read_text(), path.name)
        except TicketFileError:
            continue
        if frontmatter.get("id") == ticket_id:
            matches.append(path)
    return matches


def frontmatter_line(key, value):
    """One `key: value` line, rendered by PyYAML so quoting is always right.

    Root-level plain scalars come with a `...` document-end marker, which is
    dropped; a value that still takes several lines is refused, since the
    edits here only ever write one-line values.
    """
    # The width keeps a flow list on one line instead of wrapping at 80.
    dumped = yaml.safe_dump(value, default_flow_style=True, width=4096).splitlines()
    lines = [line for line in dumped if line != "..."]
    if len(lines) != 1:
        raise TicketFileError(f"{key!r} can't be written as one frontmatter line")
    return f"{key}: {lines[0]}"


def inline_comment(line):
    """The `# ...` tail of a frontmatter line, spaces before it included; '' when none.

    A `#` inside quotes belongs to the value, so quotes are tracked; YAML
    only starts a comment at a `#` that follows whitespace.
    """
    quote = ""
    for index, char in enumerate(line):
        if quote:
            if char == quote:
                quote = ""
        elif char in "\"'":
            quote = char
        elif char == "#" and (index == 0 or line[index - 1] in " \t"):
            start = index
            while start > 0 and line[start - 1] in " \t":
                start -= 1
            return line[start:]
    return ""


def set_frontmatter(text, updates, file):
    """Set `updates` keys in the frontmatter, leaving every other line alone.

    Replacing a key replaces its whole value, indented and `- ` block lists
    included; comments stay where they were, and new keys go at the end of
    the block. A key the file repeats is refused the way reading it would be.
    """
    lines = text.splitlines()
    end = frontmatter_bounds(lines, file)
    block = lines[1:end]
    keys = [found.group(1) for line in block if (found := FRONTMATTER_KEY.match(line))]
    repeated = sorted({key for key in keys if keys.count(key) > 1})
    if repeated:
        raise TicketFileError(f"{file}: repeated key(s) {', '.join(repeated)}")
    updated = []
    index = 0
    while index < len(block):
        line = block[index]
        found = FRONTMATTER_KEY.match(line)
        if not found or found.group(1) not in updates:
            updated.append(line)
            index += 1
            continue
        updated.append(frontmatter_line(found.group(1), updates[found.group(1)])
                       + inline_comment(line))
        index += 1
        # The rest of the old value goes with it: indented lines and `- `
        # items. Comments are transparent — kept where they were, and never
        # mistaken for the value — and the next key ends the value.
        while index < len(block):
            follower = block[index]
            if follower.lstrip().startswith("#"):
                updated.append(follower)
                index += 1
                continue
            is_key = FRONTMATTER_KEY.match(follower) is not None
            is_item = follower.startswith("- ") or follower == "-"
            if is_key or not (is_item or follower[:1] in " \t"):
                break
            index += 1
    updated += [frontmatter_line(key, updates[key]) for key in updates if key not in keys]
    return "\n".join([FRONTMATTER_FENCE, *updated, FRONTMATTER_FENCE,
                      *lines[end + 1:]]) + "\n"


def replace_body(text, body, file):
    """Swap everything after the frontmatter for `body`, keeping the block."""
    lines = text.splitlines()
    end = frontmatter_bounds(lines, file)
    return "\n".join([*lines[:end + 1], *body.splitlines()]) + "\n"


def render_ticket(frontmatter, title, body):
    """A whole ticket file: frontmatter, the `# ` title heading, then the body."""
    lines = [frontmatter_line(key, value) for key, value in frontmatter.items()]
    document = "\n".join([FRONTMATTER_FENCE, *lines, FRONTMATTER_FENCE, "", f"# {title}"])
    if body.strip():
        document += "\n\n" + body.strip("\n")
    return document + "\n"
