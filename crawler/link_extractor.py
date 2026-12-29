import json

from bs4 import BeautifulSoup
from urllib.parse import urljoin, urlsplit

def _host(value: str) -> str:
    return value.lower().rstrip(".")

def _resolve(base_url: str, value: str) -> str:
    # urljoin raises ValueError on a malformed URL such as "http://[".
    try:
        return urljoin(base_url, value)
    except ValueError:
        return ""

def _image_source(node) -> str:
    # Lazy-loading markup leaves src empty and keeps the image in data-src or
    # a srcset; an empty src would otherwise resolve to the page's own URL.
    for attribute in ("src", "data-src", "data-lazy-src"):
        value = (node.get(attribute) or "").strip()
        if value: return value
    for attribute in ("srcset", "data-srcset"):
        candidates = (node.get(attribute) or "").strip()
        if candidates: return candidates.split(",")[0].split()[0]
    return ""

def parse_html(html: bytes, base_url: str, expected_host: str) -> dict:
    soup = BeautifulSoup(html, "lxml")
    # The first <base href> sets the base URL for relative links and images.
    base_node = soup.find("base", href=True)
    if base_node:
        declared_base = _resolve(base_url, base_node["href"].strip())
        if declared_base.startswith(("http://", "https://")): base_url = declared_base
    title = soup.title.get_text(" ", strip=True) if soup.title else ""
    description = ""
    meta = soup.find("meta", attrs={"name": lambda v: v and v.lower() == "description"})
    if meta: description = (meta.get("content") or "").strip()
    # rel values are case-insensitive keywords: rel="Canonical" is a canonical link.
    canonical_nodes = soup.find_all("link", rel=lambda value: bool(value) and "canonical" in str(value).lower().split())
    canonical = (canonical_nodes[0].get("href") or "").strip() if canonical_nodes else ""
    robots_node = soup.find("meta", attrs={"name": lambda v: v and v.lower() == "robots"})
    robots = (robots_node.get("content") or "").strip() if robots_node else ""
    headings = [{"level": int(node.name[1]), "text": node.get_text(" ", strip=True)} for node in soup.find_all([f"h{i}" for i in range(1, 7)])]
    internal, external = [], []
    site_host = _host(expected_host)
    for node in soup.find_all("a", href=True):
        href = _resolve(base_url, node["href"]).split("#", 1)[0]
        if not href.startswith(("http://", "https://")): continue
        item = {"url": href, "anchor": node.get_text(" ", strip=True)}
        # Compare hostnames, not the raw netloc: a port ("example.com:8443")
        # or userinfo ("user@example.com") does not make a link external.
        (internal if _host(urlsplit(href).hostname or "") == site_host else external).append(item)
    images = []
    for node in soup.find_all("img"):
        source = _image_source(node)
        images.append({"url": _resolve(base_url, source) if source else "", "alt": node.get("alt"), "width": node.get("width"), "height": node.get("height")})
    social = {}
    for node in soup.find_all("meta"):
        key = node.get("property") or node.get("name")
        if key and (key.lower().startswith("og:") or key.lower().startswith("twitter:")):
            social[key.lower()] = node.get("content", "").strip()
    jsonld = []
    # MIME types are case-insensitive and may carry parameters
    # ("application/ld+json; charset=utf-8").
    for node in soup.find_all("script", type=lambda value: bool(value) and value.split(";")[0].strip().lower() == "application/ld+json"):
        raw = node.string or node.get_text()
        try:
            jsonld.append({"raw": raw, "valid": True, "data": json.loads(raw)})
        except (TypeError, json.JSONDecodeError) as exc:
            jsonld.append({"raw": raw, "valid": False, "data": None, "error": str(exc)})
    for node in soup(["script", "style", "noscript", "nav", "footer"]): node.decompose()
    text = " ".join(soup.stripped_strings)
    return {"title": title, "description": description, "canonical": canonical, "robots": robots, "headings": headings, "h1": [h["text"] for h in headings if h["level"] == 1], "internal_links": internal, "external_links": external, "images": images, "social": social, "jsonld": jsonld, "text": text}
