"""Checks on the real site: settled wording, address, sources and strict lint."""
import contextlib
import html
import io
import json
import re
import shutil
import tempfile
import unittest
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit

import build

BASE_URL = 'https://datacenterphobia.itsmrmetaverse.com/'
PAGES = ('index.html', 'corrections.html')

OWNER_SENTENCES = (
    "AI currently already helps design chips, control data-centre cooling and improve AI training, but soon it will completely autonomously do all of those things, better than any human can. Just look at the latest paper published by Anthropic on where AI's progress in terms of capabilities could be in 2027. Superintelligence as early as Summer 2027. Agents with autonomous working horizons that are practically infinite.",
    'In that paper, whose authors give their own views and not necessarily those of Anthropic, 69% of the modelled cases reach a level that its authors call plausibly beyond even the best human experts by the end of 2028 if AI is not slowed down, and its baseline cases get there between June 2027 and September 2028. Those are model runs, not odds.',
    'What the record shows is that the thing people feared most turned out to be one of the safest ways we have to make power, and that it took forty years to find our way back.',
    "it'll take us another forty years to get back to where we could have been. Forty years of cures we didn't find and problems we didn't solve.",
    'Whenever people complain about the electricity AI needs, they leave one thing out of the calculation: what that demand is building.',
    'The need for energy drives the development of the very technology that makes energy cleaner, for data centres and for everyone else.',
    'The direction is: every one of these contracts pulls clean power forward, for everyone.',
    'recycling costs more than storage',
    'It represents our only realistic avenue to save our world from the pollution and destruction caused by the first 3 industrial revolutions.',
    "I expect we'll see small modular fusion reactors within the next ten years. That's my forecast, not a fact yet",
    "Datacenterphobia is a play on words to get you through the door. But now you're here, so let's see what we can learn together.",
)

SETTLED_FACTS = (
    'behind industrial motors, air conditioning and electric vehicles',
    '64 gigatonnes of CO2-equivalent greenhouse gas emissions',
    "Microsoft has a contract for 50 megawatts with Helion's Orion fusion plant, which is being built in Washington State and designed to deliver at least 50 megawatts, with initial operations targeted for 2028.",
    "add new energy to the grid, extend the life of three existing nuclear plants, and accelerate new reactor technologies.",
    'Superintelligence as early as Summer 2027.',
)

REMOVED_TEXTS = (
    'Bitcoin mining, 2025',
    'electric cars',
    'among the safest ways we have to make power',
    'we could lose just as much time',
    'leave something out of the calculation',
    'helps drive the development',
    "won't sign it",
    'On these terms',
    'fair deal',
    'vote no',
    'noise limit',
)


# Links that people shared before the rewrite must keep landing on a section.
OLD_BOOKMARKS = ('changelog', 'critics', 'criticisms', 'datacenters', 'deal', 'denominator', 'featured-source',
                 'kennedy', 'nuclear', 'resources', 'sources', 'update-2026', 'worries')


class Page(HTMLParser):
    """Collect elements and visible text."""
    def __init__(self, output, track_guesses=False, omit_source_chips=True):
        super().__init__(convert_charrefs=True)
        self.elements = []
        self.chips = []
        self.parts = []
        self.element_text = {}
        self.open_tag = None
        self.skip = None
        self.track_guesses = track_guesses
        self.omit_source_chips = omit_source_chips
        self.guess_prefixes = {}
        self.guess = None
        self.guess_display = None
        self.feed(output)
        self.close()
        self.text = ' '.join(''.join(self.parts).split())

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        self.elements.append((tag, attrs))
        classes = (attrs.get('class') or '').split()
        if self.track_guesses:
            if 'guess' in classes:
                self.guess = attrs['id']
            if 'guess-controls' in classes:
                self.guess_display = attrs['data-answer']
            if 'guess-answer' in classes:
                self.guess_prefixes[self.guess] = (
                    ' '.join(self.guess_display.split()), ' '.join(''.join(self.parts).split()))
        if tag in build.BLOCK_TAGS or tag == 'br':
            self.parts.append(' ')
        if self.skip:
            return
        if tag == 'a' and 'source-chip' in classes:
            self.chips.append(attrs)
            if not self.omit_source_chips:
                return
            # The space before a chip belongs to the chip.
            while self.parts and not self.parts[-1].strip():
                self.parts.pop()
            if self.parts:
                self.parts[-1] = self.parts[-1].rstrip()
            self.skip = tag
        elif tag in ('script', 'style'):
            self.skip = tag
        elif tag in ('title', 'h1') or 'footer-title' in classes:
            self.open_tag = (tag, 'footer-title' if 'footer-title' in classes else tag)

    def handle_endtag(self, tag):
        if tag in build.BLOCK_TAGS:
            self.parts.append(' ')
        if tag == self.skip:
            self.skip = None
        if self.open_tag and tag == self.open_tag[0]:
            self.open_tag = None

    def handle_data(self, data):
        if self.skip:
            return
        data = data.replace('\u2060', '')
        self.parts.append(data)
        if self.open_tag:
            name = self.open_tag[1]
            self.element_text[name] = self.element_text.get(name, '') + data

    def attribute(self, tag, key, value, wanted):
        return [attrs.get(wanted) for name, attrs in self.elements if name == tag and attrs.get(key) == value]


class ChartStyleTests(unittest.TestCase):
    def test_bar_rules_have_no_minimum_width(self):
        css = (build.ROOT / 'assets/site.css').read_text(encoding='utf-8')
        rules = re.findall(r'([^{}]+)\{([^{}]*)\}', css)
        bars = [body for selector, body in rules if re.search(r'\.bars?\b', selector)]
        self.assertTrue(bars)
        for body in bars:
            self.assertNotRegex(body, r'(?:^|;)\s*min-width\s*:')

    def test_changelog_cells_do_not_use_grid_or_flex(self):
        css = (build.ROOT / 'assets/site.css').read_text(encoding='utf-8')
        rules = re.findall(r'([^{}]+)\{([^{}]*)\}', css)
        cells = [body for selectors, body in rules
                 if any(re.fullmatch(r'\.changelog\s+td', selector.strip()) for selector in selectors.split(','))]
        self.assertTrue(cells)
        for body in cells:
            self.assertNotRegex(body, r'(?:^|;)\s*display\s*:\s*(?:grid|flex)\b')


    def test_one_scroll_offset_per_layout_clears_the_sticky_header(self):
        css = (build.ROOT / 'assets/site.css').read_text(encoding='utf-8')
        desktop, phone = css.split('@media (max-width: 659px)', 1)
        self.assertNotIn('scroll-margin-top', css)
        for text, header in ((desktop, 125), (phone, 93)):
            offsets = re.findall(r'html \{[^}]*scroll-padding-top: (\d+)px', text)
            self.assertEqual(len(offsets), 1)
            self.assertGreaterEqual(int(offsets[0]), header)


class RealSiteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as output, contextlib.redirect_stderr(io.StringIO()):
            cls.files, cls.report = build.build(build.ROOT, output, strict=True)
            cls.built_pages = {path.relative_to(output).as_posix(): path.read_text(encoding='utf-8')
                               for path in Path(output).rglob('*.html')}
        cls.pages = {name: Page(cls.files[name]) for name in PAGES}

    def test_owner_sentences_stand_word_for_word(self):
        for sentence in OWNER_SENTENCES:
            with self.subTest(sentence=sentence):
                self.assertIn(sentence, self.pages['index.html'].text, 'sentence is missing or changed')

    def test_the_69_percent_figure_leads_to_its_evidence(self):
        output = self.files['index.html']
        registry = {name: json.loads((build.ROOT / f'content/{name}.json').read_text(encoding='utf-8'))
                    for name in ('facts', 'sources')}
        fact = registry['facts']['anthropic-rsi-69']
        figure = 'data-fact="anthropic-rsi-69" data-proof="display">69%'
        paragraphs = [text for text in re.findall(r'<p\b[^>]*>.*?</p>', output, re.S) if figure in text]
        self.assertEqual(len(paragraphs), 1)
        self.assertRegex(paragraphs[0].split(figure, 1)[1],
                         r'^[^<]*</span><span class="source-chips">&#8288;<a class="source-chip [^>]*href="#src-anthropic-rsi-2026"')
        url = html.escape(registry['sources']['anthropic-rsi-2026']['url'])
        self.assertIn(f'<a href="{url}">that paper</a>', paragraphs[0])
        item = output.split('<li id="src-anthropic-rsi-2026">', 1)[1].split('<li id="src-', 1)[0]
        self.assertIn(f'data-fact="anthropic-rsi-69" data-proof="evidence">{html.escape(fact["quote"])}</span>', item)

    def test_old_bookmarks_still_work(self):
        ids = {attrs['id'] for _, attrs in self.pages['index.html'].elements if 'id' in attrs}
        for name in OLD_BOOKMARKS:
            with self.subTest(id=name):
                self.assertIn(name, ids)

    def test_settled_facts_are_present(self):
        self.assertRegex(self.pages['index.html'].text, r'Bitcoin mining, mid[ -]2024\b')
        for text in SETTLED_FACTS:
            with self.subTest(text=text):
                self.assertTrue(text in self.pages['index.html'].text, 'text is missing or changed')

    def test_golf_correction_names_the_worldwide_comparison_first(self):
        rows = [row for row in re.findall(r'<tr\b.*?</tr>', self.files['corrections.html'], re.S)
                if 'Golf against data centres' in Page(row).text]
        self.assertEqual(len(rows), 1)
        text = Page(rows[0]).text
        worldwide = "between three and four times the IEA's 2023 estimate for all data centres in the world"
        united_states = 'A separate comparison, for the United States alone: it is about thirty times'
        for part in (worldwide, united_states):
            self.assertEqual(text.count(part), 1, part)
        self.assertLess(text.index(worldwide), text.index(united_states))

    def test_removed_texts_stay_gone(self):
        for name, page in self.pages.items():
            for text in REMOVED_TEXTS:
                with self.subTest(page=name, text=text):
                    self.assertFalse(text.casefold() in page.text.casefold(), 'old text is back')

    def test_name_and_address(self):
        self.assertEqual(self.pages['index.html'].element_text['h1'].strip(), 'Datacenterphobia')
        for name, page in self.pages.items():
            with self.subTest(page=name):
                address = BASE_URL + ('' if name == 'index.html' else Path(name).stem)
                self.assertTrue(page.element_text['title'].endswith('| Datacenterphobia'))
                self.assertEqual(page.element_text['footer-title'], 'Datacenterphobia')
                self.assertEqual(page.attribute('link', 'rel', 'canonical', 'href'), [address])
                self.assertEqual(page.attribute('meta', 'property', 'og:url', 'content'), [address])
                payload = self.files[name].split('<script type="application/ld+json">', 1)[1].split('</script>', 1)[0]
                self.assertEqual(json.loads(payload)['url'], BASE_URL)
                self.assertEqual(page.attribute('a', 'aria-current', 'page', 'href'),
                                 [] if name == 'index.html' else [Path(name).stem])
                links = [attrs['href'] for tag, attrs in page.elements if tag == 'a' and 'href' in attrs]
                self.assertEqual(links.count('corrections'), 5 if name == 'index.html' else 3)
                self.assertIn('./', links)
                self.assertNotIn('compared-to-what.itsmrmetaverse.com', self.files[name].casefold())

    def test_hand_written_files_use_the_same_address(self):
        build.check_site_addresses(build.ROOT, BASE_URL)
        self.assertIn(f']({BASE_URL}corrections)', (build.ROOT / 'llms.txt').read_text(encoding='utf-8'))

    def test_source_chips_point_to_a_source_on_the_same_page(self):
        for name, page in self.pages.items():
            ids = {attrs['id'] for _, attrs in page.elements if 'id' in attrs}
            sources = [attrs['id'] for tag, attrs in page.elements
                       if tag == 'li' and attrs.get('id', '').startswith('src-')]
            self.assertTrue(page.chips, name)
            for chip in page.chips:
                with self.subTest(page=name, source=chip['data-src']):
                    self.assertTrue(chip['href'].startswith('#src-'))
                    self.assertIn(chip['href'][1:], ids)
                    if 'source-chip-inline' in chip['class'].split():
                        number = sources.index(chip['href'][1:]) + 1
                        self.assertTrue(chip['aria-label'].startswith(f'Source {number}: '))

    def test_external_links_use_https(self):
        for name, page in self.pages.items():
            for tag, attrs in page.elements:
                href = attrs.get('href') or ''
                if re.match(r'[a-z][a-z0-9+.-]*:|//', href, re.I) and attrs.get('rel') != 'icon':
                    with self.subTest(page=name, tag=tag, href=href):
                        if tag == 'a' and href.lower().startswith('mailto:'):
                            build.validate_mailto(href, name, 1)
                        else:
                            self.assertTrue(href.startswith('https://'))

    def test_guess_answer_text_does_not_precede_its_reveal(self):
        page = Page(self.files['index.html'], track_guesses=True)
        guesses = {attrs['id'] for _, attrs in self.pages['index.html'].elements if attrs.get('class') == 'guess'}
        self.assertTrue(guesses)
        self.assertEqual(page.guess_prefixes.keys(), guesses)
        for guess, (display, prefix) in page.guess_prefixes.items():
            with self.subTest(guess=guess):
                self.assertNotIn(re.sub(r'^about ', '', display, flags=re.I), prefix)

    def test_all_facts_and_sources_are_used(self):
        self.assertEqual(self.report['facts_unused'], [])
        self.assertEqual(self.report['sources_unused'], [])

    def test_visible_text_has_no_internal_ids_or_pronoun_label(self):
        internal = re.compile(r'(?<![\w-])(?!mid-20[0-9]{2}(?![\w-]))'
                              r'[a-z]+(?:-[a-z]+)*-20[0-9]{2}(?![\w-])|(?i:\bpronoun\b)')
        for name, output in self.built_pages.items():
            with self.subTest(page=name):
                self.assertEqual(internal.findall(Page(output, omit_source_chips=False).text), [])

    def test_built_pages_have_no_github_links(self):
        for name, output in self.built_pages.items():
            for _, attrs in Page(output).elements:
                if href := attrs.get('href'):
                    host = (urlsplit(href).hostname or '').rstrip('.')
                    with self.subTest(page=name, href=href):
                        self.assertNotRegex(host, r'(?:^|\.)github\.com$')

    def test_strict_lint_notices_a_missing_rhetoric_tag(self):
        phrase = 'Superintelligence as early as Summer 2027.'
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            shutil.copytree(build.ROOT / 'content', root / 'content')
            shutil.copytree(build.ROOT / 'assets', root / 'assets')
            path = root / 'content/pages/index.html'
            text = path.read_text(encoding='utf-8')
            tagged = f'<x-rhetoric>{phrase}</x-rhetoric>'
            self.assertEqual(text.count(tagged), 1)
            path.write_text(text.replace(tagged, phrase), encoding='utf-8')
            with contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaisesRegex(build.BuildError, 'untagged number.*Summer 2027'):
                    build.build(root, root / 'out', strict=True)


class RedirectTests(unittest.TestCase):
    def test_deal_addresses_redirect_to_the_home_page(self):
        lines = (build.ROOT / '_redirects').read_text(encoding='utf-8').splitlines()
        rules = [line.split() for line in lines]
        for path in ('/deal', '/deal/', '/deal.html'):
            with self.subTest(path=path):
                matching_rules = [rule for rule in rules if rule and rule[0] == path]
                self.assertEqual(matching_rules, [[path, '/', '301']])

    def test_deal_share_image_redirects_to_the_home_page_share_image(self):
        path = '/assets/share-deal.png'
        target = '/assets/share-guess.png'
        lines = (build.ROOT / '_redirects').read_text(encoding='utf-8').splitlines()
        rules = [line.split() for line in lines]
        matching_rules = [rule for rule in rules if rule and rule[0] == path]
        self.assertEqual(matching_rules, [[path, target, '301']])
        self.assertTrue((build.ROOT / target.lstrip('/')).is_file())

    def test_old_address_sends_every_path_to_the_new_address(self):
        rules = (build.ROOT / 'redirect/_redirects').read_text(encoding='utf-8').splitlines()
        self.assertEqual([rule.split() for rule in rules], [['/*', BASE_URL + ':splat', '301']])

    def test_redirect_fallback_preserves_the_path_query_and_fragment(self):
        markup = (build.ROOT / 'redirect/index.html').read_text(encoding='utf-8')
        self.assertRegex(markup, r"""<script>location\.replace\(['"]""" + re.escape(BASE_URL.rstrip('/')) +
                         r"""['"] \+ location.pathname \+ location.search \+ location.hash\)</script>""")
        self.assertNotRegex(markup, r"""(?i)http-equiv\s*=\s*["']?refresh""")
        self.assertIn(f'<a href="{BASE_URL}">', markup)


if __name__ == '__main__':
    unittest.main()
