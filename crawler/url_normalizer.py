from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

ALLOWED_SCHEMES = {"http", "https"}

def normalize_url(url: str, base: str | None = None, strip_query: bool = False) -> str:
    value = urljoin(base, url) if base else url
    parts = urlsplit(value.strip())
    if parts.scheme.lower() not in ALLOWED_SCHEMES or not parts.netloc:
        raise ValueError("Only absolute HTTP(S) URLs are allowed")
    host = (parts.hostname or "").lower().rstrip(".")
    if ":" in host: host = f"[{host}]"
    port = parts.port
    if (parts.scheme.lower() == "http" and port == 80) or (parts.scheme.lower() == "https" and port == 443):
        port = None
    netloc = host if port is None else f"{host}:{port}"
    path = parts.path or "/"
    if path != "/":
        path = path.rstrip("/") or "/"
    query = "" if strip_query else urlencode(sorted(parse_qsl(parts.query, keep_blank_values=True)))
    return urlunsplit((parts.scheme.lower(), netloc, path, query, ""))
