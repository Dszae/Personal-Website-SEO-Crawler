import hashlib
import json
import re
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urljoin, urlsplit
from crawler.models import CrawlResult, Finding
from crawler.url_normalizer import normalize_url

SEVERITY_SCORE = {"Critical": 100, "High": 75, "Medium": 50, "Low": 25, "Informational": 5}

def _finding(kind, title, severity, category, page, evidence, why, recommendation, confidence="High", confirmed=True, key=None):
    # key replaces the evidence in the id when the evidence differs on every scan.
    key = f"{kind}:{page.url}:{evidence if key is None else key}"
    return Finding(hashlib.sha1(key.encode()).hexdigest()[:16], title, severity, category, page.url, evidence, why, recommendation, confidence, confirmed, score=SEVERITY_SCORE[severity])

def _home_url(target_url: str) -> str:
    # Page URLs are stored normalized ("https://example.com/"), the target URL
    # as it was typed ("https://Example.com"), so compare in normalized form.
    try:
        return normalize_url(target_url)
    except ValueError:
        return target_url

def _lastmod_window(value: str) -> tuple[datetime, datetime]:
    """The span a sitemap lastmod covers. sitemaps.org uses W3C Datetime, which
    may stop at the year ("2026") or the month ("2026-01"); those cover the
    whole year or month, a full date or timestamp covers one instant.
    Raises ValueError for a value that is not a W3C Datetime."""
    value = value.strip()
    if re.fullmatch(r"\d{4}", value):
        start = datetime(int(value), 1, 1, tzinfo=timezone.utc)
        return start, start.replace(year=start.year + 1)
    if re.fullmatch(r"\d{4}-\d{2}", value):
        year, month = map(int, value.split("-"))
        start = datetime(year, month, 1, tzinfo=timezone.utc)
        return start, start.replace(year=year + 1, month=1) if month == 12 else start.replace(month=month + 1)
    moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if moment.tzinfo is None: moment = moment.replace(tzinfo=timezone.utc)
    return moment, moment

def _http_date(value: str) -> datetime | None:
    try:
        parsed = parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError):
        return None
    # "-0000" parses as naive; HTTP dates are always UTC (RFC 9110).
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)

def _jsonld_nodes(data) -> list:
    """The objects in a block, with @graph members inheriting the outer @context."""
    nodes = []
    for item in data if isinstance(data, list) else [data]:
        if isinstance(item, dict) and isinstance(item.get("@graph"), list):
            nodes.extend({"@context": item.get("@context"), **node} if isinstance(node, dict) else node for node in item["@graph"])
        else:
            nodes.append(item)
    return nodes

def _blocks_indexing(value: str) -> bool:
    value = value.lower()
    # "none" means "noindex, nofollow"; an X-Robots-Tag may name a bot first ("googlebot: none").
    return "noindex" in value or any(
        part.rsplit(":", 1)[-1].strip() == "none" and not part.strip().startswith("max-image-preview")
        for part in value.split(","))

def audit(result: CrawlResult, settings: dict) -> list[Finding]:
    findings = []
    home_url = _home_url(result.target_url)
    pages = [p for p in result.pages if p.fetched]
    page_by_url = {p.url: p for p in result.pages}
    for source in pages:
        for link in source.internal_links:
            target = page_by_url.get(link["url"])
            if target and (target.status_code >= 400 if target.status_code else target.error not in {"", "Blocked by robots.txt"}):
                findings.append(_finding("broken-internal-link", "Broken internal link", "High", "Links", source, f"{link['url']} returned {target.status_code or target.error}.", "Broken internal links interrupt navigation and prevent crawlers from reaching the target page.", "Repair the target URL or remove the link.", "High", True))
    # Several crawled URLs can redirect to one page; count that page once below.
    page_by_final = {}
    for page in pages:
        final = page.final_url or page.url
        if final not in page_by_final or page.url == final: page_by_final[final] = page
    distinct = {page.url for page in page_by_final.values()}
    title_groups = defaultdict(list); description_groups = defaultdict(list); h1_groups = defaultdict(list); hash_groups = defaultdict(list)
    for page in pages:
        if not page.title:
            findings.append(_finding("missing-title", "Missing page title", "High", "Technical SEO", page, "No non-empty <title> was found.", "Titles help users and search engines understand page purpose.", "Add a unique, descriptive title for this page."))
        elif len(page.title) < 15 or len(page.title) > 65:
            findings.append(_finding("title-length", "Unusual title length", "Low", "Content", page, f"Title length is {len(page.title)} characters.", "Very short or long titles may communicate page intent less clearly.", "Review the title for clarity and concise page-specific wording.", "Medium", False))
        if page.url in distinct: title_groups[page.title.strip().lower()].append(page)
        if not page.meta_description:
            findings.append(_finding("missing-description", "Missing meta description", "Medium", "Technical SEO", page, "No meta description was found in fetched HTML.", "Search engines may generate their own snippets; a useful description can communicate relevance.", "Add a unique, accurate description for this page."))
        elif len(page.meta_description) < 50 or len(page.meta_description) > 170:
            findings.append(_finding("description-length", "Unusual meta description length", "Low", "Content", page, f"Description length is {len(page.meta_description)} characters.", "Descriptions outside common display ranges may be truncated or underspecified.", "Review the copy for clarity and page-specific relevance.", "Medium", False))
        if page.url in distinct: description_groups[page.meta_description.strip().lower()].append(page)
        if not page.h1:
            findings.append(_finding("missing-h1", "Missing H1 heading", "Medium", "Content", page, "No H1 was found.", "A meaningful primary heading improves document structure and usability.", "Add one descriptive H1 that reflects the page topic."))
        elif len(page.h1) > 1:
            findings.append(_finding("multiple-h1", "Multiple H1 headings", "Low", "Content", page, f"Found {len(page.h1)} H1 elements.", "Multiple H1s are a review recommendation, not automatically a Google penalty.", "Confirm the heading hierarchy is intentional and clear.", "High", True))
        if page.url in distinct: h1_groups["|".join(x.lower() for x in page.h1)].append(page)
        if not page.canonical:
            findings.append(_finding("missing-canonical", "Missing canonical URL", "Low", "Indexability", page, "No canonical link element was found.", "Canonical signals can help consolidate duplicate URL variants.", "Add a self-referencing canonical where canonicalization is needed.", "Medium", False))
        else:
            try:
                canonical = normalize_canonical(page.canonical, page.url)
                if urlsplit(canonical).hostname not in settings.get("allowed_domains", []):
                    findings.append(_finding("external-canonical", "Canonical points outside allowed domain", "High", "Indexability", page, canonical, "An unexpected canonical can consolidate signals away from this site.", "Verify the canonical target and keep it within the intended site domain."))
            except ValueError:
                findings.append(_finding("invalid-canonical", "Invalid canonical URL", "High", "Indexability", page, page.canonical, "Invalid canonical values cannot reliably consolidate URL signals.", "Use an absolute or valid site-relative HTTP(S) canonical URL."))
        for block in page.structured_data:
            if not block.get("valid", True):
                findings.append(_finding("invalid-jsonld", "Invalid JSON-LD", "Medium", "Structured Data", page, block.get("error", "JSON-LD could not be parsed."), "Malformed JSON-LD cannot be interpreted by crawlers or structured-data tools.", "Fix the JSON syntax and validate the block with a dedicated structured-data validator."))
                continue
            for item in _jsonld_nodes(block.get("data")):
                if not isinstance(item, dict):
                    findings.append(_finding("jsonld-shape", "Unsupported JSON-LD shape", "Low", "Structured Data", page, "A JSON-LD block did not contain an object.", "Structured-data consumers generally expect typed objects.", "Use a typed JSON-LD object or remove the unused block.", "Medium", False))
                    continue
                if not item.get("@context") or not item.get("@type"):
                    findings.append(_finding("jsonld-required-fields", "JSON-LD is missing context or type", "Low", "Structured Data", page, f"@context={bool(item.get('@context'))}, @type={bool(item.get('@type'))}.", "Context and type are needed to interpret JSON-LD vocabulary.", "Add the appropriate @context and @type, then validate the markup."))
                types = item.get("@type")
                if "Person" in (types if isinstance(types, list) else [types]) and not item.get("name"):
                    findings.append(_finding("person-schema-name", "Person JSON-LD is missing a name", "Medium", "Personal Brand", page, "A Person object has no name field.", "A person entity cannot be clearly identified without a name.", "Add the verified person's name if this markup is factually justified."))
        jsonld_blocks = [json.dumps(block.get("data"), sort_keys=True) for block in page.structured_data if block.get("valid", True) and block.get("data") is not None]
        if len(jsonld_blocks) != len(set(jsonld_blocks)):
            findings.append(_finding("duplicate-jsonld", "Duplicate JSON-LD blocks", "Low", "Structured Data", page, f"Found {len(jsonld_blocks) - len(set(jsonld_blocks))} repeated JSON-LD block(s).", "Repeated structured-data blocks can create maintenance and interpretation ambiguity.", "Keep one authoritative block for each entity or intentionally distinct type."))
        if _blocks_indexing(page.robots) or _blocks_indexing(page.x_robots_tag):
            findings.append(_finding("noindex", "Page sends a noindex directive", "Medium", "Indexability", page, f"robots={page.robots!r}, X-Robots-Tag={page.x_robots_tag!r}", "This crawl evidence indicates the page requests exclusion, but does not prove Google index status.", "Confirm this directive is intentional for the page."))
        for image in page.images:
            if image.get("alt") is None:
                findings.append(_finding("image-alt", "Image missing alt attribute", "Medium", "Images", page, image.get("url", ""), "The image has no alt attribute.", "Add concise descriptive alt text, or use alt=\"\" when the image is intentionally decorative."))
        if "og:title" not in page.social or "og:description" not in page.social:
            findings.append(_finding("social-metadata", "Incomplete Open Graph metadata", "Low", "Technical SEO", page, "og:title or og:description is missing.", "Social metadata helps control how shared pages are represented.", "Add page-specific Open Graph title and description."))
        if page.incoming_links == 0 and page.url != home_url:
            findings.append(_finding("orphan-candidate", "Orphan page candidate", "Medium", "Links", page, "No incoming internal links were discovered in this crawl.", "Pages without discovered internal links may be harder to reach; incomplete JavaScript rendering can affect this result.", "Add an intentional internal link from a relevant page.", "Medium", False))
        if not page.internal_links:
            findings.append(_finding("no-outgoing-links", "No outgoing internal links", "Low", "Links", page, "No internal links were discovered.", "Internal links help users and crawlers navigate the site.", "Add relevant navigation or contextual links where useful.", "Medium", False))
        if page.response_ms > 3000:
            findings.append(_finding("slow-response", "Slow HTTP response", "Medium", "Performance", page, f"Response time was {page.response_ms} ms.", "Response time is a basic signal, not a full Core Web Vitals or mobile usability measurement.", "Profile server and resource delivery; validate with real-user or Lighthouse measurements.", "High", True, key=""))
        if page.word_count < 80 and page.url not in {home_url, urljoin(home_url, "/contact")}:
            findings.append(_finding("thin-content", "Thin-content candidate", "Low", "Content", page, f"Only {page.word_count} visible words remained after boilerplate removal.", "Short utility pages can be valid; this is a review candidate, not an automatic quality judgment.", "Confirm the page serves a distinct user purpose and add useful detail if needed.", "Medium", False))
        if page.in_sitemap and page.sitemap_lastmod:
            try:
                window_start, window_end = _lastmod_window(page.sitemap_lastmod)
            except ValueError:
                findings.append(_finding("invalid-lastmod", "Invalid sitemap lastmod", "Low", "Indexability", page, page.sitemap_lastmod, "Malformed lastmod values are not reliable freshness metadata.", "Use an ISO 8601 date or timestamp in the sitemap.", "High", True))
            else:
                # A malformed Last-Modified header is the server's problem, not
                # the sitemap's, so it only skips the comparison.
                header_date = _http_date(page.last_modified) if page.last_modified else None
                tolerance = timedelta(days=1)
                if header_date and not window_start - tolerance <= header_date <= window_end + tolerance:
                    findings.append(_finding("sitemap-lastmod-mismatch", "Sitemap lastmod differs from HTTP Last-Modified", "Low", "Indexability", page, f"sitemap={page.sitemap_lastmod}, HTTP Last-Modified={page.last_modified}", "Conflicting freshness signals reduce confidence in the published modification date.", "Update the sitemap or response header so the dates reflect the actual content change.", "High", True))
    for label, groups in (("title", title_groups), ("description", description_groups), ("H1", h1_groups)):
        for value, group in groups.items():
            if value and len(group) > 1:
                for page in group:
                    severity = "Medium" if label in {"title", "description"} else "Low"
                    findings.append(_finding(f"duplicate-{label}", f"Duplicate {label}", severity, "Content", page, f"Shared with {len(group) - 1} other page(s): {value[:120]}", "Repeated page signals can make page differentiation less clear.", f"Make the {label} unique where the pages serve different purposes.", "High", True))
    for page in pages:
        if page.text_hash and page.url in distinct: hash_groups[page.text_hash].append(page)
    # Exact duplicate text groups are evaluated after hashes are collected.
    for value, group in hash_groups.items():
        if value and len(group) > 1:
            for page in group:
                findings.append(_finding("duplicate-content", "Duplicate page content", "Medium", "Content", page, f"Exact normalized text hash shared by {len(group)} pages.", "Identical content across URLs can make the preferred URL unclear.", "Consolidate, differentiate, or canonicalize the duplicate pages."))
    # Error responses are not in `pages`, which holds only pages that were parsed.
    for page in result.pages:
        if page.in_sitemap and page.status_code and page.status_code >= 400:
            findings.append(_finding("sitemap-error", "Sitemap URL returns an error", "High", "Indexability", page, f"Sitemap-listed URL returned HTTP {page.status_code}.", "Sitemaps should identify canonical, reachable URLs.", "Remove or repair the URL in the sitemap."))
    for link in result.external_links:
        if link.get("error") or (link.get("status_code") and link["status_code"] >= 400):
            findings.append(_finding("broken-external-link", "Broken external link", "Low", "Links", _page_for_url(result, link.get("source", "")), f"{link.get('url')} returned {link.get('status_code') or link.get('error')}.", "Broken outbound links can reduce trust and create a poor user experience.", "Update or remove the external link.", "High", True))
    brand = settings.get("brand_name", "Dipesh Sapkota").lower()
    home = next((p for p in pages if p.url == home_url), None)
    if home and brand not in (home.title + " " + home.meta_description + " " + " ".join(home.h1)).lower():
        findings.append(_finding("brand-identity", "Homepage identity is not explicit", "Medium", "Personal Brand", home, f"The configured brand name {settings.get('brand_name')!r} was not found in title, description, or H1.", "Clear identity helps visitors and search systems understand who the site represents.", "Use the verified professional name in descriptive homepage metadata or a meaningful H1.", "High", True))
    about = [p for p in pages if "/about" in p.url]
    if not about:
        findings.append(_finding("about-discoverability", "About page not discovered", "Low", "Personal Brand", result.pages[0] if result.pages else _stub(result.target_url), "No URL containing /about was discovered.", "An about page can provide context for a personal portfolio.", "Add or link an about page if it is part of the intended site structure.", "Medium", False))
    # The same issue repeated on one page (a logo without alt in the header and
    # the footer, one broken link in two menus) yields the same stable_id. Keep
    # one: the id is the findings table's primary key, and a repeat made the
    # whole scan fail to save.
    unique = {}
    for finding in findings:
        unique.setdefault(finding.stable_id, finding)
    return sorted(unique.values(), key=lambda f: (-f.score, f.category, f.url))

def normalize_canonical(value: str, base: str) -> str:
    candidate = urljoin(base, value)
    parts = urlsplit(candidate)
    if parts.scheme not in {"http", "https"} or not parts.netloc: raise ValueError("canonical is not HTTP(S)")
    return candidate

def _stub(url):
    from crawler.models import PageRecord
    return PageRecord(url=url)

def _page_for_url(result: CrawlResult, url: str):
    return next((page for page in result.pages if page.url == url), _stub(url or result.target_url))
