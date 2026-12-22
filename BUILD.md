# Build the site

Use Python 3.11 or newer. The generator uses only the standard library.

```sh
python3 -m unittest discover tests
python3 build.py --lint --strict
python3 build.py --strict
```

Lint and build run the same checks on a freshly staged site. References may use a relative URL, `http`, or `https`. Only `<link rel="icon">` can use `data:image/`. The build checks schemes before skipping external hosts. Each local HTML or CSS reference must resolve to a file. A directory URL ending in `/` resolves to its `index.html`. Any fragment must match a unique ID. Use root-relative or absolute references in `404.html`.

Use regular files for content and published assets. The build rejects symlinks. When staging passes, the build removes the old `build-report.json`, replaces `dist/`, then puts the new report in place. An interrupted swap leaves no report. If only `dist.previous/` remains, the next build restores it. The report lists each page's claims, facts and sources, plus unused fact and source IDs. Lint discards its staging folder.

Publish the contents of `dist/` to the Cloudflare Pages project for Datacenterphobia. Upload `redirect/` to the project for the old address. Its redirect rule and script preserve the path, query and fragment. The redirect page needs a canonical link and a fallback link to the home page. Every HTTP or HTTPS address on that page must be the home address with or without its trailing slash. Git merges alone do not publish either site.

## Edit content

Register sources in `content/sources.json` with a publisher, title, HTTPS URL, publication date and publication year. Use `null` for an unknown publication year. A source may also have a short name for inline chips, an author and a supporting URL.

Register facts in `content/facts.json` with one `display`, a reference period (`year`), a `scope`, and a source ID. Use `dependencies` for related facts and `note` for calculations.

- Use `sentence` for a complete source sentence. Use `excerpt` for a passage with omissions. Mark each omission with `[...]` and record the `start`, `middle` count and `end` in `evidence_cuts`. Keep at least three words or numbers from the source.
- Use `table-data` or `chart-data` with a locator for reconstructed data. Use `source-only` with a locator for facts backed by a source without a quotation.
- Give chart and ratio facts a finite `value` and a non-empty `unit`. A number shown with that unit must be non-negative and match the value at the displayed precision. If the display omits that number and unit, put the value rounded to four significant digits and its unit in the calculation note.
- The quantity check omits a final ` per year` from the unit. After the amount, an annual unit allows the end of the text, one of `. , ; : )`, or a space before `(` or `=`. It may also use “per year”, “a year”, “each year”, or “every year” before the same endings. Give the fact a single calendar year or state the annual basis in its quotation, note, or scope.
- Bars show each fact's scope and a label with up to four significant digits. Their widths follow the linear scale from zero. Use point values for bars. The label starts with “about” if rounding changes the value or the display starts with “about”, “around”, or “nearly”. Ratios require identical units.
- Page and site titles, descriptions and structured-data strings must have no digits or number words. The structured-data `@context` is exempt. The text of `llms.txt` and the visible text of `404.html` follow the same rule outside URLs.

## Edit pages

Place balanced HTML fragments in `content/pages/` and register each page's file, slug, title and navigation label in `content/site.json`. The slug sets the output file name. Edit the site navigation and footer in the same file.

| Tag | Use |
| --- | --- |
| `x-section` | Section with `id`, `label` and `title`. Use `aliases` for old bookmarks. |
| `x-fact` / `x-period` | Show a registered fact by `id`, or its reference period with `fact` and `value`. |
| `x-stat` | Fact tile with a `label` and optional `note`. Use `label-fact`, `label-period` or `note-fact` for sourced figures. |
| `x-bars` / `x-bar` | Linear chart with `title`, `unit` and optional `caption`. Each row has a `fact`, `label` and optional `label-period` and `tone`. |
| `x-ratio` | Divide fact `a` by fact `b`. Use optional `text` and `capitalise`. |
| `x-quote` | Supply `cite`, `date`, `source`, `fact` and `date-fact`. Include the entire registered passage. The fact sets the label and cuts appear as `[...]`. Use words between the numbers in a quoted range. |
| `x-video` | YouTube poster with `youtube`, `start` in seconds, `title` and a fact for a sourced title. |
| `x-results` / `x-result` | Cards with `title`, `stage`, `source` and `fact`. Use `title-fact` to source a title. |
| `x-timeline` / `x-event` | Events with `year`, `title` and `fact`. Use `title-fact` to source a title. |
| `x-cycle` / `x-step` | A titled cycle with three to five titled steps and an optional caption. |
| `x-limit` | Titled caveat. |
| `x-src` / `x-sources` | Add a source chip with `id` and `fact`. Add one source list per page with sources. |
| `x-changelog` / `x-change` | Rows with `date`, `item`, `before` and a `now` attribute or body. Keep historical Before text in `content/correction-history.json`. |
| `x-cta` | Closing container with up to two linked buttons. |
| `x-rhetoric` | Approved exact owner phrases that use numbers rhetorically. |

Use facts for numerical claims in prose and components. Digits inside names such as AlphaFold2 are allowed in page copy. Generated lines have a 12,000-byte limit.
