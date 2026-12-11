"""The `anytype` backend: Capstan's plans in an Anytype Space (D-002).

The local `anytype-cli` daemon serves API v2 (D-010). Capstan talks to it with
stdlib HTTP and JSON, using a Space-scoped key from `anytype.yaml`. Four custom
Types hold a Space's projects, features, decisions, and tickets (D-004);
`init_space` and `init_project` create them idempotently.
"""

import json
from pathlib import Path
import re
import shlex
import time
import urllib.error
import urllib.parse
import urllib.request

import fleet
import ticket_files
import tickets
import workspaces

from .base import BackendError, TicketBackend


PROJECT_TYPE = "capstan_project"
FEATURE_TYPE = "capstan_feature"
DECISIONS_TYPE = "capstan_decisions"
TICKET_TYPE = "capstan_ticket"

# Property keys are Space-wide, so a Capstan Space keeps them distinct from
# Anytype's built-ins. Feature and ticket status share one select property;
# Capstan validates the values each Type may use.
PROP_REPO_KEY = "repo_key"
PROP_SLUG = "slug"
PROP_PROJECT = "project"
PROP_FEATURE = "feature"
PROP_DECISIONS = "decisions"
PROP_STATUS = "status"
PROP_TICKET_ID = "ticket_id"
PROP_DEPENDS_ON = "depends_on"
PROP_BLOCKERS = "blockers"
PROP_OS = "os"
PROP_WORKLOAD = "workload"
PROP_PRESERVE_COMMITS = "preserve_commits"

FEATURE_STATUSES = ("backlog", "designing", "active", "closed", "abandoned")
STATUS_OPTIONS = tuple(dict.fromkeys((*FEATURE_STATUSES, *tickets.STATUSES)))

# A fresh write gets about 15 seconds to sync to a worker, with a few tries.
PREFLIGHT_DEADLINE_SECONDS = 15
PREFLIGHT_INTERVAL_SECONDS = 3.0
PAGE_SIZE = 100
HTTP_TIMEOUT_SECONDS = 30

# `key`, display name, format, and (for selects) the options they need.
PROPERTY_SPECS = (
    (PROP_REPO_KEY, "Repo key", "text", ()),
    (PROP_SLUG, "Slug", "text", ()),
    (PROP_PROJECT, "Project", "objects", ()),
    (PROP_FEATURE, "Feature", "objects", ()),
    (PROP_DECISIONS, "Decisions", "objects", ()),
    (PROP_STATUS, "Status", "select", STATUS_OPTIONS),
    (PROP_TICKET_ID, "Ticket ID", "text", ()),
    (PROP_DEPENDS_ON, "Depends on", "objects", ()),
    (PROP_BLOCKERS, "Blockers", "text", ()),
    (PROP_OS, "OS", "select", tickets.JOB_OSES),
    (PROP_WORKLOAD, "Workload", "select", tickets.WORKLOADS),
    (PROP_PRESERVE_COMMITS, "Preserve commits", "checkbox", ()),
)

TICKET_PROPERTIES = (
    PROP_TICKET_ID, PROP_PROJECT, PROP_FEATURE, PROP_STATUS, PROP_DEPENDS_ON,
    PROP_BLOCKERS, PROP_OS, PROP_WORKLOAD, PROP_PRESERVE_COMMITS,
)

# Type key, display name, plural name, and the properties it declares.
TYPE_SPECS = (
    (PROJECT_TYPE, "Capstan Project", "Capstan Projects",
     (PROP_REPO_KEY, PROP_DECISIONS)),
    (FEATURE_TYPE, "Capstan Feature", "Capstan Features",
     (PROP_SLUG, PROP_PROJECT, PROP_STATUS, PROP_DECISIONS)),
    (DECISIONS_TYPE, "Capstan Decisions", "Capstan Decisions",
     (PROP_PROJECT, PROP_FEATURE)),
    (TICKET_TYPE, "Capstan Ticket", "Capstan Tickets", TICKET_PROPERTIES),
)


def text_property(properties, key):
    """One text/select property as a string; '' when absent."""
    value = properties.get(key)
    if isinstance(value, list):
        value = value[0] if value else ""
    return "" if value is None else str(value)


def object_ids(properties, key):
    """One object-relation property as a list of object IDs."""
    value = properties.get(key)
    if value is None:
        return []
    values = value if isinstance(value, list) else [value]
    return [str(item) for item in values if item]


def ticket_id_map(rows):
    """Object ID -> ticket ID for a project's ticket rows."""
    mapping = {}
    for row in rows:
        ticket_id = text_property(row.get("properties") or {}, PROP_TICKET_ID)
        if ticket_id:
            mapping[row["id"]] = ticket_id
    return mapping


def bool_property(properties, key):
    value = properties.get(key)
    if isinstance(value, str):
        return value.lower() in ("true", "1", "yes")
    return bool(value)


def split_title(text):
    """`(heading, rest)` when the first non-empty line is a `# ` heading."""
    lines = text.splitlines()
    for index, line in enumerate(lines):
        if not line.strip():
            continue
        if line.startswith("# "):
            return line[2:].strip(), "\n".join(lines[index + 1:]).lstrip("\n")
        break
    return None, text


def strip_matching_title(text, title):
    """Drop a leading `# title`; `read_ticket` renders the title from the name."""
    heading, rest = split_title(text)
    if heading is not None and heading == title:
        return rest
    return text


FENCE_START = re.compile(r"^( {0,3})(`{3,}|~{3,})(.*)$")
ORDERED_ITEM = re.compile(r"^\s*\d+[.)]\s+")
BULLET_ITEM = re.compile(r"^\s*[-+*]\s+")
QUOTE_LINE = re.compile(r"^\s*>")
HEADING_LINE = re.compile(r"^ {0,3}#{1,6}(?:\s|$)")
# Blocks that join into one run when Anytype exports them back to back.
GROUPED_KINDS = ("bullet_list", "numbered_list", "quote")


def line_kind(line):
    # A bullet list followed by a numbered one (or back) is two lists, and
    # Anytype doesn't export the blank line that separated them.
    if ORDERED_ITEM.match(line):
        return "numbered_list"
    if BULLET_ITEM.match(line):
        return "bullet_list"
    if QUOTE_LINE.match(line):
        return "quote"
    if HEADING_LINE.match(line):
        return "heading"
    return "paragraph"


def is_closing_fence(found, fence):
    """Whether `found` closes the open `(character, length)` fence."""
    marker = found.group(2)
    return (marker[0] == fence[0]
            and len(marker) >= fence[1]
            and not found.group(3).strip())


def code_languages(blocks):
    """The language of each `code` block, in document order ('' when unset)."""
    return [block.get("language") or "" for block in blocks
            if block.get("type") == "code"]


def sorted_docs(docs):
    """Decisions docs in the order the combined read prints them."""
    return sorted(docs, key=lambda row: (row.get("name") or "", row["id"]))


def export_chunks(lines):
    """Anytype's padded export as `(kind, lines)` blocks.

    Anytype ends every block with a hard-break-padded line and drops the blank
    lines between paragraphs. Lines inside a paragraph or a fenced code block
    keep their own newlines, so a padded line is a block boundary.
    """
    chunks = []
    current, kind = [], None
    fence = None

    def flush():
        nonlocal current, kind
        if current:
            chunks.append((kind, current))
            current, kind = [], None

    for line in lines:
        if fence is not None:
            current.append(line)
            found = FENCE_START.match(line)
            if found and is_closing_fence(found, fence):
                flush()
                fence = None
            continue
        found = FENCE_START.match(line)
        if found:
            flush()
            fence = (found.group(2)[0], len(found.group(2)))
            current, kind = [line], "code"
            continue
        if not line.strip():
            flush()
            if chunks and chunks[-1][0] != "blank":
                chunks.append(("blank", []))
            continue
        padded = line.endswith("  ")
        content = line.rstrip(" ")
        if not current:
            current, kind = [content], line_kind(content)
        else:
            current.append(content)
        if padded:
            flush()
    flush()
    return chunks


def render_chunks(chunks):
    """Markdown with blank lines between blocks and list/quote items together."""
    rendered = []
    index = 0
    while index < len(chunks):
        kind, lines = chunks[index]
        if kind == "blank":
            index += 1
            continue
        if kind in GROUPED_KINDS:
            grouped = list(lines)
            index += 1
            while index < len(chunks) and chunks[index][0] == kind:
                grouped.extend(chunks[index][1])
                index += 1
            rendered.append("\n".join(grouped))
            continue
        rendered.append("\n".join(lines))
        index += 1
    if not rendered:
        return ""
    return "\n\n".join(rendered) + "\n"


def restore_code_languages(markdown, languages):
    """Put the language back on fenced code blocks Anytype exports bare."""
    if not languages:
        return markdown
    lines = markdown.split("\n")
    code_index = 0
    fence = None
    for position, line in enumerate(lines):
        found = FENCE_START.match(line)
        if not found:
            continue
        marker = found.group(2)
        if fence is None:
            language = languages[code_index] if code_index < len(languages) else ""
            if language and not found.group(3).strip():
                lines[position] = f"{found.group(1)}{marker}{language}"
            code_index += 1
            fence = (marker[0], len(marker))
        elif is_closing_fence(found, fence):
            fence = None
    return "\n".join(lines)


def clean_markdown(markdown, name, languages=()):
    """Anytype's Markdown export as readable text.

    `format=md` prefixes the object name as a heading, pads every block's last
    line with hard-break spaces, drops blank lines between paragraphs, and
    exports code fences without their language. Callers render the name
    themselves; `languages` comes from the object's `code` blocks.
    """
    lines = markdown.replace("\r\n", "\n").split("\n")
    if lines and name and lines[0].rstrip() == f"# {name}":
        lines = lines[1:]
    text = render_chunks(export_chunks(lines))
    return restore_code_languages(text, languages)


class AnytypeBackend(TicketBackend):
    name = "anytype"
    retires_in_repo = False
    # The routing entry names the Space and, optionally, the project.
    wants_entry = True

    def __init__(self, repo, entry=None, *, space=None, project=None,
                 config=None, timeout=HTTP_TIMEOUT_SECONDS):
        self.repo = Path(repo)
        self.entry = entry or {}
        self.space_name = space or self.entry.get("space")
        self.project_name = project or self.entry.get("project")
        self._config = config
        self.timeout = timeout
        self._space_id = None

    # -- connection and schema -------------------------------------------------

    def anytype_config(self):
        if self._config is None:
            self._config = fleet.load_anytype_config()
        if not isinstance(self._config, dict):
            raise BackendError(f"{fleet.ANYTYPE_CONFIG_PATH} must hold a mapping")
        return self._config

    def base_url(self):
        url = self.anytype_config().get("url")
        if not isinstance(url, str) or not url.strip():
            raise BackendError(f"{fleet.ANYTYPE_CONFIG_PATH} needs the Anytype API url")
        return url.rstrip("/") + "/v2"

    def api_key(self):
        spaces = self.anytype_config().get("spaces")
        entry = spaces.get(self.space_name) if isinstance(spaces, dict) else None
        key = entry.get("api_key") if isinstance(entry, dict) else None
        if not isinstance(key, str) or not key:
            raise BackendError(
                f"{fleet.ANYTYPE_CONFIG_PATH} has no API key for Space "
                f"{self.space_name!r}; add it under spaces:")
        return key

    def api_version(self):
        version = self.anytype_config().get("api_version")
        if not isinstance(version, str) or not version:
            raise BackendError(f"{fleet.ANYTYPE_CONFIG_PATH} needs api_version")
        return version

    def redact(self, text):
        """Keep a key out of an error even if a lower layer echoed it."""
        try:
            key = self.api_key()
        except BackendError:
            return text
        return text.replace(key, "***") if key else text

    def request(self, method, path, body=None, query=None):
        url = self.base_url() + path
        if query:
            url += "?" + urllib.parse.urlencode(query, doseq=True)
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(url, data=data, method=method)
        request.add_header("Authorization", "Bearer " + self.api_key())
        request.add_header("Anytype-Version", self.api_version())
        request.add_header("Accept", "application/json")
        if data is not None:
            request.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                payload = response.read()
        except urllib.error.HTTPError as error:
            detail = self.http_error_detail(error)
            raise BackendError(
                self.redact(f"Anytype {method} {path} failed ({error.code}): {detail}")) from None
        except (urllib.error.URLError, TimeoutError) as error:
            reason = getattr(error, "reason", error)
            raise BackendError(
                self.redact(f"can't reach Anytype at {self.base_url()}: {reason}")) from None
        if not payload:
            return None
        try:
            return json.loads(payload)
        except json.JSONDecodeError:
            raise BackendError(f"Anytype {method} {path} returned invalid JSON") from None

    def http_error_detail(self, error):
        """The API's message and code, never the request or its headers."""
        try:
            payload = json.loads(error.read())
        except (OSError, ValueError):
            return error.reason or "HTTP error"
        if not isinstance(payload, dict):
            return str(payload)
        message = payload.get("message") or "HTTP error"
        code = payload.get("code")
        return f"{code}: {message}" if code else str(message)

    def paged(self, method, path, body=None, query=None):
        """Every row of a list response, following `has_more`."""
        rows = []
        offset = 0
        while True:
            page_query = {**(query or {}), "limit": PAGE_SIZE, "offset": offset}
            payload = self.request(method, path, body=body, query=page_query)
            data = payload.get("data") or []
            rows.extend(data)
            if not payload.get("has_more") or not data:
                return rows
            offset += len(data)

    def search(self, space_id, type_key, filters=None, fields=None):
        body = {"type": type_key}
        if filters:
            body["filters"] = filters
        if fields:
            body["fields"] = list(fields)
        return self.paged("POST", f"/spaces/{space_id}/search", body=body)

    def space_id(self):
        if self._space_id is not None:
            return self._space_id
        if not isinstance(self.space_name, str) or not self.space_name:
            raise BackendError(
                "no Anytype Space configured for this repository; add `space:` to "
                f"its entry in {fleet.BACKENDS_CONFIG_PATH}")
        spaces = self.paged("GET", "/spaces")
        matches = [space for space in spaces if space.get("name") == self.space_name]
        if not matches:
            raise BackendError(
                f"Anytype Space {self.space_name!r} isn't visible to this API key; "
                "check the Space name and the key's grant")
        if len(matches) > 1:
            raise BackendError(f"several Anytype Spaces are named {self.space_name!r}")
        self._space_id = matches[0]["id"]
        return self._space_id

    def init_space(self):
        """Create the Capstan properties and Types, leaving existing ones alone."""
        space_id = self.space_id()
        properties = {row["key"]: row for row in self.paged(
            "GET", f"/spaces/{space_id}/properties")}
        created_properties = []
        for key, display, fmt, options in PROPERTY_SPECS:
            existing = properties.get(key)
            if existing is not None:
                if existing.get("format") != fmt:
                    raise BackendError(
                        f"Anytype property {key!r} is {existing.get('format')}, "
                        f"but Capstan needs {fmt}")
                continue
            body = {"key": key, "name": display, "format": fmt}
            if options:
                body["options"] = [{"name": option} for option in options]
            self.request("POST", f"/spaces/{space_id}/properties", body=body,
                         query={"create_missing_options": "true"})
            created_properties.append(key)

        types = {row["key"]: row for row in self.paged("GET", f"/spaces/{space_id}/types")}
        type_results = {}
        for key, display, plural, property_keys in TYPE_SPECS:
            if key not in types:
                body = {
                    "name": display,
                    "plural_name": plural,
                    "api_key": key,
                    "layout": "basic",
                    "property_definitions": [
                        {"property": property_key} for property_key in property_keys],
                }
                self.request("POST", f"/spaces/{space_id}/types", body=body,
                             query={"create_missing_options": "true"})
                type_results[key] = "created"
            else:
                type_results[key] = "existing"
            # A Space may already have a property such as `status` with no
            # options. New types reference it, so fill its options now rather
            # than leaving the first run half-bootstrapped.
            self.ensure_type_properties(space_id, key, property_keys)
        return {
            "space": self.space_name,
            "space_id": space_id,
            "types": type_results,
            "properties_created": created_properties,
        }

    def ensure_type_properties(self, space_id, type_key, property_keys):
        """Add any missing Capstan properties/options to an existing Type."""
        current = self.request("GET", f"/spaces/{space_id}/types/{type_key}")
        settings = current.get("type_settings") or {}
        definitions = settings.get("property_definitions") or []
        present = {definition.get("property") for definition in definitions}
        specs = {key: (fmt, options) for key, _, fmt, options in PROPERTY_SPECS}
        ops = []
        for key in property_keys:
            fmt, options = specs[key]
            missing_options = self.missing_options(space_id, key, options)
            if key in present and not missing_options:
                continue
            op = {"op": "add_property", "property": key, "format": fmt}
            if missing_options:
                op["options"] = [{"name": option} for option in missing_options]
            ops.append(op)
        if ops:
            self.request("PATCH", f"/spaces/{space_id}/types/{type_key}", body={"ops": ops},
                         query={"create_missing_options": "true"})

    def missing_options(self, space_id, key, options):
        if not options:
            return []
        existing = self.paged("GET", f"/spaces/{space_id}/properties/{key}/options")
        names = {row.get("name") for row in existing}
        return [option for option in options if option not in names]

    # -- lookups ---------------------------------------------------------------

    def find_project(self, repo_key):
        """The capstan_project row, or None; several matches are an error."""
        space_id = self.space_id()
        if self.project_name:
            filters = [{"property": "name", "condition": "equal",
                        "value": self.project_name}]
        else:
            if not repo_key:
                raise BackendError("this checkout has no repository key for Anytype")
            filters = [{"property": PROP_REPO_KEY, "condition": "equal",
                        "value": repo_key}]
        rows = self.search(space_id, PROJECT_TYPE, filters=filters,
                           fields=(PROP_REPO_KEY, PROP_DECISIONS))
        if len(rows) > 1:
            raise BackendError(f"several Anytype projects match {repo_key} in "
                               f"Space {self.space_name!r}")
        return rows[0] if rows else None

    def project(self, repo_key):
        """The capstan_project for `repo_key` (or the configured override)."""
        project = self.find_project(repo_key)
        if project is None:
            if self.project_name:
                raise BackendError(
                    f"no Anytype project named {self.project_name!r} in Space "
                    f"{self.space_name!r}; run `capstan-ticket init-project`")
            raise BackendError(
                f"no Anytype project for {repo_key} in Space {self.space_name!r}; "
                "run `capstan-ticket init-project`")
        return project

    def init_project(self, repo_key):
        """Create this repository's capstan_project, or return the existing one."""
        space_id = self.space_id()
        existing = self.find_project(repo_key)
        if existing is not None:
            return {"id": existing["id"], "name": existing.get("name") or "",
                    "repo_key": repo_key, "created": False}
        name = self.project_name or repo_key.rstrip("/").rsplit("/", 1)[-1]
        if not name:
            raise BackendError("an Anytype project needs a name")
        result = self.request("POST", f"/spaces/{space_id}/objects", body={
            "type": PROJECT_TYPE,
            "name": name,
            "properties": {PROP_REPO_KEY: repo_key},
        })
        return {"id": result["id"], "name": name, "repo_key": repo_key, "created": True}

    def find_feature(self, project, slug):
        filters = [
            {"property": PROP_SLUG, "condition": "equal", "value": slug},
            {"property": PROP_PROJECT, "condition": "contains", "value": project["id"]},
        ]
        rows = self.search(self.space_id(), FEATURE_TYPE, filters=filters,
                           fields=(PROP_SLUG, PROP_PROJECT, PROP_STATUS, PROP_DECISIONS))
        if len(rows) > 1:
            raise BackendError(f"several Anytype features have slug {slug!r}")
        return rows[0] if rows else None

    def feature(self, project, slug):
        feature = self.find_feature(project, slug)
        if feature is None:
            raise BackendError(
                f"no feature {slug!r} in Anytype project "
                f"{project.get('name') or project['id']!r}")
        return feature

    def find_ticket(self, project, feature, ticket_id):
        filters = [
            {"property": PROP_TICKET_ID, "condition": "equal", "value": ticket_id},
            {"property": PROP_PROJECT, "condition": "contains", "value": project["id"]},
            {"property": PROP_FEATURE, "condition": "contains", "value": feature["id"]},
        ]
        rows = self.search(self.space_id(), TICKET_TYPE, filters=filters,
                           fields=TICKET_PROPERTIES)
        if len(rows) > 1:
            raise BackendError(f"several Anytype tickets have id {ticket_id} in this feature")
        return rows[0] if rows else None

    def ticket(self, project, feature, ticket_id):
        ticket = self.find_ticket(project, feature, ticket_id)
        if ticket is None:
            raise BackendError(
                f"no ticket {ticket_id} in {feature.get('name') or feature['id']}")
        return ticket

    def project_tickets(self, project):
        return self.search(self.space_id(), TICKET_TYPE,
                           filters=[{"property": PROP_PROJECT, "condition": "contains",
                                     "value": project["id"]}],
                           fields=TICKET_PROPERTIES)

    def dependency_map(self, project):
        return ticket_id_map(self.project_tickets(project))

    # -- reading ---------------------------------------------------------------

    def ticket_values(self, row, dependency_map):
        properties = row.get("properties") or {}
        depends_on = [dependency_map.get(object_id, object_id)
                      for object_id in object_ids(properties, PROP_DEPENDS_ON)]
        blockers = [line.strip() for line in text_property(
            properties, PROP_BLOCKERS).splitlines() if line.strip()]
        return {
            "id": text_property(properties, PROP_TICKET_ID),
            "status": text_property(properties, PROP_STATUS) or "planned",
            "depends_on": depends_on,
            "blockers": blockers,
            "os": text_property(properties, PROP_OS) or tickets.DEFAULTS["os"],
            "workload": text_property(properties, PROP_WORKLOAD) or tickets.DEFAULTS["workload"],
            "preserve_commits": bool_property(properties, PROP_PRESERVE_COMMITS),
        }

    def read_plan(self, repo_key, feature):
        try:
            project = self.project(repo_key)
            feature_row = self.feature(project, feature)
            rows = self.project_tickets(project)
        except BackendError as error:
            return [], [str(error)]
        dependencies = ticket_id_map(rows)
        documents, errors = [], []
        for row in rows:
            properties = row.get("properties") or {}
            if feature_row["id"] not in object_ids(properties, PROP_FEATURE):
                continue
            values = self.ticket_values(row, dependencies)
            if not values["id"]:
                errors.append(f"Anytype ticket {row['id']} has no ticket_id")
                continue
            documents.append((None, row.get("name") or values["id"], values))
        documents.sort(key=lambda document: document[2]["id"])
        return documents, errors

    def object_body(self, space_id, object_id, name):
        path = f"/spaces/{space_id}/objects/{object_id}"
        payload = self.request("GET", path, query={"format": "md"})
        # The Markdown export drops code-fence languages; the blocks keep them.
        blocks = self.request("GET", path).get("blocks") or []
        return clean_markdown(payload.get("markdown") or "", name,
                              code_languages(blocks))

    def read_ticket(self, repo_key, feature, ticket_id):
        self.checked_id(ticket_id)
        project = self.project(repo_key)
        feature_row = self.feature(project, feature)
        row = self.ticket(project, feature_row, ticket_id)
        values = self.ticket_values(row, self.dependency_map(project))
        body = self.object_body(self.space_id(), row["id"], row.get("name") or "")
        return ticket_files.render_ticket(values, row.get("name") or ticket_id, body)

    def object_row(self, space_id, object_id):
        """One object in the shape search rows use."""
        payload = self.request("GET", f"/spaces/{space_id}/objects/{object_id}")
        properties = payload.get("properties") or {}
        return {"id": payload["id"], "name": properties.get("name") or "",
                "type": payload.get("type"), "properties": properties}

    def decisions_rows(self, project, feature_row):
        space_id = self.space_id()
        rows = self.search(
            space_id, DECISIONS_TYPE,
            filters=[{"property": PROP_PROJECT, "condition": "contains",
                      "value": project["id"]}],
            fields=(PROP_PROJECT, PROP_FEATURE))
        project_docs, feature_docs = [], []
        known = set()
        for row in rows:
            known.add(row["id"])
            feature_ids = object_ids(row.get("properties") or {}, PROP_FEATURE)
            if feature_row["id"] in feature_ids:
                feature_docs.append(row)
            elif not feature_ids:
                project_docs.append(row)
        # The Types also carry a direct `decisions` relation. Honor it when a
        # doc was linked there without the reciprocal project/feature fields.
        for object_id in object_ids(project.get("properties") or {}, PROP_DECISIONS):
            if object_id not in known:
                project_docs.append(self.object_row(space_id, object_id))
                known.add(object_id)
        for object_id in object_ids(feature_row.get("properties") or {}, PROP_DECISIONS):
            if object_id not in known:
                feature_docs.append(self.object_row(space_id, object_id))
                known.add(object_id)
        return project_docs, feature_docs

    def decisions_text(self, docs):
        """The given decisions docs as Markdown, without the combined headings."""
        bodies = []
        for row in sorted_docs(docs):
            body = self.object_body(self.space_id(), row["id"],
                                    row.get("name") or "").rstrip()
            if body:
                bodies.append(body)
        if not bodies:
            return ""
        return "\n\n".join(bodies) + "\n"

    def read_doc(self, repo_key, feature, kind, feature_only=False):
        project = self.project(repo_key)
        if kind == "design":
            feature_row = self.feature(project, feature)
            return self.object_body(self.space_id(), feature_row["id"],
                                    feature_row.get("name") or "")
        if kind != "decisions":
            raise BackendError(f"unknown doc kind {kind!r}; design or decisions")
        feature_row = self.feature(project, feature)
        project_docs, feature_docs = self.decisions_rows(project, feature_row)
        if feature_only:
            return self.decisions_text(feature_docs)
        sections = []
        where = f"Anytype Space {self.space_name!r}"
        for heading, docs in (("Project decisions", project_docs),
                              ("Feature decisions", feature_docs)):
            for row in sorted_docs(docs):
                body = self.object_body(self.space_id(), row["id"],
                                        row.get("name") or "")
                sections.append(f"## {heading} ({where})\n\n{body.rstrip()}")
        if not sections:
            raise BackendError(f"no decisions doc for {feature} in Anytype")
        return "\n\n".join(sections) + "\n"

    # -- writing ---------------------------------------------------------------

    def checked_id(self, ticket_id):
        problems = tickets.id_problems(ticket_id)
        if problems:
            raise BackendError(problems[0])
        return ticket_id

    def refuse_unknown_fields(self, fields):
        writable = tickets.TICKET_WRITE_FIELDS
        unknown = sorted(set(fields) - set(writable))
        if unknown:
            raise BackendError(f"unknown ticket field(s) {', '.join(unknown)}; "
                               f"a ticket carries {', '.join(writable)}")

    def resolve_dependencies(self, project, feature, depends_on):
        """Object IDs for `depends_on`, resolved within this feature.

        Ticket IDs only have to be unique inside a feature, so a project-wide
        lookup could link another feature's ticket with the same ID.
        """
        resolved = []
        for dependency in depends_on:
            problems = tickets.id_problems(dependency)
            if problems:
                raise BackendError(problems[0])
            row = self.find_ticket(project, feature, dependency)
            if row is None:
                raise BackendError(
                    f"no ticket {dependency} in feature "
                    f"{feature.get('name') or feature['id']} to depend on")
            resolved.append(row["id"])
        return resolved

    def create_object(self, space_id, type_key, name, properties, body=""):
        result = self.request("POST", f"/spaces/{space_id}/objects", body={
            "type": type_key,
            "name": name,
            "properties": properties,
        })
        object_id = result["id"]
        if body.strip():
            self.request("PATCH", f"/spaces/{space_id}/objects/{object_id}",
                         body={"ops": [{"op": "insert_blocks", "markdown": body}]})
        return object_id

    def patch_object(self, space_id, object_id, ops):
        if not ops:
            return None
        return self.request("PATCH", f"/spaces/{space_id}/objects/{object_id}",
                            body={"ops": ops})

    def replace_body_ops(self, space_id, object_id, text):
        current = self.request("GET", f"/spaces/{space_id}/objects/{object_id}")
        ops = [{"op": "delete_block", "id": block["id"], "recursive": True}
               for block in current.get("blocks") or [] if block.get("id")]
        if text.strip():
            ops.append({"op": "insert_blocks", "markdown": text})
        return ops

    def create_decisions(self, space_id, project, feature_id, name, body):
        properties = {
            PROP_PROJECT: [project["id"]],
            PROP_FEATURE: [feature_id],
        }
        return self.create_object(space_id, DECISIONS_TYPE, name, properties, body)

    def feature_create(self, repo_key, feature, design, decisions=None, *, title=None):
        project = self.project(repo_key)
        if self.find_feature(project, feature) is not None:
            raise BackendError(f"feature {feature} already exists in Anytype project "
                               f"{project.get('name') or project['id']}")
        space_id = self.space_id()
        name = title or feature
        feature_id = self.create_object(space_id, FEATURE_TYPE, name, {
            PROP_SLUG: feature,
            PROP_PROJECT: [project["id"]],
            PROP_STATUS: ["active"],
        }, design)
        if decisions is not None:
            decisions_id = self.create_decisions(
                space_id, project, feature_id, f"{name} decisions", decisions)
            self.patch_object(space_id, feature_id, [{
                "op": "set_properties",
                "set": {PROP_DECISIONS: [decisions_id]},
            }])
        return feature_id

    def ticket_create(self, repo_key, feature, ticket_id, title, fields, body=""):
        ticket_id = self.checked_id(ticket_id)
        if not isinstance(title, str) or not title.strip():
            raise BackendError("a ticket needs a non-empty title")
        self.refuse_unknown_fields(fields)
        project = self.project(repo_key)
        feature_row = self.feature(project, feature)
        if self.find_ticket(project, feature_row, ticket_id) is not None:
            raise BackendError(f"ticket {ticket_id} already exists in {feature}")
        values = {"id": ticket_id, "status": "planned", "depends_on": [],
                  "blockers": [], **tickets.DEFAULTS, **fields}
        problems = tickets.field_problems(None, values)
        if problems:
            raise BackendError("; ".join(problems))
        self.check_blockers(values["blockers"])
        dependencies = self.resolve_dependencies(
            project, feature_row, values["depends_on"])
        properties = {
            PROP_TICKET_ID: ticket_id,
            PROP_PROJECT: [project["id"]],
            PROP_FEATURE: [feature_row["id"]],
            PROP_STATUS: [values["status"]],
            PROP_DEPENDS_ON: dependencies,
            PROP_BLOCKERS: "\n".join(values["blockers"]),
            PROP_OS: [values["os"]],
            PROP_WORKLOAD: [values["workload"]],
            PROP_PRESERVE_COMMITS: bool(values["preserve_commits"]),
        }
        self.validate_body(body)
        stored = strip_matching_title(body, title)
        return self.create_object(self.space_id(), TICKET_TYPE, title, properties, stored)

    def check_blockers(self, blockers):
        for blocker in blockers:
            if "\n" in blocker or "\r" in blocker:
                raise BackendError("a blocker must be one line")

    def ticket_update(self, repo_key, feature, ticket_id, fields, body=None):
        self.checked_id(ticket_id)
        if "id" in fields:
            raise BackendError("a ticket's id can't change")
        self.refuse_unknown_fields(fields)
        project = self.project(repo_key)
        feature_row = self.feature(project, feature)
        row = self.ticket(project, feature_row, ticket_id)
        current = self.ticket_values(row, self.dependency_map(project))
        values = {**current, **fields}
        problems = tickets.field_problems(None, values)
        if problems:
            raise BackendError("; ".join(problems))
        self.check_blockers(values["blockers"])

        updates = {}
        if "status" in fields:
            updates[PROP_STATUS] = [values["status"]]
        if "depends_on" in fields:
            updates[PROP_DEPENDS_ON] = self.resolve_dependencies(
                project, feature_row, values["depends_on"])
        if "blockers" in fields:
            updates[PROP_BLOCKERS] = "\n".join(values["blockers"])
        if "os" in fields:
            updates[PROP_OS] = [values["os"]]
        if "workload" in fields:
            updates[PROP_WORKLOAD] = [values["workload"]]
        if "preserve_commits" in fields:
            updates[PROP_PRESERVE_COMMITS] = bool(values["preserve_commits"])

        ops = []
        if updates:
            ops.append({"op": "set_properties", "set": updates})
        if body is not None:
            self.validate_body(body)
            name = row.get("name") or ticket_id
            heading, rest = split_title(body)
            if heading:
                name = heading
                body = rest
            ops.append({"op": "set_properties", "set": {"name": name}})
            ops.extend(self.replace_body_ops(self.space_id(), row["id"], body))
        self.patch_object(self.space_id(), row["id"], ops)
        return row["id"]

    def doc_set(self, repo_key, feature, kind, text):
        self.validate_body(text)
        project = self.project(repo_key)
        feature_row = self.feature(project, feature)
        space_id = self.space_id()
        if kind == "design":
            name = feature_row.get("name") or feature
            heading, _ = split_title(text)
            if heading:
                name = heading
            ops = [{"op": "set_properties", "set": {"name": name}}]
            ops.extend(self.replace_body_ops(space_id, feature_row["id"], text))
            self.patch_object(space_id, feature_row["id"], ops)
            return feature_row["id"]
        if kind != "decisions":
            raise BackendError(f"unknown doc kind {kind!r}; design or decisions")
        _, feature_docs = self.decisions_rows(project, feature_row)
        if len(feature_docs) > 1:
            raise BackendError(f"several Anytype decisions docs exist for {feature}")
        if feature_docs:
            decisions_id = feature_docs[0]["id"]
        else:
            decisions_id = self.create_decisions(
                space_id, project, feature_row["id"],
                f"{feature_row.get('name') or feature} decisions", "")
            self.patch_object(space_id, feature_row["id"], [{
                "op": "set_properties",
                "add": {PROP_DECISIONS: [decisions_id]},
            }])
        ops = self.replace_body_ops(space_id, decisions_id, text)
        self.patch_object(space_id, decisions_id, ops)
        return decisions_id

    def set_status(self, repo_key, feature, ticket_id, status):
        if status not in tickets.STATUSES:
            raise BackendError(f"status must be one of: {', '.join(tickets.STATUSES)}")
        self.checked_id(ticket_id)
        project = self.project(repo_key)
        feature_row = self.feature(project, feature)
        row = self.ticket(project, feature_row, ticket_id)
        self.patch_object(self.space_id(), row["id"], [{
            "op": "set_properties",
            "set": {PROP_STATUS: [status]},
        }])

    def close_feature(self, repo_key, feature):
        project = self.project(repo_key)
        feature_row = self.feature(project, feature)
        self.patch_object(self.space_id(), feature_row["id"], [{
            "op": "set_properties",
            "set": {PROP_STATUS: ["closed"]},
        }])

    # -- projects and worker handoff -------------------------------------------

    def list_projects(self, repo_key):
        space_id = self.space_id()
        projects = self.search(space_id, PROJECT_TYPE, fields=(PROP_REPO_KEY,))
        features = self.search(space_id, FEATURE_TYPE,
                               fields=(PROP_SLUG, PROP_PROJECT))
        entries = []
        for project in projects:
            properties = project.get("properties") or {}
            project_repo_key = text_property(properties, PROP_REPO_KEY)
            if not project_repo_key:
                continue
            slugs = []
            for feature in features:
                feature_properties = feature.get("properties") or {}
                if project["id"] in object_ids(feature_properties, PROP_PROJECT):
                    slug = text_property(feature_properties, PROP_SLUG)
                    if slug:
                        slugs.append(slug)
            entries.append({"repo_key": project_repo_key, "backend": self.name,
                            "features": sorted(slugs)})
        return sorted(entries, key=lambda entry: entry["repo_key"])

    def docs_ref(self, repo_key, feature):
        return (f"Anytype Space {self.space_name!r} "
                f"(`capstan-ticket doc design --feature {feature}`)")

    def preflight_command(self, feature, ticket, is_check):
        if is_check:
            return f"capstan-ticket list --feature {shlex.quote(feature)}"
        return (f"capstan-ticket show {shlex.quote(ticket.id)} "
                f"--feature {shlex.quote(feature)} --check")

    def worker_read_lines(self, feature, ticket, is_check):
        quoted_feature = shlex.quote(feature)
        lines = []
        if is_check:
            lines.append(f"- Read: `capstan-ticket list --feature {quoted_feature}`")
            lines.append("- Read: `capstan-ticket show <id> "
                         f"--feature {quoted_feature}`")
        else:
            lines.append(f"- Read: `capstan-ticket show {shlex.quote(ticket.id)} "
                         f"--feature {quoted_feature}`")
        lines.append(f"- Read: `capstan-ticket doc design --feature {quoted_feature}`")
        lines.append(f"- Read: `capstan-ticket doc decisions --feature {quoted_feature}`")
        return lines

    def preflight_error(self, host, feature, what, detail):
        return BackendError(
            f"{host.label} can't read {what} for {feature} from Anytype: "
            f"{detail}. Check that anytype-cli is running on {host.label}, "
            f"has synced Space {self.space_name!r}, and has its key in "
            f"{fleet.ANYTYPE_CONFIG_PATH}.")

    def prepare_worker(self, host, repo_key, feature, ticket, placement):
        """Wait out one overall deadline for the worker's Anytype to sync (D-006).

        Each attempt gets only the budget that remains, and no attempt starts
        once the deadline has passed.
        """
        is_check = tickets.FEATURE_CHECK.fullmatch(ticket.id) is not None
        command = self.preflight_command(feature, ticket, is_check)
        what = "the feature's tickets" if is_check else f"ticket {ticket.id}"
        deadline = time.monotonic() + PREFLIGHT_DEADLINE_SECONDS
        last_error = None
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                workspaces.run_on(host, placement["checkout"], command,
                                  timeout=remaining)
                return self.worker_read_lines(feature, ticket, is_check)
            except fleet.FleetError as error:
                last_error = error
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                pause = min(PREFLIGHT_INTERVAL_SECONDS, remaining)
                if pause > 0:
                    time.sleep(pause)
        if last_error is None:
            detail = (f"no attempt fit in the "
                      f"{PREFLIGHT_DEADLINE_SECONDS:g}-second budget")
        else:
            detail = self.redact(str(last_error))
        raise self.preflight_error(host, feature, what, detail)
