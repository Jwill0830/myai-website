#!/usr/bin/env python3
"""Unit tests for scripts/validate_site.py."""

from __future__ import annotations

import io
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from validate_site import (
    EXPECTED_CANONICALS,
    REQUIRED_SITEMAP_LASTMOD,
    REQUIRED_SITEMAP_URLS,
    main,
    validate_site,
)

REPO_ROOT = Path(__file__).resolve().parent.parent

MINIMAL_PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<meta name="referrer" content="strict-origin-when-cross-origin">
<meta http-equiv="Content-Security-Policy" content="default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'none'; object-src 'none'; base-uri 'self'; form-action 'self'">
<title>{title}</title>
<meta name="description" content="{description}">
<link rel="canonical" href="{canonical}">
<meta property="og:site_name" content="Solas">
<meta property="og:type" content="website">
<meta property="og:title" content="{title}">
<meta property="og:description" content="{description}">
<meta property="og:url" content="{canonical}">
<meta name="twitter:card" content="summary">
<meta name="twitter:title" content="{title}">
<meta name="twitter:description" content="{description}">
{extra_head}
</head>
<body>
{body}
</body>
</html>
"""

SITEMAP_XML = """<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
{urls}
</urlset>
"""

ROBOTS_TXT = """User-agent: *
Allow: /
Sitemap: https://get-solas.com/sitemap.xml
"""

SECURITY_TXT = """Contact: mailto:privacy@get-solas.com
Contact: mailto:support@get-solas.com
Expires: 2027-12-31T23:59:59.000Z
Preferred-Languages: en
Canonical: https://get-solas.com/.well-known/security.txt
"""


def canonical_for(name: str) -> str:
    filename = Path(name).name
    if filename in EXPECTED_CANONICALS:
        return EXPECTED_CANONICALS[filename]
    stem = Path(filename).stem
    if stem == "index":
        return "https://get-solas.com/"
    return f"https://get-solas.com/{stem}"


def write_page(
    root: Path,
    name: str,
    *,
    title: str = "Page",
    extra_head: str = "",
    body: str = "<p>Hello</p>",
    description: str = "Test page description.",
    canonical: str | None = None,
) -> Path:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        MINIMAL_PAGE.format(
            title=title,
            extra_head=extra_head,
            body=body,
            description=description,
            canonical=canonical or canonical_for(name),
        ),
        encoding="utf-8",
    )
    return path


def write_seo_root_files(root: Path) -> None:
    urls = "\n".join(
        "  <url>\n"
        f"    <loc>{loc}</loc>\n"
        f"    <lastmod>{REQUIRED_SITEMAP_LASTMOD}</lastmod>\n"
        "  </url>"
        for loc in REQUIRED_SITEMAP_URLS
    )
    (root / "sitemap.xml").write_text(SITEMAP_XML.format(urls=urls), encoding="utf-8")
    (root / "robots.txt").write_text(ROBOTS_TXT, encoding="utf-8")
    well_known = root / ".well-known"
    well_known.mkdir(exist_ok=True)
    (well_known / "security.txt").write_text(SECURITY_TXT, encoding="utf-8")


def codes(issues) -> set[str]:
    return {issue.code for issue in issues}


class ValidateSiteTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / "CNAME").write_text("get-solas.com\n", encoding="utf-8")
        write_seo_root_files(self.root)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_valid_site_passes(self) -> None:
        write_page(
            self.root,
            "index.html",
            title="Home",
            extra_head='<link rel="canonical" href="https://get-solas.com/">',
            body='<a href="/privacy.html">Privacy</a> <a href="#about">About</a> <h2 id="about">About</h2>',
        )
        write_page(self.root, "privacy.html", title="Privacy", body='<a href="/tos">Terms</a>')
        write_page(self.root, "tos.html", title="Terms", body='<a href="/privacy">Privacy</a>')
        issues = validate_site(self.root)
        self.assertEqual(issues, [], msg="\n".join(issue.format() for issue in issues))

    def test_pretty_url_resolves_html_extension(self) -> None:
        write_page(self.root, "index.html", body='<a href="/tos">Terms</a>')
        write_page(self.root, "tos.html", title="Terms")
        self.assertEqual(validate_site(self.root), [])

    def test_broken_relative_privacy_html_is_caught(self) -> None:
        write_page(
            self.root,
            "CustomerSupport.html",
            title="Support",
            body='<a href="Privacy.html">Privacy</a> <a href="TermsOfService.html">Terms</a>',
        )
        write_page(self.root, "privacy.html", title="Privacy")
        write_page(self.root, "tos.html", title="Terms")
        issues = validate_site(self.root)
        messages = " ".join(issue.message for issue in issues)
        self.assertIn("broken-link", codes(issues))
        self.assertIn("Privacy.html", messages)
        self.assertIn("TermsOfService.html", messages)

    def test_github_pages_absolute_broken_links_are_caught(self) -> None:
        write_page(
            self.root,
            "Marketing.html",
            title="Marketing",
            body=(
                '<a href="https://jwill0830.github.io/myai-website/Privacy.html">Privacy</a>'
                '<a href="https://jwill0830.github.io/myai-website/TermsOfService.html">Terms</a>'
                '<a href="https://jwill0830.github.io/myai-website/CustomerSupport.html">Support</a>'
            ),
        )
        write_page(self.root, "index.html", title="Home")
        write_page(self.root, "privacy.html", title="Privacy")
        write_page(self.root, "tos.html", title="Terms")
        write_page(self.root, "CustomerSupport.html", title="Support")
        issues = validate_site(self.root)
        broken = [issue for issue in issues if issue.code == "broken-link"]
        messages = " ".join(issue.message for issue in broken)
        self.assertEqual(len(broken), 2)
        self.assertIn("Privacy.html", messages)
        self.assertIn("TermsOfService.html", messages)
        self.assertNotIn("CustomerSupport.html", messages)

    def test_missing_asset_src_is_caught(self) -> None:
        write_page(
            self.root,
            "index.html",
            body='<img src="/logo.png" alt="Solas">',
        )
        issues = validate_site(self.root)
        self.assertIn("broken-link", codes(issues))
        self.assertTrue(any("logo.png" in issue.message for issue in issues))

    def test_existing_asset_src_passes(self) -> None:
        (self.root / "logo.png").write_bytes(b"png")
        write_page(self.root, "index.html", body='<img src="/logo.png" alt="Solas">')
        self.assertEqual(validate_site(self.root), [])

    def test_external_https_links_are_not_fetched(self) -> None:
        write_page(
            self.root,
            "index.html",
            extra_head='<link href="https://fonts.googleapis.com/css2?family=DM+Sans&display=swap" rel="stylesheet">',
            body='<a href="https://www.iasp.info/resources/Crisis_Centres/">Crisis</a>',
        )
        self.assertEqual(validate_site(self.root), [])

    def test_mailto_and_same_page_fragments_pass(self) -> None:
        write_page(
            self.root,
            "index.html",
            body='<a href="mailto:support@get-solas.com">Email</a> <a href="#waitlist">Join</a> <div id="waitlist"></div>',
        )
        self.assertEqual(validate_site(self.root), [])

    def test_missing_fragment_fails(self) -> None:
        write_page(self.root, "index.html", body='<a href="#missing">Nope</a>')
        issues = validate_site(self.root)
        self.assertIn("broken-fragment", codes(issues))

    def test_unclosed_tag_fails(self) -> None:
        path = self.root / "index.html"
        path.write_text(
            """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Home</title>
</head>
<body>
<div>
<p>Unclosed
</body>
</html>
""",
            encoding="utf-8",
        )
        issues = validate_site(self.root)
        self.assertTrue({"html-unclosed", "html-mismatch"} & codes(issues))

    def test_unexpected_closing_tag_fails(self) -> None:
        write_page(
            self.root,
            "index.html",
            body="<footer><p>Copy</p></footer></footer>",
        )
        issues = validate_site(self.root)
        self.assertTrue({"html-unexpected-close", "html-mismatch"} & codes(issues))

    def test_missing_doctype_and_title_fail(self) -> None:
        (self.root / "index.html").write_text(
            """<html>
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
</head>
<body><p>Hi</p></body>
</html>
""",
            encoding="utf-8",
        )
        issues = validate_site(self.root)
        found = codes(issues)
        self.assertIn("html-doctype", found)
        self.assertIn("html-lang", found)
        self.assertIn("html-title", found)

    def test_unquoted_meta_fails(self) -> None:
        (self.root / "index.html").write_text(
            """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset=UTF-8>
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Home</title>
</head>
<body><p>Hi</p></body>
</html>
""",
            encoding="utf-8",
        )
        issues = validate_site(self.root)
        self.assertIn("meta-unquoted", codes(issues))

    def test_broken_meta_missing_close_fails(self) -> None:
        (self.root / "index.html").write_text(
            """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8"
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Home</title>
</head>
<body><p>Hi</p></body>
</html>
""",
            encoding="utf-8",
        )
        issues = validate_site(self.root)
        self.assertIn("meta-broken", codes(issues))

    def test_http_canonical_fails(self) -> None:
        write_page(
            self.root,
            "index.html",
            extra_head='<link rel="canonical" href="http://get-solas.com/">',
        )
        issues = validate_site(self.root)
        self.assertIn("canonical-https", codes(issues))

    def test_https_canonical_passes(self) -> None:
        write_page(
            self.root,
            "index.html",
            extra_head='<link rel="canonical" href="https://get-solas.com/">',
        )
        self.assertEqual(validate_site(self.root), [])

    def test_same_site_http_link_fails(self) -> None:
        write_page(
            self.root,
            "index.html",
            body='<a href="http://get-solas.com/privacy.html">Privacy</a>',
        )
        write_page(self.root, "privacy.html", title="Privacy")
        issues = validate_site(self.root)
        self.assertIn("https-required", codes(issues))

    def test_committed_secret_fails(self) -> None:
        write_page(self.root, "index.html")
        (self.root / "config.txt").write_text(
            "aws_key = AKIAIOSFODNN7EXAMPLE\n",
            encoding="utf-8",
        )
        issues = validate_site(self.root)
        self.assertIn("secret", codes(issues))

    def test_privacy_copy_mentioning_password_is_not_a_secret(self) -> None:
        write_page(
            self.root,
            "privacy.html",
            title="Privacy",
            body="<p>Name, email address, password, and optional profile information</p>",
        )
        self.assertEqual(validate_site(self.root), [])

    def test_cli_exit_codes(self) -> None:
        write_page(self.root, "index.html")
        with redirect_stdout(io.StringIO()):
            self.assertEqual(main(["--root", str(self.root)]), 0)
        write_page(self.root, "index.html", body='<a href="Privacy.html">Privacy</a>')
        with redirect_stdout(io.StringIO()):
            self.assertEqual(main(["--root", str(self.root)]), 1)

    def test_missing_description_fails(self) -> None:
        write_page(self.root, "index.html")
        html = (self.root / "index.html").read_text(encoding="utf-8")
        html = html.replace('<meta name="description" content="Test page description.">\n', "")
        (self.root / "index.html").write_text(html, encoding="utf-8")
        issues = validate_site(self.root)
        self.assertIn("meta-description", codes(issues))

    def test_missing_canonical_fails(self) -> None:
        write_page(self.root, "privacy.html", title="Privacy")
        html = (self.root / "privacy.html").read_text(encoding="utf-8")
        html = html.replace('<link rel="canonical" href="https://get-solas.com/privacy">\n', "")
        (self.root / "privacy.html").write_text(html, encoding="utf-8")
        issues = validate_site(self.root)
        self.assertIn("canonical-missing", codes(issues))

    def test_wrong_canonical_url_fails(self) -> None:
        write_page(
            self.root,
            "tos.html",
            title="Terms",
            canonical="https://get-solas.com/terms",
        )
        issues = validate_site(self.root)
        self.assertIn("canonical-url", codes(issues))

    def test_missing_og_and_referrer_fail(self) -> None:
        write_page(self.root, "index.html")
        html = (self.root / "index.html").read_text(encoding="utf-8")
        html = html.replace('<meta property="og:title" content="Page">\n', "")
        html = html.replace('<meta property="og:description" content="Test page description.">\n', "")
        html = html.replace('<meta property="og:url" content="https://get-solas.com/">\n', "")
        html = html.replace(
            '<meta name="referrer" content="strict-origin-when-cross-origin">\n',
            "",
        )
        (self.root / "index.html").write_text(html, encoding="utf-8")
        found = codes(validate_site(self.root))
        self.assertIn("og-missing", found)
        self.assertIn("referrer-policy", found)

    def test_missing_sitemap_fails(self) -> None:
        write_page(self.root, "index.html")
        (self.root / "sitemap.xml").unlink()
        issues = validate_site(self.root)
        self.assertIn("sitemap-missing", codes(issues))

    def test_invalid_sitemap_fails(self) -> None:
        write_page(self.root, "index.html")
        (self.root / "sitemap.xml").write_text("<urlset><url></urlset>", encoding="utf-8")
        issues = validate_site(self.root)
        self.assertIn("sitemap-invalid", codes(issues))

    def test_missing_robots_fails(self) -> None:
        write_page(self.root, "index.html")
        (self.root / "robots.txt").unlink()
        issues = validate_site(self.root)
        self.assertIn("robots-missing", codes(issues))

    def test_missing_security_txt_fails(self) -> None:
        write_page(self.root, "index.html")
        (self.root / ".well-known" / "security.txt").unlink()
        issues = validate_site(self.root)
        self.assertIn("security-txt-missing", codes(issues))

    def test_repository_pages_include_required_seo_tags(self) -> None:
        required_files = [
            "index.html",
            "Marketing.html",
            "privacy.html",
            "tos.html",
            "aup.html",
            "CustomerSupport.html",
            "delete-account.html",
        ]
        referrer_tag = '<meta name="referrer" content="strict-origin-when-cross-origin">'
        for name in required_files:
            raw = (REPO_ROOT / name).read_text(encoding="utf-8")
            self.assertIn('<meta name="description"', raw, msg=name)
            self.assertIn('<link rel="canonical"', raw, msg=name)
            self.assertIn('property="og:title"', raw, msg=name)
            self.assertIn('property="og:description"', raw, msg=name)
            self.assertIn('property="og:url"', raw, msg=name)
            self.assertEqual(raw.count(referrer_tag), 1, msg=name)
            self.assertIn('http-equiv="Content-Security-Policy"', raw, msg=name)
            self.assertIn(f'href="{EXPECTED_CANONICALS[name]}"', raw, msg=name)

    def test_repository_static_seo_files_exist(self) -> None:
        self.assertTrue((REPO_ROOT / "sitemap.xml").is_file())
        self.assertTrue((REPO_ROOT / "robots.txt").is_file())
        self.assertTrue((REPO_ROOT / ".well-known" / "security.txt").is_file())
        self.assertTrue((REPO_ROOT / ".nojekyll").is_file())

    def test_repository_site_validates(self) -> None:
        issues = validate_site(REPO_ROOT)
        self.assertEqual(issues, [], msg="\n".join(issue.format() for issue in issues))

    def test_missing_referrer_meta_fails(self) -> None:
        (self.root / "index.html").write_text(
            """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<meta http-equiv="Content-Security-Policy" content="default-src 'self'; script-src 'none'">
<title>Home</title>
</head>
<body><p>Hi</p></body>
</html>
""",
            encoding="utf-8",
        )
        issues = validate_site(self.root)
        self.assertIn("meta-referrer", codes(issues))

    def test_missing_csp_meta_fails(self) -> None:
        (self.root / "index.html").write_text(
            """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<meta name="referrer" content="strict-origin-when-cross-origin">
<title>Home</title>
</head>
<body><p>Hi</p></body>
</html>
""",
            encoding="utf-8",
        )
        issues = validate_site(self.root)
        self.assertIn("meta-csp", codes(issues))

    def test_csp_meta_with_frame_ancestors_fails(self) -> None:
        write_page(
            self.root,
            "index.html",
            extra_head=(
                '<meta http-equiv="Content-Security-Policy" '
                'content="default-src \'self\'; frame-ancestors \'none\'">'
            ),
        )
        issues = validate_site(self.root)
        self.assertIn("meta-csp-frame-ancestors", codes(issues))

    def test_blank_target_without_rel_fails(self) -> None:
        write_page(
            self.root,
            "index.html",
            body='<a href="https://example.com" target="_blank">Example</a>',
        )
        issues = validate_site(self.root)
        self.assertIn("link-blank-rel", codes(issues))

    def test_blank_target_missing_noreferrer_fails(self) -> None:
        write_page(
            self.root,
            "index.html",
            body='<a href="https://example.com" target="_blank" rel="noopener">Example</a>',
        )
        issues = validate_site(self.root)
        self.assertIn("link-blank-rel", codes(issues))

    def test_blank_target_with_noopener_noreferrer_passes(self) -> None:
        write_page(
            self.root,
            "index.html",
            body='<a href="https://example.com" target="_blank" rel="noopener noreferrer">Example</a>',
        )
        self.assertEqual(validate_site(self.root), [])

    def test_repository_html_pages_include_security_headers(self) -> None:
        repo_root = Path(__file__).resolve().parent.parent
        issues = validate_site(repo_root)
        self.assertEqual(issues, [], msg="\n".join(issue.format() for issue in issues))


if __name__ == "__main__":
    unittest.main()
