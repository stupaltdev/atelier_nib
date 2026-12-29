"""Remote MCP servers that admins connect to Nib. Core does the connecting, this only checks and writes its config."""

import ipaddress
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from urllib.parse import urlsplit

_NAME_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
# Needs a dot and a last label starting with a letter, so `localhost`, `127.1` and `0x7f.1` don't pass as names.
_HOST_RE = re.compile(r"(?:[a-z0-9_-]+\.)+[a-z][a-z0-9-]*")
_PRIVATE_SUFFIXES = (".localhost", ".local", ".internal", ".localdomain")
MAX_NAME_LEN = 32


@dataclass(frozen=True)
class McpServer:
    name: str
    url: str
    auth_key: str = field(default="", repr=False)


def clean_name(raw: str) -> str:
    name = raw.strip().lower()
    if len(name) > MAX_NAME_LEN or not _NAME_RE.fullmatch(name):
        raise ValueError(f"names can only use letters, numbers and single dashes, up to {MAX_NAME_LEN} characters.")
    return name


def clean_url(raw: str) -> str:
    url = raw.strip()
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
        _ = parts.port  # raises on a bad port
    except ValueError:
        raise ValueError("that isn't a valid URL.") from None
    if parts.scheme != "https":
        raise ValueError("the URL must start with `https://`. only remote MCP servers work.")
    if "@" in parts.netloc:
        raise ValueError("don't put a login in the URL. use `/agentadmin mcp key` instead.")
    if not url.isascii() or not url.isprintable() or " " in url or "\\" in url:
        raise ValueError("that isn't a valid URL.")
    try:
        public = ipaddress.ip_address(host).is_global
    except ValueError:
        public = bool(_HOST_RE.fullmatch(host)) and not host.endswith(_PRIVATE_SUFFIXES)
    if not public:
        raise ValueError("that address isn't public. only remote MCP servers work.")
    return url


def clean_key(raw: str) -> str:
    key = re.sub(r"^bearer\s+", "", raw.strip(), flags=re.IGNORECASE)
    if not key or not key.isascii() or not key.isprintable() or " " in key:
        raise ValueError("that doesn't look like an auth key. paste just the key, with no spaces or line breaks.")
    return key


def core_config(servers: Iterable[McpServer]) -> dict:
    """The `mcp.json` core reads."""
    entries = {}
    for server in servers:
        entry: dict = {"url": server.url}
        if server.auth_key:
            # Core expands "$NAME" in header values, "$$" is a literal "$".
            entry["headers"] = {"Authorization": "Bearer " + server.auth_key.replace("$", "$$")}
        entries[server.name] = entry
    return {"mcpServers": entries}
