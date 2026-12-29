import pytest
import requests

from crawler.sitemap import discover_sitemap

@pytest.fixture(autouse=True)
def _public_dns(monkeypatch):
    """Resolve names without the network: internal.test is private, the rest public."""
    def resolve(host, *args, **kwargs):
        return [(0, 0, 0, "", ("10.0.0.5" if host == "internal.test" else "93.184.216.34", 0))]
    monkeypatch.setattr("crawler.security.socket.getaddrinfo", resolve)

def _urlset(*urls):
    locs = "".join(f"<url><loc>{url}</loc></url>" for url in urls)
    return f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{locs}</urlset>'.encode()

def _index(*urls):
    locs = "".join(f"<sitemap><loc>{url}</loc></sitemap>" for url in urls)
    return f'<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{locs}</sitemapindex>'.encode()

def _serve(monkeypatch, pages):
    fetched = []
    class Response:
        def __init__(self, url):
            self.url = url
            target = pages.get(url)
            self.is_redirect = isinstance(target, str)
            self.headers = {"Location": target} if self.is_redirect else {}
        @property
        def content(self):
            return pages[self.url]
        def raise_for_status(self):
            if self.url not in pages:
                raise requests.HTTPError(f"404 for {self.url}")
    def fake_get(url, *args, **kwargs):
        fetched.append(url)
        return Response(url)
    monkeypatch.setattr("crawler.sitemap.requests.get", fake_get)
    return fetched

def test_sitemap_index_fetches_each_child_sitemap(monkeypatch):
    fetched = _serve(monkeypatch, {
        "https://example.com/sitemap.xml": _index("https://example.com/sitemap-pages.xml", "https://example.com/sitemap-posts.xml"),
        "https://example.com/sitemap-pages.xml": _urlset("https://example.com/", "https://example.com/about"),
        "https://example.com/sitemap-posts.xml": _urlset("https://example.com/blog/first"),
    })
    entries, errors = discover_sitemap("https://example.com/", "", 1, "test")
    assert [entry["url"] for entry in entries] == ["https://example.com/", "https://example.com/about", "https://example.com/blog/first"]
    assert errors == []
    assert fetched == ["https://example.com/sitemap.xml", "https://example.com/sitemap-pages.xml", "https://example.com/sitemap-posts.xml"]

def test_sitemap_index_from_robots_reads_children_not_root_sitemap(monkeypatch):
    fetched = _serve(monkeypatch, {
        "https://example.com/sitemap_index.xml": _index("https://example.com/page-sitemap.xml"),
        "https://example.com/page-sitemap.xml": _urlset("https://example.com/contact"),
    })
    entries, errors = discover_sitemap("https://example.com/", "Sitemap: https://example.com/sitemap_index.xml", 1, "test")
    assert [entry["url"] for entry in entries] == ["https://example.com/contact"]
    assert errors == []
    assert "https://example.com/sitemap.xml" not in fetched

def test_sitemap_index_cycle_is_read_once(monkeypatch):
    fetched = _serve(monkeypatch, {
        "https://example.com/a.xml": _index("https://example.com/b.xml", "https://example.com/a.xml"),
        "https://example.com/b.xml": _index("https://example.com/a.xml", "https://example.com/pages.xml"),
        "https://example.com/pages.xml": _urlset("https://example.com/"),
    })
    entries, errors = discover_sitemap("https://example.com/", "Sitemap: https://example.com/a.xml", 1, "test")
    assert [entry["url"] for entry in entries] == ["https://example.com/"]
    assert errors == []
    assert sorted(fetched) == ["https://example.com/a.xml", "https://example.com/b.xml", "https://example.com/pages.xml"]

def test_invalid_sitemap_is_reported(monkeypatch):
    class Response:
        content = b"<broken>"
        is_redirect = False
        def raise_for_status(self): pass
    monkeypatch.setattr("crawler.sitemap.requests.get", lambda *args, **kwargs: Response())
    entries, errors = discover_sitemap("https://example.com/", "", 1, "test")
    assert entries == []
    assert errors

@pytest.mark.parametrize("namespace", [
    "http://www.sitemaps.org/schemas/sitemap/0.9",
    "https://www.sitemaps.org/schemas/sitemap/0.9",  # a common typo of the standard one
    "http://www.google.com/schemas/sitemap/0.84",  # the pre-standard Google namespace
    None,
])
def test_sitemaps_are_read_whatever_their_namespace(monkeypatch, namespace):
    xmlns = f' xmlns="{namespace}"' if namespace else ""
    _serve(monkeypatch, {
        "https://example.com/sitemap.xml": f"<sitemapindex{xmlns}><sitemap><loc> https://example.com/pages.xml </loc></sitemap></sitemapindex>".encode(),
        "https://example.com/pages.xml": f"<urlset{xmlns}><url><loc>https://example.com/about</loc><lastmod>2026-01-02</lastmod></url></urlset>".encode(),
    })
    entries, errors = discover_sitemap("https://example.com/", "", 1, "test")
    assert entries == [{"url": "https://example.com/about", "lastmod": "2026-01-02"}]
    assert errors == []

def test_robots_sitemap_lines_allow_comments_spacing_and_relative_urls(monkeypatch):
    fetched = _serve(monkeypatch, {
        "https://example.com/a.xml": _urlset("https://example.com/one"),
        "https://example.com/b.xml": _urlset("https://example.com/two"),
    })
    robots = "\n".join([
        "User-agent: *",
        "  Sitemap: https://example.com/a.xml  # main sitemap",
        "sitemap : /b.xml",
        "# Sitemap: https://example.com/commented-out.xml",
    ])
    entries, errors = discover_sitemap("https://example.com/", robots, 1, "test")
    assert [entry["url"] for entry in entries] == ["https://example.com/one", "https://example.com/two"]
    assert errors == []
    assert fetched == ["https://example.com/a.xml", "https://example.com/b.xml"]

def test_an_empty_sitemap_line_keeps_the_default_location(monkeypatch):
    fetched = _serve(monkeypatch, {"https://example.com/sitemap.xml": _urlset("https://example.com/")})
    entries, errors = discover_sitemap("https://example.com/", "Sitemap:\n", 1, "test")
    assert [entry["url"] for entry in entries] == ["https://example.com/"]
    assert fetched == ["https://example.com/sitemap.xml"]

def test_a_gzipped_sitemap_is_read(monkeypatch):
    import gzip
    packed = gzip.compress(_urlset("https://example.com/about"))
    _serve(monkeypatch, {"https://example.com/sitemap.xml.gz": packed, "https://example.com/cut.xml.gz": packed[:20]})
    robots = "Sitemap: https://example.com/cut.xml.gz\nSitemap: https://example.com/sitemap.xml.gz"
    entries, errors = discover_sitemap("https://example.com/", robots, 1, "test")
    assert [entry["url"] for entry in entries] == ["https://example.com/about"]
    assert len(errors) == 1 and "cut.xml.gz" in errors[0]

def test_private_sitemap_addresses_are_not_fetched(monkeypatch):
    fetched = _serve(monkeypatch, {
        "https://example.com/moved.xml": "http://internal.test/secret.xml",
        "https://example.com/old.xml": "/new.xml",
        "https://example.com/new.xml": _urlset("https://example.com/about"),
        "http://internal.test/secret.xml": _urlset("https://example.com/secret"),
    })
    robots = "\n".join(f"Sitemap: {url}" for url in ("http://internal.test/secret.xml", "http://localhost/s.xml", "https://example.com/moved.xml", "https://example.com/old.xml"))
    entries, errors = discover_sitemap("https://example.com/", robots, 1, "test")
    assert [entry["url"] for entry in entries] == ["https://example.com/about"]
    assert len(errors) == 3
    assert fetched == ["https://example.com/moved.xml", "https://example.com/old.xml", "https://example.com/new.xml"]
