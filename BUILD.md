# Building the site

This site needs Python 3.11 or newer. It uses only the standard library. Run these commands from the repository root:

```sh
python3 build.py
python3 build.py --lint
python3 build.py --check
python3 -m unittest discover tests
```

A build validates the inputs and writes `index.html`, one `<slug>.html` per other page, and `build-report.json`. Edit files in `content/`, not the generated pages. `--lint` validates without changing site files. `--check` builds in a temporary directory, compares the results with the files in the worktree, and reports missing, changed, or obsolete generated pages. Commit the generated files with their inputs when the lead is ready to do so.

The build uses the real facts, sources, and quotations in `content/`, checks its inputs, and does not include sample pages. Lint prints every sample fact ID. Run `python3 build.py --lint --strict` before shipping: it fails while any fact has `"sample": true`.

## Add a source

Add a unique ID to `content/sources.json`. IDs use letters, numbers, underscores, and hyphens. Every source needs `publisher`, `title`, `date`, and an HTTPS `url`. Add `accessed`, `kind`, and other provenance fields when useful. An optional `short` field supplies the name for inline source chips. It must be a non-empty string of at most 24 characters. Inline chips fall back to `publisher` when `short` is absent. Use short names for long publishers to keep chips legible on phones. Cards, chart rows, and source lists always show the full publisher. Every chip also shows its year.

```json
"example-source": {
  "publisher": "Example Institute",
  "short": "EI",
  "title": "Example study",
  "date": "2025-03",
  "url": "https://example.org/study",
  "accessed": "2026-12-08",
  "kind": "primary"
}
```

## Add a fact

Add a unique ID to `content/facts.json`. Each fact needs `display`, `year`, `scope`, and the ID of an existing `source`. The `display` string appears exactly as written. The year can be a number or a string such as `"2024-2025"`. Add the exact source sentence as `quote`, plus `unit`, `verdict`, or `note` as needed. Supply a finite numeric `value` for every fact used in a chart or ratio. Use values with compatible units and scope for a comparison.

```json
"example-fact": {
  "value": 100,
  "display": "100 example units",
  "unit": "units/year",
  "year": 2025,
  "scope": "Example population and measurement",
  "source": "example-source",
  "quote": "Exact sentence from the source."
}
```

Use `<x-fact id="example-fact"/>` in prose. Its chip links to this page's numbered source list. Use `text="..."` only when the nearby wording needs a different display. The source chip cannot be hidden. Add `<x-sources/>` once to each page that uses sources. It lists sources in first-use order and shows the scope and exact sentence for each referenced fact. A missing quote is identified as missing.

## Add a page

Create a balanced HTML fragment in `content/pages/`. Add its `slug`, input `file`, `title`, `description`, and `nav_label` to the `pages` array in `content/site.json`. The `index` slug produces `index.html`; another slug such as `other-criticisms` produces `other-criticisms.html`. Add a navigation item and footer links in `site.json` when appropriate. The shared shell, booking link, metadata, structured data, and footer also come from `site.json`.

The sample pages show the supported components:

| Tag | Use |
| --- | --- |
| `x-section` | Section with `id`, `label`, and `title`. Put body HTML inside. |
| `x-fact` | Inline fact; attributes `id` and optional `text`. |
| `x-stat` | Tile with `fact`, `label`, and optional `note`. Put tiles inside `.stats-grid`. |
| `x-bars` / `x-bar` | Chart with `title`, `unit`, `scale`, and optional `caption`. Rows need `fact` and `label`; `tone` is `gold`, `muted`, or `accent`. Linear bars start at zero. Log bars use `log10(1 + value)`, which is disclosed in the caption. |
| `x-ratio` | Ratio of facts `a` and `b`, with optional `text` and both source chips. The denominator must be positive. |
| `x-video` | Lazy YouTube embed with `youtube`, `start` in seconds, and `title`. Without JavaScript the poster links to the video. |
| `x-quote` | Pull quote with `cite` and `date`; put the quotation inside. |
| `x-results` / `x-result` | Grid of cards. Each card needs `title`, `stage`, `source`, and `year`. Stages are `deployed`, `approved`, `trials`, and `research`. |
| `x-timeline` / `x-event` | Timeline; events need `year` and `title`. |
| `x-cycle` / `x-step` | Closed loop of three to five steps. The cycle needs a `title` and may have a `caption`. Each step needs a digit-free `title` and may contain inline HTML, `x-fact`, and `x-src`. Its body follows the normal number-sourcing rules. |
| `x-limit` | Caveat with a `title` and body. |
| `x-src` | Bare source chip with `id` and `year`, including for non-numeric claims. |
| `x-sources` | Page-specific numbered list. |
| `x-changelog` / `x-change` | Table of changes. Each row needs `date`, `item`, `before`, and `now`. |
| `x-cta` | Closing container. Add a heading, body, and at most two linked buttons inside. |

## Lint and reports

Normal builds run the same checks as `--lint`. Errors include the file and line. Lint checks required fact and source fields, HTTPS source URLs, unknown custom tags and IDs, unsupported component options, unresolved internal anchors, duplicate IDs, prohibited dashes and names, and unsourced digits in page text. Charts, ratios, source chips and lists, results, change rows, timeline years, and attributed quotations mark their own sourced text. Video titles and heading numbers are allowed.

For an intentional exception such as a route number, add `data-nolint="reason"` to the smallest enclosing element. A nonempty reason is required and printed as a warning on every build. Do not use this exception to hide an unsupported factual claim.

`build-report.json` records fact IDs used by each page, unused facts, and unused sources. Check it when replacing content. An ID is counted when any component uses the fact. Source lists only include references made on their own page.

The static site loads `assets/site.css` and `assets/site.js`; it does not load the legacy CSS or scripts. The script activates video embeds on demand and expands source quotations for printing. It does not track visitors.
