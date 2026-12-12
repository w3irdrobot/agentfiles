"""The `repo-files` backend: today's docs/designs layout behind the interface.

The checkout is bound when the backend is built; `repo_key` only names the
repository in errors and listings, since one checkout is one project here.
"""

import fcntl
from os import SEEK_END
from pathlib import Path
import re

import document
import gitops
import ticket_files
import tickets

from .base import BackendError, TicketBackend


DESIGN = "design.md"
DECISIONS = "decisions.md"
DOCS_ROOT = Path("docs/designs")
PROJECT_DECISIONS = Path("docs/decisions.md")
TICKETS_DIR = "tickets"
# The frontmatter ticket_create and ticket_update own, in the documented order.
TICKET_FIELDS = tickets.TICKET_WRITE_FIELDS


def slugify(title):
    """A file-name slug from a title: lowercase, with dashes between words."""
    return re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-") or "ticket"


class RepoFilesBackend(TicketBackend):
    name = "repo-files"
    retires_in_repo = True

    def __init__(self, repo, tickets_dir=None):
        self.repo = Path(repo)
        # An explicit `--tickets` directory, which stands in for the feature's own.
        self.override = Path(tickets_dir) if tickets_dir is not None else None

    def docs_dir(self, feature):
        """The feature's docs directory.

        A feature names a directory under docs/designs and a branch, so a
        name that escapes the one or bends the other is refused here.
        """
        try:
            gitops.check_name("feature", feature)
        except gitops.GitError as error:
            raise BackendError(str(error)) from None
        return self.repo / DOCS_ROOT / feature

    def tickets_dir(self, feature):
        if self.override is not None:
            return self.override
        return self.docs_dir(feature) / TICKETS_DIR

    def checked_id(self, ticket_id):
        problems = tickets.id_problems(ticket_id)
        if problems:
            raise BackendError(problems[0])
        return ticket_id

    def ticket_path(self, feature, ticket_id):
        try:
            return ticket_files.ticket_path(self.tickets_dir(feature), ticket_id)
        except ticket_files.TicketFileError as error:
            raise BackendError(str(error)) from None

    def read_plan(self, repo_key, feature):
        directory = self.tickets_dir(feature)
        if not directory.is_dir():
            return [], [f"{directory}: ticket directory is missing"]
        return ticket_files.read_documents(directory)

    def read_ticket(self, repo_key, feature, ticket_id):
        path = self.ticket_path(feature, self.checked_id(ticket_id))
        try:
            frontmatter, lines = ticket_files.parse_frontmatter(path.read_text(), path.name)
        except ticket_files.TicketFileError as error:
            raise BackendError(str(error)) from None
        problems = tickets.field_problems(path.name, frontmatter)
        if problems:
            raise BackendError("; ".join(problems))
        values = {**tickets.DEFAULTS, **frontmatter}
        metadata = {field: values[field] for field in TICKET_FIELDS}
        body = self.parse_body("\n".join(lines), path)
        title = document.leading_title(body)
        if title is not None:
            body = document.Document(body.blocks[1:])
        return document.TicketRecord(id=ticket_id, title=title or ticket_id, body=body, **metadata)

    def read_design(self, repo_key, feature):
        body = self.read_document(self.docs_dir(feature) / DESIGN)
        title = document.leading_title(body) or feature
        return document.DesignRecord(feature, title, None, body)

    def read_decisions(self, repo_key, feature, *, feature_only=False):
        docs = self.docs_dir(feature)
        if feature_only and not docs.is_dir():
            raise BackendError(f"{docs} is missing")
        project = self.repo / PROJECT_DECISIONS
        local = docs / DECISIONS
        has_project = not feature_only and project.is_file()
        has_feature = local.is_file()
        return document.DecisionsRecord(
            feature,
            project=self.read_document(project) if has_project else None,
            project_source=str(PROJECT_DECISIONS) if has_project else None,
            feature_doc=self.read_document(local) if has_feature else None,
            feature_source=str(local.relative_to(self.repo)) if has_feature else None,
        )

    def read_document(self, path):
        if not path.is_file():
            raise BackendError(f"{path} is missing")
        return self.parse_body(path.read_text(), path)

    def parse_body(self, text, path):
        try:
            return document.parse_markdown(text)
        except document.DocumentError as error:
            raise BackendError(f"{path}: {error}") from None

    def doc_path(self, docs, kind):
        if kind == "design":
            return docs / DESIGN
        if kind == "decisions":
            return docs / DECISIONS
        raise BackendError(f"unknown doc kind {kind!r}; design or decisions")

    def set_status(self, repo_key, feature, ticket_id, status):
        if status not in tickets.STATUSES:
            raise BackendError(f"status must be one of: {', '.join(tickets.STATUSES)}")
        path = self.ticket_path(feature, self.checked_id(ticket_id))
        try:
            text = ticket_files.set_frontmatter(path.read_text(), {"status": status}, path.name)
        except ticket_files.TicketFileError as error:
            raise BackendError(str(error)) from None
        path.write_text(text)

    def feature_create(self, repo_key, feature, title, design, decisions=None):
        # The design's own heading carries the title in repo-files.
        docs = self.docs_dir(feature)
        if docs.exists():
            raise BackendError(f"{docs} already exists")
        design_text = document.render_markdown(design)
        decisions_text = document.render_markdown(decisions) if decisions is not None else None
        docs.mkdir(parents=True)
        (docs / DESIGN).write_text(design_text)
        if decisions_text is not None:
            (docs / DECISIONS).write_text(decisions_text)
        return docs

    def ticket_create(self, repo_key, feature, ticket):
        """Write `<id>-<slug>.md` with the documented frontmatter, validated."""
        ticket_id = self.checked_id(ticket.id)
        if not ticket.title.strip():
            raise BackendError("a ticket needs a non-empty title")
        directory = self.tickets_dir(feature)
        if ticket_files.tickets_with_id(directory, ticket_id):
            raise BackendError(f"ticket {ticket_id} already exists in {directory}")
        name = f"{ticket_id}-{slugify(ticket.title)}.md"
        problems = tickets.field_problems(name, ticket.metadata())
        if problems:
            raise BackendError("; ".join(problems))
        text = document.render_ticket(ticket)
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / name
        # Another ticket can land on the same file name (`ENG-142` with the
        # title "Fix Long Id" collides with `ENG-142-fix` and "Long Id"), and
        # so can a file too broken to have an id; neither may be overwritten.
        try:
            with path.open("x") as output:
                output.write(text)
        except FileExistsError:
            raise BackendError(f"can't create {path}: it already exists") from None
        return path

    def ticket_update(self, repo_key, feature, ticket_id, fields, body=None):
        path = self.ticket_path(feature, self.checked_id(ticket_id))
        text = path.read_text()
        try:
            if fields:
                if "id" in fields:
                    raise BackendError("a ticket's id can't change; "
                                       "its file name is the id's prefix")
                self.refuse_unknown_fields(fields)
                frontmatter, _ = ticket_files.parse_frontmatter(text, path.name)
                problems = tickets.field_problems(path.name, {**frontmatter, **fields})
                if problems:
                    raise BackendError("; ".join(problems))
                text = ticket_files.set_frontmatter(text, fields, path.name)
            if body is not None:
                if document.leading_title(body) is None:
                    _, lines = ticket_files.split_frontmatter(text, path.name)
                    title = ticket_files.first_heading(lines) or ticket_id
                    body = document.Document([document.HeadingBlock(1, title), *body.blocks])
                rendered = document.render_markdown(body)
                text = ticket_files.replace_body(text, "\n" + rendered, path.name)
        except ticket_files.TicketFileError as error:
            raise BackendError(str(error)) from None
        path.write_text(text)
        return path

    def refuse_unknown_fields(self, fields):
        unknown = sorted(set(fields) - set(TICKET_FIELDS))
        if unknown:
            raise BackendError(f"unknown ticket field(s) {', '.join(unknown)}; "
                               f"a ticket carries {', '.join(TICKET_FIELDS)}")

    def doc_set(self, repo_key, feature, kind, doc):
        path = self.doc_path(self.docs_dir(feature), kind)
        text = document.render_markdown(doc)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def doc_append(self, repo_key, feature, kind, doc):
        docs = self.docs_dir(feature)
        path = self.doc_path(docs, kind)
        if not docs.is_dir():
            raise BackendError(f"{docs} is missing")
        mode = "a+b"
        if kind == "design":
            # Open the existing design without allowing a missing one to be created.
            mode = "r+b"
        text = document.render_markdown(doc).encode("utf-8")
        try:
            with path.open(mode) as output:
                if not text:
                    return path
                fcntl.flock(output, fcntl.LOCK_EX)
                size = output.seek(0, SEEK_END)
                # Two line breaks take up to four bytes with CRLF.
                output.seek(max(0, size - len(b"\r\n\r\n")))
                tail = output.read()
                # Keep the original bytes and add only the missing line breaks.
                newline = b"\r\n" if tail.endswith(b"\r\n") else b"\n"
                if tail and not tail.endswith(newline * 2):
                    separator = newline if tail.endswith(newline) else newline * 2
                    text = separator + text
                output.write(text)
        except FileNotFoundError:
            raise BackendError(f"{path} is missing") from None
        return path

    def close_feature(self, repo_key, feature):
        """Retiring the tickets is Hamster's commit (D-032); nothing to close here."""

    def list_projects(self, repo_key):
        """This checkout's one project and the features planned in it."""
        designs = self.repo / DOCS_ROOT
        features = (sorted(path.name for path in designs.iterdir() if path.is_dir())
                    if designs.is_dir() else [])
        return [{"repo_key": repo_key, "backend": self.name, "features": features}]

    def docs_ref(self, repo_key, feature):
        return str(DOCS_ROOT / feature)

    def prepare_worker(self, host, repo_key, feature, ticket, placement):
        """Today's read line; repo-files workers read files, so nothing to check."""
        document = self.repo_relative(self.tickets_dir(feature))
        if ticket.file:
            document = document / ticket.file
        return [f"- Read: `{document}` (relative to the repository root)"]

    def repo_relative(self, path):
        try:
            return path.resolve().relative_to(self.repo.resolve())
        except ValueError:
            raise BackendError(f"{path} isn't inside the repository at {self.repo}") from None
