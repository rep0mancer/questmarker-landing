#!/usr/bin/env python3
"""Validate QuestMarker's static release-policy website."""

from __future__ import annotations

import re
import unittest
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlparse


ROOT = Path(__file__).resolve().parent.parent
REQUIRED_PAGES = ("index.html", "privacy.html", "support.html", "imprint.html")


class DocumentParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.links: list[dict[str, str]] = []
        self.images: list[dict[str, str]] = []
        self.stylesheets: list[dict[str, str]] = []
        self.forms: list[dict[str, str]] = []
        self.scripts: list[dict[str, str]] = []
        self.text_parts: list[str] = []
        self._load_time_attribute_urls: list[str] = []
        self._css_parts: list[str] = []
        self._inside_style = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = {name.lower(): value or "" for name, value in attrs}
        tag = tag.lower()
        for attribute in ("src", "data", "poster", "action", "formaction"):
            self._record_external_url(attributes.get(attribute, ""))
        for attribute in ("srcset", "imagesrcset"):
            for candidate in attributes.get(attribute, "").split(","):
                self._record_external_url(candidate.strip().split(" ", 1)[0])
        if tag not in {"a", "area"}:
            self._record_external_url(attributes.get("href", ""))
        self._record_external_url(attributes.get("xlink:href", ""))
        for ping_url in attributes.get("ping", "").split():
            self._record_external_url(ping_url)
        if tag == "meta" and attributes.get("http-equiv", "").lower() == "refresh":
            refresh = re.search(
                r"(?:^|;)\s*url\s*=\s*([\"']?)([^\"';\s]+)\1",
                attributes.get("content", ""),
                flags=re.IGNORECASE,
            )
            if refresh:
                self._record_external_url(refresh.group(2))
        if tag == "iframe" and attributes.get("srcdoc"):
            embedded = DocumentParser()
            embedded.feed(attributes["srcdoc"])
            self._load_time_attribute_urls.extend(embedded.external_load_time_urls)
        if attributes.get("style"):
            self._css_parts.append(attributes["style"])

        if tag == "a":
            self.links.append(attributes)
        elif tag == "img":
            self.images.append(attributes)
        elif tag == "link" and "stylesheet" in attributes.get("rel", "").lower().split():
            self.stylesheets.append(attributes)
        elif tag == "form":
            self.forms.append(attributes)
        elif tag == "script":
            self.scripts.append(attributes)
        elif tag == "style":
            self._inside_style = True

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "style":
            self._inside_style = False

    def handle_data(self, data: str) -> None:
        self.text_parts.append(data)
        if self._inside_style:
            self._css_parts.append(data)

    def _record_external_url(self, url: str) -> None:
        if url and is_external(url):
            self._load_time_attribute_urls.append(url)

    @property
    def external_load_time_urls(self) -> list[str]:
        css = "\n".join(self._css_parts)
        css_urls = re.findall(
            r"url\(\s*[\"']?((?:https?:)?//[^\"')\s]+)",
            css,
            flags=re.IGNORECASE,
        )
        css_imports = re.findall(
            r"@import\s+(?:url\(\s*)?[\"']?((?:https?:)?//[^\"')\s;]+)",
            css,
            flags=re.IGNORECASE,
        )
        return list(dict.fromkeys(self._load_time_attribute_urls + css_urls + css_imports))

    @property
    def visible_text(self) -> str:
        return " ".join(" ".join(self.text_parts).split())


def parse_file(path: Path) -> tuple[str, DocumentParser]:
    source = path.read_text(encoding="utf-8")
    parser = DocumentParser()
    parser.feed(source)
    return source, parser


def is_external(url: str) -> bool:
    return urlparse(url).scheme.lower() in {"http", "https"} or url.startswith("//")


class StaticSiteValidationTests(unittest.TestCase):
    maxDiff = None

    def existing_pages(self) -> list[Path]:
        return [ROOT / page for page in REQUIRED_PAGES if (ROOT / page).is_file()]

    def test_required_pages_and_internal_links(self) -> None:
        missing = [page for page in REQUIRED_PAGES if not (ROOT / page).is_file()]
        self.assertEqual(missing, [], f"Missing required page(s): {', '.join(missing)}")

        _, index = parse_file(ROOT / "index.html")
        index_hrefs = {link.get("href", "") for link in index.links}
        self.assertIn("privacy.html", index_hrefs)
        self.assertIn("support.html", index_hrefs)
        self.assertIn("imprint.html", index_hrefs)

        broken: list[str] = []
        for page_name in REQUIRED_PAGES:
            _, parser = parse_file(ROOT / page_name)
            page_hrefs = {link.get("href", "") for link in parser.links}
            self.assertIn(
                "imprint.html",
                page_hrefs,
                f"{page_name} must link to the imprint",
            )
            for link in parser.links:
                href = link.get("href", "").strip()
                if not href or href.startswith(("#", "mailto:", "tel:")) or is_external(href):
                    continue
                destination = href.split("#", 1)[0].split("?", 1)[0]
                if destination and not (ROOT / destination).is_file():
                    broken.append(f"{page_name} -> {href}")
        self.assertEqual(broken, [], f"Broken internal link(s): {broken}")

    def test_no_stale_or_third_party_embeds(self) -> None:
        violations: list[str] = []
        analytics_markers = (
            "google-analytics",
            "googletagmanager",
            "gtag(",
            "analytics.js",
            "plausible.io",
            "usefathom.com",
            "segment.com",
            "mixpanel",
        )

        for page in self.existing_pages():
            source, parser = parse_file(page)
            upper_text = parser.visible_text.upper()
            lower_source = source.lower()

            if "REWARD" in upper_text:
                violations.append(f"{page.name}: stale REWARD copy")
            if re.search(r"\bXP\b", upper_text):
                violations.append(f"{page.name}: stale XP copy")
            for marker in ("fonts.googleapis.com", "fonts.gstatic.com"):
                if marker in lower_source:
                    violations.append(f"{page.name}: external font reference {marker}")
            if parser.scripts or "<script" in lower_source:
                violations.append(f"{page.name}: script element")
            if any(marker in lower_source for marker in analytics_markers):
                violations.append(f"{page.name}: analytics/tracking integration")
            if re.search(r"tracking[-_ ]?pixel|pixel[-_ ]?tracking", lower_source):
                violations.append(f"{page.name}: tracking pixel")
            if parser.forms:
                violations.append(f"{page.name}: form element")
            for image in parser.images:
                if is_external(image.get("src", "")):
                    violations.append(f"{page.name}: third-party image")
            for stylesheet in parser.stylesheets:
                if is_external(stylesheet.get("href", "")):
                    violations.append(f"{page.name}: third-party stylesheet")
            for url in parser.external_load_time_urls:
                violations.append(f"{page.name}: third-party load-time resource {url}")
            if re.search(
                r"https://github\.com/rep0mancer/QuestMarker(?:[/?#\"']|$)",
                source,
                flags=re.IGNORECASE,
            ):
                violations.append(f"{page.name}: dead rep0mancer/QuestMarker source link")

        self.assertEqual(violations, [], "\n".join(violations))

    def test_privacy_policy_contract(self) -> None:
        path = ROOT / "privacy.html"
        self.assertTrue(path.is_file(), "privacy.html is required")
        _, parser = parse_file(path)
        text = parser.visible_text.lower()

        required_statements = {
            "local storage": "stored locally on your device",
            "optional Reminders access": "optional apple reminders access",
            "Reminders deletion": "delete imported reminders",
            "local notifications": "local notifications",
            "StoreKit": "storekit",
            "backups": "device backups",
            "no developer backend": "no developer-operated backend",
            "no analytics": "no analytics",
            "effective date": "effective date",
            "no advertising SDK": "no advertising sdk",
            "GitHub Pages hosting": "hosted with github pages",
            "GitHub Pages IP logging": "ip address",
        }
        missing = [label for label, phrase in required_statements.items() if phrase not in text]
        self.assertEqual(missing, [], f"Privacy contract missing: {missing}")

    def test_privacy_declares_accounts_and_app_group_storage(self) -> None:
        _, parser = parse_file(ROOT / "privacy.html")
        text = parser.visible_text.lower()

        self.assertIn("no account system", text)
        self.assertIn(
            "task and settings data are stored locally in an app group container "
            "shared by the app and widget",
            text,
        )

    def test_landing_copy_is_accurate_and_backup_qualified(self) -> None:
        _, index = parse_file(ROOT / "index.html")
        _, support = parse_file(ROOT / "support.html")
        index_text = index.visible_text.lower()
        support_text = support.visible_text.lower()

        self.assertNotIn("never miss a mission-critical deadline", index_text)
        self.assertNotIn("your data stays on your device", index_text)
        self.assertNotIn("skin-specific haptics", index_text)
        self.assertIn(
            "skin-specific visual completion feedback and timing",
            index_text,
        )
        self.assertNotIn("the questmarker app version shown in settings", support_text)
        self.assertIn(
            "optional local notifications require notification permission and use "
            "the reminder time you schedule",
            index_text,
        )
        self.assertIn(
            "tasks and settings are stored locally and may be included in normal "
            "apple device backups",
            index_text,
        )

    def test_landing_has_main_nav_label_and_accessible_secondary_contrast(self) -> None:
        source = (ROOT / "index.html").read_text(encoding="utf-8")
        self.assertRegex(source, r"<nav\b[^>]*\baria-label=[\"'][^\"']+[\"']")
        self.assertEqual(len(re.findall(r"<main\b", source, flags=re.IGNORECASE)), 1)

        match = re.search(r"--secondary:\s*(#[0-9A-Fa-f]{6})", source)
        self.assertIsNotNone(match, "Landing page needs a --secondary color token")
        secondary = match.group(1)

        def luminance(hex_color: str) -> float:
            channels = [int(hex_color[index : index + 2], 16) / 255 for index in (1, 3, 5)]
            linear = [
                channel / 12.92
                if channel <= 0.04045
                else ((channel + 0.055) / 1.055) ** 2.4
                for channel in channels
            ]
            return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]

        def contrast(first: str, second: str) -> float:
            lighter, darker = sorted((luminance(first), luminance(second)), reverse=True)
            return (lighter + 0.05) / (darker + 0.05)

        self.assertGreaterEqual(contrast(secondary, "#0A0A0F"), 4.5)
        self.assertGreaterEqual(contrast(secondary, "#14141F"), 4.5)

    def test_support_privacy_warning(self) -> None:
        path = ROOT / "support.html"
        self.assertTrue(path.is_file(), "support.html is required")
        _, parser = parse_file(path)
        text = parser.visible_text.lower()

        for phrase in ("github issues", "may be public", "tasks", "reminders", "receipt"):
            self.assertIn(phrase, text)

        new_issue_url = "https://github.com/rep0mancer/questmarker-landing/issues/new"
        issue_actions = [
            link
            for link in parser.links
            if link.get("href") == new_issue_url
            and "primary-action" in link.get("class", "").split()
        ]
        self.assertTrue(issue_actions, "Support needs a prominent primary issue action")

        github_privacy = (
            "https://docs.github.com/en/site-policy/privacy-policies/"
            "github-general-privacy-statement"
        )
        self.assertIn(github_privacy, {link.get("href", "") for link in parser.links})

    def test_support_explains_local_data_recovery(self) -> None:
        _, parser = parse_file(ROOT / "support.html")
        text = parser.visible_text.lower()

        for phrase in (
            "local data and recovery",
            "tasks are stored locally",
            "recovery depends on your normal device backups",
            "removing or uninstalling questmarker can remove this local data",
        ):
            self.assertIn(phrase, text)

    def test_private_imprint_contract(self) -> None:
        path = ROOT / "imprint.html"
        self.assertTrue(path.is_file(), "imprint.html is required")
        source, parser = parse_file(path)
        text = parser.visible_text.lower()

        for phrase in (
            "legal notice / impressum",
            "website operator",
            "andreas steiner",
            "steinerx93@gmail.com",
            "information about and support for the questmarker ios app",
            "responsible for content",
            "hosted with github pages",
            "ip address",
        ):
            self.assertIn(phrase, text)

        self.assertNotIn("private website operator", source.lower())
        self.assertIn(
            "we do not add cookies, scripts, analytics, or tracking resources",
            text,
        )

        hrefs = {link.get("href", "") for link in parser.links}
        self.assertIn("mailto:steinerx93@gmail.com", hrefs)
        self.assertNotIn("mailto:flowreader@proton.me", hrefs)
        self.assertIn("support.html", hrefs)
        self.assertEqual(len(re.findall(r"<main\b", source, flags=re.IGNORECASE)), 1)
        current_links = [
            link
            for link in parser.links
            if link.get("href") == "imprint.html"
            and link.get("aria-current") == "page"
        ]
        self.assertTrue(current_links, "Imprint navigation needs aria-current=page")

    def test_load_time_resource_guard_rejects_embeds_but_allows_links(self) -> None:
        source = """
            <style>
                @import "https://tracker.example/import.css";
                .hero { background-image: url(//tracker.example/background.png); }
            </style>
            <div style="mask-image: url('https://tracker.example/mask.svg')"></div>
            <link rel="preload" href="https://tracker.example/font.woff2">
            <iframe src="https://tracker.example/frame"></iframe>
            <object data="https://tracker.example/object"></object>
            <embed src="https://tracker.example/embed">
            <video src="https://tracker.example/video.mp4"
                   poster="https://tracker.example/poster.jpg"></video>
            <audio src="https://tracker.example/audio.mp3"></audio>
            <picture><source src="https://tracker.example/source.webp"></picture>
            <img srcset="https://tracker.example/one.webp 1x,
                         https://tracker.example/two.webp 2x">
            <custom-media data="https://tracker.example/custom"></custom-media>
            <iframe srcdoc='<iframe srcdoc="&amp;lt;img src=&amp;quot;https://tracker.example/srcdoc-deep.png&amp;quot;&amp;gt;"></iframe>'></iframe>
            <svg><use xlink:href="https://tracker.example/sprite.svg#icon"></use></svg>
            <meta http-equiv="refresh" content="0; url=https://tracker.example/refresh">
            <button formaction="https://tracker.example/submit">Submit</button>
            <a href="https://github.com/rep0mancer/questmarker-landing/issues/new"
               ping="https://tracker.example/ping">
                User-click support link
            </a>
        """
        parser = DocumentParser()
        parser.feed(source)

        expected = {
            "https://tracker.example/import.css",
            "//tracker.example/background.png",
            "https://tracker.example/mask.svg",
            "https://tracker.example/font.woff2",
            "https://tracker.example/frame",
            "https://tracker.example/object",
            "https://tracker.example/embed",
            "https://tracker.example/video.mp4",
            "https://tracker.example/poster.jpg",
            "https://tracker.example/audio.mp3",
            "https://tracker.example/source.webp",
            "https://tracker.example/one.webp",
            "https://tracker.example/two.webp",
            "https://tracker.example/custom",
            "https://tracker.example/srcdoc-deep.png",
            "https://tracker.example/sprite.svg#icon",
            "https://tracker.example/refresh",
            "https://tracker.example/submit",
            "https://tracker.example/ping",
        }
        actual = set(getattr(parser, "external_load_time_urls", []))
        self.assertEqual(actual, expected)
        self.assertNotIn(
            "https://github.com/rep0mancer/questmarker-landing/issues/new",
            actual,
        )

    def test_pages_workflow_is_pinned_allowlisted_timed_and_isolated(self) -> None:
        workflow = (ROOT / ".github/workflows/pages.yml").read_text(encoding="utf-8")
        expected_pins = {
            "actions/checkout": (
                "9c091bb21b7c1c1d1991bb908d89e4e9dddfe3e0",
                "v7.0.0",
                2,
            ),
            "actions/configure-pages": (
                "45bfe0192ca1faeb007ade9deae92b16b8254a0d",
                "v6.0.0",
                1,
            ),
            "actions/upload-pages-artifact": (
                "fc324d3547104276b827a68afc52ff2a11cc49c9",
                "v5.0.0",
                1,
            ),
            "actions/deploy-pages": (
                "cd2ce8fcbc39b97be8ca5fce6e763baed58fa128",
                "v5.0.0",
                1,
            ),
        }
        for action, (sha, version, count) in expected_pins.items():
            pin = f"uses: {action}@{sha} # {version}"
            self.assertEqual(workflow.count(pin), count, f"Unexpected pin for {action}")
        self.assertNotRegex(
            workflow,
            r"uses:\s+actions/(?:checkout|configure-pages|upload-pages-artifact|deploy-pages)@v\d",
        )

        for statement in (
            "rm -rf _site",
            "mkdir _site",
            "cp index.html privacy.html support.html imprint.html _site/",
            "path: '_site'",
        ):
            self.assertIn(statement, workflow)
        self.assertNotIn("path: '.'", workflow)

        self.assertIn("questmarker-site-pr-{0}", workflow)
        self.assertIn("questmarker-pages-production", workflow)
        self.assertIn(
            "cancel-in-progress: ${{ github.event_name == 'pull_request' }}",
            workflow,
        )
        self.assertEqual(workflow.count("timeout-minutes:"), 3)


if __name__ == "__main__":
    unittest.main(verbosity=2)
