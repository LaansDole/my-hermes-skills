#!/usr/bin/env python3
"""Regression tests for scripts/generate_docs.py (reports and the skills chart).

Pure helpers are imported straight from the generator; anything touching the
filesystem runs a *copy* of the generator inside a temporary fixture repo, so
the live reports/, skills/ and docs/ trees are never written to.

Run:  python3 -m unittest -v tests.test_generate_docs_reports
"""

import importlib.util
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
GEN = REPO / "scripts" / "generate_docs.py"


def _load_generator():
    spec = importlib.util.spec_from_file_location("generate_docs_under_test", GEN)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


gd = _load_generator()
GH = gd.GH

SKILL_MD = """---
name: fixture-skill
version: 1.0.0
description: Fixture skill used only by the generator tests.
tags: [fixture]
---

# fixture-skill
"""


def skill_md(name: str, version: str = "1.0.0") -> str:
    ver = f"version: {version}\n" if version else ""
    return f"---\nname: {name}\n{ver}description: Fixture {name}.\ntags: [fixture]\n---\n"


# Explicit skill-name sections, a dir fallback (creative -> Design), a
# nested child with its own entry, a child with no entry that inherits its
# parent's section, a symbol collision (Dr) and an unmapped top-level dir
# that must land in Unfiled.
CHART_SKILLS = {
    "skills/productivity/demo-runbook/SKILL.md": skill_md("demo-runbook", "0.1.0"),
    "skills/productivity/demo-runbook/demo-runbook-notes/SKILL.md": skill_md("demo-runbook-notes"),
    "skills/creative/dev-runbook/SKILL.md": skill_md("dev-runbook", ""),
    "skills/covidence-full-text-retrieval/SKILL.md": skill_md("covidence-full-text-retrieval"),
    "skills/covidence-full-text-retrieval/covidence-full-text-review/SKILL.md":
        skill_md("covidence-full-text-review", "2.0.0"),
    "skills/zz-unknown/SKILL.md": skill_md("zz-unknown"),
}

LONG_REPORT = """# Fixture Long Report

- **Date:** 2026-09-25
- **Scope:** Fixture.

---

## Verdict

It works.

---

## 1. What It Does

Body text.

### Field reference

| Field | Meaning |
| --- | --- |
| `id` | Row identifier. |
| `state` | Evidence. |

## 2. Naming Boundary

Body text.

```bash
# Torch: CUDA, MPS, or explicit CPU
pip install -e '.[test]'

## not a heading either
echo done
```

### Notes

First notes block.

## 3. Requirements

Body text.

### Notes

Second notes block, duplicate heading on purpose.

## 4. Deployment

Body text.
"""

SHORT_REPORT = """# Fixture Short Report

## Verdict

Short.

## Detail

One section only.
"""

IMRAD_REPORT = """# Does the fixture answer its question?

- **Date:** 2026-10-02
- **Report type:** Evidence review

## Abstract

**Background.** Context matters [1].
**Objective.** Ask a question.
**Methods.** Read `sources` carefully.
**Results.** Numbers went up [1].
**Conclusions.** Answer **sentence** with `code` and a [link](https://e.com) [1, 2]. More.

## 1. Introduction

Intro.

## 2. Methods

### 2.1 Sources and search strategy

Searched.

## 3. Results

### 3.1 First result

Table 1. Fixture numbers (measured).

| a | n |
| --- | ---: |
| x | 1 |

## 4. Discussion

Talk.

## References

[1] Pub, One (2026): <https://one.example/a>
[2] Pub, Two (2026): <https://two.example/b>
"""

ABSTRACT_ONLY_REPORT = """# Abstract only

## Abstract

Plain abstract line without labels.
"""

LONG_CONCLUSION_REPORT = "# Long\n\n## Abstract\n\n**Conclusions.** " + "word " * 120 + "\n"


def build_fixture_repo(root: Path, reports: dict, skills: dict = None) -> None:
    """Minimal repo: a copy of the generator, given skills, docs/, given reports."""
    (root / "scripts").mkdir(parents=True, exist_ok=True)
    shutil.copy2(GEN, root / "scripts" / "generate_docs.py")
    (root / "docs").mkdir(parents=True, exist_ok=True)
    files = dict(skills or {"skills/fixture-skill/SKILL.md": SKILL_MD})
    files.update(reports)
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)


def generate(root: Path, *args: str) -> None:
    r = subprocess.run(
        [sys.executable, str(root / "scripts" / "generate_docs.py"), *args],
        capture_output=True, text=True,
    )
    if r.returncode != 0:
        raise AssertionError(f"generator failed ({r.returncode}): {r.stderr}")


def docs_snapshot(root: Path) -> dict:
    docs = root / "docs"
    return {str(p.relative_to(docs)): p.read_bytes()
            for p in sorted(docs.rglob("*")) if p.is_file()}


class HelperTests(unittest.TestCase):
    """Pure functions: slugs, heading ids, table of contents, table wrappers."""

    def test_heading_ids_are_stable_and_duplicates_are_disambiguated(self):
        self.assertEqual(gd.slugify("5-minute overview"), "5-minute-overview")
        self.assertEqual(
            gd.slugify("Choosing Between `direct`, `serial`, and `shared`"),
            "choosing-between-direct-serial-and-shared")
        self.assertEqual(gd.slugify("**Bold** heading!"), "bold-heading")
        self.assertEqual(gd.slugify("7. Output API"), "7-output-api")
        self.assertEqual(gd.slugify("???"), "section")

        md = "## Notes\n\none\n\n## Notes\n\ntwo\n\n### Notes\n\nthree\n"
        out = gd.md_to_html(md)
        self.assertEqual(re.findall(r'<h[23] id="([^"]+)"', out),
                         ["notes", "notes-2", "notes-3"])
        # stable: same input renders byte-identically on a second call
        self.assertEqual(out, gd.md_to_html(md))

    def test_natural_suffix_slug_cannot_collide_with_a_disambiguated_id(self):
        # "Notes-2" slugifies to the id the second "Notes" would otherwise claim.
        md = "## Notes\n\none\n\n## Notes-2\n\ntwo\n\n## Notes\n\nthree\n"
        ids = [hid for _, _, hid in gd.heading_index(md.split("\n"))]
        self.assertEqual(ids, ["notes", "notes-2", "notes-3"])
        out = gd.md_to_html(md)
        self.assertEqual(re.findall(r'<h2 id="([^"]+)"', out), ids)

    def test_long_report_toc_targets_generated_heading_ids(self):
        out = gd.md_to_html(LONG_REPORT)
        hrefs = re.findall(r'<a href="#([^"]+)"', out)
        self.assertGreaterEqual(len(hrefs), 5, "long report should get a TOC")
        for href in hrefs:
            self.assertEqual(out.count(f'id="{href}"'), 1,
                             f"TOC target #{href} must exist exactly once")
        # duplicate H3 headings are still individually reachable
        self.assertIn("notes-2", hrefs)
        # TOC sits after the lead-in and before the first H2 section
        self.assertLess(out.index('class="toc"'), out.index("<h2 "))
        self.assertLess(out.index("<h1"), out.index('class="toc"'))

        # '#' lines inside a fence are shell comments, not headings: no id is
        # minted for them, they stay verbatim in the <pre>, and the heading
        # pass stays aligned with the rendered document.
        self.assertEqual(out.count("<h1"), 1)
        self.assertNotIn("torch-cuda-mps-or-explicit-cpu", out)
        self.assertNotIn("not-a-heading-either", out)
        self.assertIn("# Torch: CUDA, MPS, or explicit CPU", out)
        self.assertEqual(len(re.findall(r'<h[123] id="', out)),
                         len(re.findall(r"^#{1,3} ", LONG_REPORT, re.M)) - 2)

        short = gd.md_to_html(SHORT_REPORT)
        self.assertNotIn('class="toc"', short)

    def test_lead_metadata_labels_drop_their_colon_only_under_the_title(self):
        md = ("# Title\n\n- **Date:** 2026-09-25\n- **Scope**: Fixture.\n\n"
              "## Body\n\n- **Hybrid:** keep it.\n")
        out = gd.md_to_html(md)
        self.assertIn("<li><strong>Date</strong> 2026-09-25</li>"
                      "<li><strong>Scope</strong> Fixture.</li>", out)
        self.assertIn("<li><strong>Hybrid:</strong> keep it.</li>", out)

    def test_tables_are_wrapped_for_horizontal_overflow(self):
        out = gd.md_to_html(LONG_REPORT)
        self.assertEqual(out.count("<table>"), 1)
        self.assertEqual(out.count('<div class="table-scroll"><table>'), 1)
        self.assertEqual(out.count("</table></div>"), 1)

    def test_numbered_sources_render_as_individual_linked_list_items(self):
        md = "## Sources\n\n[1] https://example.com/one — First source\n[2] https://example.com/two — Second source\n"
        out = gd.md_to_html(md)
        self.assertIn('<ol class="refs">', out)
        self.assertIn('<li id="ref-1" value="1">', out)
        self.assertIn('<li id="ref-2" value="2">', out)
        self.assertEqual(out.count("<li"), 2)
        self.assertIn('href="https://example.com/one"', out)
        self.assertIn('href="https://example.com/two"', out)

    def test_inline_citations_link_both_ways_with_a_hover_title(self):
        md = ("# T\n\n## Body\n\nClaim one [2]. Claim two [1, 2]. Not a ref [9]. "
              "Code `x[1]` stays. A [link](https://e.com) too. Once [3].\n\n"
              "| a | b |\n| --- | --- |\n| cell [1] | y |\n\n"
              "## References\n\n- First: <https://one.example/a>\n- Second title (2026): <https://two.example/b>\n"
              "- <https://three.example/c>\n")
        out = gd.md_to_html(md)
        # every marker links to its reference and carries the reference title for the preview
        self.assertIn('<a id="cite-2-1" href="#ref-2" data-ref="Second title (2026)"', out)
        self.assertIn('<a id="cite-1-1" href="#ref-1" data-ref="First"', out)
        self.assertIn('<a id="cite-1-2" href="#ref-1"', out)  # the table cell citation
        self.assertIn('<sup class="cite">[<a id="cite-1-1"', out)
        # the space before a marker is absorbed so the superscript sits on its word
        self.assertIn('Claim one<sup class="cite">', out)
        # GFM alignment hints survive as classes
        self.assertIn("al-right", gd.md_to_html("| a | n |\n| --- | ---: |\n| x | 1 |\n"))
        # unknown numbers and code are left alone
        self.assertIn("Not a ref [9].", out)
        self.assertIn("<code>x[1]</code>", out)
        # plain bullets in a References section are numbered in order
        self.assertIn('<li id="ref-1" value="1"><span class="ref-num">[1]</span> First:', out)
        self.assertIn('<li id="ref-2" value="2"><span class="ref-num">[2]</span> Second title (2026):', out)
        # back-links: a single citation gets one link, several get numbered links
        ref1 = out[out.index('id="ref-1"'):].split("</li>")[0]
        self.assertIn('href="#cite-1-1"', ref1)
        self.assertIn('href="#cite-1-2"', ref1)
        ref3 = out[out.index('id="ref-3"'):].split("</li>")[0]
        self.assertIn('class="ref-back" href="#cite-3-1"', ref3)
        # a URL-only reference falls back to its domain for the preview
        self.assertIn('data-ref="three.example"', out)
        # every citation anchor id is unique and every back-link target exists
        ids = re.findall(r'id="(cite-[^"]+)"', out)
        self.assertEqual(len(ids), len(set(ids)))
        for target in re.findall(r'href="#(cite-[^"]+)"', out):
            self.assertIn(target, ids)
        # headings never get citation markup
        self.assertNotIn("cite-", out[: out.index("<p>")])

    def test_reports_without_references_are_untouched_by_citation_pass(self):
        md = "# T\n\n## Body\n\nArray index [0] and [1] stay literal.\n"
        self.assertIn("Array index [0] and [1] stay literal.", gd.md_to_html(md))

    def test_symbols_are_unique_and_overrides_are_reserved_first(self):
        names = ["demo-runbook", "dev-runbook", "data-run", "d", "dr"]
        syms = gd.assign_symbols(names)
        self.assertEqual(len(set(syms.values())), len(names))
        self.assertEqual(syms["demo-runbook"], "Dr")
        for name, sym in syms.items():
            self.assertRegex(sym, r"^[A-Z][a-z0-9]$")
            self.assertEqual(sym[0], name[0].upper())

        # an override claims its symbol even when a later-derived name wants it
        old = dict(gd.SYMBOL_OVERRIDES)
        self.addCleanup(lambda: (gd.SYMBOL_OVERRIDES.clear(), gd.SYMBOL_OVERRIDES.update(old)))
        gd.SYMBOL_OVERRIDES.clear()
        gd.SYMBOL_OVERRIDES["dev-runbook"] = "Dr"
        syms = gd.assign_symbols(["demo-runbook", "dev-runbook"])
        self.assertEqual(syms["dev-runbook"], "Dr")
        self.assertNotEqual(syms["demo-runbook"], "Dr")


class ImageTests(unittest.TestCase):
    """Block images: `![alt](assets/...)` on its own line, from the report's own folder only."""

    REPORT = ("# T\n\n## Body\n\nBefore.\n\n![A \"quoted\" <b>alt</b>](assets/fig/one.svg)\n\n"
              "Figure 1. Parts of the `system` [1].\n\nAfter.\n\n## References\n\n[1] A: <https://a.example>\n")

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.month = self.root / "reports" / "2026-12"
        (self.month / "assets" / "fig").mkdir(parents=True)
        (self.month / "assets" / "fig" / "one.svg").write_text("<svg><script>x</script></svg>")

    def build(self, text=None):
        build_fixture_repo(self.root, {"reports/2026-12/2026-12-01-fig.md": text or self.REPORT})

    def test_block_image_is_a_captioned_figure_and_its_file_is_copied(self):
        self.build()
        generate(self.root)
        out = self.root / "docs" / "reports" / "2026-12"
        page = (out / "2026-12-01-fig.html").read_text()
        self.assertIn('<figure><div class="fig-scroll" tabindex="0" role="group" '
                      'aria-label="Figure 1"><img src="assets/fig/one.svg" '
                      'alt="A &quot;quoted&quot; &lt;b&gt;alt&lt;/b&gt;"></div>'
                      "<figcaption>Figure 1. Parts of the <code>system</code>", page)
        self.assertEqual(page.count("Figure 1. Parts"), 1)  # the caption is not also a paragraph
        self.assertIn("<p>After.</p>", page)
        self.assertIn('href="#ref-1"', page.split("<figcaption>")[1].split("</figcaption>")[0])
        self.assertNotIn("<script>x</script>", page)  # never inlined
        self.assertEqual((out / "assets/fig/one.svg").read_bytes(),
                         (self.month / "assets/fig/one.svg").read_bytes())

    def test_image_without_a_caption_and_image_syntax_in_a_fence(self):
        self.build("# T\n\n![Plain](assets/fig/one.svg)\nNext line.\n\n"
                   "```\n![x](https://evil.example/x.png)\n```\n")
        generate(self.root)
        page = (self.root / "docs/reports/2026-12/2026-12-01-fig.html").read_text()
        self.assertNotIn("<figcaption>", page)
        self.assertIn('aria-label="Figure"', page)
        self.assertIn("<p>Next line.</p>", page)
        self.assertIn("<pre><code>![x](https://evil.example/x.png)", page)
        self.assertEqual(page.count("<img"), 1)

    def test_a_heading_right_after_a_caption_is_still_a_heading(self):
        out = gd.md_to_html("# T\n\n![x](assets/fig/one.svg)\n\nFigure 1. A\nlong one.\n## Next\n\n"
                            "## Last\n", self.month)
        self.assertIn("<figcaption>Figure 1. A long one.</figcaption>", out)
        self.assertIn('<h2 id="next">Next</h2>', out)
        self.assertIn('<h2 id="last">Last</h2>', out)

    def test_unsafe_or_missing_images_stop_the_build(self):
        (self.root / "secret.svg").write_text("<svg/>")
        (self.root / "reports" / "2026-11" / "assets").mkdir(parents=True)
        (self.root / "reports" / "2026-11" / "assets" / "other.svg").write_text("<svg/>")
        (self.month / "assets" / "note.html").write_text("no")
        (self.month / "assets" / "link.svg").symlink_to(self.root / "secret.svg")
        for src in ("https://evil.example/x.svg", "//evil.example/x.svg", "javascript:alert(1)",
                    "data:image/svg+xml,x", "/etc/hosts.svg", "../../secret.svg",
                    "assets/../../../secret.svg", "../2026-11/assets/other.svg",
                    "assets/%2e%2e/%2e%2e/secret.svg", "assets/link.svg", "assets/note.html",
                    "assets/missing.svg", "assets/fig", 'assets/fig/one.svg"onload="x'):
            with self.subTest(src=src), self.assertRaises(ValueError):
                gd.md_to_html(f"# T\n\n![x]({src})\n", self.month)
        for line in ("![](assets/fig/one.svg)", "![x](assets/fig/one.svg) and more text"):
            with self.subTest(line=line), self.assertRaisesRegex(ValueError, "alt text"):
                gd.md_to_html(f"# T\n\n{line}\n", self.month)
        outside = self.root / "reports" / "2026-10"
        outside.mkdir()
        (outside / "assets").symlink_to(self.root)  # the folder itself leads out
        with self.assertRaises(ValueError):
            gd.md_to_html("# T\n\n![x](assets/secret.svg)\n", outside)
        self.build("# T\n\n![x](../../secret.svg)\n")
        with self.assertRaisesRegex(AssertionError, "2026-12-01-fig.md"):
            generate(self.root)

    def test_assets_of_a_removed_image_are_pruned(self):
        self.build()
        generate(self.root)
        copied = self.root / "docs/reports/2026-12/assets"
        self.assertTrue((copied / "fig/one.svg").is_file())
        self.build("# T\n\nNo image.\n")
        generate(self.root)
        self.assertFalse(copied.exists())
        self.assertTrue((self.month / "assets/fig/one.svg").is_file())  # the source stays


class FixtureRepoTests(unittest.TestCase):
    """Filesystem behaviour, exercised against a throwaway repo copy."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_reports_index_is_canonical_and_daily_news_is_compatible(self):
        build_fixture_repo(self.root, {
            "reports/2026-09/2026-09-25-long.md": LONG_REPORT,
            "reports/2026-09/2026-09-24-short.md": SHORT_REPORT,
        })
        generate(self.root)

        reports_html = (self.root / "docs" / "reports.html").read_text()
        compat_html = (self.root / "docs" / "daily-news.html").read_text()
        index_html = (self.root / "docs" / "index.html").read_text()

        self.assertIn("<h1>Reports</h1>", reports_html)
        # edition comes from the newest report, never the clock
        self.assertIn("Edition 25 Sep 2026", reports_html)
        self.assertIn("Edition 25 Sep 2026", index_html)
        self.assertIn(
            '<link rel="canonical" href="https://laansdole.github.io/'
            'my-hermes-skills/reports.html" />', reports_html)
        self.assertIn(
            '<link rel="canonical" href="https://laansdole.github.io/'
            'my-hermes-skills/reports.html" />', compat_html)
        self.assertIn('href="reports.html"', compat_html)

        # both root-level indexes list every report, pointing at generated HTML
        for page in (reports_html, compat_html):
            hrefs = re.findall(r'<a class="report-row" href="([^"]+)"', page)
            self.assertEqual(sorted(hrefs), [
                "reports/2026-09/2026-09-24-short.html",
                "reports/2026-09/2026-09-25-long.html",
            ])
            for h in hrefs:
                self.assertTrue((self.root / "docs" / h).is_file(), h)

        # skills index routes to the canonical page, no stale label anywhere
        self.assertIn('<a href="reports.html">Reports</a>', index_html)
        self.assertNotIn("Daily News", index_html)
        self.assertNotIn("Daily News", reports_html)
        self.assertNotIn("Daily News", compat_html)

    def test_report_detail_uses_depth_aware_reports_route(self):
        build_fixture_repo(self.root, {
            "reports/2026-09/2026-09-25-long.md": LONG_REPORT,
        })
        generate(self.root)

        page = (self.root / "docs" / "reports" / "2026-09"
                / "2026-09-25-long.html").read_text()
        self.assertGreaterEqual(page.count('href="../../reports.html"'), 2)
        self.assertNotIn('href="daily-news.html"', page)
        self.assertNotIn("Daily News", page)
        self.assertIn('id="theme-toggle"', page)

    def test_stale_generated_report_pages_are_removed(self):
        build_fixture_repo(self.root, {
            "reports/2026-09/2026-09-25-long.md": LONG_REPORT,
            "reports/2026-09/2026-09-24-short.md": SHORT_REPORT,
        })
        generate(self.root)
        gen_dir = self.root / "docs" / "reports" / "2026-09"
        keeper = gen_dir / "2026-09-25-long.html"
        stale = gen_dir / "2026-09-24-short.html"
        self.assertTrue(stale.is_file())

        # non-HTML assets and files outside docs/reports/ must survive
        asset = gen_dir / "diagram.png"
        asset.write_bytes(b"png")
        outside = self.root / "docs" / "keep-me.html"
        outside.write_text("keep")

        (self.root / "reports" / "2026-09" / "2026-09-24-short.md").unlink()
        old_month = self.root / "docs" / "reports" / "2026-08"
        old_month.mkdir(parents=True, exist_ok=True)
        (old_month / "2026-08-01-gone.html").write_text("gone")
        generate(self.root)

        self.assertTrue(keeper.is_file())
        self.assertFalse(stale.exists())
        self.assertFalse(old_month.exists(), "emptied month dir should be removed")
        self.assertTrue(asset.is_file())
        self.assertTrue(outside.is_file())

    def test_private_and_noncanonical_report_paths_are_not_published(self):
        build_fixture_repo(self.root, {
            "reports/2026-09/2026-09-25-long.md": LONG_REPORT,
            "reports/2026-09/.private/2026-09-26-secret.md": SHORT_REPORT,
            "reports/2026-09/nested/2026-09-27-scratch.md": SHORT_REPORT,
            "reports/2026-09/session-notes.md": SHORT_REPORT,
        })
        generate(self.root)

        reports_html = (self.root / "docs" / "reports.html").read_text()
        self.assertIn("2026-09-25-long.html", reports_html)
        self.assertNotIn("secret", reports_html)
        self.assertNotIn("scratch", reports_html)
        self.assertNotIn("session-notes", reports_html)
        self.assertTrue((self.root / "docs/reports/2026-09/2026-09-25-long.html").is_file())
        self.assertFalse((self.root / "docs/reports/2026-09/.private/2026-09-26-secret.html").exists())
        self.assertFalse((self.root / "docs/reports/2026-09/nested/2026-09-27-scratch.html").exists())

    def test_report_generation_is_deterministic(self):
        build_fixture_repo(self.root, {
            "reports/2026-09/2026-09-25-long.md": LONG_REPORT,
            "reports/2026-09/2026-09-24-short.md": SHORT_REPORT,
        })
        generate(self.root)
        first = docs_snapshot(self.root)
        generate(self.root)
        self.assertEqual(first, docs_snapshot(self.root))


class ResearcherReportTests(unittest.TestCase):
    """IMRaD reports: Conclusions summary, Summary ledger, skills.json reports feed."""

    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.root = Path(tmp.name)
        build_fixture_repo(cls.root, {
            "reports/2026-09/2026-09-24-short.md": SHORT_REPORT,
            "reports/2026-10/2026-10-02-imrad.md": IMRAD_REPORT,
            "reports/2026-10/2026-10-03-abstract-only.md": ABSTRACT_ONLY_REPORT,
            "reports/2026-10/2026-10-04-long-conclusion.md": LONG_CONCLUSION_REPORT,
        })
        generate(cls.root)
        generate(cls.root, "--json")
        cls.ledger = (cls.root / "docs" / "reports.html").read_text()
        cls.feed = json.loads((cls.root / "skills.json").read_text())["reports"]

    def row(self, stem: str) -> str:
        return self.ledger.split(f'{stem}.html"')[1].split("</li>")[0]

    def test_ledger_summary_is_the_conclusions_paragraph(self):
        excerpt = re.search(r'<span class="r-summary">(.*?)</span>\s*</a>',
                            self.row("2026-10-02-imrad"), re.S).group(1)
        self.assertTrue(excerpt.startswith("Answer <strong>sentence</strong>"), excerpt)
        self.assertNotIn("Conclusions.", excerpt)
        self.assertIn("Short.", self.row("2026-09-24-short"))  # legacy Verdict
        self.assertIn("Plain abstract line", self.row("2026-10-03-abstract-only"))

    def test_ledger_header_reads_summary(self):
        self.assertIn("<span>Summary</span>", self.ledger)
        self.assertNotIn("Verdict", self.ledger)

    def test_skills_json_reports_feed(self):
        self.assertEqual([r["slug"] for r in self.feed], [
            "2026-10-04-long-conclusion", "2026-10-03-abstract-only",
            "2026-10-02-imrad", "2026-09-24-short"])
        for r in self.feed:
            self.assertEqual(set(r), {"date", "title", "slug", "path", "url", "summary"})
            month = r["date"][:7]
            self.assertEqual(r["path"], f"reports/{month}/{r['slug']}.md")
            self.assertEqual(r["url"], "https://laansdole.github.io/my-hermes-skills/"
                                       f"reports/{month}/{r['slug']}.html")
            self.assertLessEqual(len(r["summary"]), 280)
            self.assertNotRegex(r["summary"], r"\*\*|`|\[\d")
        imrad = self.feed[2]
        self.assertEqual(imrad["title"], "Does the fixture answer its question?")
        self.assertEqual(imrad["summary"], "Answer sentence with code and a link. More.")
        self.assertTrue(self.feed[0]["summary"].endswith("…"))

    def test_template_report_renders_numbered_sections_labels_and_captions(self):
        page = (self.root / "docs/reports/2026-10/2026-10-02-imrad.html").read_text()
        self.assertIn('<h2 id="2-methods">2. Methods</h2>', page)
        self.assertIn('<h3 id="2-1-sources-and-search-strategy">2.1 Sources and search strategy</h3>', page)
        # each abstract label opens its own paragraph
        for label in ("Background", "Objective", "Methods", "Results", "Conclusions"):
            self.assertIn(f"<p><strong>{label}.</strong>", page)
        self.assertIn("<p>Table 1. Fixture numbers (measured).</p>", page)
        self.assertIn('<li id="ref-2" value="2">', page)


class ChartTests(unittest.TestCase):
    """The skills chart: cells, symbols, entries, links, fonts, manifest."""

    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.root = Path(tmp.name)
        build_fixture_repo(cls.root, {
            "reports/2026-09/2026-09-25-long.md": LONG_REPORT,
        }, CHART_SKILLS)
        generate(cls.root)
        cls.index = (cls.root / "docs" / "index.html").read_text()
        cls.chart = re.search(r'<ol class="chart">(.*?)</ol>', cls.index, re.S).group(1)

    def test_one_cell_per_skill_in_chart_order(self):
        cells = re.findall(r'<a class="cell f-([a-z-]+)" href="#entry-([^"]+)"', self.chart)
        self.assertEqual(cells, [
            ("research-writing", "covidence-full-text-retrieval"),
            ("research-writing", "covidence-full-text-review"),  # child right after parent
            ("coding-workflow", "demo-runbook"),
            ("coding-workflow", "demo-runbook-notes"),  # unmapped child inherits parent
            ("design", "dev-runbook"),  # unmapped skill falls back to its dir
            ("unfiled", "zz-unknown"),
        ])
        self.assertIn("child of 01", self.chart.split('href="#entry-covidence-full-text-review"')[1]
                      .split("</li>")[0])
        self.assertIn('aria-label="01 covidence-full-text-retrieval, Research &amp; Writing, '
                      'version 1.0.0"', self.chart)
        self.assertIn('aria-label="03 demo-runbook, Coding Workflow, version 0.1.0"', self.chart)
        self.assertIn('aria-label="05 dev-runbook, Design, unversioned"', self.chart)
        self.assertNotIn("Research & Writing", self.index)  # always escaped in HTML
        self.assertIn('<span class="kf-name">Research &amp; Writing</span>', self.index)
        self.assertIn('id="family-research-writing">Research &amp; Writing <span>', self.index)

    def test_symbols_are_unique(self):
        syms = re.findall(r'<span class="c-sym">([^<]+)</span>', self.chart)
        self.assertEqual(len(syms), len(CHART_SKILLS))
        self.assertEqual(len(set(syms)), len(syms))

    def test_each_family_is_one_labelled_block_of_marked_cells(self):
        blocks = re.findall(
            r'<li class="fam-block" data-fam="([a-z-]+)"[^>]*>\s*'
            r'<p class="fb-h"><span>([^<]+)</span><span class="fb-n">(\d+)'
            r'.*?<ul class="fb-cells">(.*?)</ul>', self.chart, re.S)
        self.assertEqual([(slug, word, n) for slug, word, n, _ in blocks], [
            ("research-writing", "Research &amp; Writing", "2"),
            ("coding-workflow", "Coding Workflow", "2"),
            ("design", "Design", "1"),
            ("unfiled", "Unfiled", "1"),
        ])
        marks = {gd.slugify(f): m for f, (_, _, m) in gd.FAMILIES.items()}
        for slug, _, n, body in blocks:
            fams = re.findall(r'<a class="cell f-([a-z-]+)"', body)
            self.assertEqual(fams, [slug] * int(n), f"block {slug} mixes families")
            self.assertEqual(re.findall(r'<span class="c-mark">([^<]+)</span>', body),
                             [marks[slug]] * int(n), f"{slug} cells lack their mark")

    def test_every_cell_resolves_to_exactly_one_entry(self):
        for name in re.findall(r'href="#(entry-[^"]+)"', self.chart):
            self.assertEqual(self.index.count(f'id="{name}"'), 1, name)

    def test_entries_link_skill_md_and_source_to_real_paths(self):
        entries = re.findall(r'<article class="entry" id="entry-[^"]+".*?</article>', self.index, re.S)
        self.assertEqual(len(entries), len(CHART_SKILLS))
        for e in entries:
            md = re.search(rf'href="{GH}/blob/main/([^"]+/SKILL\.md)"[^>]*>SKILL\.md</a>', e)
            src = re.search(rf'href="{GH}/tree/main/([^"]+)"[^>]*>Source</a>', e)
            self.assertTrue(md and src, e[:120])
            self.assertTrue((self.root / md.group(1)).is_file(), md.group(1))
            self.assertTrue((self.root / src.group(1)).is_dir(), src.group(1))

    def test_font_faces_point_at_committed_fonts(self):
        report = (self.root / "docs/reports/2026-09/2026-09-25-long.html").read_text()
        for page, prefix in ((self.index, ""), (report, "../../")):
            urls = re.findall(r'url\("([^"]+)"\)', page)
            self.assertTrue(urls)
            for u in urls:
                self.assertTrue(u.startswith(prefix + "fonts/"), u)
                self.assertTrue((REPO / "docs" / u[len(prefix):]).is_file(), u)

    def test_manifest_keeps_section_titles_and_child_order(self):
        generate(self.root, "--json")
        manifest = json.loads((self.root / "skills.json").read_text())
        self.assertEqual([s["title"] for s in manifest["sections"]],
                         ["Research & Writing", "Coding Workflow", "Design", "zz-unknown"])
        self.assertEqual([s["name"] for s in manifest["sections"][0]["skills"]],
                         ["covidence-full-text-retrieval", "covidence-full-text-review"])
        self.assertEqual([s["name"] for s in manifest["sections"][1]["skills"]],
                         ["demo-runbook", "demo-runbook-notes"])
        self.assertEqual(sorted(manifest["skills"][0]), sorted(
            ["name", "version", "description", "category", "path", "url"]))


def _contrast(a: str, b: str) -> float:
    def lum(h):
        c = [int(h.lstrip("#")[i:i + 2], 16) / 255 for i in (0, 2, 4)]
        c = [x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4 for x in c]
        return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]
    hi, lo = sorted((lum(a), lum(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


class SectionTests(unittest.TestCase):
    """Sections are assigned per skill name against the real skills/ tree."""

    EXPECTED = {
        "Research & Writing": ["covidence-full-text-retrieval", "covidence-full-text-review",
                               "covidence-screening", "sci-hub-access", "writing-reports"],
        "Coding Workflow": ["auditing-worktrees", "demo-runbook", "multi-repo-pr-review-merge-round",
                            "oh-my-pi", "superpowers-using-superpowers"],
        "Agent & Machine Setup": ["hermes-deepseek-cache", "mac-windows-game-setup", "memory-ui",
                                  "mnemosyne-obsidian-mirror", "oh-my-ghostty"],
        "Browser Automation": ["camofox-browser", "ilearning-autoadvance"],
        "Communication": ["i-have-adhd", "slack-mention-watch", "slack-scan", "tldr"],
        "Design": ["impeccable"],
    }

    def test_every_real_skill_maps_to_its_section(self):
        skills = gd.find_skills()
        got = {}
        for s in skills:
            got.setdefault(gd.section_title(s), []).append(s["name"])
        self.assertEqual({t: sorted(n) for t, n in got.items()}, self.EXPECTED)
        self.assertEqual([t for t, _ in gd.ordered_sections(skills)], gd.SECTION_ORDER)
        dirs = {p.name for p in gd.SKILLS.iterdir() if p.is_dir()}
        self.assertFalse(dirs & set(got), "a section is titled by a raw dir")

    def test_every_section_has_a_family_with_unique_mark_and_readable_text(self):
        self.assertEqual(list(gd.FAMILIES), gd.SECTION_ORDER + [gd.UNFILED])
        marks = [m for _, _, m in gd.FAMILIES.values()]
        self.assertEqual(len(set(marks)), len(marks))
        self.assertEqual(len({bg for bg, _, _ in gd.FAMILIES.values()}), len(gd.FAMILIES))
        for name, (bg, fg, _) in gd.FAMILIES.items():
            self.assertGreaterEqual(_contrast(bg, fg), 4.5, name)
            dark = gd.DARK_FILLS.get(name)
            if dark:
                self.assertGreaterEqual(_contrast(dark, fg), 4.5, f"{name} dark")


class ChangelogTests(unittest.TestCase):
    """docs/changelog.html: dated sections only, newest first, bullets rendered."""

    def test_dated_sections_sorted_and_rendered(self):
        with tempfile.TemporaryDirectory() as d:
            for name, text in (
                    ("a", "# x\n\n## [Unreleased]\n\n- wip\n\n## [1.1.0] - 2026-11-02\n\n"
                          "### Fixed\n- one `x`\n  continued\n\n## [1.0.0] - 2026-10-01\n\n- old\n"),
                    ("b", "## [2.0.0] - 2026-11-02\n\nPlain note.\n")):
                (Path(d) / name).mkdir()
                (Path(d) / name / "CHANGELOG.md").write_text(text)
            old = gd.REPO
            gd.REPO = Path(d)
            try:
                entries = gd.find_changelog([{"name": n, "rel_dir": n} for n in ("b", "a")])
            finally:
                gd.REPO = old
        self.assertEqual([(e["name"], e["version"]) for e in entries],
                         [("a", "1.1.0"), ("b", "2.0.0"), ("a", "1.0.0")])
        self.assertEqual(gd.changes_html(entries[0]["lines"]),
                         '<p class="cl-kind">Fixed</p><ul><li>one <code>x</code> continued</li></ul>')
        self.assertEqual(gd.changes_html(entries[1]["lines"]), "<p>Plain note.</p>")


if __name__ == "__main__":
    unittest.main()
