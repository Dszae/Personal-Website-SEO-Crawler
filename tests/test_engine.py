"""Runs the crawl loop against pages held in memory."""
from urllib.robotparser import RobotFileParser

import pytest

from crawler.engine import CrawlEngine


class _Raw:
    def __init__(self, body):
        self.body = body

    def read(self, amount):
        return self.body[:amount]


class _Response:
    status_code = 200
    headers = {"Content-Type": "text/html"}
    is_redirect = is_permanent_redirect = False

    def __init__(self, url, body):
        self.url, self.raw = url, _Raw(body)

    def close(self):
        pass


@pytest.fixture
def crawl(monkeypatch):
    def run(site, robots="", **settings):
        parser = RobotFileParser()
        parser.parse(robots.splitlines())
        monkeypatch.setattr("crawler.engine.load_robots", lambda *args: (parser, robots, ""))
        monkeypatch.setattr("crawler.engine.validate_public_url", lambda *args, **kwargs: None)
        engine = CrawlEngine({"user_agent": "test", "target_url": "https://example.com/", "allowed_domains": ["example.com"], "timeout": 1, "max_pages": 10, "max_depth": 3, "check_sitemap": False, **settings})
        monkeypatch.setattr(engine.session, "get", lambda url, **kwargs: _Response(url, site[url.removeprefix("https://example.com")]))
        return engine.crawl()
    return run


def test_robots_blocked_urls_do_not_use_up_the_page_limit(crawl):
    site = {"/": b'<a href="/x/1">1</a><a href="/x/2">2</a><a href="/about">About</a>', "/about": b"<title>About</title>"}
    result = crawl(site, robots="User-agent: *\nDisallow: /x/", max_pages=2)
    assert [p.url for p in result.pages if p.fetched] == ["https://example.com/", "https://example.com/about"]


def test_a_page_linking_to_itself_has_no_incoming_links(crawl):
    result = crawl({"/": b'<a href="/">Home</a><a href="/a">A</a>', "/a": b'<a href="/a">A</a>'})
    assert {p.url: p.incoming_links for p in result.pages} == {"https://example.com/": 0, "https://example.com/a": 1}


def test_the_pagespeed_key_is_not_kept_with_the_scan(crawl, monkeypatch):
    used = []
    monkeypatch.setattr("crawler.engine.run_pagespeed", lambda url, key, timeout: used.append(key) or {"status": "ok"})
    result = crawl({"/": b"<title>Home</title>"}, pagespeed_api_key="not-a-real-key")
    assert used == ["not-a-real-key"]
    assert "not-a-real-key" not in str(result.settings)
