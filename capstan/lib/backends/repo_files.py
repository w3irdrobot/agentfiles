"""The `repo-files` backend: today's docs/designs layout behind the interface.

The checkout is bound when the backend is built; `repo_key` only names the
repository in errors and listings, since one checkout is one project here.
"""

from pathlib import Path
import re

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
FIELD_DEFAULTS = {"status": "planned", "depends_on": [], "blockers": [], **tickets.DEFAULTS}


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
        return self.ticket_path(feature, self.checked_id(ticket_id)).read_text()

    def read_doc(self, repo_key, feature, kind, feature_only=False):
        docs = self.docs_dir(feature)
        if kind == "decisions":
            return self.read_decisions(docs, feature_only=feature_only)
        return self.read_file(self.doc_path(docs, kind))

    def read_decisions(self, docs, feature_only=False):
        """The project's and the feature's decisions together, each headed (D-008).

        `feature_only` is the close-out read: just the feature's own Markdown,
        with no heading, so it can be written back without the project section.
        """
        if feature_only:
            path = docs / DECISIONS
            return path.read_text() if path.is_file() else ""
        sources = [("Project decisions", self.repo / PROJECT_DECISIONS),
                   ("Feature decisions", docs / DECISIONS)]
        found = [(heading, path) for heading, path in sources if path.is_file()]
        if not found:
            missing = " or ".join(str(path) for _, path in sources)
            raise BackendError(f"no decisions doc: {missing}")
        sections = []
        for heading, path in found:
            sections.append(f"## {heading} ({path.relative_to(self.repo)})\n\n"
                           f"{path.read_text().rstrip()}")
        return "\n\n".join(sections) + "\n"

    def read_file(self, path):
        if not path.is_file():
            raise BackendError(f"{path} is missing")
        return path.read_text()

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

    def feature_create(self, repo_key, feature, design, decisions=None, *, title=None):
        # In repo-files the design Markdown already carries the feature's title.
        docs = self.docs_dir(feature)
        if docs.exists():
            raise BackendError(f"{docs} already exists")
        docs.mkdir(parents=True)
        (docs / DESIGN).write_text(design)
        if decisions is not None:
            (docs / DECISIONS).write_text(decisions)
        return docs

    def ticket_create(self, repo_key, feature, ticket_id, title, fields, body=""):
        """Write `<id>-<slug>.md` with the documented frontmatter, validated."""
        ticket_id = self.checked_id(ticket_id)
        if not isinstance(title, str) or not title.strip():
            raise BackendError("a ticket needs a non-empty title")
        self.refuse_unknown_fields(fields)
        self.validate_body(body)
        directory = self.tickets_dir(feature)
        if ticket_files.tickets_with_id(directory, ticket_id):
            raise BackendError(f"ticket {ticket_id} already exists in {directory}")
        frontmatter = {"id": ticket_id}
        for field in TICKET_FIELDS:
            frontmatter[field] = fields.get(field, FIELD_DEFAULTS[field])
        name = f"{ticket_id}-{slugify(title)}.md"
        problems = tickets.field_problems(name, frontmatter)
        if problems:
            raise BackendError("; ".join(problems))
        try:
            text = ticket_files.render_ticket(frontmatter, title, body)
        except ticket_files.TicketFileError as error:
            raise BackendError(str(error)) from None
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / name
        # Another ticket can land on the same file name (`ENG-142` with the
        # title "Fix Long Id" collides with `ENG-142-fix` and "Long Id"), and
        # so can a file too broken to have an id; neither may be overwritten.
        if path.exists():
            raise BackendError(f"can't create {path}: it already exists")
        path.write_text(text)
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
                self.validate_body(body)
                text = ticket_files.replace_body(text, body, path.name)
        except ticket_files.TicketFileError as error:
            raise BackendError(str(error)) from None
        path.write_text(text)
        return path

    def refuse_unknown_fields(self, fields):
        unknown = sorted(set(fields) - set(TICKET_FIELDS))
        if unknown:
            raise BackendError(f"unknown ticket field(s) {', '.join(unknown)}; "
                               f"a ticket carries {', '.join(TICKET_FIELDS)}")

    def doc_set(self, repo_key, feature, kind, text):
        self.validate_body(text)
        path = self.doc_path(self.docs_dir(feature), kind)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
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
