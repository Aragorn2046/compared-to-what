"""Safety rules of the generator, proved on a small synthetic site."""
import contextlib
import datetime
import html
import io
import json
import tempfile
import unittest
from html.parser import HTMLParser
from pathlib import Path
from unittest import mock

import build

SOURCES = '<x-sources/>'


class MarkupCollector(HTMLParser):
    def __init__(self, output):
        super().__init__(convert_charrefs=True)
        self.elements = []
        self.text = ''
        self.chips = []
        self.in_chip = False
        self.feed(output)
        self.close()

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        self.elements.append((tag, attrs))
        if tag == 'a' and 'source-chip' in attrs.get('class', '').split():
            self.chips.append([attrs, ''])
            self.in_chip = True

    def handle_endtag(self, tag):
        if tag == 'a':
            self.in_chip = False

    def handle_data(self, data):
        self.text += data
        if self.in_chip:
            self.chips[-1][1] += data


class SiteFixture(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / 'content' / 'pages').mkdir(parents=True)

        def fact(value, year, name, source):
            return {'value': value, 'unit': 'units', 'display': f'{value} units', 'year': year,
                    'scope': f'{name} scope', 'source': source,
                    'quote': f'Exact {name.lower()} sentence.', 'evidence_type': 'sentence'}

        def source(name, title, year):
            return {'publisher': name, 'title': title, 'date': str(year), 'publication_year': year,
                    'url': 'https://example.org/' + title.split()[0].lower()}

        self.facts = {'first': fact(100, 2021, 'First', 'one'),
                      'second': fact(4, '2019-2020', 'Second', 'two'),
                      'third': fact(50, 2023, 'Third', 'one')}
        self.sources = {'one': source('Publisher One', 'First paper', 2024),
                        'two': source('Publisher Two', 'Second paper', 2023)}
        self.site = {
            'title': 'Example', 'base_url': 'https://example.org/', 'booking_url': 'https://example.org/book',
            'description': 'Example description', 'disclaimer': 'Example disclaimer',
            'nav': [{'label': 'Home', 'href': 'index.html'}], 'footer_groups': [],
            'pages': [{'slug': 'index', 'file': 'index.html', 'title': 'Home', 'nav_label': 'Home'}],
        }
        self.page = '<h1>Example</h1><p><x-fact id="first"/></p>' + SOURCES

    def save(self):
        for name in ('facts', 'sources', 'site'):
            self.write(f'content/{name}.json', json.dumps(getattr(self, name)))
        self.write('content/pages/index.html', self.page)

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')

    def build(self, strict=False):
        self.save()
        with contextlib.redirect_stderr(io.StringIO()):
            return build.build(self.root, self.root / 'out', strict=strict)

    def output(self):
        return self.build(strict=True)[0]['index.html']

    @staticmethod
    def main_content(output):
        return output.split('<main id="main">', 1)[1].split('</main>', 1)[0]

    def assert_error(self, pattern, location='', strict=False):
        with self.assertRaisesRegex(build.BuildError, pattern) as caught:
            self.build(strict=strict)
        self.assertIn(location, str(caught.exception))

    def assert_page_error(self, markup, pattern):
        """The page fails, and the message points at the markup on its second line."""
        self.page = '<h1>Example</h1>\n' + markup + SOURCES
        self.assert_error(pattern, 'content/pages/index.html:2:')


class MarkupSafetyTests(SiteFixture):
    def test_html_escaping(self):
        self.facts['first'].update(display='100 < 200 & "quoted"', scope='<Scope & group>',
                                   quote='Exact <sentence> & "quoted".')
        self.sources['one'].update(publisher='A & B', title='<Research>')
        self.site['title'] = '<Site & title>'
        output = self.output()
        for text in ('100 &lt; 200 &amp; &quot;quoted&quot;', '&lt;Scope &amp; group&gt;',
                     'Exact &lt;sentence&gt; &amp; &quot;quoted&quot;.', '>A &amp; B</span>',
                     '&lt;Research&gt;', '&lt;Site &amp; title&gt;'):
            self.assertIn(text, output)
        self.assertNotIn('<Research>', output)

    def test_authored_text_and_attributes_escape_decoded_values_once(self):
        value = 'A < B > C & "D" \'E\' <script>alert()</script>'
        escaped = html.escape(value, quote=True)
        self.page = f'<h1 title="{escaped}">{escaped} <strong>safe</strong></h1>'
        main = self.main_content(self.output())
        markup = MarkupCollector(main)
        self.assertIn(('h1', {'title': value}), markup.elements)
        self.assertIn(value + ' safe', markup.text)
        self.assertIn(escaped + ' <strong>safe</strong>', main)
        self.assertNotIn('script', [tag for tag, _ in markup.elements])

    def test_json_ld_round_trips_special_text_without_executable_markup(self):
        value = 'A & < > </script><script> "quoted" \'single\''
        self.site['json_ld'] = {'name': value}
        payload = self.output().split('<script type="application/ld+json">', 1)[1].split('</script>', 1)[0]
        self.assertEqual(json.loads(payload)['name'], value)
        for char in '<>&':
            self.assertNotIn(char, payload)

    def test_rejects_executable_unknown_and_unapproved_markup(self):
        cases = {
            '<script>alert("unsafe")</script>': 'unsafe tag <script>',
            '<iframe src="https://example.org/"></iframe>': 'unsafe tag <iframe>',
            '<style>p { color: red }</style>': 'unsafe tag <style>',
            '<unknown>Text</unknown>': 'unsafe tag <unknown>',
            '<x-facct id="first"/>': 'unknown custom tag',
            '<p style="color:red">Text</p>': "unknown p attribute 'style'",
            '<p data-source-evidence="true">Text</p>': 'unknown p attribute',
            '<p onclick="attack()">Text</p>': 'event attribute',
            '<img src="assets/icon.png" alt="" onerror="attack()">': 'event attribute',
            '<x-fact id="first" onclick="attack()"/>': 'event attribute',
            '<x-fact id="first" unknown="value"/>': 'unknown x-fact attribute',
        }
        for markup, message in cases.items():
            with self.subTest(markup=markup):
                self.assert_page_error(markup, message)

    def test_unsafe_urls_are_rejected_in_every_field(self):
        unsafe = ('http://example.org/path', 'javascript:alert(1)', 'data:text/plain,hello',
                  'file:///tmp/example', '//example.org/path',
                  'https://:443/path', ' https://example.org/path ',
                  'https://user:pass@example.org/', 'https://example.org\\evil', 'https://example.org/%0a')
        fields = {
            'source': (self.sources['one'], 'url', 'content/sources.json'),
            'base': (self.site, 'base_url', 'content/site.json'),
            'booking': (self.site, 'booking_url', 'content/site.json'),
            'nav': (self.site['nav'][0], 'href', 'content/site.json'),
        }
        for name, (record, key, location) in fields.items():
            original = record[key]
            for value in unsafe:
                with self.subTest(field=name, url=value):
                    record[key] = value
                    self.assert_error('URL', location)
            record[key] = original
        for value in unsafe:
            with self.subTest(field='page', url=value):
                self.assert_page_error(f'<p><a href="{html.escape(value)}">Open</a></p>', 'URL')
                self.assert_page_error(f'<img src="{html.escape(value)}" alt="">', 'URL')
        self.assert_page_error('<p><a href="java&#x73;cript:alert(1)">Open</a></p>', 'URL')

    def test_unresolved_internal_anchor_is_rejected(self):
        for href in ('#missing', 'index.html#missing', 'missing.html', 'https://example.org/#missing'):
            with self.subTest(href=href):
                self.assert_page_error(f'<p><a href="{href}">Go</a></p>', 'unresolved internal anchor')

    def test_dash_in_authored_prose_is_rejected(self):
        for markup in ('<p>Authored — prose.</p>', '<p>Authored &ndash; prose.</p>', '<p title="A – B">Text</p>'):
            with self.subTest(markup=markup):
                self.page = markup
                self.assert_error('dash is not permitted')

    def test_prohibited_name_is_rejected(self):
        first, last = 'Speakers', 'Academy'
        for markup in (f'<p>{first} {last}</p>', f'<p>&#83;peakers {last}</p>',
                       f'<p>Spe<strong>akers</strong> {last}</p>'):
            with self.subTest(markup=markup):
                self.page = markup
                self.assert_error('prohibited name')
        self.page = '<p>Text</p>'
        self.facts['second']['quote'] = f'{first} {last}.'
        self.assert_error('prohibited name', 'content/facts.json')

    def test_oversize_line_is_rejected(self):
        for payload in ('x' * 12001, '界' * 4500):
            with self.subTest(character=payload[0]):
                self.assert_page_error(f'<p>{payload}</p>', '12000 bytes')


class ClaimTests(SiteFixture):
    def test_source_chips_resolve_locally_and_carry_the_publication_year(self):
        self.page = ('<p><x-fact id="first"/> <x-src id="two" fact="second" year="2029"/></p>'
                     '<x-result title="Result" stage="research" source="one" fact="first" year="2027">'
                     '<p>Details.</p></x-result>' + SOURCES)
        markup = MarkupCollector(self.output())
        self.assertEqual([text for _, text in markup.chips],
                         ['Publisher One 2024', 'Publisher Two 2023', 'Publisher One 2024'])
        ids = [attrs['id'] for _, attrs in markup.elements if 'id' in attrs]
        for attrs, _ in markup.chips:
            self.assertEqual(attrs['href'], '#src-' + attrs['data-src'])
            self.assertEqual(ids.count(attrs['href'][1:]), 1)
            self.assertEqual(ids.count(attrs['aria-describedby']), 1)

    def test_unknown_fact_is_rejected(self):
        self.assert_page_error('<p><x-fact id="missing"/></p>', 'unknown fact id')
        self.assert_page_error('<p data-src="one" data-fact="missing">Claim.</p>', 'unknown fact id')

    def test_unknown_source_is_rejected(self):
        for markup in ('<p>Claim <x-src id="missing" fact="first"/></p>',
                       '<p data-src="missing">Claim.</p>',
                       '<p data-src="missing" data-fact="first">100 units</p>'):
            with self.subTest(markup=markup):
                self.assert_page_error(markup, 'unknown source id')
        self.facts['first']['source'] = 'missing'
        self.assert_error('unknown source id', 'content/facts.json')

    def test_data_src_needs_its_own_fact_and_exact_text(self):
        for markup, message in (
                ('<p data-src="one">42 apples.</p>', "missing 'data-fact'"),
                ('<p data-src="two" data-fact="first">100 units</p>', 'does not match data-fact'),
                ('<p data-src="one" data-fact="first">101 units</p>', 'does not support this exact claim')):
            with self.subTest(markup=markup):
                self.assert_page_error(markup, message)

    def test_untagged_digits_are_rejected(self):
        for markup in ('<p>There are 42 apples.</p>', '<h2>42 apples</h2>', '<p>&#52;<strong>&#50;</strong> apples</p>',
                       '<p>½ of apples</p>', '<p><x-fact id="first"/> and 42 apples.</p>'):
            with self.subTest(markup=markup):
                self.assert_page_error(markup, 'untagged number')

    def test_untagged_number_words_are_rejected(self):
        for word in ('one', 'fifth', 'million', 'twice', 'half', 'eighties'):
            with self.subTest(word=word):
                self.assert_page_error(f'<p>The study found {word} cases.</p>', 'untagged number')
        self.assert_page_error('<p>The study found se<em>ven</em> cases.</p>', 'untagged number')

    def test_nolint_gives_no_exemption(self):
        self.assert_page_error('<p data-nolint="Route number">42 apples.</p>', 'untagged number')

    def test_nonclaim_marker_cannot_be_authored(self):
        for marker in ('cycle-step', 'owner-rhetoric', 'superseded-claim', 'invented'):
            with self.subTest(marker=marker):
                self.assert_page_error(f'<p><span data-nonclaim="{marker}">one</span></p>', 'nonclaim marker')

    def test_owner_rhetoric_accepts_only_exact_registered_phrases(self):
        for phrase in build.OWNER_RHETORIC:
            with self.subTest(phrase=phrase):
                self.page = f'<p>Text <x-rhetoric>{html.escape(phrase)}</x-rhetoric> text.</p>'
                self.output()
        for phrase in ('one thing and seven results', 'One thing', 'seven results', '', '<em>one thing</em>'):
            with self.subTest(phrase=phrase):
                self.assert_page_error(f'<p><x-rhetoric>{phrase}</x-rhetoric></p>', 'allowed exact phrase')
        self.assert_page_error('<p><x-rhetoric>one thing</x-rhetoric> and seven results.</p>', 'untagged number')

    def test_correction_before_text_must_match_the_history(self):
        record = {'date': '2026-12-10', 'item': 'Example', 'before': '42 old apples'}
        self.write('content/correction-history.json', json.dumps({'index': [record]}))
        page = ('<x-changelog><x-change date="2026-12-10" item="Example" '
                'before="42 old apples" now="Removed"/></x-changelog>')
        self.page = page
        self.assertIn('42 old apples', self.output())
        for old, new in (('42 old', '43 old'), ('12-10', '12-11'), ('"Example"', '"Other"')):
            with self.subTest(change=new):
                self.page = page.replace(old, new)
                self.assert_error('untagged number')


class EvidenceTests(SiteFixture):
    def test_unverified_evidence_is_never_quoted_and_fails_strict(self):
        self.facts['first'].update(evidence_type=None, evidence_status='unverified')
        files, report = self.build()
        self.assertNotIn('Exact first sentence.', files['index.html'])
        self.assertEqual(report['evidence_unverified'], ['first'])
        self.assert_error('unverified evidence for used facts: first', strict=True)

    def test_unverified_publication_year_fails_strict(self):
        self.sources['one']['publication_year_status'] = 'unverified'
        self.assertEqual(self.build()[1]['publication_year_unverified'], ['one'])
        self.assert_error('unverified publication year for used sources: one', strict=True)

    def test_sample_facts_fail_strict(self):
        self.facts['first']['sample'] = True
        self.assertEqual(self.build()[1]['sample_facts'], ['first'])
        self.assert_error('sample facts remain', strict=True)

    def test_future_publication_year_is_rejected(self):
        future = datetime.date.today().year + 1
        self.sources['one'].update(publication_year=future, date=str(future))
        self.assert_error('non-future year', 'content/sources.json')

    def test_excerpt_needs_every_cut_marked(self):
        fact = self.facts['first']
        fact.update(evidence_type='excerpt', quote='[...] start [...] middle [...]')
        self.assert_error('explicit cut markers')
        fact['evidence_cuts'] = {'start': True, 'middle': 1, 'end': True}
        self.assertIn('Show the source excerpt', self.output())
        for text in ('start [...] middle [...]', '[...] start middle [...]', '[...] start [...] middle',
                     '[...] start ... middle [...]', '[...] start … middle [...]'):
            with self.subTest(quote=text):
                fact['quote'] = text
                self.assert_error('excerpt cut marker')

    def test_table_and_chart_data_are_never_labelled_a_quotation(self):
        fact = self.facts['first']
        for kind, label in (('table-data', 'Show the table data'), ('chart-data', 'Show the chart data')):
            with self.subTest(kind=kind):
                fact.update(evidence_type=kind, quote='Series: 100 units', evidence_locator='')
                self.assert_error('needs a table or chart locator')
                fact['evidence_locator'] = 'Report, annex.'
                details = self.output().split('<li data-fact="first">', 1)[1].split('</li>', 1)[0]
                self.assertIn(f'<summary>{label}</summary>', details)
                self.assertIn('Report, annex.', details)
                for text in ('exact sentence', 'excerpt', 'uotation', '<q', '<blockquote'):
                    self.assertNotIn(text, details)


class ChartTests(SiteFixture):
    def chart(self, *facts, scale='linear'):
        rows = ''.join(f'<x-bar fact="{fact}" label="Row"/>' for fact in facts)
        self.page = f'<x-bars title="Chart" unit="units" scale="{scale}">{rows}</x-bars>' + SOURCES

    def bars(self, output):
        return [attrs for tag, attrs in MarkupCollector(output).elements
                if 'bar-fill' in attrs.get('class', '').split()]

    def test_linear_bars_keep_scale(self):
        self.facts['second']['value'] = 0
        self.chart('first', 'third', 'second')
        output = self.output()
        bars = self.bars(output)
        self.assertEqual([bar['style'] for bar in bars],
                         ['width:100.000000%', 'width:50.000000%', 'width:0.000000%'])
        self.assertEqual(['bar-linear-positive' in bar['class'].split() for bar in bars], [True, True, False])
        self.assertIn('Linear scale, starting at zero.', output)
        self.assertNotIn('Logarithmic', output)

    def test_log_bars_disclose_their_scale(self):
        self.chart('first', 'second', scale='log')
        output = self.output()
        self.assertIn('Logarithmic scale (log10 of 1 + value).', output)
        self.assertNotIn('Linear scale', output)
        self.assertEqual(self.bars(output)[1]['style'], f'width:{build.bar_width(4, 100, "log"):.6f}%')

    def test_unit_mismatch_is_rejected(self):
        self.chart('first', 'third')
        for unit in ('litres', None):
            with self.subTest(unit=unit):
                self.facts['third']['unit'] = unit
                self.assert_error('bar canonical unit must match chart unit')

    def test_ratio_formatting(self):
        for value, text in ((1.25, '1.2'), (9.94, '9.9'), (10, '10'), (25.4, '25'), (1234, '1200')):
            with self.subTest(value=value):
                self.assertEqual(build.format_ratio(value), text)
        for value in (-1, float('inf'), float('nan')):
            with self.subTest(value=value), self.assertRaises(ValueError):
                build.format_ratio(value)


class DistTests(SiteFixture):
    def setUp(self):
        super().setUp()
        base = self.site['base_url']
        self.save()
        self.write('assets/site.css', 'body {}')
        self.write('assets/brand/mark.png', 'image')
        self.write('robots.txt', f'User-agent: *\nAllow: /\nSitemap: {base}sitemap.xml\n')
        self.write('sitemap.xml', f'<urlset><url><loc>{base}</loc></url></urlset>')
        self.write('llms.txt', f'[Example]({base})\n')
        self.write('404.html', '<p>Not found</p>')
        self.write('CNAME', 'example.org')
        self.write('redirect/_redirects', f'/* {base}:splat 301\n')
        self.dist = self.root / 'dist'
        for name, value in (('ROOT', self.root), ('DIST', self.dist)):
            patcher = mock.patch.object(build, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def dist_files(self):
        return {str(path.relative_to(self.dist)): path.read_bytes()
                for path in self.dist.rglob('*') if path.is_file()}

    def assert_address_error(self, pattern):
        with self.assertRaisesRegex(build.BuildError, pattern):
            build.check_site_addresses(self.root, self.site['base_url'])

    def test_dist_holds_exactly_the_public_files(self):
        self.write('dist/stale.html', 'stale')
        build.build_dist(strict=True)
        files = self.dist_files()
        self.assertEqual(set(files), {'index.html', 'assets/site.css', 'assets/brand/mark.png',
                                      'robots.txt', 'sitemap.xml', 'llms.txt', '404.html'})
        self.assertEqual(files['robots.txt'], (self.root / 'robots.txt').read_bytes())
        self.assertTrue((self.root / 'build-report.json').is_file())

    def test_failed_build_leaves_the_previous_dist_untouched(self):
        build.build_dist(strict=True)
        before = self.dist_files()
        entries = sorted(path.name for path in self.root.iterdir())
        for name, text in (('content/pages/index.html', '<p>42 apples</p>'), ('404.html', None)):
            with self.subTest(file=name):
                path = self.root / name
                original = path.read_text(encoding='utf-8')
                path.unlink() if text is None else path.write_text(text, encoding='utf-8')
                with self.assertRaises(build.BuildError):
                    build.build_dist(strict=True)
                path.write_text(original, encoding='utf-8')
                self.assertEqual(self.dist_files(), before)
        rename = Path.rename

        def failing_rename(path, target):
            if path.name == 'new':
                raise OSError('disk error')
            return rename(path, target)

        with mock.patch.object(Path, 'rename', failing_rename), self.assertRaisesRegex(OSError, 'disk error'):
            build.build_dist(strict=True)
        self.assertEqual(self.dist_files(), before)
        self.assertEqual(sorted(path.name for path in self.root.iterdir()), entries)

    def test_site_addresses_reject_each_mismatch(self):
        base = self.site['base_url']
        build.check_site_addresses(self.root, base)
        cases = (
            ('robots.txt', f'Sitemap: {base}sitemap.xml\n# other.itsmrmetaverse.com', 'robots.txt: unexpected host'),
            ('robots.txt', 'Sitemap: https://other.org/sitemap.xml', 'robots.txt: must have exactly one sitemap line'),
            ('sitemap.xml', '<urlset><url><loc>https://other.org/</loc></url></urlset>', 'sitemap.xml: unexpected address'),
            ('sitemap.xml', '<urlset></urlset>', 'sitemap.xml: addresses differ'),
            ('sitemap.xml', f'<urlset><loc>{base}</loc><loc>{base}extra.html</loc></urlset>', 'sitemap.xml: addresses differ'),
            ('CNAME', 'other.org', 'CNAME: must contain exactly'),
            ('llms.txt', 'https://other.org/', 'llms.txt: must contain'),
            ('redirect/_redirects', '/* https://other.org/:splat 301', 'redirect/_redirects: must be exactly one line'),
            ('redirect/_redirects', f'/* {base}:splat 301\n/a /b 301', 'redirect/_redirects: must be exactly one line'),
        )
        for name, text, message in cases:
            with self.subTest(file=name, message=message):
                original = (self.root / name).read_text(encoding='utf-8')
                self.write(name, text)
                self.assert_address_error(message)
                self.write(name, original)

    def test_leftover_old_host_is_rejected_in_every_file(self):
        for name in ('robots.txt', 'sitemap.xml', 'llms.txt', 'CNAME', '404.html'):
            with self.subTest(file=name):
                original = (self.root / name).read_text(encoding='utf-8')
                self.write(name, original + '\nCompared-to-what.itsmrmetaverse.com')
                self.assert_address_error(f'{name}: contains the old address')
                self.write(name, original)


if __name__ == '__main__':
    unittest.main()
