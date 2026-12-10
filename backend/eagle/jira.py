"""Jira Cloud: fetch issues a reviewer linked and turn them into review context.

The worker fetches the issues before the review starts and adds the text to the
prompt. The Jira token never reaches the runner pod or the agent.

Authentication is an Atlassian account email and API token (HTTP Basic). A
classic API token works against the site URL. A scoped token only works through
the Atlassian API gateway (https://api.atlassian.com/ex/jira/<cloud id>), so when
the site URL rejects the token we look up the site's cloud id and try the gateway.
"""

import asyncio
import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx

from eagle import __version__

GATEWAY = "https://api.atlassian.com/ex/jira"
ISSUE_KEY = re.compile(r"\b([A-Z][A-Z0-9_]{0,49}-[1-9][0-9]{0,9})\b")
_BARE_KEY = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,49}-[1-9][0-9]{0,9}$")

DEPTHS = ("ticket", "ancestors")
MAX_REFS = 10
MAX_ANCESTORS = 6  # story -> epic -> feature -> ... is rarely deeper than 3
MAX_ISSUES = 30
MAX_COMMENTS = 5
DESCRIPTION_MAX = 8000
CRITERIA_MAX = 4000
COMMENT_MAX = 1500
CONTEXT_MAX = 60_000
FETCH_TIMEOUT = 90  # seconds for the whole context

# Custom fields we look up by name, since their ids differ between sites.
FIELD_NAMES = {"parent_link": "parent link", "acceptance_criteria": "acceptance criteria"}


class JiraError(Exception):
    pass


class JiraRefError(ValueError):
    pass


def normalize_site_url(url: str) -> str:
    """Keep only https://host from whatever Jira address was pasted."""
    parts = urlsplit(url.strip())
    if parts.scheme != "https" or not parts.hostname:
        raise ValueError(
            "The Jira URL must start with https://, e.g. https://example.atlassian.net"
        )
    host = parts.hostname.lower()
    if not re.fullmatch(r"[a-z0-9.-]+", host):
        raise ValueError("The Jira URL has an invalid host name")
    return f"https://{host}" + (f":{parts.port}" if parts.port else "")


@dataclass(frozen=True)
class SiteRef:
    id: int
    url: str


def parse_ref(ref: str, sites: list[SiteRef]) -> tuple[int, str]:
    """An issue key ("PROJ-12") or issue URL -> (site id, key)."""
    text = ref.strip()
    if not text:
        raise JiraRefError("Empty Jira issue reference")
    if _BARE_KEY.match(text):
        if not sites:
            raise JiraRefError("No Jira site is configured. Ask an admin to add one.")
        if len(sites) > 1:
            raise JiraRefError(
                f"Several Jira sites are configured; paste the issue URL instead of {text}"
            )
        return sites[0].id, text.upper()

    parts = urlsplit(text)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise JiraRefError(f"Not a Jira issue key or URL: {text[:100]}")
    host = parts.hostname.lower()
    site = next((s for s in sites if urlsplit(s.url).hostname == host), None)
    if site is None:
        raise JiraRefError(f"{host} is not a configured Jira site")
    # /browse/KEY, or a board or search URL with ?selectedIssue=KEY.
    selected = parse_qs(parts.query).get("selectedIssue", [])
    for candidate in [*selected, parts.path]:
        if match := ISSUE_KEY.search(candidate.upper() if candidate in selected else candidate):
            return site.id, match[1]
    raise JiraRefError(f"No issue key found in {text[:200]}")


def adf_to_text(node: Any) -> str:
    """Atlassian Document Format (Jira Cloud rich text) -> plain text with light markdown."""
    if node is None:
        return ""
    if isinstance(node, str):
        return node
    if isinstance(node, list):
        return "".join(adf_to_text(n) for n in node)
    if not isinstance(node, dict):
        return str(node)

    kind = node.get("type")
    attrs = node.get("attrs") or {}
    content = node.get("content") or []

    if kind == "text":
        text = node.get("text", "")
        for mark in node.get("marks") or []:
            if mark.get("type") == "code":
                text = f"`{text}`"
            elif mark.get("type") == "link":
                href = (mark.get("attrs") or {}).get("href")
                if href and href != text:
                    text = f"{text} ({href})"
        return text
    if kind == "hardBreak":
        return "\n"
    if kind in ("mention", "emoji", "status"):
        return attrs.get("text") or attrs.get("shortName") or ""
    if kind in ("inlineCard", "blockCard", "embedCard"):
        return attrs.get("url", "")
    if kind == "date":
        return str(attrs.get("timestamp", ""))
    if kind in ("mediaSingle", "mediaGroup", "media"):
        return "[attachment]\n"
    if kind == "rule":
        return "---\n\n"

    inner = adf_to_text(content)
    if kind == "paragraph":
        return inner + "\n\n"
    if kind == "heading":
        return "#" * int(attrs.get("level", 3)) + " " + inner.strip() + "\n\n"
    if kind == "codeBlock":
        return f"```{attrs.get('language') or ''}\n{inner.rstrip()}\n```\n\n"
    if kind == "blockquote":
        return "".join(f"> {line}\n" for line in inner.strip().splitlines()) + "\n"
    if kind in ("bulletList", "orderedList"):
        lines = []
        for i, item in enumerate(content, start=1):
            marker = f"{i}." if kind == "orderedList" else "-"
            text = adf_to_text(item).strip()
            first, *rest = text.splitlines() or [""]
            lines.append(f"{marker} {first}")
            lines.extend(f"  {line}" for line in rest)
        return "\n".join(lines) + "\n\n"
    if kind == "tableRow":
        return (
            "| " + " | ".join(adf_to_text(c).strip().replace("\n", " ") for c in content) + " |\n"
        )
    if kind == "table":
        return inner + "\n"
    return inner


def _clip(text: str, limit: int) -> str:
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return text if len(text) <= limit else text[:limit].rstrip() + "\n[... cut]"


# Sections a reviewer needs most; kept first when a long description must be cut.
_KEY_SECTION = re.compile(
    r"acceptance|definition of done|\bdod\b|\bscope\b|requirement", re.IGNORECASE
)
_HEADING = re.compile(r"(?m)^(#{1,6}) +(.+?) *$")


def clip_sections(text: str, limit: int) -> str:
    """Cut a long markdown text to `limit`, keeping whole sections where possible.

    Sections whose heading mentions acceptance criteria, scope, requirements or a
    definition of done (with their sub-sections) go in first; the room left is
    filled with the other sections in order. The result keeps the original order
    and ends with a note naming the sections left out.
    """
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if len(text) <= limit:
        return text
    heads = [(m.start(), len(m[1]), m[2]) for m in _HEADING.finditer(text)]
    if not heads:
        return _clip(text, limit)

    # Flat chunks: the intro, then each heading up to the next heading of any level.
    starts = [0] + [h[0] for h in heads if h[0] > 0] + [len(text)]
    chunks = [text[a:b] for a, b in zip(starts, starts[1:], strict=False)]
    levels = {h[0]: (h[1], h[2]) for h in heads}
    info = [levels.get(a) for a in starts[:-1]]  # None for an intro without a heading

    priority: list[int] = []
    for i, meta in enumerate(info):
        if meta and _KEY_SECTION.search(meta[1]) and i not in priority:
            priority.append(i)
            j = i + 1  # include its sub-sections
            while j < len(info) and info[j] and info[j][0] > meta[0]:
                priority.append(j)
                j += 1

    budget = limit - 200  # room for the note
    chosen: dict[int, str] = {}
    for i in priority + [i for i in range(len(chunks)) if i not in priority]:
        room = budget - sum(len(c) for c in chosen.values())
        if len(chunks[i]) <= room:
            chosen[i] = chunks[i]
        elif i in priority and room > 300:
            chosen[i] = chunks[i][:room].rstrip() + "\n[... cut]\n\n"
    left_out = [info[i][1] for i in range(len(chunks)) if i not in chosen and info[i]]
    out = "".join(chosen[i] for i in sorted(chosen)).strip()
    if left_out:
        names = left_out[:8]
        more = f" and {len(left_out) - len(names)} more" if len(left_out) > len(names) else ""
        out += "\n\n[Left out to save space: " + "; ".join(n[:60] for n in names) + more + "]"
    return out


def _field_text(value: Any) -> str:
    """Plain text from a field value: ADF, a string, or an option ({"value": ...})."""
    if isinstance(value, dict) and "value" in value and "type" not in value:
        return str(value["value"])
    if (
        isinstance(value, list)
        and value
        and all(isinstance(v, dict) and "value" in v for v in value)
    ):
        return ", ".join(str(v["value"]) for v in value)
    return adf_to_text(value)


def _key_of(value: Any) -> str | None:
    """An issue key from a parent-style field value."""
    if isinstance(value, str):
        match = ISSUE_KEY.fullmatch(value.strip())
        return match[1] if match else None
    if isinstance(value, dict):
        for candidate in (value.get("key"), (value.get("data") or {}).get("key")):
            if isinstance(candidate, str) and ISSUE_KEY.fullmatch(candidate):
                return candidate
    return None


class JiraClient:
    def __init__(
        self,
        site_url: str,
        email: str,
        token: str,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = 20,
    ) -> None:
        self.site_url = site_url.rstrip("/")
        self.api_base: str | None = None
        self._client = httpx.AsyncClient(
            auth=httpx.BasicAuth(email, token),
            headers={"Accept": "application/json", "User-Agent": f"eagle/{__version__}"},
            transport=transport,
            timeout=timeout,
            follow_redirects=False,
        )
        self._fields: dict[str, str | None] | None = None

    async def __aenter__(self) -> "JiraClient":
        return self

    async def __aexit__(self, *exc) -> None:
        await self._client.aclose()

    async def _get(self, url: str, **params: Any) -> httpx.Response:
        try:
            return await self._client.get(url, params=params or None)
        except httpx.HTTPError as exc:
            raise JiraError(f"Could not reach Jira at {self.site_url}: {exc}") from exc

    async def connect(self) -> dict[str, Any]:
        """Find a base URL the token works with; returns the account (/myself)."""
        resp = await self._get(f"{self.site_url}/rest/api/3/myself")
        if resp.status_code == 200:
            self.api_base = self.site_url
            return resp.json()
        if resp.status_code not in (401, 403, 404):
            raise JiraError(f"Jira returned HTTP {resp.status_code} for {self.site_url}")

        # Possibly a scoped token: those only work through the API gateway.
        info = await self._get(f"{self.site_url}/_edge/tenant_info")
        cloud_id = None
        if info.status_code == 200:
            try:
                cloud_id = info.json().get("cloudId")
            except (ValueError, AttributeError):
                cloud_id = None
        if cloud_id:
            gateway = f"{GATEWAY}/{cloud_id}"
            resp = await self._get(f"{gateway}/rest/api/3/myself")
            if resp.status_code == 200:
                self.api_base = gateway
                return resp.json()
        raise JiraError(
            f"Jira rejected the email or API token (HTTP {resp.status_code}). Check both, and "
            "that the token has not expired. A scoped token needs the read:jira-work and "
            "read:jira-user scopes."
        )

    @property
    def via_gateway(self) -> bool:
        return bool(self.api_base and self.api_base.startswith(GATEWAY))

    async def _api(self, path: str, **params: Any) -> httpx.Response:
        if self.api_base is None:
            await self.connect()
        return await self._get(f"{self.api_base}/rest/api/3{path}", **params)

    async def field_ids(self) -> dict[str, str | None]:
        """Ids of the custom fields in FIELD_NAMES (None when the site has no such field)."""
        if self._fields is None:
            found: dict[str, str | None] = dict.fromkeys(FIELD_NAMES)
            resp = await self._api("/field")
            if resp.status_code == 200:
                by_name = {str(f.get("name", "")).strip().lower(): f.get("id") for f in resp.json()}
                for key, name in FIELD_NAMES.items():
                    found[key] = by_name.get(name)
            self._fields = found
        return self._fields

    async def issue(self, key: str) -> dict[str, Any]:
        fields = await self.field_ids()
        wanted = ["summary", "issuetype", "status", "priority", "description", "parent"]
        wanted += ["labels", "components", "fixVersions", "assignee"]
        wanted += [f for f in fields.values() if f]
        resp = await self._api(f"/issue/{key}", fields=",".join(wanted))
        if resp.status_code == 404:
            raise JiraError(f"{key} does not exist, or the Jira account cannot see it")
        if resp.status_code != 200:
            raise JiraError(f"Jira returned HTTP {resp.status_code} for {key}")
        return resp.json()

    async def recent_comments(self, key: str, limit: int = MAX_COMMENTS) -> list[dict[str, Any]]:
        resp = await self._api(f"/issue/{key}/comment", orderBy="-created", maxResults=limit)
        if resp.status_code != 200:
            raise JiraError(f"Jira returned HTTP {resp.status_code} for the comments of {key}")
        return list(reversed(resp.json().get("comments", [])))[-limit:]


# Building the context


@dataclass(frozen=True)
class SiteCredentials:
    id: int
    url: str
    email: str
    token: str


@dataclass
class FetchedIssue:
    key: str
    url: str
    relation: str
    data: dict[str, Any]
    comments: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class JiraContext:
    text: str = ""
    issues: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    truncated: bool = False

    def summary(self) -> dict[str, Any]:
        return {
            "issues": self.issues,
            "warnings": self.warnings,
            "truncated": self.truncated,
            "chars": len(self.text),
        }


def parent_key(issue: dict[str, Any], fields: dict[str, str | None]) -> str | None:
    data = issue.get("fields") or {}
    if key := _key_of(data.get("parent")):
        return key
    if fields.get("parent_link"):
        return _key_of(data.get(fields["parent_link"]))
    return None


def render_issue(item: FetchedIssue, fields: dict[str, str | None]) -> str:
    data = item.data.get("fields") or {}
    name = lambda v: (v or {}).get("name") if isinstance(v, dict) else None  # noqa: E731
    title = str(data.get("summary") or "").strip()
    lines = [f"## {item.key}: {title}", f"Relation: {item.relation}"]
    facts = [
        f"{label}: {value}"
        for label, value in (
            ("Type", name(data.get("issuetype"))),
            ("Status", name(data.get("status"))),
            ("Priority", name(data.get("priority"))),
        )
        if value
    ]
    if facts:
        lines.append(" | ".join(facts))
    if assignee := (data.get("assignee") or {}).get("displayName"):
        lines.append(f"Assignee: {assignee}")
    for label, key in (
        ("Labels", "labels"),
        ("Components", "components"),
        ("Fix versions", "fixVersions"),
    ):
        values = [v if isinstance(v, str) else name(v) for v in data.get(key) or []]
        if values := [v for v in values if v]:
            lines.append(f"{label}: {', '.join(values)}")
    lines.append(f"URL: {item.url}")

    out = "\n".join(lines)
    if description := clip_sections(adf_to_text(data.get("description")), DESCRIPTION_MAX):
        out += "\n\n### Description\n" + description
    if fields.get("acceptance_criteria"):
        criteria = _clip(_field_text(data.get(fields["acceptance_criteria"])), CRITERIA_MAX)
        if criteria:
            out += "\n\n### Acceptance criteria\n" + criteria
    if item.comments:
        out += "\n\n### Recent comments (oldest first)"
        for c in item.comments:
            who = (c.get("author") or {}).get("displayName") or "unknown"
            when = str(c.get("created") or "")[:10]
            body = _clip(adf_to_text(c.get("body")), COMMENT_MAX)
            out += f"\n- {who} ({when}): " + body.replace("\n", "\n  ")
    return out


async def _fetch_site(
    site: SiteCredentials,
    keys: list[str],
    depth: str,
    comments: bool,
    transport: httpx.AsyncBaseTransport | None,
    warnings: list[str],
) -> tuple[list[FetchedIssue], dict[str, str | None]]:
    fetched: list[FetchedIssue] = []
    seen: set[str] = set()
    async with JiraClient(site.url, site.email, site.token, transport) as client:
        try:
            await client.connect()
            fields = await client.field_ids()
        except JiraError as exc:
            warnings.append(f"{', '.join(keys)}: {exc}")
            return [], {}

        async def get(key: str, relation: str, with_comments: bool) -> FetchedIssue | None:
            if key in seen or len(seen) >= MAX_ISSUES:
                return None
            seen.add(key)
            try:
                data = await client.issue(key)
                notes = await client.recent_comments(key) if with_comments else []
            except JiraError as exc:
                warnings.append(str(exc))
                return None
            item = FetchedIssue(
                data.get("key", key), f"{site.url}/browse/{key}", relation, data, notes
            )
            fetched.append(item)
            return item

        requested = [i for k in keys if (i := await get(k, "requested", comments))]
        if depth == "ancestors":
            for item in requested:
                child = item
                for _ in range(MAX_ANCESTORS):
                    parent = parent_key(child.data, fields)
                    if not parent or parent in seen:
                        break
                    found = await get(parent, f"parent of {child.key}", False)
                    if found is None:
                        break
                    child = found
    return fetched, fields


async def build_context(
    sites: dict[int, SiteCredentials],
    refs: list[tuple[int, str]],
    depth: str = "ancestors",
    comments: bool = True,
    transport: httpx.AsyncBaseTransport | None = None,
) -> JiraContext:
    """Fetch the referenced issues (and their parents, for depth "ancestors")."""
    ctx = JiraContext()
    by_site: dict[int, list[str]] = {}
    for site_id, key in refs:
        if site_id not in sites:
            ctx.warnings.append(f"{key}: its Jira site was removed")
            continue
        by_site.setdefault(site_id, [])
        if key not in by_site[site_id]:
            by_site[site_id].append(key)

    blocks: list[tuple[FetchedIssue, str]] = []
    for site_id, keys in by_site.items():
        try:
            fetched, fields = await asyncio.wait_for(
                _fetch_site(sites[site_id], keys, depth, comments, transport, ctx.warnings),
                FETCH_TIMEOUT,
            )
        except TimeoutError:
            ctx.warnings.append(f"Jira at {sites[site_id].url} took too long to answer")
            continue
        blocks += [(item, render_issue(item, fields)) for item in fetched]

    parts: list[str] = []
    used = 0
    left_out: list[str] = []
    for item, block in blocks:
        room = CONTEXT_MAX - used
        if room < 500:
            left_out.append(item.key)
            continue
        if len(block) > room:
            block = block[: room - 20].rstrip() + "\n[... cut]"
            ctx.truncated = True
        parts.append(block)
        used += len(block) + 2
        data = item.data.get("fields") or {}
        ctx.issues.append(
            {
                "key": item.key,
                "url": item.url,
                "relation": item.relation,
                "title": str(data.get("summary") or "")[:300],
                "type": (data.get("issuetype") or {}).get("name"),
                "status": (data.get("status") or {}).get("name"),
                "chars": len(block),
            }
        )
    if left_out:
        ctx.truncated = True
        ctx.warnings.append(
            f"Left out {', '.join(left_out)} to keep the context under {CONTEXT_MAX:,} characters"
        )
    ctx.text = "\n\n".join(parts)
    return ctx
