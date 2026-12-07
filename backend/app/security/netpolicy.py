"""Which hosts a camera URL may point at.

Default: EVERY network is allowed for rtsp:// and rtsps:// camera URLs: private LAN, loopback, link-local (169.254/16,
many cameras default to it), CGNAT (100.64/10), public IPv4/IPv6, and host names including DDNS names. Cameras are
often reached over port-forwarding or the internet, so no address range is refused. What stays: only the rtsp/rtsps
schemes (validate_source), only roles that may add cameras, credentials encrypted and masked.
`VMS_CAMERA_ALLOWED_NETS` (comma-separated CIDRs) is an OPTIONAL administrator restriction: when set, every address a
host resolves to must lie inside one of those networks. Unset or empty = no restriction."""
import ipaddress
import os
import socket

def allowed_nets() -> list[ipaddress._BaseNetwork] | None:
    """The administrator's restriction, or None (the default) for no restriction."""
    raw = os.environ.get("VMS_CAMERA_ALLOWED_NETS", "")
    items = [s.strip() for s in raw.split(",") if s.strip()]
    return [ipaddress.ip_network(s, strict=False) for s in items] if items else None


def host_problem(host: str, resolve=socket.getaddrinfo) -> str | None:
    """None unless an administrator restricted camera networks and `host` resolves outside them; then a message for the user."""
    nets = allowed_nets()
    if nets is None:
        return None
    host = host.strip("[]")
    try:
        addrs = {ipaddress.ip_address(host)}
    except ValueError:
        try:
            addrs = {ipaddress.ip_address(info[4][0].split("%")[0]) for info in resolve(host, None)}
        except (socket.gaierror, UnicodeError, OSError):
            return None                                     # unresolvable: the connection test itself reports it
    bad = sorted(str(a) for a in addrs if not any(a in n for n in nets))
    if bad:
        return (f"{host} resolves to {', '.join(bad)}, outside the allowed camera networks "
                f"(this server's administrator restricted cameras with VMS_CAMERA_ALLOWED_NETS)")
    return None
