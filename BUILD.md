# Build the site

Use Python 3.11 or newer. The generator uses only the standard library.

```sh
python3 -m unittest discover tests
python3 build.py --lint --strict
python3 build.py --strict
```

Lint and build check a freshly staged site. Link to the home page at `/` and use the slug without `.html` for other pages. For example, `/corrections` serves `corrections.html`. Links to local `.html` pages, `/index` and `http` addresses of the site fail because they redirect. The same check covers addresses in published `.txt` and `.xml` files. No published file may contain the old address. A directory URL ending in `/` resolves to `index.html`. Each local HTML or CSS reference must resolve, and any fragment must match a unique ID. Use root-relative or absolute references in `404.html`. References may be relative, `http`, or `https`. Only `<link rel="icon">` can use `data:image/`.

Use regular files for content and published assets. Lint discards its staging folder. Once staging passes, the build moves `dist/` to `dist.previous/`, then moves the staged site to `dist/`. If the swap fails, the build restores the old site. After a successful swap, it deletes `dist.previous/`. Only one build can run at a time, and a second one stops without changes. A later build restores `dist.previous/` if an interruption left it without `dist/`.

A push to `main` publishes the site: a scheduled job builds that commit and uploads `dist/` to the Cloudflare Pages project for Datacenterphobia. The project for the old address holds only `redirect/`. Upload nothing else there. Its redirect rule and script preserve the path, query and fragment. The script tag must have no attributes. The redirect page needs a canonical link and a fallback link to the home page. Every HTTP or HTTPS address on that page must be the home address with or without its trailing slash. A change to `redirect/` is not published by a push. Upload it by hand.

## Edit content

Register sources in `content/sources.json` with a publisher, title, HTTPS URL, publication date and publication year. Use `null` for an unknown publication year. A source may also have a short name for inline chips, an author and a supporting URL.

Register facts in `content/facts.json` with one `display`, a reference period (`year`), a `scope`, and a source ID. Use `dependencies` for related facts and `note` for calculations.

- Use `sentence` for a complete source sentence. Use `excerpt` for a passage with omissions. Mark each omission with `[...]` and record the `start`, `middle` count and `end` in `evidence_cuts`. Keep at least three words or numbers from the source.
- Use `table-data` or `chart-data` with a locator for reconstructed data. Use `source-only` with a locator for facts backed by a source without a quotation.
- Give chart and ratio facts a finite `value` and a `unit`. The whole `display` must be one plain number, a space and the unit, with an optional “about”, “around”, “nearly” or “close to” before the number. It may end with a second quantity of the same form in parentheses.
- For a unit that ends in `per year`, those words are optional in `display`. `UNIT_PHRASES` in `build.py` lists other accepted wording and its conversion factor. Every shown number must match `value` at the precision shown. `note` explains a calculation to readers and has no part in this check.
- Give an annual fact an integer year or a four-digit year string, which can end in ` (projection)`. Otherwise `quote` or `scope` must say “per year” or use a word starting with “annual”.
- Bars show each fact's scope and use a linear scale from zero. The amount starts with “about” if it was rounded or the display uses an allowed prefix. Ratios require identical units.
- Page and site titles, descriptions and structured-data strings must have no digits or number words. The structured-data `@context` is exempt. The text of `llms.txt` and the visible text of `404.html` follow the same rule outside URLs.

## Edit pages

Place balanced HTML fragments in `content/pages/` and register each page's file, slug, title and navigation label in `content/site.json`. The slug sets the output file name. Edit the site navigation and footer in the same file.

| Tag | Use |
| --- | --- |
| `x-section` | Section with `id`, `label` and `title`. Use `aliases` for old bookmarks. |
| `x-fact` / `x-period` | Show a registered fact by `id`, or its reference period with `fact` and `value`. |
| `x-stat` | Fact tile with a `label` and optional `note`. Use `label-fact`, `label-period` or `note-fact` for sourced figures. |
| `x-bars` / `x-bar` | Linear chart with `title`, `unit` and optional `caption`. Each row has a `fact`, `label` and optional `label-period` and `tone` (`gold` or `muted`). |
| `x-ratio` | Divide fact `a` by fact `b`. Use optional `text` and `capitalise`. |
| `x-quote` | Supply `cite`, `date`, `source`, `fact` and `date-fact`. Include the entire registered passage. The fact sets the label and cuts appear as `[...]`. A dash or minus sign directly before a number stops the build. |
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
