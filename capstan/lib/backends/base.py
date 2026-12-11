"""The interface every Capstan ticket backend implements.

A backend translates its own storage into the `(source, title, frontmatter)`
documents `tickets.build_plan` validates, and persists the writes Capstan's
commands ask for. Plan validation and scheduling stay in `tickets.py` and
`dispatch.py`; concurrency stays inside each backend.
"""

from abc import ABC, abstractmethod

import tickets


class BackendError(ValueError):
    pass


class TicketBackend(ABC):
    """One ticket store behind Capstan's read and write commands.

    `repo_key` (`host/owner/name`) picks the project inside the backend; the
    feature and ticket IDs pick the plan within it.
    """

    # The name backends.yaml routes a repository with.
    name = ""
    # Whether Hamster retires the feature's tickets with a commit in the repo.
    retires_in_repo = False
    # Whether the backend needs its backends.yaml entry to be constructed.
    wants_entry = False

    def validate_body(self, text):
        """Refuse a body with a frontmatter header; settings go in flags."""
        if tickets.body_starts_with_frontmatter(text):
            raise BackendError(tickets.BODY_FRONTMATTER_ERROR)

    @abstractmethod
    def read_plan(self, repo_key, feature):
        """`(documents, read_errors)` for `tickets.build_plan`."""

    @abstractmethod
    def read_ticket(self, repo_key, feature, ticket_id):
        """One ticket's full Markdown, frontmatter included."""

    @abstractmethod
    def read_doc(self, repo_key, feature, kind, feature_only=False):
        """The feature's `design` or `decisions` doc as Markdown.

        `feature_only` returns just the feature's decisions without the
        project-level doc or the combined read's headings.
        """

    @abstractmethod
    def set_status(self, repo_key, feature, ticket_id, status):
        """Persist one ticket's status transition."""

    @abstractmethod
    def close_feature(self, repo_key, feature):
        """Mark the feature closed once its PR is ready or merged."""

    @abstractmethod
    def docs_ref(self, repo_key, feature):
        """Where this feature's docs live, for people and agents to read."""

    @abstractmethod
    def prepare_worker(self, host, repo_key, feature, ticket, placement):
        """Check the worker can read its ticket; return the `## This job` read lines."""

    @abstractmethod
    def feature_create(self, repo_key, feature, design, decisions=None, *, title=None):
        """Create a feature with its design and optional title and decisions."""

    @abstractmethod
    def ticket_create(self, repo_key, feature, ticket_id, title, fields, body=""):
        """Write one new ticket; `fields` are the frontmatter minus `id`."""

    @abstractmethod
    def ticket_update(self, repo_key, feature, ticket_id, fields, body=None):
        """Change a ticket's frontmatter fields, and its body when given."""

    @abstractmethod
    def doc_set(self, repo_key, feature, kind, text):
        """Replace the feature's `design` or `decisions` doc."""

    @abstractmethod
    def list_projects(self, repo_key):
        """The projects this backend serves, as mappings with a `repo_key` field."""
