"""Friendly names for time sources (stdlib only, pure functions).

chronyc can print a source two ways: `-n` gives its IP address (stable identity), `-N` gives the name from the
configuration (time.cloudflare.com, us.pool.ntp.org). join_names() pairs the two, provider_name() turns well-known
hostnames into brand names, and decorate() produces what the UI shows: display name, key for manual renaming, IP.
"""
import ipaddress
from collections import Counter

# (domain suffix, name). The first match wins, so more specific suffixes come first.
PROVIDERS = (
    ("time.cloudflare.com", "Cloudflare"), ("cloudflare.com", "Cloudflare"),
    ("time.google.com", "Google"), ("google.com", "Google"),
    ("time.windows.com", "Microsoft"), ("windows.com", "Microsoft"), ("microsoft.com", "Microsoft"),
    ("time.apple.com", "Apple"), ("apple.com", "Apple"),
    ("time.facebook.com", "Meta"), ("facebook.com", "Meta"),
    ("time.aws.com", "Amazon"), ("aws.com", "Amazon"),
    ("nist.gov", "NIST"), ("ptb.de", "PTB"), ("nict.go.jp", "NICT"), ("ntp.se", "Netnod"),
    ("aliyun.com", "Alibaba Cloud"), ("tencent.com", "Tencent"),
    ("ntp.ubuntu.com", "Ubuntu"), ("ubuntu.com", "Ubuntu"),
)
POOL = "pool.ntp.org"
POOL_VENDORS = {"debian": "Debian", "ubuntu": "Ubuntu", "fedora": "Fedora", "centos": "CentOS", "opensuse": "openSUSE",
                "openwrt": "OpenWrt", "arch": "Arch Linux", "gentoo": "Gentoo", "amazon": "Amazon", "rhel": "RHEL", "suse": "SUSE"}


def is_ip(s):
    try: ipaddress.ip_address(str(s)); return True
    except ValueError: return False


def _under(host, domain): return host == domain or host.endswith("." + domain)


def provider_name(host):
    """Brand name for a configured hostname, or None. IP addresses never match."""
    if not host or is_ip(host): return None
    h = str(host).strip().lower().rstrip(".")
    if _under(h, POOL):
        for label in h[: -len(POOL)].split("."):
            if label in POOL_VENDORS: return f"NTP Pool ({POOL_VENDORS[label]})"
        return "NTP Pool"
    for domain, name in PROVIDERS:
        if _under(h, domain): return name
    return None


def join_names(ip_rows, name_rows):
    """Pair `chronyc -n -c sources` rows with `chronyc -N -c sources` rows -> {ip_or_refid: configured_name}.
    The two calls happen a moment apart, so None is returned if the lists do not line up (the sources changed in between)."""
    if len(ip_rows) != len(name_rows): return None
    out = {}
    for a, b in zip(ip_rows, name_rows):
        if len(a) < 3 or len(b) < 3 or a[0] != b[0]: return None          # same count and same source mode on every row
        if not is_ip(a[2]) and a[2] != b[2]: return None                  # reference clocks (GPS) have the same name both ways
        out[a[2]] = b[2]
    return out


def decorate(sources, overrides):
    """Adds display fields to copies of the parsed sources. Each source has `name` (IP or refclock id) and optionally `host`
    (configured name). Display name precedence: your custom name, a known provider, the configured hostname, the IP."""
    count = Counter((s.get("host") or s["name"]) for s in sources)
    out = []
    for s in sources:
        name, host = s["name"], s.get("host") or s["name"]
        ip = name if is_ip(name) else None
        # A hostname identifies the source across IP changes, unless several sources share it (pool members): then use the IP.
        key = host if (not is_ip(host) and count[host] == 1) else name
        custom = overrides.get(key) or overrides.get(name)
        provider = provider_name(host)
        display, kind = (custom, "custom") if custom else (provider, "provider") if provider else (host, "host") if host != name else (name, "raw")
        out.append({**s, "host": host, "ip": ip, "key": key, "display": display, "kind": kind})
    return out
