"""Capstan's structured documents and their strict Markdown representation."""

from __future__ import annotations

from dataclasses import asdict, dataclass, fields
import re
from typing import NamedTuple

import ticket_files
import tickets


class DocumentError(ValueError):
    """An unsupported Markdown construct or invalid document value."""


_HEADING = re.compile(r"(#+) (.*)")
_LIST = re.compile(r"([-*] |[0-9]+\. )(.*)")
_CHECKBOX = re.compile(r"\[([ xX])\] (.*)")
_FENCE = re.compile(r"(`{3,}) *([^`\s]*) *")
# A paragraph may open with an inline code span whose backticks look like a fence.
_INLINE_CODE = re.compile(r"(`{3,})(?!`).*?(?<!`)\1(?!`)")
_RULE = re.compile(r"(?:-[ \t]*){3,}|(?:\*[ \t]*){3,}|(?:_[ \t]*){3,}")
_REFERENCE = re.compile(r"\[(?:\\.|[^\]\\])+\]:")
# CommonMark's HTML block tags, plus comments, declarations, and processing instructions.
_HTML_BLOCK = re.compile(
    r"<!--|<![A-Z]|<!\[CDATA\[|<\?|"
    r"</?(?:address|article|aside|base|basefont|blockquote|body|caption|center|"
    r"col|colgroup|dd|details|dialog|dir|div|dl|dt|fieldset|figcaption|figure|"
    r"footer|form|frame|frameset|h[1-6]|head|header|hr|html|iframe|legend|li|"
    r"link|main|menu|menuitem|nav|noframes|ol|optgroup|option|p|param|pre|"
    r"script|search|section|style|summary|table|tbody|td|textarea|tfoot|th|"
    r"thead|title|tr|track|ul)(?=[\s/>]|$)",
    re.IGNORECASE,
)
_HTML_TAG = re.compile(r"</?[a-zA-Z][\w-]*(?:\s[^<>]*)?/?>")
_PIPE_SEPARATOR = re.compile(r"(?:\s*:?-+:?\s*\|)+\s*:?-+:?\s*")
_LIST_STYLES = ("bullet", "ordered", "task")

_MAX_HEADING_LEVEL = 3
_CODE_INDENT = 4  # Markdown's four-space indented code block
_QUOTE_PREFIX = "> "
_INDENTED_CODE_ERROR = "indented code blocks are unsupported; use a backtick fence"


def _single_line(value, field):
    """Require a string that fits on one line."""
    if not isinstance(value, str) or "\n" in value or "\r" in value:
        raise DocumentError(f"{field} must be a single-line string")


def _trimmed_line(value, field):
    _single_line(value, field)
    if value != value.strip():
        raise DocumentError(f"{field} cannot start or end with whitespace")


def _indent_width(line):
    """The number of leading spaces in a line."""
    return len(line) - len(line.lstrip(" "))


@dataclass(frozen=True)
class HeadingBlock:
    level: int
    text: str

    def __post_init__(self):
        if type(self.level) is not int or not 1 <= self.level <= _MAX_HEADING_LEVEL:
            raise DocumentError("heading level must be an integer from 1 to 3")
        _single_line(self.text, "heading text")


@dataclass(frozen=True)
class ParagraphBlock:
    text: str

    def __post_init__(self):
        _trimmed_line(self.text, "paragraph text")
        # A paragraph that reads as another block start would not survive a round trip.
        if not self.text or _classify_line(self.text) != "paragraph":
            raise DocumentError("paragraph text must be a plain Markdown line")


@dataclass(frozen=True)
class ListItem:
    text: str
    checked: bool | None = None
    children: tuple[ListBlock | ParagraphBlock | CodeBlock | QuoteBlock, ...] = ()

    def __post_init__(self):
        _single_line(self.text, "list item text")
        if self.checked is not None and type(self.checked) is not bool:
            raise DocumentError("list item checked must be a boolean or null")
        children = _canonical_blocks(self.children, allowed=_CHILD_BLOCKS)
        object.__setattr__(self, "children", tuple(children))


@dataclass(frozen=True)
class ListBlock:
    style: str
    items: list[ListItem]

    def __post_init__(self):
        if self.style not in _LIST_STYLES:
            raise DocumentError("list style must be bullet, ordered, or task")
        if not isinstance(self.items, list) or not self.items:
            raise DocumentError("list items must be a non-empty array")
        for item in self.items:
            if not isinstance(item, ListItem):
                raise DocumentError("expected a list item")
            if (item.checked is not None) != (self.style == "task"):
                raise DocumentError("only task list items require a checked boolean")


@dataclass(frozen=True)
class CodeBlock:
    language: str
    text: str

    def __post_init__(self):
        _single_line(self.language, "code language")
        if re.search(r"[`\s]", self.language):
            raise DocumentError("code language must be a single tag or empty")
        if not isinstance(self.text, str) or "\r" in self.text:
            raise DocumentError("code text must be a string with LF line endings")


@dataclass(frozen=True)
class QuoteBlock:
    text: str

    def __post_init__(self):
        _single_line(self.text, "quote text")


@dataclass(frozen=True)
class TableBlock:
    headers: list[str]
    rows: list[list[str]]

    def __post_init__(self):
        if not isinstance(self.headers, list) or not self.headers:
            raise DocumentError("table headers must be a non-empty array")
        if not isinstance(self.rows, list):
            raise DocumentError("table rows must be an array")
        for row in (self.headers, *self.rows):
            if not isinstance(row, list) or len(row) != len(self.headers):
                raise DocumentError("every table row must match the header width")
            for cell in row:
                _trimmed_line(cell, "table cell")


Block = HeadingBlock | ParagraphBlock | ListBlock | CodeBlock | QuoteBlock | TableBlock
_BLOCK_TYPES = {
    "heading": HeadingBlock,
    "paragraph": ParagraphBlock,
    "list": ListBlock,
    "code": CodeBlock,
    "quote": QuoteBlock,
    "table": TableBlock,
}
_BLOCK_NAMES = {block_type: name for name, block_type in _BLOCK_TYPES.items()}
_CHILD_BLOCKS = (ListBlock, ParagraphBlock, CodeBlock, QuoteBlock)


def _canonical_blocks(blocks, *, allowed):
    """Validate blocks for one position, merging adjacent lists of the same style."""
    if not isinstance(blocks, (list, tuple)):
        raise DocumentError("expected an array of blocks")
    result = []
    for block in blocks:
        if type(block) not in allowed:
            raise DocumentError("unsupported block in this position")
        if result and isinstance(block, ListBlock):
            previous = result[-1]
            if isinstance(previous, ListBlock) and previous.style == block.style:
                result[-1] = ListBlock(block.style, previous.items + block.items)
                continue
        result.append(block)
    return result


def _object(data, label, required, *, optional=()):
    """A JSON object's fields, with missing and unknown keys rejected."""
    if not isinstance(data, dict):
        raise DocumentError(f"{label} must be an object")
    for key in required:
        if key not in data:
            raise DocumentError(f"{label} is missing {key!r}")
    for key in data:
        if key not in required and key not in optional:
            raise DocumentError(f"{label} has an unknown field {key!r}")
    return dict(data)


def _array(data, label, convert):
    """A JSON array's converted items."""
    if not isinstance(data, list):
        raise DocumentError(f"{label} must be an array")
    return [convert(value) for value in data]


def _item_from_dict(data):
    values = _object(data, "list item", ("text",), optional=("checked", "children"))
    values["children"] = _array(values.get("children", []), "children", _block_from_dict)
    return ListItem(**values)


def _block_from_dict(data):
    kind = data.get("type") if isinstance(data, dict) else None
    if not isinstance(kind, str) or kind not in _BLOCK_TYPES:
        raise DocumentError("expected a block with a supported type")
    block_type = _BLOCK_TYPES[kind]
    required = ("type", *(field.name for field in fields(block_type)))
    values = _object(data, f"{kind} block", required)
    del values["type"]
    if kind == "list":
        values["items"] = _array(values["items"], "list items", _item_from_dict)
    return block_type(**values)


def _item_to_dict(item):
    data = {"text": item.text, "children": [_block_to_dict(child) for child in item.children]}
    if item.checked is not None:
        data["checked"] = item.checked
    return data


def _block_to_dict(block):
    kind = _BLOCK_NAMES[type(block)]
    if isinstance(block, ListBlock):
        items = [_item_to_dict(item) for item in block.items]
        return {"type": kind, "style": block.style, "items": items}
    return {"type": kind, **asdict(block)}


@dataclass(frozen=True)
class Document:
    blocks: list[Block]

    def __post_init__(self):
        blocks = _canonical_blocks(self.blocks, allowed=tuple(_BLOCK_NAMES))
        object.__setattr__(self, "blocks", blocks)

    def to_dict(self) -> dict:
        return {"blocks": [_block_to_dict(block) for block in self.blocks]}

    @classmethod
    def from_dict(cls, data) -> Document:
        values = _object(data, "document", ("blocks",))
        return cls(_array(values["blocks"], "blocks", _block_from_dict))


def _check_document(value, field):
    if not isinstance(value, Document):
        raise DocumentError(f"{field} must be a Document")


_TICKET_METADATA = ("id", *tickets.TICKET_WRITE_FIELDS)


@dataclass(frozen=True)
class TicketRecord:
    id: str
    title: str
    status: str
    depends_on: list[str]
    blockers: list[str]
    os: str
    workload: str
    preserve_commits: bool
    body: Document

    def __post_init__(self):
        for field in ("id", "title", "status", "os", "workload"):
            _single_line(getattr(self, field), field)
        for field in ("depends_on", "blockers"):
            if not tickets.is_list_of_strings(getattr(self, field)):
                raise DocumentError(f"{field} must be an array of non-empty strings")
        if type(self.preserve_commits) is not bool:
            raise DocumentError("preserve_commits must be a boolean")
        _check_document(self.body, "ticket body")

    def to_dict(self) -> dict:
        return {
            # Copy the lists so the returned dict does not alias the record.
            **self.metadata(),
            "depends_on": list(self.depends_on),
            "blockers": list(self.blockers),
            "title": self.title,
            "body": self.body.to_dict(),
        }

    def metadata(self) -> dict:
        return {field: getattr(self, field) for field in _TICKET_METADATA}

    @classmethod
    def from_dict(cls, data) -> TicketRecord:
        values = _object(data, "ticket record", (*_TICKET_METADATA, "title", "body"))
        values["body"] = Document.from_dict(values["body"])
        return cls(**values)


@dataclass(frozen=True)
class DesignRecord:
    feature: str
    title: str
    status: str | None
    body: Document

    def __post_init__(self):
        _single_line(self.feature, "feature")
        _single_line(self.title, "title")
        if self.status is not None:
            _single_line(self.status, "design status")
        _check_document(self.body, "design body")

    def to_dict(self) -> dict:
        return {
            "feature": self.feature,
            "title": self.title,
            "status": self.status,
            "body": self.body.to_dict(),
        }

    @classmethod
    def from_dict(cls, data) -> DesignRecord:
        values = _object(data, "design record", ("feature", "title", "status", "body"))
        values["body"] = Document.from_dict(values["body"])
        return cls(**values)


@dataclass(frozen=True)
class DecisionsRecord:
    feature: str
    project: Document | None = None
    project_source: str | None = None
    feature_doc: Document | None = None
    feature_source: str | None = None

    def __post_init__(self):
        _single_line(self.feature, "feature")
        for field in ("project_source", "feature_source"):
            value = getattr(self, field)
            if value is not None:
                _single_line(value, field)
        for field in ("project", "feature_doc"):
            value = getattr(self, field)
            if value is not None:
                _check_document(value, field)

    def to_dict(self) -> dict:
        return {
            "feature": self.feature,
            "project": self.project.to_dict() if self.project is not None else None,
            "project_source": self.project_source,
            "feature_doc": self.feature_doc.to_dict() if self.feature_doc is not None else None,
            "feature_source": self.feature_source,
        }

    @classmethod
    def from_dict(cls, data) -> DecisionsRecord:
        optional = ("project", "project_source", "feature_doc", "feature_source")
        values = _object(data, "decisions record", ("feature",), optional=optional)
        for field in ("project", "feature_doc"):
            if values.get(field) is not None:
                values[field] = Document.from_dict(values[field])
        return cls(**values)


def _classify_line(line):
    """The block kind of a nonblank line, or a message saying why it is unsupported.

    Callers that only ask whether a line continues some block compare against the
    kind; `blocks` reports any other value as an error.
    """
    if _RULE.fullmatch(line):
        return "horizontal rules are unsupported"
    if line.startswith("#"):
        heading = _HEADING.fullmatch(line)
        if heading:
            if len(heading[1]) > _MAX_HEADING_LEVEL:
                return "headings deeper than level 3 are unsupported"
            return "heading"
        if re.match(r"#+[\t ]|#+$", line):
            return "ATX headings require a space after the marker"
    if line.startswith("```"):
        if _FENCE.fullmatch(line):
            return "code"
        if not _INLINE_CODE.match(line):
            return "invalid backtick fence"
    if line.startswith("~~~"):
        return "tilde fences are unsupported"
    if _LIST.fullmatch(line):
        return "list"
    if re.fullmatch(r"=+|-+", line.rstrip()):
        return "setext headings are unsupported"
    if re.match(r"(?:\+|[0-9]+\))[ \t]|(?:[-*]|[0-9]+\.)\t", line):
        return "unsupported list marker"
    if line.startswith(_QUOTE_PREFIX):
        return "quote"
    if line.startswith(">"):
        return "blockquotes require a space after the marker"
    if line.startswith("|"):
        return "table"
    if _PIPE_SEPARATOR.fullmatch(line):
        return "table rows must start and end with pipes"
    if _HTML_BLOCK.match(line) or _HTML_TAG.fullmatch(line.rstrip()):
        return "raw HTML blocks are unsupported"
    if _REFERENCE.match(line):
        return "reference link definitions are unsupported"
    return "paragraph"


class _ListMarker(NamedTuple):
    style: str
    width: int
    text: str
    checked: bool | None


def _list_marker(line):
    marker, text = _LIST.fullmatch(line).groups()
    if marker == "- ":
        task = _CHECKBOX.fullmatch(text)
        if task:
            return _ListMarker("task", len(marker), task[2], task[1] != " ")
    style = "ordered" if marker[0].isdigit() else "bullet"
    return _ListMarker(style, len(marker), text, None)


def _table_cells(line):
    # The subset gives backslash a special meaning only before a pipe.
    line = line.rstrip()
    if len(line) < 2 or not line.endswith("|") or line.endswith(r"\|"):
        raise DocumentError("table row must end with an unescaped pipe")
    cells = re.split(r"(?<!\\)\|", line[1:-1])
    return [cell.strip().replace(r"\|", "|") for cell in cells]


def _join_text(parts):
    """Join a block's source lines, collapsing the wrapping whitespace."""
    if len(parts) == 1:
        return parts[0]
    return " ".join(part.strip() for part in parts).strip()


class _MarkdownParser:
    def __init__(self, lines):
        self.lines = lines
        self.index = 0

    def error(self, message):
        """Raise an error at the current line."""
        raise DocumentError(f"line {self.index + 1}: {message}")

    def skip_blank_lines(self):
        while self.index < len(self.lines) and not self.lines[self.index].strip():
            self.index += 1

    def line_at(self, indent):
        """The current line within this block, or None at a blank or dedent."""
        if self.index == len(self.lines):
            return None
        line = self.lines[self.index]
        if not line.strip() or not line.startswith(" " * indent):
            return None
        return line[indent:]

    def blocks(self, indent=0, *, item_indent=None):
        blocks = []
        while True:
            self.skip_blank_lines()
            line = self.line_at(0)
            if line is None:
                return blocks

            width = _indent_width(line)
            if item_indent is not None:
                # A line at or before the item's marker ends its child blocks.
                if width <= item_indent:
                    return blocks
                if width != indent:
                    self.error(
                        f"mixed list child indentation (expected {indent} spaces, got {width})"
                    )
            content = line[width:]
            if content.startswith("\t") or width - indent >= _CODE_INDENT:
                self.error(_INDENTED_CODE_ERROR)
            kind = _classify_line(content)

            if kind == "heading":
                if indent:
                    self.error("headings are unsupported inside list items")
                level, text = _HEADING.fullmatch(content).groups()
                blocks.append(HeadingBlock(len(level), text))
                self.index += 1
            elif kind == "code":
                blocks.append(self.code(indent, content))
            elif kind == "list":
                blocks.append(self.list_block(width))
            elif kind == "quote":
                blocks.append(QuoteBlock(self.text_lines(indent, kind)))
            elif kind == "paragraph":
                start = self.index
                text = self.text_lines(indent, kind)
                try:
                    blocks.append(ParagraphBlock(text))
                except DocumentError as error:
                    raise DocumentError(f"line {start + 1}: {error}") from None
            elif kind == "table":
                if indent:
                    self.error("tables are unsupported inside list items")
                blocks.append(self.table())
            else:
                self.error(kind)  # the message `_classify_line` returned

    def text_lines(self, indent, kind):
        parts = []
        while (line := self.line_at(indent)) is not None:
            content = line.lstrip(" ")
            if _indent_width(line) >= _CODE_INDENT or content.startswith("\t"):
                break
            if _classify_line(content) != kind:
                break
            parts.append(content[len(_QUOTE_PREFIX):] if kind == "quote" else content.strip())
            self.index += 1
        return _join_text(parts)

    def code(self, indent, opening):
        start = self.index
        fence, language = _FENCE.fullmatch(opening).groups()
        self.index += 1
        parts = []
        prefix = " " * indent
        while self.index < len(self.lines):
            line = self.lines[self.index]
            if line and not line.startswith(prefix) and line.strip():
                break
            content = line[indent:]
            self.index += 1
            closing = content.lstrip(" ")
            is_closing_fence = (
                _indent_width(content) < _CODE_INDENT and closing.rstrip(" ") == fence
            )
            if is_closing_fence:
                return CodeBlock(language, "\n".join(parts))
            parts.append(content)
        raise DocumentError(f"line {start + 1}: unclosed backtick fence")

    def list_block(self, indent):
        style = _list_marker(self.line_at(indent)).style
        items = []
        while (line := self.line_at(indent)) is not None and _classify_line(line) == "list":
            marker = _list_marker(line)
            if marker.style != style:
                break
            self.index += 1
            parts = [marker.text]
            # Plain lines before a blank or child block wrap onto the item.
            while (line := self.line_at(indent)) is not None:
                content = line.lstrip(" ")
                if content.startswith("\t") or _classify_line(content) != "paragraph":
                    break
                parts.append(content)
                self.index += 1

            self.skip_blank_lines()
            children = ()
            content_indent = indent + marker.width
            child_line = self.line_at(content_indent)
            if child_line is not None:
                child_indent = content_indent + _indent_width(child_line)
                children = self.blocks(child_indent, item_indent=indent)
            items.append(ListItem(_join_text(parts), marker.checked, children))
        return ListBlock(style, items)

    def table_row(self, line, width=None):
        content = line.lstrip(" ")
        if _indent_width(line) >= _CODE_INDENT:
            self.error(_INDENTED_CODE_ERROR)
        try:
            cells = _table_cells(content)
        except DocumentError as error:
            self.error(str(error))
        if width is not None and len(cells) != width:
            self.error("table row must match the header width")
        self.index += 1
        return cells

    def table(self):
        """A header row, a separator row, and same-width body rows; always at top level."""
        start = self.index
        headers = self.table_row(self.line_at(0))
        width = len(headers)
        separator = self.line_at(0)
        if separator is None or not separator.lstrip(" ").startswith("|"):
            raise DocumentError(f"line {start + 1}: table requires a separator row")
        separator_number = self.index + 1
        cells = self.table_row(separator, width)
        if not all(re.fullmatch(r"-{3,}", cell) for cell in cells):
            raise DocumentError(f"line {separator_number}: invalid table separator row")

        rows = []
        while (line := self.line_at(0)) is not None and line.lstrip(" ").startswith("|"):
            rows.append(self.table_row(line, width))
        return TableBlock(headers, rows)


def parse_markdown(text: str) -> Document:
    """Parse a Markdown body; syntax errors carry the source line number."""
    text = text.removeprefix("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    parser = _MarkdownParser(text.split("\n"))
    parser.skip_blank_lines()
    first = parser.line_at(0)
    if first is not None and first.strip() == ticket_files.FRONTMATTER_FENCE:
        parser.error(tickets.BODY_FRONTMATTER_ERROR)
    return Document(parser.blocks())


def leading_title(doc: Document) -> str | None:
    """Return a document's opening H1 title, if present."""
    if doc.blocks:
        first = doc.blocks[0]
        if isinstance(first, HeadingBlock) and first.level == 1:
            return first.text.strip() or None
    return None


def _render_table_row(cells):
    escaped = [cell.replace("|", r"\|") for cell in cells]
    return "| " + " | ".join(escaped) + " |"


def _render_block(block):
    if isinstance(block, HeadingBlock):
        return "#" * block.level + " " + block.text
    if isinstance(block, ParagraphBlock):
        return block.text
    if isinstance(block, QuoteBlock):
        return _QUOTE_PREFIX + block.text
    if isinstance(block, CodeBlock):
        longest = max((len(run) for run in re.findall(r"`+", block.text)), default=0)
        fence = "`" * max(3, longest + 1)
        body = block.text + "\n" if block.text else ""
        return f"{fence}{block.language}\n{body}{fence}"
    if isinstance(block, TableBlock):
        rows = [block.headers, ["---"] * len(block.headers), *block.rows]
        return "\n".join(_render_table_row(row) for row in rows)
    if isinstance(block, ListBlock):
        return _render_list(block)
    raise TypeError(f"cannot render block {type(block).__name__}")


def _render_list(block):
    lines = []
    for number, item in enumerate(block.items, 1):
        marker = "- "
        if block.style == "ordered":
            marker = f"{number}. "
        elif block.style == "bullet":
            # Text that reads as a checkbox or rule needs the other bullet marker.
            if _CHECKBOX.fullmatch(item.text) or _RULE.fullmatch(marker + item.text):
                marker = "* "
        text = item.text
        if block.style == "task":
            check = "x" if item.checked else " "
            text = f"[{check}] {text}"
        lines.append(marker + text)
        # A blank line distinguishes a child paragraph from a wrapped item.
        if item.children:
            prefix = " " * len(marker)
            lines.append("")
            children = _render_blocks(item.children)
            lines.extend(prefix + line if line else "" for line in children.split("\n"))
    return "\n".join(lines)


def _render_blocks(blocks):
    return "\n\n".join(_render_block(block) for block in blocks)


def render_markdown(doc: Document) -> str:
    if not doc.blocks:
        return ""
    text = _render_blocks(doc.blocks)
    # Parsing drops a leading BOM, so push the block below the first line to keep it.
    if text.startswith("\ufeff"):
        text = "\n" + text
    return text + "\n"


def _opens_with_title(blocks):
    return bool(blocks) and isinstance(blocks[0], HeadingBlock) and blocks[0].level == 1


def render_ticket(record: TicketRecord) -> str:
    """The ticket file, titled by the record when the body lacks a `# ` heading."""
    title, blocks = record.title, record.body.blocks
    if _opens_with_title(blocks):
        title, blocks = blocks[0].text, blocks[1:]
    body = render_markdown(Document(blocks))
    try:
        return ticket_files.render_ticket(record.metadata(), title, body)
    except ticket_files.TicketFileError as error:
        raise DocumentError(str(error)) from None


def render_design(record: DesignRecord) -> str:
    """The design document, titled by the record when the body lacks a `# ` heading."""
    blocks = record.body.blocks
    if not _opens_with_title(blocks):
        blocks = [HeadingBlock(1, record.title), *blocks]
    return render_markdown(Document(blocks))


def _under_section(blocks):
    """A doc's blocks with headings one level down, to sit under a `# ` section.

    A doc without a `# ` heading already fits as it is. Headings stop at
    level 3 (D-016), so a level-3 heading stays level 3.
    """
    if not any(isinstance(block, HeadingBlock) and block.level == 1 for block in blocks):
        return blocks
    return [
        HeadingBlock(min(block.level + 1, _MAX_HEADING_LEVEL), block.text)
        if isinstance(block, HeadingBlock) else block
        for block in blocks
    ]


def render_decisions(record: DecisionsRecord, feature_only=False) -> str:
    """Both decision sections, or only the feature section when `feature_only`."""
    if feature_only:
        return "" if record.feature_doc is None else render_markdown(record.feature_doc)

    blocks = []
    sections = (
        ("Project decisions", record.project, record.project_source),
        ("Feature decisions", record.feature_doc, record.feature_source),
    )
    for title, doc, source in sections:
        if doc is not None:
            if source:
                title += f" ({source})"
            blocks.extend([HeadingBlock(1, title), *_under_section(doc.blocks)])
    return render_markdown(Document(blocks))
