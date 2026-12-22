# Building the site

This site needs Python 3.11 or newer. It uses only the standard library. Run these commands from the repository root:

```sh
python3 build.py
python3 build.py --lint
python3 -m unittest discover tests
```

A build validates the inputs and writes the whole public site to `dist/`: `index.html`, one `<slug>.html` per other page, and copies of `assets/`, `robots.txt`, `sitemap.xml`, `llms.txt` and `404.html`. A failed build leaves the previous `dist/` as it was. During the swap the old output waits in `dist.previous/`; the next build restores it when `dist/` is missing. `build-report.json` is a diagnostic file in the repository root. Git ignores all three. `--lint` validates without writing the site.

## Publishing

The site runs on Cloudflare Pages by direct upload. A merge does not publish it. Upload the contents of `dist/` to the project that serves `datacenterphobia.itsmrmetaverse.com`. The folder `redirect/` is the complete content of the project behind the old address: it sends every old link to the same path on the new address. The build checks that every file uses the one address set in `content/site.json`.

The page as it was before December 2026 is kept in `archive/` and is not published.

The build uses the real facts, sources, and quotations in `content/` and checks its inputs. Lint prints every sample fact ID. Run `python3 build.py --lint --strict` before shipping: it fails while any fact has `"sample": true`, any used fact has unverified evidence, or any used source has an unverified publication year.

When unfinished content prevents a build, `python3 build.py --report-only` writes a diagnostic `build-report.json` and does not write HTML. It exits unsuccessfully while the report contains blockers. This mode is not an acceptance check.

## Add a source

Add a unique ID to `content/sources.json`. IDs use letters, numbers, underscores, and hyphens. Every source needs `publisher`, `title`, `date`, `publication_year`, and an HTTPS `url`. Use an integer for a verified publication year or `null` when it is unknown. A publication year cannot be in the future. Record the source's publication date in `date`, or use `undated` if it is unknown. Keep `updated` and `accessed` separate. Never use an access date, update, figure period, or future target as the publication year. An optional `short` field supplies the name for inline source chips. It must be a non-empty string of at most 24 characters. Inline chips fall back to `publisher` when `short` is absent. Use short names for long publishers to keep chips legible on phones. Cards, chart rows, and source lists always show the full publisher. Every chip shows the source's publication year or `undated`.

```json
"example-source": {
  "publisher": "Example Institute",
  "short": "EI",
  "title": "Example study",
  "date": "2025-03",
  "publication_year": 2025,
  "url": "https://example.org/study",
  "accessed": "2026-12-08",
  "kind": "primary"
}
```

## Add a fact

Add a unique ID to `content/facts.json`. Each fact needs `display`, `year`, `scope`, a source ID, and `evidence_type`. The fact's `year` describes its observation, estimate, or target period, not the source's publication date. Supply a finite numeric `value` for every fact used in a chart or ratio. Use values with compatible units and scope for a comparison.

Use `sentence` only for a complete sentence checked against the source. Use `excerpt` for checked extracts, with literal `[...]` at every omitted boundary and an `evidence_cuts` object with boolean `start` and `end` and an integer `middle` count. Use `table-data` or `chart-data` for reconstructions and give an `evidence_locator` naming the table, figure, chart, page or timeline. Add `evidence_format: "timeline"` for a timeline. Reconstructed data is not a quotation. A punctuation check cannot establish verbatim accuracy.

For a source-only claim, use `evidence_type: "source-only"`, give an `evidence_locator`, and omit `quote`. Never invent a quotation. Mark an unchecked source passage with `evidence_status: "unverified"`. The source list identifies the claim without presenting an invented quotation. A locator containing `exact supporting passage requires verification` cannot be treated as verified by removing that status.

If the existing source text cannot be verified, retain it for review with `evidence_type: null` and `evidence_status: "unverified"`. The source list displays the fact scope without presenting that text as evidence. A normal build warns and records used fact IDs under `evidence_unverified` and unused fact IDs under `evidence_unverified_unused` in `build-report.json`. Strict lint rejects unverified used facts, including dependencies; unused records are reported but do not block it. Missing evidence fails validation, including in strict lint. A source's original dash is retained in verified quotation text; authored prose still follows the dash rule.

```json
"example-fact": {
  "value": 100,
  "display": "100 example units",
  "unit": "units/year",
  "year": 2025,
  "scope": "Example population and measurement",
  "source": "example-source",
  "quote": "Exact sentence from the source.",
  "evidence_type": "sentence"
}
```

Use `<x-fact id="example-fact"/>` in prose. Its chip links to the source list. A different display must be registered under that fact's `display_variants`, then selected by `variant="name"`. Each variant needs a `display` and an evidence `basis`. Numeric variants declare a `value` equal to the canonical fact value and its canonical `unit`. Optional `significant_digits` permits a rounded value only with approximate wording. Text-only variants cannot contain a number word or a digit, except a digit that directly follows a letter in a name such as `AlphaFold2`. `x-stat` and `x-bar` support the same variant attribute. Free `text` overrides are rejected.

Use the optional `note` for our own arithmetic. The source list shows it as `Our calculation: <note>`.

Use `dependencies` to list other fact IDs needed for a calculation. The build displays their source chips and includes their own evidence in the source list. Add `<x-sources/>` once to each page that uses sources. The source chip cannot be hidden.

Each chip's visible text is its accessible name. Its description points to the source's bibliographic paragraph on the same page. The source list retains the publisher, title, publication date, and every associated fact scope.

## Add a page

Create a balanced HTML fragment in `content/pages/`. Add its `slug`, input `file`, `title`, `description`, and `nav_label` to the `pages` array in `content/site.json`. The `index` slug produces `index.html`; another slug such as `other-criticisms` produces `other-criticisms.html`. Add a navigation item and footer links in `site.json` when appropriate. The shared shell, booking link, metadata, structured data, and footer also come from `site.json`.

These are the supported components:

| Tag | Use |
| --- | --- |
| `x-section` | Section with `id`, `label`, and `title`. Put body HTML inside. Optional `aliases` lists old ids, separated by spaces, that must keep working as links. |
| `x-fact` | Inline fact; attributes `id` and optional registered `variant`. |
| `x-stat` | Tile with `fact`, `label`, optional `note` and registered `variant`. A sourced note may use `note-fact`; its exact display must match the note and its source must match the tile's fact. Put tiles inside `.stats-grid`. |
| `x-bars` / `x-bar` | Chart with `title`, `unit`, `scale`, and optional `caption`. Rows need `fact` and `label`; `tone` is `gold`, `muted`, or `accent`. When all rows share a source, each row displays its fact scope. Linear bars start at zero. Log bars use `log10(1 + value)`, which is disclosed in the caption. |
| `x-ratio` | Ratio of facts `a` and `b`, with optional `text` and both source chips. The denominator must be positive. |
| `x-video` | Lazy YouTube embed with `youtube`, `start` in seconds, and `title`. Without JavaScript the poster links to the video. |
| `x-quote` | Pull quote with `cite`, `date`, `source`, `fact`, `date-fact` and optional `kind` (`quotation` or `excerpt`); an excerpt may use `prefix-cut="yes"`. Each numerical claim in the quoted text needs its own fact. The shown words must match the registered `quote` of `fact`, with `…` at every cut in an excerpt, and every part of `cite` must occur in the source's `publisher`, `title`, `short` or optional `author`. |
| `x-results` / `x-result` | Grid of cards. Each card needs `title`, `stage`, `source`, and an associated `fact`. Each factual quantity needs its own fact. A numerical title can use `title-fact`. |
| `x-timeline` / `x-event` | Timeline; each event needs `year`, `title`, and a `fact` whose display matches the year. |
| `x-cycle` / `x-step` | Closed loop of three to five steps. The cycle needs a `title` and may have a `caption`. Each step needs a digit-free `title` and may contain inline HTML, `x-fact`, and `x-src`. Its body follows the normal number-sourcing rules. |
| `x-limit` | Caveat with a `title` and body. |
| `x-src` | Source chip with source `id` and associated `fact`, including for non-numeric claims. |
| `x-sources` | Page-specific numbered list. |
| `x-changelog` / `x-change` | Table of changes. Each row needs `date`, `item`, and `before`, plus either a plain `now` attribute or independently rendered Now content. Numeric Now claims need facts. Historical Before exceptions must match `content/correction-history.json`. |
| `x-cta` | Closing container. Add a heading, body, and at most two linked buttons inside. |

## Lint and reports

Normal builds run the same checks as `--lint`. Errors include the file and line. Lint checks required fact and source fields, HTTPS source URLs, unknown custom tags and IDs, unsupported component options, unresolved internal anchors, duplicate IDs, prohibited dashes and names, and unsourced digits and number words in the full public document. A source on a container cannot support a neighbouring figure. A video title, heading, quotation, chart or result card is not a blanket exception.

`data-nolint` cannot exempt a number. The generator alone emits narrowly checked nonclaim markers for section ordinals, cycle steps, correction dates, preserved Before claims, and approved exact owner-rhetoric phrases.

`build-report.json` records each page's claim, fact and source associations, unused facts and sources, unverified evidence and publication years, and diagnostic lint blockers. An ID is counted when any component uses the fact. Source lists only include references made on their own page.

The report uses compact deterministic JSON with line breaks between complete members and items. Generated HTML uses safe boundaries where possible. Individual lines cannot exceed 12,000 UTF-8 bytes.

The static site loads `assets/site.css` and `assets/site.js`; it does not load the legacy CSS or scripts. The script activates video embeds on demand and expands source quotations for printing. It does not track visitors.
