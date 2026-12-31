"""The interface every Capstan ticket backend implements.

A backend translates its own storage into the `(source, title, metadata)`
documents `tickets.build_plan` validates, and persists the writes Capstan's
commands ask for. Plan validation and scheduling stay in `tickets.py` and
`dispatch.py`; concurrency stays inside each backend.
"""

from abc import ABC, abstractmethod

from document import DecisionsRecord, DesignRecord, Document, TicketRecord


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

    @abstractmethod
    def read_plan(self, repo_key, feature):
        """`(documents, read_errors)` for `tickets.build_plan`."""

    @abstractmethod
    def read_ticket(self, repo_key, feature, ticket_id) -> TicketRecord:
        """One ticket's metadata and body."""

    @abstractmethod
    def read_design(self, repo_key, feature) -> DesignRecord:
        """The feature's design."""

    @abstractmethod
    def read_decisions(self, repo_key, feature, *, feature_only=False) -> DecisionsRecord:
        """Project and feature decisions, skipping project decisions for `feature_only`."""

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
    def feature_create(
        self, repo_key, feature, title, design: Document, decisions: Document | None = None
    ):
        """Create a feature with its design and optional decisions."""

    @abstractmethod
    def ticket_create(self, repo_key, feature, ticket: TicketRecord):
        """Write one new ticket."""

    @abstractmethod
    def ticket_update(self, repo_key, feature, ticket_id, fields, body: Document | None = None):
        """Change a ticket's metadata fields, and its body when given."""

    @abstractmethod
    def ticket_move(
        self, repo_key, src_feature, dst_feature, ticket_ids, *,
        convert_deps_to_blockers=False
    ):
        """Move one or more tickets from `src_feature` to `dst_feature`."""

    @abstractmethod
    def doc_set(self, repo_key, feature, kind, doc: Document):
        """Replace the feature's `design` or `decisions` doc."""

    @abstractmethod
    def doc_append(self, repo_key, feature, kind, doc: Document):
        """Append blocks to the feature's `design` or `decisions` doc."""

    @abstractmethod
    def list_projects(self, repo_key):
        """The projects this backend serves, as mappings with a `repo_key` field."""
