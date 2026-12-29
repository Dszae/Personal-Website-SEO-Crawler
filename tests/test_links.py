from crawler.link_extractor import parse_html

def test_html_link_and_alt_extraction():
    data = parse_html(b'<html><head><title>Home</title></head><body><h1>Home</h1><a href="/about">About</a><img src="x.jpg"></body></html>', 'https://example.com/', 'example.com')
    assert data['internal_links'][0]['url'] == 'https://example.com/about'
    assert data['images'][0]['alt'] is None

def test_links_are_classified_by_host_not_port_or_userinfo():
    html = (
        b'<a href="/about">About</a>'
        b'<a href="https://example.com:8443/blog">Blog</a>'
        b'<a href="https://Example.COM/contact">Contact</a>'
        b'<a href="https://user@example.com/login">Login</a>'
        b'<a href="https://example.com./docs">Docs</a>'
        b'<a href="https://other.org/">Other</a>'
        b'<a href="https://example.com.evil.net/">Lookalike</a>'
    )
    # A site served on a non-default port: every resolved URL carries ":8443".
    data = parse_html(html, 'https://example.com:8443/', 'example.com')
    assert [link['anchor'] for link in data['internal_links']] == ['About', 'Blog', 'Contact', 'Login', 'Docs']
    assert [link['anchor'] for link in data['external_links']] == ['Other', 'Lookalike']

def test_canonical_rel_is_matched_case_insensitively():
    for rel in (b'canonical', b'Canonical', b'CANONICAL'):
        html = b'<link rel="' + rel + b'" href="https://example.com/x">'
        assert parse_html(html, 'https://example.com/', 'example.com')['canonical'] == 'https://example.com/x', rel
    # A different relation that merely contains the word is not canonical.
    assert parse_html(b'<link rel="noncanonical" href="https://example.com/y">', 'https://example.com/', 'example.com')['canonical'] == ''

def test_jsonld_is_found_whatever_the_type_spelling():
    html = (
        b'<script type="application/ld+json">{"@type": "Person", "name": "A"}</script>'
        b'<script type="application/ld+json; charset=utf-8">{"@type": "WebSite"}</script>'
        b'<script type="Application/LD+JSON">{"@type": "Organization"}</script>'
        b'<script type="application/json">{"not": "structured data"}</script>'
    )
    data = parse_html(html, 'https://example.com/', 'example.com')
    assert [block['data']['@type'] for block in data['jsonld']] == ['Person', 'WebSite', 'Organization']

def test_lazy_loaded_images_report_their_own_url():
    # Lazy-loading markup leaves src empty; the image is in data-src or srcset.
    html = (
        b'<img data-src="/hero.jpg" alt="">'
        b'<img srcset="/card.jpg 1x, /card@2x.jpg 2x" alt="Card">'
        b'<img data-srcset="/thumb.webp 320w, /thumb-lg.webp 640w">'
        b'<img src="/plain.png" data-src="/ignored.png">'
        b'<img alt="no source at all">'
    )
    data = parse_html(html, 'https://example.com/page', 'example.com')
    assert [image['url'] for image in data['images']] == [
        'https://example.com/hero.jpg',
        'https://example.com/card.jpg',
        'https://example.com/thumb.webp',
        'https://example.com/plain.png',
        '',
    ]

def test_relative_urls_resolve_against_the_base_element():
    # <base href> sets the base URL for every relative link and image (HTML spec).
    html = b'<html><head><base href="/docs/"></head><body><a href="intro">Intro</a><img src="diagram.png" alt="Diagram"></body></html>'
    data = parse_html(html, 'https://example.com/', 'example.com')
    assert data['internal_links'][0]['url'] == 'https://example.com/docs/intro'
    assert data['images'][0]['url'] == 'https://example.com/docs/diagram.png'
    # A base that is not HTTP(S) is ignored, as browsers ignore it.
    data = parse_html(b'<base href="javascript:void(0)"><a href="/about">About</a>', 'https://example.com/', 'example.com')
    assert data['internal_links'][0]['url'] == 'https://example.com/about'

def test_a_malformed_url_does_not_lose_the_page():
    html = b'<base href="http://["><title>Home</title><a href="http://[">Bad</a><a href="/ok#top">Good</a><img src="http://[">'
    data = parse_html(html, 'https://example.com/', 'example.com')
    assert data['title'] == 'Home'
    assert [link['url'] for link in data['internal_links']] == ['https://example.com/ok']
    assert data['images'][0]['url'] == ''
