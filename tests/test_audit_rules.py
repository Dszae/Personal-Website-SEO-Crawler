from analyzers.audit import audit
from crawler.models import CrawlResult, PageRecord


def _page(path="/", **fields):
    return PageRecord(**{"url": f"https://example.com{path}", "fetched": True, "title": f"Example page {path}", "h1": [path], "word_count": 200, **fields})


def _titles(*pages):
    return [f.title for f in audit(CrawlResult("https://example.com/", "", pages=list(pages)), {"allowed_domains": ["example.com"], "brand_name": "Example"})]


def _jsonld(data):
    return [{"raw": "", "valid": True, "data": data}]


def test_jsonld_graph_nodes_are_checked():
    graph = {"@context": "https://schema.org", "@graph": [{"@type": "WebSite"}, {"@type": "Person"}]}
    titles = _titles(_page(structured_data=_jsonld(graph)))
    assert "JSON-LD is missing context or type" not in titles
    assert "Person JSON-LD is missing a name" in titles


def test_person_is_found_in_a_list_of_types():
    node = {"@context": "https://schema.org", "@type": ["Person", "Patient"]}
    assert "Person JSON-LD is missing a name" in _titles(_page(structured_data=_jsonld(node)))


def test_robots_none_counts_as_noindex():
    title = "Page sends a noindex directive"
    assert title in _titles(_page(robots="none"))
    assert title in _titles(_page(x_robots_tag="googlebot: none"))
    assert title in _titles(_page(robots="NoIndex, follow"))
    assert title not in _titles(_page(robots="index, max-image-preview:none"))


def test_only_failed_targets_are_broken_links():
    def broken(**target):
        home = _page(internal_links=[{"url": "https://example.com/x", "anchor": "X"}])
        return "Broken internal link" in _titles(home, PageRecord(url="https://example.com/x", **target))
    assert not broken(error="Blocked by robots.txt")
    assert not broken(status_code=200, error="Response exceeded configured size limit")
    assert broken(status_code=404, error="HTTP 404")
    assert broken(error="Connection refused")


def test_a_sitemap_url_with_an_error_is_reported():
    gone = PageRecord(url="https://example.com/gone", in_sitemap=True, status_code=404, error="HTTP 404")
    assert "Sitemap URL returns an error" in _titles(_page(), gone)


def test_a_redirect_is_not_a_duplicate_of_its_target():
    same = {"title": "The new page title", "h1": ["New"], "meta_description": "d", "text_hash": "abc"}
    new = _page("/new", final_url="https://example.com/new", **same)
    old = _page("/old", final_url="https://example.com/new", **same)
    copy = _page("/copy", final_url="https://example.com/copy", **same)
    assert not [t for t in _titles(old, new) if t.startswith("Duplicate")]
    assert _titles(old, new, copy).count("Duplicate title") == 2


def test_a_slow_page_keeps_its_finding_id_between_scans():
    def slow_id(ms):
        result = CrawlResult("https://example.com/", "", pages=[_page(response_ms=ms)])
        return [f.stable_id for f in audit(result, {"allowed_domains": ["example.com"]}) if f.title == "Slow HTTP response"]
    assert slow_id(3100.5) == slow_id(4200.0) != []
