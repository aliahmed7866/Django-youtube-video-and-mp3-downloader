"""Extract a single supported URL from a phone share payload or pasted caption."""
import ipaddress
import re
import socket
from urllib.parse import urlsplit


NAT64_PREFIX = ipaddress.ip_network('64:ff9b::/96')
SOCIAL_DOMAINS = ('youtube.com', 'youtu.be', 'tiktok.com', 'instagram.com', 'twitter.com', 'x.com')


def social_host(host):
    return any(host == domain or host.endswith('.' + domain) for domain in SOCIAL_DOMAINS)


def public_ip(host):
    ip = ipaddress.ip_address(host)
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        elif ip in NAT64_PREFIX:
            ip = ipaddress.IPv4Address(ip.packed[-4:])
        elif ip.sixtofour or ip.teredo:
            return False
    return ip.is_global and not ip.is_multicast and not ip.is_reserved


def public_page(raw):
    """Check URL syntax without making the paste or share action contact the site."""
    parsed = urlsplit(raw)
    host = (parsed.hostname or '').rstrip('.').lower()
    error = 'Use a public HTTP or HTTPS page link without a username or password.'
    if (parsed.scheme not in ('http', 'https') or not host or '@' in parsed.netloc
            or parsed.port == 0 or '\\' in raw or '%' in host
            or '__youtubedl_smuggle' in parsed.fragment or re.search(r'[\s\x00-\x1f\x7f]', raw)):
        raise ValueError(error)
    try:
        # inet_aton also recognises legacy numeric IPv4 spellings accepted by Android.
        address = socket.inet_ntoa(socket.inet_aton(host))
    except OSError:
        address = host if ':' in host else None
    if address is not None:
        if not public_ip(address):
            raise ValueError(error)
    else:
        try:
            labels = host.encode('idna').decode('ascii').split('.')
        except UnicodeError as exc:
            raise ValueError(error) from exc
        if (len(labels) < 2 or labels[-1].isdigit()
                or host.endswith(('.localhost', '.local', '.internal', '.home.arpa', '.test', '.invalid'))
                or any(not re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', label) for label in labels)):
            raise ValueError(error)
    return raw


def extract_shared_link(value, validate):
    if not isinstance(value, str) or not value.strip() or len(value) > 8000:
        raise ValueError('Paste one public video page or direct media link.')
    value = value.strip()
    if re.fullmatch(r'https?://[^\s<>"\x00-\x1f]+', value, flags=re.I):
        return validate(value)
    candidates = re.findall(r'https?://[^\s<>"\x00-\x1f]+', value, flags=re.I)
    if not candidates:
        raise ValueError('No video link found. Use Copy link or Share in the original app.')
    urls = set()
    for candidate in candidates:
        candidate = candidate.rstrip('.,!;\u3002')
        if candidate.endswith(')') and candidate.count(')') > candidate.count('('):
            candidate = candidate[:-1]
        urls.add(validate(candidate))
    if len(urls) != 1:
        raise ValueError('Share or paste one video at a time.')
    return urls.pop()
