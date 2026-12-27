# Build the site

Use Python 3.11 or newer. The generator uses only the standard library.

```sh
python3 -m unittest discover tests
python3 build.py --lint --strict
python3 build.py --strict
```

Lint and build check a freshly staged site. Link to the home page at `/` and use the slug without `.html` for other pages. For example, `/corrections` serves `corrections.html`. Links to local `.html` pages, `/index` and `http` addresses of the site fail because they redirect. The same check covers addresses in published `.txt` and `.xml` files. No published file may contain the old address. A directory URL ending in `/` resolves to `index.html`. Each local HTML or CSS reference must resolve, including share images. Each fragment must match a unique ID. Use root-relative or absolute references in `404.html`. References may be relative, `http`, or `https`. Only `<link rel="icon">` can use `data:image/`. An anchor can use `mailto:?subject=The%20deal&amp;body=Read%20the%20deal` with both fields percent-encoded and an empty recipient. The decoded subject and body follow the same checks as share titles. The build puts `<!--email_off-->` and `<!--/email_off-->` around every `mailto:` link, because Cloudflare ([Email Address Obfuscation](https://developers.cloudflare.com/waf/tools/scrape-shield/email-address-obfuscation/)) otherwise rewrites it on the live site and the link is dead without scripts. Keep those comments.

Use regular files for content and published assets. Lint discards its staging folder. Once staging passes, the build moves `dist/` to `dist.previous/`, then moves the staged site to `dist/`. If the swap fails, the build restores the old site. After a successful swap, it deletes `dist.previous/`. Only one build can run at a time, and a second one stops without changes. A later build restores `dist.previous/` if an interruption left it without `dist/`.

A push to `main` publishes the site: a scheduled job builds that commit and uploads `dist/` to the Cloudflare Pages project for Datacenterphobia. The project for the old address holds only `redirect/`. Upload nothing else there. Its redirect rule and script preserve the path, query and fragment. The script tag must have no attributes. The redirect page needs a canonical link and a fallback link to the home page. Every HTTP or HTTPS address on that page must be the home address with or without its trailing slash. A change to `redirect/` is not published by a push. Upload it by hand.

## Edit content

Register sources in `content/sources.json` with a publisher, title, HTTPS URL, publication date and publication year. Use `null` for an unknown publication year. A source may also have a short name for inline chip announcements, an author and a supporting URL.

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

Set `share_title` and `share_description` on a page to customise its link preview. Set `share_image` to a 1200 × 630 PNG path under `assets/` and give it `share_image_alt`. All three preview texts follow the title rule for figures.

| Tag | Use |
| --- | --- |
| `x-section` | Section with `id`, `label` and `title`. Use `aliases` for old bookmarks. |
| `x-fact` / `x-period` | Show a registered fact by `id`, or its reference period with `fact` and `value`. |
| `x-stat` | Fact tile with a `label` and optional `note`. Use `label-fact`, `label-period` or `note-fact` for sourced figures. |
| `x-bars` / `x-bar` | Linear chart with `title`, `unit` and optional `caption`. Each row has a `fact`, `label` and optional `label-period` and `tone` (`gold` or `muted`). |
| `x-dots` | Dot chart with quantitative `whole`, `part` and optional `sub` facts in the same unit. Set `count` to 10–1000 and `columns` to 10–50. Supply `whole-label`, `part-label` and, with `sub`, `sub-label` in plain text without figures or number words. The build adds each dot count and its value fact's source chips. |
| `x-guess` | Guess with `id`, `question`, `hint`, answer `fact`, `min`, `max`, `start` and optional `suffix` and `suffix-one`. Use `suffix-one` when the displayed guess is 1. Use `scale="linear"` with a positive `step` and a `start` on the step grid from `min`, or `scale="log"` with a positive minimum. Show the answer fact's display text in the body with `x-fact`, `x-stat` or a `data-fact` span. |
| `x-include` | Insert a regular file whose real path is inside `content/shared/` under the build root. The shared directory must be a regular directory. Use the filename without `.html` as `name`. Shared fragments cannot include another fragment. |
| `x-ratio` | Divide fact `a` by fact `b`. Use optional `text` and `capitalise`. |
| `x-quote` | Supply `cite`, `date`, `source`, `fact` and `date-fact`. Include the entire registered passage. The fact sets the label and cuts appear as `[...]`. A dash or minus sign directly before a number stops the build. |
| `x-video` | YouTube poster with `youtube`, `start` in seconds, `title` and a fact for a sourced title. |
| `x-results` / `x-result` | Cards with `title`, `stage`, `source` and `fact`. Use `title-fact` to source a title. |
| `x-timeline` / `x-event` | Events with `year`, `title` and `fact`. Use `title-fact` to source a title. |
| `x-cycle` / `x-step` | A titled cycle with three to five titled steps and an optional caption. |
| `x-limit` | Titled caveat. |
| `x-src` / `x-sources` | Add a source chip with `id` and `fact`. Inline chips, including those in dots, stats, bars and ratios, show the source's position in the page's ordered list. A chip shared by several facts opens their evidence together. Add one list per page with sources. |
| `x-changelog` / `x-change` | Rows with `date`, `item`, `before` and a `now` attribute or body. Keep historical Before text in `content/correction-history.json`. |
| `x-cta` | Closing container with up to two linked buttons. |
| `x-rhetoric` | Approved exact owner phrases that use numbers rhetorically. |

Use facts for numerical claims in prose and components. Digits inside names such as AlphaFold2 are allowed in page copy. Generated lines have a 12,000-byte limit.

### Doors

Use the same `name` on each door in a group. Add `open` to one door to start it open. Use `<details class="fold"><summary>Read more</summary><p>More detail.</p></details>` for a simple fold. Use `<div class="person">` around a text block and a figure.

```html
<div class="doors">
  <details class="door" name="door">
    <summary><h3>Power</h3><span class="door-note">Where it comes from</span></summary>
    <div class="door-body"><p class="door-label">The record</p><p>Explain the evidence here.</p></div>
  </details>
  <details class="door" name="door">
    <summary><h3>Water</h3><span class="door-note">How it is used</span></summary>
    <div class="door-body"><p>Explain the evidence here.</p></div>
  </details>
  <details class="door" name="door">
    <summary><h3>Results</h3><span class="door-note">What we get</span></summary>
    <div class="door-body"><p>Explain the evidence here.</p></div>
  </details>
</div>
```

### Guess and dots

Replace the fact IDs with registered IDs. Keep `<x-sources/>` on every page that uses them. Omit both `sub` and `sub-label` for a chart with a single part.

```html
<x-guess id="water-guess" question="How much water?" hint="Think about annual use."
  fact="F" min="0" max="50" start="15" step="0.5" scale="linear" suffix=" litres">
  <p>Annual use was <x-fact id="F"/>.</p>
</x-guess>

<x-dots whole="F1" part="F2" sub="F3" count="1000" columns="40"
  whole-label="dots are all samples" part-label="of them have results" sub-label="of those have a full result"/>
```

### Deal sheet

Register the page with slug `deal` and add its address to `sitemap.xml`. Place the conditions in `content/shared/deal.html`. You can include that fragment on other pages too.

```html
<ol class="deal" role="list">
  <li><strong>Publish the figures</strong> Make the data available to everyone.</li>
</ol>
```

Use this in `content/pages/deal.html`. The build adds the print logo and page address. The script adds the print button.

```html
<section class="section">
  <div class="container">
    <h1>The deal</h1>
    <p>These are the conditions.</p>
    <x-include name="deal"/>
    <div class="deal-actions screen-only">
      <a class="button button-secondary" href="mailto:?subject=The%20deal&amp;body=Read%20the%20deal">Share by email</a>
    </div>
    <div class="sheet-sign print-only"><p>Name</p><p>Date</p></div>
  </div>
</section>
```
