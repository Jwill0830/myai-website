#!/usr/bin/env python3
"""Validate the get-solas.com static site without network access.

Checks every .html file for structure, internal href/src targets (including
GitHub Pages pretty URLs and same-site absolute links), and basic hygiene
(secrets, meta tags, https canonicals, SEO tags, referrer/CSP meta, and
target=_blank rel tokens). Also validates sitemap.xml, robots.txt, and
.well-known/security.txt. External URLs are never fetched.

Usage:
  python3 scripts/validate_site.py
  python3 scripts/validate_site.py --root /path/to/site
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from typing import Iterable
import xml.etree.ElementTree as ET
from urllib.parse import unquote, urlparse

VOID_TAGS = frozenset(
    {
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "param",
        "source",
        "track",
        "wbr",
    }
)

SKIP_SCHEMES = frozenset({"mailto", "tel", "sms", "javascript", "data", "blob"})

DEFAULT_SITE_HOSTS = frozenset(
    {
        "get-solas.com",
        "www.get-solas.com",
        "jwill0830.github.io",
    }
)

GITHUB_PAGES_PREFIXES = {
    "jwill0830.github.io": "/myai-website",
}

SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("AWS access key", re.compile(r"AKIA[0-9A-Z]{16}")),
    ("GitHub personal access token", re.compile(r"ghp_[A-Za-z0-9]{36}")),
    ("GitHub fine-grained token", re.compile(r"github_pat_[A-Za-z0-9_]{22,}")),
    ("Slack token", re.compile(r"xox[baprs]-[A-Za-z0-9-]{10,}")),
    (
        "private key",
        re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"),
    ),
    (
        "generic secret assignment",
        re.compile(
            r"""(?i)(?:api[_-]?key|secret[_-]?key|access[_-]?token|auth[_-]?token)\s*[:=]\s*['"][A-Za-z0-9_\-]{16,}['"]"""
        ),
    ),
)

META_TAG_RE = re.compile(r"<meta\b([^>]*?)(/?)>", re.IGNORECASE | re.DOTALL)
ATTR_RE = re.compile(
    r"""([^\s=/>]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'=<>`]+)))?""",
    re.IGNORECASE,
)
CANONICAL_LINK_RE = re.compile(
    r"""<link\b[^>]*\brel\s*=\s*['"]canonical['"][^>]*>""",
    re.IGNORECASE | re.DOTALL,
)
HREF_IN_TAG_RE = re.compile(
    r"""\bhref\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))""",
    re.IGNORECASE,
)
LINK_TAG_RE = re.compile(r"<link\b([^>]*?)(/?)>", re.IGNORECASE | re.DOTALL)
ANCHOR_TAG_RE = re.compile(r"<a\b([^>]*)>", re.IGNORECASE | re.DOTALL)

SITE_ORIGIN = "https://get-solas.com"
EXPECTED_CANONICALS = {
    "index.html": f"{SITE_ORIGIN}/",
    "Marketing.html": f"{SITE_ORIGIN}/",
    "privacy.html": f"{SITE_ORIGIN}/privacy",
    "tos.html": f"{SITE_ORIGIN}/tos",
    "aup.html": f"{SITE_ORIGIN}/aup",
    "CustomerSupport.html": f"{SITE_ORIGIN}/CustomerSupport",
    "delete-account.html": f"{SITE_ORIGIN}/delete-account",
}
REQUIRED_SITEMAP_URLS = (
    f"{SITE_ORIGIN}/",
    f"{SITE_ORIGIN}/privacy",
    f"{SITE_ORIGIN}/tos",
    f"{SITE_ORIGIN}/aup",
    f"{SITE_ORIGIN}/CustomerSupport",
    f"{SITE_ORIGIN}/delete-account",
)
REQUIRED_SITEMAP_LASTMOD = "2026-12-24"
REQUIRED_REFERRER_POLICY = "strict-origin-when-cross-origin"
REQUIRED_REFERRER = REQUIRED_REFERRER_POLICY
REQUIRED_SECURITY_CONTACTS = (
    "mailto:privacy@get-solas.com",
    "mailto:support@get-solas.com",
)
REQUIRED_SECURITY_EXPIRES = "2027-12-31T23:59:59.000Z"
REQUIRED_SECURITY_CANONICAL = f"{SITE_ORIGIN}/.well-known/security.txt"

SKIP_DIR_NAMES = frozenset({".git", ".github", "__pycache__", "node_modules"})
TEXT_SUFFIXES = frozenset(
    {
        ".html",
        ".htm",
        ".css",
        ".js",
        ".json",
        ".txt",
        ".md",
        ".yml",
        ".yaml",
        ".svg",
        ".xml",
        ".py",
        "",
    }
)


@dataclass(frozen=True)
class Issue:
    path: str
    line: int
    code: str
    message: str

    def format(self) -> str:
        loc = f"{self.path}:{self.line}" if self.line else self.path
        return f"{loc}: [{self.code}] {self.message}"


@dataclass
class ParsedPage:
    path: Path
    rel: str
    issues: list[Issue] = field(default_factory=list)
    ids: set[str] = field(default_factory=set)
    refs: list[tuple[int, str, str]] = field(default_factory=list)  # line, attr, value
    has_doctype: bool = False
    has_html: bool = False
    has_head: bool = False
    has_body: bool = False
    has_title: bool = False
    title_text: str = ""
    html_lang: str | None = None
    has_charset: bool = False
    has_viewport: bool = False
    in_title: bool = False
    stack: list[tuple[str, int]] = field(default_factory=list)


class SiteHTMLParser(HTMLParser):
    def __init__(self, page: ParsedPage) -> None:
        super().__init__(convert_charrefs=True)
        self.page = page

    def handle_decl(self, decl: str) -> None:
        if decl.lower().startswith("doctype"):
            self.page.has_doctype = True
            if "html" not in decl.lower():
                self._issue("html-doctype", f"DOCTYPE must be HTML, found {decl!r}")

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._start(tag, attrs, self_closing=False)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._start(tag, attrs, self_closing=True)

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        line = self.getpos()[0]
        if tag in VOID_TAGS:
            return
        if tag == "title":
            self.page.in_title = False
        if not self.page.stack:
            self.page.issues.append(
                Issue(self.page.rel, line, "html-unexpected-close", f"Unexpected closing tag </{tag}>")
            )
            return
        open_tag, open_line = self.page.stack[-1]
        if open_tag != tag:
            self.page.issues.append(
                Issue(
                    self.page.rel,
                    line,
                    "html-mismatch",
                    f"Closing tag </{tag}> does not match open <{open_tag}> from line {open_line}",
                )
            )
            # Recover by popping until we find a match, if present.
            names = [name for name, _ in self.page.stack]
            if tag in names:
                while self.page.stack and self.page.stack[-1][0] != tag:
                    leftover, leftover_line = self.page.stack.pop()
                    self.page.issues.append(
                        Issue(
                            self.page.rel,
                            leftover_line,
                            "html-unclosed",
                            f"Unclosed <{leftover}> (closed while matching </{tag}>)",
                        )
                    )
                if self.page.stack and self.page.stack[-1][0] == tag:
                    self.page.stack.pop()
            return
        self.page.stack.pop()

    def handle_data(self, data: str) -> None:
        if self.page.in_title:
            self.page.title_text += data

    def _start(
        self,
        tag: str,
        attrs: list[tuple[str, str | None]],
        self_closing: bool,
    ) -> None:
        tag = tag.lower()
        line = self.getpos()[0]
        attr_map = {name.lower(): (value if value is not None else "") for name, value in attrs}

        if tag == "html":
            self.page.has_html = True
            self.page.html_lang = attr_map.get("lang")
        elif tag == "head":
            self.page.has_head = True
        elif tag == "body":
            self.page.has_body = True
        elif tag == "title":
            self.page.has_title = True
            self.page.in_title = True
        elif tag == "meta":
            charset = attr_map.get("charset", "")
            if charset:
                self.page.has_charset = True
            http_equiv = attr_map.get("http-equiv", "").lower()
            content = attr_map.get("content", "")
            if http_equiv == "content-type" and "charset=" in content.lower():
                self.page.has_charset = True
            if attr_map.get("name", "").lower() == "viewport":
                self.page.has_viewport = True

        element_id = attr_map.get("id")
        if element_id:
            if element_id in self.page.ids:
                self.page.issues.append(
                    Issue(self.page.rel, line, "html-duplicate-id", f'Duplicate id="{element_id}"')
                )
            self.page.ids.add(element_id)

        for attr_name in ("href", "src"):
            if attr_name in attr_map:
                self.page.refs.append((line, attr_name, attr_map[attr_name]))

        if tag not in VOID_TAGS and not self_closing:
            self.page.stack.append((tag, line))

    def _issue(self, code: str, message: str) -> None:
        self.page.issues.append(Issue(self.page.rel, self.getpos()[0], code, message))


def iter_html_files(root: Path) -> list[Path]:
    files: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [name for name in dirnames if name not in SKIP_DIR_NAMES and not name.startswith(".")]
        for filename in filenames:
            if filename.lower().endswith(".html"):
                files.append(Path(dirpath) / filename)
    return sorted(files)


def iter_scan_files(root: Path) -> Iterable[Path]:
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [name for name in dirnames if name not in {".git", "__pycache__", "node_modules"}]
        for filename in filenames:
            path = Path(dirpath) / filename
            if path.suffix.lower() in TEXT_SUFFIXES or path.name in {"CNAME", "LICENSE"}:
                yield path


def rel_to_root(root: Path, path: Path) -> str:
    return path.resolve().relative_to(root.resolve()).as_posix()


def read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def parse_html_file(root: Path, path: Path) -> ParsedPage:
    page = ParsedPage(path=path, rel=rel_to_root(root, path))
    raw = read_text(path)
    parser = SiteHTMLParser(page)
    try:
        parser.feed(raw)
        parser.close()
    except Exception as exc:  # html.parser is lenient; unexpected errors still fail CI
        page.issues.append(Issue(page.rel, 0, "html-parse", f"HTML parser error: {exc}"))
        return page

    if not page.has_doctype:
        page.issues.append(Issue(page.rel, 1, "html-doctype", "Missing <!DOCTYPE html>"))
    if not page.has_html:
        page.issues.append(Issue(page.rel, 1, "html-root", "Missing <html> element"))
    elif not page.html_lang:
        page.issues.append(Issue(page.rel, 1, "html-lang", "<html> is missing a lang attribute"))
    if not page.has_head:
        page.issues.append(Issue(page.rel, 1, "html-head", "Missing <head> element"))
    if not page.has_body:
        page.issues.append(Issue(page.rel, 1, "html-body", "Missing <body> element"))
    if not page.has_title or not page.title_text.strip():
        page.issues.append(Issue(page.rel, 1, "html-title", "Missing or empty <title>"))
    if not page.has_charset:
        page.issues.append(Issue(page.rel, 1, "html-charset", "Missing charset declaration"))
    if not page.has_viewport:
        page.issues.append(Issue(page.rel, 1, "html-viewport", "Missing viewport meta tag"))

    for tag, line in page.stack:
        page.issues.append(Issue(page.rel, line, "html-unclosed", f"Unclosed <{tag}>"))

    page.issues.extend(check_meta_tags(page.rel, raw))
    page.issues.extend(check_security_headers(page.rel, raw))
    page.issues.extend(check_blank_target_rel(page.rel, raw))
    page.issues.extend(check_canonical_and_https(page.rel, raw, page.refs))
    page.issues.extend(check_seo_metadata(page.rel, raw))
    return page


def check_meta_tags(rel: str, raw: str) -> list[Issue]:
    issues: list[Issue] = []
    for match in META_TAG_RE.finditer(raw):
        line = raw.count("\n", 0, match.start()) + 1
        inner = match.group(1)
        if not inner.strip():
            issues.append(Issue(rel, line, "meta-empty", "Empty <meta> tag"))
            continue
        # Reconstruct attributes from the raw source so unquoted values are visible.
        seen_content = False
        for attr_match in ATTR_RE.finditer(inner):
            name = attr_match.group(1)
            double, single, unquoted = attr_match.group(2), attr_match.group(3), attr_match.group(4)
            if double is None and single is None and unquoted is None:
                continue  # boolean attribute
            if unquoted is not None:
                issues.append(
                    Issue(
                        rel,
                        line,
                        "meta-unquoted",
                        f'<meta> attribute {name} is unquoted',
                    )
                )
            if name.lower() in {"content", "charset", "name", "http-equiv"}:
                seen_content = True
        if "charset" in inner.lower() or "name=" in inner.lower() or "http-equiv" in inner.lower():
            if not seen_content and "=" not in inner:
                issues.append(Issue(rel, line, "meta-broken", "Broken <meta> tag is missing attributes"))
    # html.parser is lenient, so detect a <meta> that never closes before the next tag.
    for match in re.finditer(r"<meta\b[^<]*", raw, flags=re.IGNORECASE):
        snippet = match.group(0)
        if ">" not in snippet:
            line = raw.count("\n", 0, match.start()) + 1
            issues.append(Issue(rel, line, "meta-broken", "Unclosed <meta> tag"))
    return issues


def parse_tag_attrs(inner: str) -> dict[str, str]:
    attrs: dict[str, str] = {}
    for attr_match in ATTR_RE.finditer(inner):
        name = attr_match.group(1).lower()
        double, single, unquoted = attr_match.group(2), attr_match.group(3), attr_match.group(4)
        if double is not None:
            attrs[name] = double
        elif single is not None:
            attrs[name] = single
        elif unquoted is not None:
            attrs[name] = unquoted
        else:
            attrs[name] = ""
    return attrs


def check_security_headers(rel: str, raw: str) -> list[Issue]:
    issues: list[Issue] = []
    has_referrer = False
    has_csp = False
    for match in META_TAG_RE.finditer(raw):
        line = raw.count("\n", 0, match.start()) + 1
        attrs = parse_tag_attrs(match.group(1))
        name = attrs.get("name", "").strip().lower()
        http_equiv = attrs.get("http-equiv", "").strip().lower()
        content = attrs.get("content", "").strip()
        if name == "referrer":
            has_referrer = True
            if content.lower() != REQUIRED_REFERRER_POLICY:
                issues.append(
                    Issue(
                        rel,
                        line,
                        "meta-referrer",
                        f'referrer meta content must be "{REQUIRED_REFERRER_POLICY}", found {content!r}',
                    )
                )
        if http_equiv == "content-security-policy":
            has_csp = True
            if not content:
                issues.append(
                    Issue(rel, line, "meta-csp", "Content-Security-Policy meta tag is missing content")
                )
            elif re.search(r"\bframe-ancestors\b", content, flags=re.IGNORECASE):
                issues.append(
                    Issue(
                        rel,
                        line,
                        "meta-csp-frame-ancestors",
                        "Content-Security-Policy meta tag must not include frame-ancestors",
                    )
                )
    if not has_referrer:
        issues.append(
            Issue(
                rel,
                1,
                "meta-referrer",
                f'Missing <meta name="referrer" content="{REQUIRED_REFERRER_POLICY}">',
            )
        )
    if not has_csp:
        issues.append(
            Issue(
                rel,
                1,
                "meta-csp",
                'Missing <meta http-equiv="Content-Security-Policy"> tag',
            )
        )
    return issues


def check_blank_target_rel(rel: str, raw: str) -> list[Issue]:
    issues: list[Issue] = []
    for match in ANCHOR_TAG_RE.finditer(raw):
        attrs = parse_tag_attrs(match.group(1))
        if attrs.get("target", "").strip().lower() != "_blank":
            continue
        line = raw.count("\n", 0, match.start()) + 1
        rel_tokens = {token.lower() for token in attrs.get("rel", "").split()}
        missing = [token for token in ("noopener", "noreferrer") if token not in rel_tokens]
        if missing:
            issues.append(
                Issue(
                    rel,
                    line,
                    "link-blank-rel",
                    'target="_blank" links must include rel="noopener noreferrer"',
                )
            )
    return issues


def check_canonical_and_https(
    rel: str,
    raw: str,
    refs: list[tuple[int, str, str]],
) -> list[Issue]:
    issues: list[Issue] = []
    for match in CANONICAL_LINK_RE.finditer(raw):
        line = raw.count("\n", 0, match.start()) + 1
        href_match = HREF_IN_TAG_RE.search(match.group(0))
        if not href_match:
            issues.append(Issue(rel, line, "canonical-missing-href", "Canonical link is missing href"))
            continue
        href = next(group for group in href_match.groups() if group is not None)
        parsed = urlparse(href)
        if parsed.scheme != "https":
            issues.append(
                Issue(rel, line, "canonical-https", f"Canonical URL must use https://, found {href!r}")
            )
        host = (parsed.hostname or "").lower()
        if host and host not in DEFAULT_SITE_HOSTS:
            issues.append(
                Issue(rel, line, "canonical-host", f"Canonical URL host should be get-solas.com, found {host}")
            )

    for line, attr, value in refs:
        parsed = urlparse(value.strip())
        if parsed.scheme == "http":
            host = (parsed.hostname or "").lower()
            if host in DEFAULT_SITE_HOSTS or not host:
                issues.append(
                    Issue(
                        rel,
                        line,
                        "https-required",
                        f"Same-site {attr} must use https://, found {value!r}",
                    )
                )
            else:
                issues.append(
                    Issue(
                        rel,
                        line,
                        "https-external",
                        f"External {attr} should use https://, found {value!r}",
                    )
                )
    return issues


def collect_meta_values(raw: str) -> dict[str, list[str]]:
    values: dict[str, list[str]] = {}
    for match in META_TAG_RE.finditer(raw):
        attrs = parse_tag_attrs(match.group(1))
        content = attrs.get("content", "").strip()
        for key in ("name", "property"):
            ident = attrs.get(key, "").strip().lower()
            if ident:
                values.setdefault(ident, []).append(content)
    return values


def collect_canonical_hrefs(raw: str) -> list[str]:
    hrefs: list[str] = []
    for match in LINK_TAG_RE.finditer(raw):
        attrs = parse_tag_attrs(match.group(1))
        rel = attrs.get("rel", "").lower().split()
        if "canonical" in rel:
            hrefs.append(attrs.get("href", "").strip())
    return hrefs


def first_nonempty(values: list[str] | None) -> str:
    if not values:
        return ""
    for value in values:
        if value.strip():
            return value.strip()
    return ""


def check_seo_metadata(rel: str, raw: str) -> list[Issue]:
    issues: list[Issue] = []
    metas = collect_meta_values(raw)
    filename = Path(rel).name

    description = first_nonempty(metas.get("description"))
    if not description:
        issues.append(Issue(rel, 1, "meta-description", 'Missing or empty <meta name="description">'))

    canonicals = [href for href in collect_canonical_hrefs(raw) if href]
    if not canonicals:
        issues.append(Issue(rel, 1, "canonical-missing", 'Missing <link rel="canonical">'))
    else:
        expected = EXPECTED_CANONICALS.get(filename)
        if expected and expected not in canonicals:
            issues.append(
                Issue(
                    rel,
                    1,
                    "canonical-url",
                    f"Canonical URL must be {expected!r}, found {canonicals[0]!r}",
                )
            )

    required_og = {
        "og:site_name": "Solas",
        "og:type": "website",
        "og:title": None,
        "og:description": None,
        "og:url": None,
    }
    for key, expected_value in required_og.items():
        value = first_nonempty(metas.get(key))
        if not value:
            issues.append(Issue(rel, 1, "og-missing", f'Missing or empty <meta property="{key}">'))
        elif expected_value is not None and value != expected_value:
            issues.append(
                Issue(rel, 1, "og-value", f'{key} must be {expected_value!r}, found {value!r}')
            )

    og_url = first_nonempty(metas.get("og:url"))
    expected_canonical = EXPECTED_CANONICALS.get(filename)
    if og_url and expected_canonical and og_url != expected_canonical:
        issues.append(
            Issue(rel, 1, "og-url", f"og:url must be {expected_canonical!r}, found {og_url!r}")
        )

    twitter_card = first_nonempty(metas.get("twitter:card"))
    if twitter_card != "summary":
        issues.append(
            Issue(rel, 1, "twitter-card", 'twitter:card must be "summary"')
        )
    for key in ("twitter:title", "twitter:description"):
        if not first_nonempty(metas.get(key)):
            issues.append(Issue(rel, 1, "twitter-missing", f'Missing or empty <meta name="{key}">'))

    referrer = first_nonempty(metas.get("referrer"))
    if referrer != REQUIRED_REFERRER:
        issues.append(
            Issue(
                rel,
                1,
                "referrer-policy",
                f'<meta name="referrer"> must be {REQUIRED_REFERRER!r}',
            )
        )
    return issues


def check_sitemap(root: Path) -> list[Issue]:
    path = root / "sitemap.xml"
    rel = "sitemap.xml"
    if not path.is_file():
        return [Issue(rel, 0, "sitemap-missing", "Missing sitemap.xml")]
    try:
        raw = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return [Issue(rel, 0, "sitemap-invalid", "sitemap.xml is not valid UTF-8")]

    issues: list[Issue] = []
    try:
        tree = ET.fromstring(raw)
    except ET.ParseError as exc:
        return [Issue(rel, 0, "sitemap-invalid", f"sitemap.xml is not valid XML: {exc}")]

    ns = {"sm": "http://www.sitemaps.org/schemas/sitemap/0.9"}
    tag = tree.tag
    if tag not in {"urlset", "{http://www.sitemaps.org/schemas/sitemap/0.9}urlset"}:
        issues.append(Issue(rel, 1, "sitemap-invalid", "sitemap.xml root element must be urlset"))
        return issues

    found: dict[str, str] = {}
    urls = tree.findall("sm:url", ns) or tree.findall("url")
    for url_el in urls:
        loc_el = url_el.find("sm:loc", ns)
        if loc_el is None:
            loc_el = url_el.find("loc")
        lastmod_el = url_el.find("sm:lastmod", ns)
        if lastmod_el is None:
            lastmod_el = url_el.find("lastmod")
        loc = (loc_el.text or "").strip() if loc_el is not None else ""
        lastmod = (lastmod_el.text or "").strip() if lastmod_el is not None else ""
        if loc:
            found[loc] = lastmod

    for required in REQUIRED_SITEMAP_URLS:
        if required not in found:
            issues.append(Issue(rel, 1, "sitemap-url", f"sitemap.xml is missing {required}"))
        elif found[required] != REQUIRED_SITEMAP_LASTMOD:
            issues.append(
                Issue(
                    rel,
                    1,
                    "sitemap-lastmod",
                    f"{required} lastmod must be {REQUIRED_SITEMAP_LASTMOD}, found {found[required]!r}",
                )
            )
    return issues


def check_robots(root: Path) -> list[Issue]:
    path = root / "robots.txt"
    rel = "robots.txt"
    if not path.is_file():
        return [Issue(rel, 0, "robots-missing", "Missing robots.txt")]
    try:
        raw = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return [Issue(rel, 0, "robots-invalid", "robots.txt is not valid UTF-8")]

    issues: list[Issue] = []
    lines = [line.strip() for line in raw.splitlines() if line.strip() and not line.strip().startswith("#")]
    lowered = [line.lower() for line in lines]
    if "user-agent: *" not in lowered:
        issues.append(Issue(rel, 1, "robots-invalid", "robots.txt must include 'User-agent: *'"))
    if "allow: /" not in lowered:
        issues.append(Issue(rel, 1, "robots-invalid", "robots.txt must include 'Allow: /'"))
    sitemap_line = f"sitemap: {SITE_ORIGIN}/sitemap.xml"
    if sitemap_line not in lowered:
        issues.append(
            Issue(rel, 1, "robots-invalid", f"robots.txt must declare Sitemap: {SITE_ORIGIN}/sitemap.xml")
        )
    if any(line.startswith("disallow: /") and line.split(":", 1)[1].strip() in {"/", "/*"} for line in lowered):
        issues.append(Issue(rel, 1, "robots-invalid", "robots.txt must not disallow indexing of /"))
    return issues


def check_security_txt(root: Path) -> list[Issue]:
    path = root / ".well-known" / "security.txt"
    rel = ".well-known/security.txt"
    if not path.is_file():
        return [Issue(rel, 0, "security-txt-missing", "Missing .well-known/security.txt")]
    try:
        raw = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return [Issue(rel, 0, "security-txt-invalid", "security.txt is not valid UTF-8")]

    issues: list[Issue] = []
    fields: dict[str, list[str]] = {}
    for line_no, line in enumerate(raw.splitlines(), start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if ":" not in stripped:
            issues.append(Issue(rel, line_no, "security-txt-invalid", f"Malformed security.txt line: {stripped!r}"))
            continue
        name, value = stripped.split(":", 1)
        fields.setdefault(name.strip().lower(), []).append(value.strip())

    contacts = fields.get("contact", [])
    for required in REQUIRED_SECURITY_CONTACTS:
        if required not in contacts:
            issues.append(Issue(rel, 1, "security-txt-invalid", f"security.txt must include Contact: {required}"))
    expires_values = fields.get("expires", [])
    if REQUIRED_SECURITY_EXPIRES not in expires_values:
        issues.append(
            Issue(rel, 1, "security-txt-invalid", f"security.txt Expires must be {REQUIRED_SECURITY_EXPIRES}")
        )
    languages = fields.get("preferred-languages", [])
    if "en" not in languages:
        issues.append(Issue(rel, 1, "security-txt-invalid", "security.txt Preferred-Languages must include en"))
    canonicals = fields.get("canonical", [])
    if REQUIRED_SECURITY_CANONICAL not in canonicals:
        issues.append(
            Issue(rel, 1, "security-txt-invalid", f"security.txt Canonical must be {REQUIRED_SECURITY_CANONICAL}")
        )
    return issues


def load_site_hosts(root: Path) -> tuple[set[str], dict[str, str]]:
    hosts = set(DEFAULT_SITE_HOSTS)
    prefixes = dict(GITHUB_PAGES_PREFIXES)
    cname = root / "CNAME"
    if cname.is_file():
        domain = cname.read_text(encoding="utf-8").strip().lower()
        if domain:
            hosts.add(domain)
            if domain.startswith("www."):
                hosts.add(domain[4:])
            else:
                hosts.add(f"www.{domain}")
    return hosts, prefixes


def split_url(value: str) -> tuple[str, str]:
    """Return (path_or_url_without_fragment, fragment)."""
    value = value.strip()
    if "#" in value:
        path, fragment = value.split("#", 1)
        return path, fragment
    return value, ""


def is_external_http(parsed_scheme: str, host: str, site_hosts: set[str]) -> bool:
    return parsed_scheme in {"http", "https"} and host not in site_hosts


def same_site_path(url: str, site_hosts: set[str], prefixes: dict[str, str]) -> str | None:
    """If url is same-site http(s), return the site path; otherwise None."""
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"}:
        return None
    host = (parsed.hostname or "").lower()
    if host not in site_hosts:
        return None
    path = unquote(parsed.path or "/")
    prefix = prefixes.get(host)
    if prefix:
        if path == prefix or path == prefix + "/":
            path = "/"
        elif path.startswith(prefix + "/"):
            path = path[len(prefix) :]
        else:
            # github.io URL that does not include the project prefix is still treated
            # as a site path so missing files are reported.
            pass
    return path or "/"


def exact_child(directory: Path, name: str) -> Path | None:
    try:
        for child in directory.iterdir():
            if child.name == name:
                return child
    except FileNotFoundError:
        return None
    return None


def resolve_exact(root: Path, relative: str) -> Path | None:
    """Resolve a site-relative path with case-sensitive lookup. No pretty URLs."""
    relative = relative.lstrip("/")
    if relative in {"", "."}:
        return root
    current = root
    parts = Path(relative).parts
    for part in parts:
        if part in {"", "."}:
            continue
        if part == "..":
            parent = current.parent
            try:
                parent.resolve().relative_to(root.resolve())
            except ValueError:
                return None
            current = parent
            continue
        child = exact_child(current, part)
        if child is None:
            return None
        current = child
    return current


def resolve_site_target(root: Path, site_path: str) -> Path | None:
    """Map a URL path to a file, including GitHub Pages pretty URLs."""
    raw = unquote(site_path.split("?", 1)[0])
    if not raw.startswith("/"):
        # Caller should pass root-relative or already-joined relative paths starting with /
        raw = "/" + raw
    stripped = raw.rstrip("/") or "/"

    candidates: list[str] = []
    if stripped == "/":
        candidates.extend(["index.html"])
    else:
        rel = stripped.lstrip("/")
        candidates.append(rel)
        if not Path(rel).suffix:
            candidates.append(rel + ".html")
            candidates.append(rel + "/index.html")
        candidates.append(rel + "/index.html")

    seen: set[str] = set()
    for candidate in candidates:
        if candidate in seen:
            continue
        seen.add(candidate)
        found = resolve_exact(root, candidate)
        if found is None:
            continue
        if found.is_dir():
            index = exact_child(found, "index.html")
            if index is not None and index.is_file():
                return index
            continue
        if found.is_file():
            return found
    return None


def page_ids_for(root: Path, html_path: Path, cache: dict[Path, set[str]]) -> set[str]:
    resolved = html_path.resolve()
    if resolved not in cache:
        parsed = parse_html_file(root, html_path)
        cache[resolved] = parsed.ids
    return cache[resolved]


def check_refs(
    root: Path,
    page: ParsedPage,
    pages_by_path: dict[Path, ParsedPage],
    site_hosts: set[str],
    prefixes: dict[str, str],
    id_cache: dict[Path, set[str]],
) -> list[Issue]:
    issues: list[Issue] = []
    page_dir = page.path.parent

    for line, attr, raw_value in page.refs:
        value = raw_value.strip()
        if value == "":
            continue

        path_part, fragment = split_url(value)
        parsed = urlparse(path_part)
        scheme = (parsed.scheme or "").lower()

        if scheme in SKIP_SCHEMES:
            continue
        if path_part.startswith("//"):
            issues.append(
                Issue(page.rel, line, "protocol-relative", f"Protocol-relative {attr} is not allowed: {value!r}")
            )
            continue

        target_file: Path | None = None
        check_fragment_on: Path | None = None

        if scheme in {"http", "https"}:
            host = (parsed.hostname or "").lower()
            if is_external_http(scheme, host, site_hosts):
                continue  # zero-network: do not crawl third-party URLs
            site_path = same_site_path(path_part, site_hosts, prefixes)
            if site_path is None:
                continue
            target_file = resolve_site_target(root, site_path)
            if target_file is None:
                issues.append(
                    Issue(
                        page.rel,
                        line,
                        "broken-link",
                        f"Same-site {attr} does not resolve to a file: {value!r}",
                    )
                )
                continue
            check_fragment_on = target_file
        elif path_part.startswith("#") or (path_part == "" and fragment):
            check_fragment_on = page.path
        elif path_part.startswith("/"):
            target_file = resolve_site_target(root, path_part)
            if target_file is None:
                issues.append(
                    Issue(
                        page.rel,
                        line,
                        "broken-link",
                        f"Root-relative {attr} does not resolve to a file: {value!r}",
                    )
                )
                continue
            check_fragment_on = target_file
        else:
            # Relative path from the current HTML file's directory.
            joined = (page_dir / unquote(path_part.split("?", 1)[0])).resolve()
            try:
                joined.relative_to(root.resolve())
            except ValueError:
                issues.append(
                    Issue(page.rel, line, "broken-link", f"Relative {attr} escapes the site root: {value!r}")
                )
                continue
            rel_joined = joined.relative_to(root.resolve()).as_posix()
            target_file = resolve_site_target(root, "/" + rel_joined)
            # Also try the exact relative file (assets with extensions).
            if target_file is None:
                exact = resolve_exact(root, rel_joined)
                if exact is not None and exact.is_file():
                    target_file = exact
                elif exact is not None and exact.is_dir():
                    index = exact_child(exact, "index.html")
                    if index is not None:
                        target_file = index
            if target_file is None:
                issues.append(
                    Issue(
                        page.rel,
                        line,
                        "broken-link",
                        f"Relative {attr} does not resolve to a file: {value!r}",
                    )
                )
                continue
            check_fragment_on = target_file

        if fragment and check_fragment_on is not None and check_fragment_on.suffix.lower() == ".html":
            ids = page_ids_for(root, check_fragment_on, id_cache)
            # Prefer already-parsed current page ids.
            if check_fragment_on.resolve() == page.path.resolve():
                ids = page.ids
            elif check_fragment_on.resolve() in {p.resolve() for p in pages_by_path}:
                ids = pages_by_path[check_fragment_on.resolve()].ids if check_fragment_on.resolve() in pages_by_path else ids
            if fragment not in ids:
                issues.append(
                    Issue(
                        page.rel,
                        line,
                        "broken-fragment",
                        f"{attr} fragment #{fragment} was not found in {rel_to_root(root, check_fragment_on)}",
                    )
                )
    return issues


def scan_secrets(root: Path) -> list[Issue]:
    issues: list[Issue] = []
    for path in iter_scan_files(root):
        rel = rel_to_root(root, path)
        # Pattern definitions live in the validator; skip self-matches there.
        if rel in {"scripts/validate_site.py", "scripts/test_validate_site.py"}:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        for line_no, line in enumerate(text.splitlines(), start=1):
            for label, pattern in SECRET_PATTERNS:
                if pattern.search(line):
                    issues.append(
                        Issue(rel, line_no, "secret", f"Possible committed {label}")
                    )
    return issues


def validate_site(root: Path) -> list[Issue]:
    root = root.resolve()
    issues: list[Issue] = []
    html_files = iter_html_files(root)
    if not html_files:
        return [Issue(".", 0, "no-html", "No .html files found")]

    pages: list[ParsedPage] = []
    pages_by_path: dict[Path, ParsedPage] = {}
    for html_path in html_files:
        page = parse_html_file(root, html_path)
        pages.append(page)
        pages_by_path[html_path.resolve()] = page
        issues.extend(page.issues)

    site_hosts, prefixes = load_site_hosts(root)
    id_cache: dict[Path, set[str]] = {path: page.ids for path, page in pages_by_path.items()}
    for page in pages:
        issues.extend(check_refs(root, page, pages_by_path, site_hosts, prefixes, id_cache))

    issues.extend(scan_secrets(root))
    issues.extend(check_sitemap(root))
    issues.extend(check_robots(root))
    issues.extend(check_security_txt(root))
    issues.sort(key=lambda item: (item.path, item.line, item.code, item.message))
    return issues


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate the static site with no network access.")
    parser.add_argument(
        "--root",
        default=str(Path(__file__).resolve().parent.parent),
        help="Site root (defaults to the repository root)",
    )
    args = parser.parse_args(argv)
    root = Path(args.root)
    issues = validate_site(root)
    if not issues:
        html_count = len(iter_html_files(root))
        print(
            f"OK: {html_count} HTML file(s) passed structure, link, SEO, hygiene, and security-header checks."
        )
        return 0
    print(f"FAILED: {len(issues)} issue(s) found\n")
    for issue in issues:
        print(issue.format())
    return 1


if __name__ == "__main__":
    sys.exit(main())
