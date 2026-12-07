"""Normalise whatever a person pastes as a camera link into a URL MediaMTX/ffmpeg accept.

Rules: trim; add `rtsp://` when the scheme is missing; lower-case the scheme; default port 554 (322 for rtsps) is added
only when the URL has no port; user/password are percent-encoded (so `p@ss#1` works) without double-encoding;
path and query strings (e.g. Dahua `?channel=1&subtype=0`) are kept as typed."""
from __future__ import annotations

import re
from urllib.parse import quote, unquote

_SCHEME_RE = re.compile(r"^\s*([A-Za-z][A-Za-z0-9+.-]*)://", re.S)
_PCT_RE = re.compile(r"%[0-9A-Fa-f]{2}")
OTHER_SCHEMES = ("mailto:", "http:", "https:", "ftp:", "file:", "javascript:", "data:")
DEFAULT_PORT = {"rtsp": 554, "rtsps": 322}


def _encode_part(value: str) -> str:
    """Percent-encode a user or password; an already well-formed %XX escape is kept (decoded then re-encoded)."""
    return quote(unquote(value) if _PCT_RE.search(value) and "%" not in _PCT_RE.sub("", value) else value, safe="*")      # "*" stays: masked passwords (****) must round-trip


_HOST_RE = re.compile(r"^(\[[^\]]+\]|[^/?#:]*)(?::(\d*))?(.*)$", re.S)


def _parse_at(rest: str, at: int) -> tuple[str, str, str | None, str] | None:
    """(userinfo, host, port, tail) when splitting `rest` at index `at` ('@', or -1 for none) gives a usable host."""
    userinfo, hostpart = (rest[:at], rest[at + 1:]) if at != -1 else ("", rest)
    m = _HOST_RE.match(hostpart)
    if not m or not m.group(1):
        return None
    tail = m.group(3).split("#", 1)[0]                         # fragments mean nothing to RTSP
    if tail and tail[0] not in "/?":
        return None
    return userinfo, m.group(1), m.group(2), tail


def _split_authority(rest: str) -> tuple[str, str, str | None, str] | None:
    """Find the login/host '@'. First the last '@' before the first '/' or '?' (so an '@' in the path or query,
    e.g. `/user=admin&password=p@ss`, stays in the path). Only when that does not parse (an unencoded '/' or '?' in
    the password, e.g. `user:p/ss@host`) fall back to the last '@' anywhere."""
    end = min((i for i in (rest.find("/"), rest.find("?")) if i != -1), default=len(rest))
    first = _parse_at(rest, rest.rfind("@", 0, end))
    if first is not None:
        return first
    last = rest.rfind("@")
    return _parse_at(rest, last) if last != -1 else None


def normalize_rtsp_url(raw: str, default_port: bool = True) -> str:
    """Return the normalised URL, or the stripped input unchanged when it cannot be an RTSP link (validation then rejects it)."""
    text = (raw or "").strip()
    if not text:
        return text
    m = _SCHEME_RE.match(text)
    if m:
        scheme = m.group(1).lower()
        if scheme not in DEFAULT_PORT:
            return text
        rest = text[m.end():]
    else:
        if "://" in text or text.lower().startswith(OTHER_SCHEMES):                 # http:, mailto: ...
            return text
        scheme, rest = "rtsp", text.lstrip("/")
    parsed = _split_authority(rest)
    if parsed is None:
        return text
    userinfo, host, port, tail = parsed
    if userinfo:
        user, sep, pw = userinfo.partition(":")
        userinfo = _encode_part(user) + (sep + _encode_part(pw) if sep else "") + "@"
    port_text = f":{port}" if port else (f":{DEFAULT_PORT[scheme]}" if default_port else "")
    return f"{scheme}://{userinfo}{host}{port_text}{tail}"


def over_public_internet(uri: str) -> bool:
    """True when the link probably crosses the public internet unencrypted (plain rtsp:// to a public IP or a real
    domain name). The UI then recommends rtsps:// or a VPN. LAN, loopback, link-local, CGNAT and single-label or
    .local/.lan/.home names are not flagged; rtsps:// never is."""
    import ipaddress
    from urllib.parse import urlsplit
    try:
        parts = urlsplit(uri)
        host = (parts.hostname or "").lower()
    except ValueError:
        return False
    if parts.scheme.lower() != "rtsp" or not host:
        return False
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return "." in host and not host.endswith((".local", ".lan", ".home", ".internal", ".localdomain"))
    return not (ip.is_private or ip.is_loopback or ip.is_link_local or ip in ipaddress.ip_network("100.64.0.0/10"))


class RecentLinkError(ValueError):
    """A remembered camera's password would be sent to a different camera."""


def split_userinfo(uri: str) -> tuple[str, str, str]:
    """('rtsp://', 'user:pw' or '', 'host:port/path?query') of a normalised rtsp(s) link; ('', '', uri) otherwise."""
    m = re.match(r"^(rtsps?://)", uri, re.I)
    if not m:
        return "", "", uri
    rest = uri[m.end():]
    end = min((i for i in (rest.find("/"), rest.find("?")) if i != -1), default=len(rest))
    at = rest.rfind("@", 0, end)
    return (m.group(1), rest[:at], rest[at + 1:]) if at != -1 else (m.group(1), "", rest)


def _authority(rest: str) -> str:
    return re.split(r"[/?]", rest, maxsplit=1)[0].lower()


def merge_recent_link(typed: str | None, stored: str | None, username: str | None, password: str | None) -> str | None:
    """The link to save when a camera was filled from the Recent list and then (maybe) edited.

    typed None -> the stored link. A typed link with the masked password (****) or no login, on the SAME scheme and
    host:port as the stored one, gets the stored login (e.g. channel 101 -> 201 on the same NVR). A username typed in
    the form replaces the login. A masked link on another host is refused: a remembered password only ever goes to
    the camera it was saved for."""
    base = normalize_rtsp_url(typed) if typed is not None else stored
    if not base:
        return None
    scheme, userinfo, rest = split_userinfo(base)
    if not scheme:
        return base                                             # not an rtsp link: validation rejects it
    if username:
        cred = quote(username, safe="") + (f":{quote(password, safe='')}" if password else "")
        return f"{scheme}{cred}@{rest}"
    masked = userinfo.partition(":")[2] == "****"
    if userinfo and not masked:
        return base                                             # a login typed into the link itself
    if stored:
        s_scheme, s_userinfo, s_rest = split_userinfo(stored)
        if s_scheme.lower() == scheme.lower() and _authority(s_rest) == _authority(rest):
            return f"{scheme}{s_userinfo}@{rest}" if s_userinfo else f"{scheme}{rest}"
    if masked:
        raise RecentLinkError("This link points to a different camera than the remembered one: enter its username and password.")
    return base
