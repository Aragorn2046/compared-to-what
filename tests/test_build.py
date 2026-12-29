"""Generator safety rules and built site checks."""
import contextlib
import datetime
import fcntl
import hashlib
import html
import io
import json
import re
import struct
import tempfile
import unittest
import zlib
from decimal import Decimal
from html.parser import HTMLParser
from pathlib import Path
from unittest import mock
from xml.etree.ElementTree import TreeBuilder

import build

SOURCES = '<x-sources/>'

WORDMARKS = ('wordmark-v31-fade-name-800.png', 'wordmark-small-fade-40px.png',
             'wordmark-small-fade-32px.png', 'wordmark-small-fade-24px.png')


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
            return {'display': f'{value} units', 'year': year,
                    'scope': f'{name} scope', 'source': source,
                    'quote': f'Exact {name.lower()} sentence.', 'evidence_type': 'sentence'}

        def source(name, title, year):
            return {'publisher': name, 'title': title, 'date': str(year), 'publication_year': year,
                    'url': 'https://research.example.org/' + title.split()[0].lower()}

        self.facts = {'first': fact(100, 2021, 'First', 'one'),
                      'second': fact(4, '2019-2020', 'Second', 'two'),
                      'third': fact(50, 2023, 'Third', 'one')}
        self.sources = {'one': source('Publisher One', 'First paper', 2024),
                        'two': source('Publisher Two', 'Second paper', 2023)}
        self.site = {
            'title': 'Example', 'base_url': 'https://example.org/', 'booking_url': 'https://book.example.org/',
            'description': 'Example description', 'disclaimer': 'Example disclaimer',
            'nav': [{'label': 'Home', 'href': './'}, {'label': 'Corrections', 'href': 'corrections'}],
            'footer_groups': [],
            'pages': [{'slug': 'index', 'file': 'index.html', 'title': 'Home', 'nav_label': 'Home'},
                      {'slug': 'corrections', 'file': 'corrections.html', 'title': 'Corrections', 'nav_label': 'Corrections'}],
        }
        self.page = '<h1>Example</h1><p><x-fact id="first"/></p>' + SOURCES

        base = self.site['base_url']
        self.write('assets/site.css', 'body {}')
        self.write('assets/site.js', '')
        for name in ('mark.png', *WORDMARKS):
            self.write(f'assets/brand/{name}', 'image')
        self.write('robots.txt', f'User-agent: *\nAllow: /\nSitemap: {base}sitemap.xml\n')
        self.write('sitemap.xml', f'<urlset><loc>{base}</loc><loc>{base}corrections</loc></urlset>')
        self.write('llms.txt', f'[Example]({base})\n')
        self.write('404.html', '<p>Not found</p>')
        self.write('_redirects', '/old / 301\n')
        self.write('redirect/_redirects', f'/* {base}:splat 301\n')
        self.write('redirect/index.html', f'<link rel="canonical" href="{base}">'
                   f"<script>location.replace('{base.rstrip('/')}' + location.pathname + "
                   f'location.search + location.hash)</script><a href="{base}">Home</a>')

    def save(self):
        for name in ('facts', 'sources', 'site'):
            self.write(f'content/{name}.json', json.dumps(getattr(self, name)))
        self.write('content/pages/index.html', self.page)
        self.write('content/pages/corrections.html', '<h1>Corrections</h1>')

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')

    def build(self, strict=False):
        self.save()
        with tempfile.TemporaryDirectory(dir=self.root) as output:
            return build.build(self.root, output, strict=strict)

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
    def test_details_accept_name_and_boolean_open(self):
        self.page = '<details name="door" open><summary>Door</summary><p>Inside.</p></details>'
        markup = MarkupCollector(self.output())
        self.assertIn(('details', {'name': 'door', 'open': ''}), markup.elements)
        self.assertIn(('body', {'class': 'page-index'}), markup.elements)
        self.assert_page_error('<details open name="door" name="other"></details>', 'duplicate attribute')
        self.assert_page_error('<p open>Open</p>', 'unknown p attribute')

    def test_door_note_is_a_span(self):
        self.page = ('<details class="door"><summary><h3>Door</h3>'
                     '<span class="door-note">Preview</span></summary></details>')
        self.assertIn(('span', {'class': 'door-note'}), MarkupCollector(self.output()).elements)
        self.assert_page_error(self.page.replace('<span', '<p').replace('</span>', '</p>'),
                               'door-note must be a span')

    def test_recipientless_mailto_accepts_only_encoded_subject_and_body(self):
        permitted = ('mailto:?subject=The%20deal&body=Agreed%0D%0AThanks%20%26%20best%3A'
                     '%20https%3A%2F%2Fexample.org%2Fdeal')
        self.page = f'<p><a href="{html.escape(permitted)}">Share</a></p>'
        self.assertIn(('a', {'href': permitted}), MarkupCollector(self.output()).elements)
        for href in ('mailto:me@example.org?subject=Share&body=Text', 'mailto:?subject=Share',
                     'mailto:?subject=Share&subject=Text', 'mailto:?subject=Share&body=A&cc=B',
                     'mailto:?subject=Share&body=A+B', 'mailto:?subject=Share&body=%xx',
                     'mailto:?subject=%0ABcc&body=Text', 'mailto:?subject=Share&body=Text#other'):
            with self.subTest(href=href):
                self.assert_page_error(f'<a href="{html.escape(href)}">Share</a>', 'mailto URL')
        self.assert_page_error('<img src="mailto:?subject=Share&amp;body=Text" alt="">', 'https URL')

    def test_mailto_checks_decoded_share_text(self):
        for field in ('subject', 'body'):
            for value, error in (('%32%35%20units', f'mailto {field} must contain no figures'),
                                 ('%54wo%20units', f'mailto {field} must contain no figures'),
                                 (''.join(f'%{ord(char):02x}' for char in build.FORBIDDEN), 'prohibited name')):
                with self.subTest(field=field, error=error):
                    fields = {'subject': 'Share', 'body': 'Text', field: value}
                    href = f'mailto:?subject={fields["subject"]}&body={fields["body"]}'
                    with self.assertRaisesRegex(build.BuildError, error):
                        build.validate_mailto(href, 'page.html', 2)

    def test_mailto_links_are_wrapped_for_cloudflare(self):
        mailto = '<a class="button" href="mailto:?subject=Share&amp;body=Text">Share</a>'
        normal = '<a class="button" href="corrections">Corrections</a>'
        row = f'<div>{normal}{mailto}</div>'
        expected = row.replace(mailto, f'<!--email_off-->{mailto}<!--/email_off-->')
        self.write('content/shared/share.html', row)
        for origin, markup in (('page', row), ('shared', '<x-include name="share"/>')):
            with self.subTest(origin=origin):
                self.page = markup
                output = self.output()
                self.assertIn(expected, output)
                self.assertEqual(output.count('<!--email_off-->'), 1)
                self.assertEqual(output.count('<!--/email_off-->'), 1)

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
        value = 'A & < > </script><script> "quoted" \'other\''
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
        for href in ('#missing', './#missing', '/correcitons', 'missing.html', 'corrections#missing', 'https://example.org/#missing',
                     'https://example.org/missing.html', 'https://EXAMPLE.org:443/missing.html', 'https://example.org/missing/'):
            with self.subTest(href=href):
                self.assert_page_error(f'<p><a href="{href}">Go</a></p>', 'unresolved internal reference')

    def test_resolvable_and_foreign_links_pass(self):
        for href in ('corrections', '/corrections', 'https://example.org', 'https://example.org/corrections#main',
                     'https://example.org/#sources', 'https://other.org/corrections.html#missing'):
            with self.subTest(href=href):
                self.page = f'<p><a href="{href}">Go</a> <x-fact id="first"/></p>' + SOURCES
                self.output()

    def test_links_to_same_site_html_pages_are_rejected(self):
        for href in ('index.html', '/corrections.html', 'https://EXAMPLE.org/corrections.html?x=1',
                     '/corrections%2ehtml', '/index', 'index', 'https://example.org/index#sources'):
            with self.subTest(href=href):
                self.assert_page_error(f'<p><a href="{href}">Go</a></p>', 'links to a redirect')

    def test_address_without_a_path_means_the_index_page(self):
        self.site['nav'][0]['href'] = 'https://example.org#top'
        self.page = '<p id="top">Top</p>'
        self.output()
        self.site['nav'][0]['href'] = 'https://example.org#missing'
        self.assert_error('unresolved internal reference')

    def test_missing_corrections_page_is_rejected(self):
        self.site['pages'].pop()
        self.assert_error("unresolved internal reference 'corrections'", 'content/site.json')

    def test_section_aliases_are_link_targets(self):
        section = '<x-section id="new" aliases="old older" label="Label" title="Title"><p>Text</p></x-section>'
        self.page = '<p><a href="#old">Go</a> <a href="./#older">Go</a></p>' + section
        self.assertIn('<section class="section" id="new"><span class="anchor-alias" id="old"></span>'
                      '<span class="anchor-alias" id="older"></span><div class="container">', self.output())
        for aliases, message in (('old old', 'duplicate id'), ('new', 'duplicate id'),
                                 ('a.b', 'invalid section alias identifier'), (' ', "missing 'aliases'")):
            with self.subTest(aliases=aliases):
                self.assert_page_error(section.replace('old older', aliases), message)

    def test_dash_in_authored_prose_is_rejected(self):
        for markup in ('<p>Authored — prose.</p>', '<p>Authored &ndash; prose.</p>',
                       '<p title="A – B">Text</p>', '<blockquote class="pull-quote"><div>10–20</div></blockquote>'):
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

    def test_metadata_rejects_digits_and_number_words(self):
        self.output()
        for target in (self.site, self.site['pages'][0]):
            original = target.copy()
            for field in ('title', 'description'):
                for text in ('Forecast for 2030', 'The second forecast'):
                    with self.subTest(field=field, text=text):
                        target[field] = text
                        self.assert_error('must contain no figures', 'content/site.json')
                        target.clear()
                        target.update(original)

    def test_structured_data_only_exempts_context(self):
        self.site['json_ld'] = {'@context': 'https://example.org/schema/2026', 'name': ['A forecast']}
        self.output()
        self.site['json_ld']['name'][0] = 'Forecast for 2030'
        self.assert_error('json_ld must contain no figures', 'content/site.json')

    def test_static_page_and_summary_exempt_urls_from_figure_check(self):
        self.write('llms.txt', '[Example](https://example.org/) https://other.org/2026')
        self.write('404.html', '<p>Read https://example.org/2026 for details.</p>')
        self.output()
        for filename in ('llms.txt', '404.html'):
            with self.subTest(file=filename):
                prior = (self.root / filename).read_text()
                self.write(filename, prior + ' See page two.')
                self.assert_error('must contain no figures', filename)
                self.write(filename, prior)

    def test_prohibited_spellings_fail_in_staged_text(self):
        first, last = 'Speakers', 'Academy'
        cases = (
            ('assets/site.js', f'const text = "{first}{last}";'),
            ('assets/site.css', f'p::after {{ content: "{first}-{last}"; }}'),
            ('assets/other.html', f'<a href="https://other.org/{first}%20{last}">Open</a>'),
            ('assets/other.html', f'<p>{first[:3]}<b>{first[3:]}</b> {last}</p>'),
            ('assets/other.html', f'<p title="{first[:3]}&lt;b&gt;{first[3:]}&lt;/b&gt; {last}">Text</p>'),
            ('assets/other.xml', f'<root>{first}&#45;{last}</root>'),
            ('assets/other.txt', f'%53{first[1:]}%2D{last}'),
        )
        for name, value in cases:
            with self.subTest(file=name, value=value):
                path = self.root / name
                prior = path.read_text() if path.exists() else ''
                self.write(name, value)
                self.assert_error('prohibited name', name)
                self.write(name, prior)
        self.output()

    def test_oversize_line_is_rejected(self):
        for payload in ('x' * 12001, '界' * 4500):
            with self.subTest(character=payload[0]):
                self.assert_page_error(f'<p>{payload}</p>', '12000 bytes')


class TitleKeyTests(SiteFixture):
    def test_key_marks_the_heading_of_each_component_without_changing_text_or_attributes(self):
        self.facts['first'].update(value=100, unit='units')
        self.facts['third']['display'] = '2023'
        self.page = (
            '<x-section id="power" label="Context" title="Where the power goes" key="power goes"></x-section>'
            '<x-result title="Tools already in use" key="in use" stage="deployed" source="two" fact="second"></x-result>'
            '<x-timeline><x-event year="2023" title="The plant opened" key="plant opened" fact="third"></x-event></x-timeline>'
            '<x-limit title="Where the evidence stops" key="evidence stops"></x-limit>'
            '<x-cycle title="How water returns" key="water returns">'
            '<x-step title="Collect the rain" key="the rain"></x-step>'
            '<x-step title="Store it safely"></x-step><x-step title="Send it back"></x-step></x-cycle>'
            '<x-bars title="Compare the demand" key="the demand" unit="units"><x-bar fact="first" label="Power"/></x-bars>'
            '<x-guess id="estimate" question="How much water?" key="much water" hint="Think about the scale." '
            'fact="second" min="0" max="50" start="15" step="0.5">'
            '<p>The answer is <x-fact id="second"/>.</p></x-guess>' + SOURCES
        )
        output = self.output()
        for heading in (
            '<h2>Where the <span class="key">power goes</span></h2>',
            '<h3>Tools already <span class="key">in use</span></h3>',
            '<h3>The <span class="key">plant opened</span></h3>',
            '<h3>Where the <span class="key">evidence stops</span></h3>',
            '<h3>How <span class="key">water returns</span></h3>',
            '<h4>Collect <span class="key">the rain</span></h4>',
            '<h3>Compare <span class="key">the demand</span></h3>',
            '<h3 id="estimate-question">How <span class="key">much water</span>?</h3>',
        ):
            with self.subTest(heading=heading):
                self.assertIn(heading, output)
        self.page = re.sub(r' key="[^"]*"', '', self.page)
        marked, plain = MarkupCollector(output), MarkupCollector(self.output())
        self.assertEqual(marked.text, plain.text)
        self.assertEqual([element for element in marked.elements if element != ('span', {'class': 'key'})],
                         plain.elements)

    def test_two_key_phrases_escape_ampersands_and_apostrophes(self):
        self.page = ('<x-limit title="Power &amp; water for the town&#39;s homes" '
                     'key="Power &amp; water|town&#39;s homes"></x-limit>')
        self.assertIn('<h3><span class="key">Power &amp; water</span> for the '
                      '<span class="key">town&#x27;s homes</span></h3>', self.output())

    def test_key_preserves_the_full_fact_proof_in_result_and_event_titles(self):
        self.facts['first']['display'] = '2021'
        self.facts['third']['display'] = 'Demand reached 42 units here'
        attrs = 'title="Demand reached 42 units here" title-fact="third" key="42 units"'
        self.page = (f'<x-result {attrs} stage="deployed" source="two" fact="second"></x-result>'
                     f'<x-timeline><x-event {attrs} year="2021" fact="first"></x-event></x-timeline>' + SOURCES)
        proof = ('<h3><span data-src="one" data-fact="third" data-proof="display">'
                 'Demand reached <span class="key">42 units</span> here</span></h3>')
        self.assertEqual(self.output().count(proof), 2)

    def test_title_proof_rejects_bad_key_markup_and_changed_text(self):
        self.facts['third']['display'] = 'Demand reached 42 units here'
        result = ('<x-result title="Demand reached 42 units here" title-fact="third" '
                  'stage="deployed" source="two" fact="second"></x-result>')
        for phrase, error in (
            ('<b>42 units</b>', 'generated proof must contain text only'),
            ('<span class="other">42 units</span>', 'generated proof must contain text only'),
            ('<span class="key" data-fact="third">42 units</span>', 'generated proof must contain text only'),
            ('<span class="key"><span class="key">42 units</span></span>', 'generated proof must contain text only'),
            ('<span class="key">43 units</span>', 'does not support this exact display text'),
        ):
            with self.subTest(phrase=phrase), mock.patch.object(
                    build, 'heading_html', return_value=f'Demand reached {phrase} here'):
                self.assert_page_error(result, error)

    def test_invalid_key_phrases_report_the_title_location(self):
        for title, key, error in (
            ('Heat and water', '', 'must not be empty'),
            ('Heat and water', 'Heat||water', 'must not be empty'),
            ('Heat and water', 'Heat| ', 'must not be empty'),
            ('Heat and water', 'power', 'does not occur'),
            ('Heat or water or power', 'or', 'occurs more than once'),
            ('Heat and water', 'water|Heat', 'follow title order'),
            ('Stored heat and water', 'Stored heat|heat and water', 'must not overlap'),
            ('Heat, water?', 'Heat|water', 'cover the whole title'),
            ('Heat and water', 'Heat and water', 'cover the whole title'),
            ('Heat and water', 'ater', 'word boundary'),
            ('Heat and water', 'wat', 'word boundary'),
        ):
            with self.subTest(title=title, key=key):
                self.assert_page_error(f'<x-limit title="{title}" key="{key}"></x-limit>', error)

    def test_absent_and_whole_keys_fail_for_sourced_titles_and_guess_questions(self):
        self.facts['third']['display'] = 'Where the water goes'
        for component, whole in (
            ('<x-result title="Where the water goes" key="{key}" title-fact="third" '
             'stage="deployed" source="two" fact="second"></x-result>', 'Where the water goes'),
            ('<x-guess id="estimate" question="How much water?" key="{key}" hint="Think about the scale." '
             'fact="second" min="0" max="50" start="15" step="0.5">'
             '<p>The answer is <x-fact id="second"/>.</p></x-guess>', 'How much water'),
        ):
            for key, error in (('power', 'does not occur'), (whole, 'cover the whole title')):
                with self.subTest(heading=whole, key=key):
                    self.assert_page_error(component.format(key=key), error)

    def test_raw_key_span_passes_lint_and_keeps_number_checks(self):
        self.page = '<h1>Where the <span class="key">power goes</span></h1>'
        self.assertIn(self.page, self.output())
        self.assert_page_error('<h2>Costs <span class="key">42</span> units</h2>', 'untagged number')


class BuildingBlockTests(SiteFixture):
    dots = ('<x-dots whole="first" part="third" sub="second" count="100" columns="10" '
            'whole-label="dots are all samples" part-label="of them have results" '
            'sub-label="of those have a full result"/>')
    guess = ('<x-guess id="estimate" question="How much?" hint="Think about the scale." '
             'fact="second" min="0" max="50" start="15" step="0.5" scale="linear" suffix=" litres">'
             '<p id="answer">The answer is <x-fact id="second"/>.</p></x-guess>')
    picks = ('<x-picks id="pick-share" labelledby="hook" options="2|10|25|50" suffix="%" '
             'verdicts="Good eye.|Lower &amp; try &lt;again&gt;.|Much lower.|Not even close." fact="share" '
             'before="All the data centres on Earth really use" after="of the world\'s electricity" '
             'whole="The whole block is all the electricity in the world.">'
             '<p class="picks-more">For context, this other amount is <x-fact id="second"/>.</p></x-picks>')

    def setUp(self):
        super().setUp()
        self.facts['share'] = dict(self.facts['second'], display='about 1.7%')

    def test_include_renders_shared_markup_and_uses_its_sources(self):
        self.page = '<p>Before <x-include name="deal"/> after.</p>' + SOURCES
        self.write('content/shared/deal.html', '<strong>Shared</strong> <x-fact id="second"/>')
        output = self.output()
        self.assertIn('Before <strong>Shared</strong>', output)
        self.assertIn('Source 1: Publisher Two 2023', output)
        self.assertNotIn('<x-include', output)

    def test_include_name_file_and_shared_lines_are_checked(self):
        self.assert_page_error('<x-include name="../deal"/>', 'invalid include identifier')
        self.page = '<x-include name="deal"/>'
        path = 'content/shared/deal.html'
        self.assert_error('cannot|No such file', path + ':1:')
        (self.root / path).mkdir(parents=True)
        self.assert_error('regular file', path + ':1:')
        (self.root / path).rmdir()
        for fragment, message in (('<x-include name="other"/>', 'nested x-include'),
                                  ('<x-fact id="missing"/>', 'unknown fact'),
                                  ('<p>Costs 42.</p>', 'untagged number'),
                                  ('<a href="#missing">Link</a>', 'unresolved internal reference'),
                                  ('<script>Unsafe</script>', 'unsafe tag')):
            with self.subTest(fragment=fragment):
                self.write(path, '\n' + fragment)
                self.assert_error(message, path + ':2:')

    def test_include_rejects_a_symlinked_shared_directory(self):
        self.write('fragments/deal.html', '<p>Shared.</p>')
        path = 'content/shared/deal.html'
        (self.root / path).parent.symlink_to(self.root / 'fragments', target_is_directory=True)
        with self.assertRaisesRegex(build.BuildError, f'{path}:1: shared directory must not be a symlink'):
            build.read_template(self.root, path, shared=True)

    def test_include_does_not_follow_content_outside_the_root(self):
        with tempfile.TemporaryDirectory() as external:
            target = Path(external) / 'shared'
            target.mkdir()
            (target / 'deal.html').write_text('<p>Shared.</p>', encoding='utf-8')
            root = self.root / 'nested'
            root.mkdir()
            (root / 'content').symlink_to(external, target_is_directory=True)
            with self.assertRaisesRegex(build.BuildError, 'inside content/shared under the build root'):
                build.read_template(root, 'content/shared/deal.html', shared=True)

    def set_dot_values(self):
        for fact, value in (('first', 100), ('third', 50), ('second', 4)):
            self.facts[fact].update(value=value, unit='units')
        self.facts['second']['dependencies'] = ['first']

    def test_dots_are_small_accessible_and_ordered(self):
        self.set_dot_values()
        self.page = self.dots + self.dots + SOURCES
        output = self.output()
        markup = MarkupCollector(output)
        self.assertEqual([attrs['aria-labelledby'] for tag, attrs in markup.elements if tag == 'svg'],
                         ['dots-1-legend', 'dots-2-legend'])
        self.assertIn(('figcaption', {'id': 'dots-1-legend'}), markup.elements)
        self.assertIn(('path', {'fill': 'url(#dots-1-solid)', 'd': 'M0 0h40v10h-40z'}), markup.elements)
        self.assertIn(('path', {'fill': 'url(#dots-1-ring)', 'd': 'M40 0h60v10h-60zM0 10h100v40h-100z'}),
                      markup.elements)
        self.assertEqual(sum(tag == 'circle' for tag, _ in markup.elements), 6)
        self.assertTrue(all('source-chip-inline' in attrs['class'].split() for attrs, _ in markup.chips))
        self.assertEqual([(attrs['data-fact'], text.strip()) for attrs, text in markup.chips],
                         [('first', '[1]'), ('third', '[1]'), ('second', '[2]'), ('first', '[1]')] * 2)
        legend = output.split('<ul class="dots-legend" role="list">', 1)[1].split('</ul>', 1)[0]
        total, part, sub = legend.split('<li>')[1:]
        self.assertNotIn('dots-swatch', total)
        self.assertIn('dots-swatch dots-ring', part)
        self.assertIn('dots-swatch dots-solid', sub)
        self.page = self.dots.replace('count="100"', 'count="1000"') + SOURCES
        markup = MarkupCollector(self.output())
        for legend in ('1,000 dots are all samples [1]', '500 of them have results [1]',
                       '40 of those have a full result [2] [1]'):
            self.assertIn(legend, markup.text.replace('\u2060', '').replace('\n', ''))
        self.page = self.dots.replace('count="100"', 'count="101"') + SOURCES
        self.assertIn('viewBox="0 0 100 110"', self.output())

        self.facts['second'].pop('value')
        self.facts['second'].pop('unit')
        self.page = self.dots.replace(' sub="second"', '').replace(' sub-label="of those have a full result"', '') + SOURCES
        output = self.output()
        self.assertIn('url(#dots-1-solid)', output)
        self.assertNotIn('url(#dots-1-ring)', output)

    def test_dots_validate_bounds_units_and_labels(self):
        self.set_dot_values()
        for old, new, error in (('count="100"', 'count="1001"', 'dots count'),
                                ('columns="10"', 'columns="9"', 'dots columns'),
                                ('sub-label="of those have a full result"', '', 'must appear together'),
                                ('samples', '100 samples', 'whole-label must contain no figures'),
                                ('have results', 'have fifty results', 'part-label must contain no figures')):
            with self.subTest(attribute=old):
                self.assert_page_error(self.dots.replace(old, new), error)
        self.assert_page_error(self.dots.replace('part="third" sub="second"', 'part="second" sub="third"'),
                               'sub <= part')
        self.facts['second'].update(unit='samples', display='4 samples')
        self.assert_page_error(self.dots, 'same unit')
        self.facts['second'].pop('value')
        self.facts['second'].pop('unit')
        self.assert_page_error(self.dots, 'sub value must be a finite number')

    def test_ring_dots_have_the_same_outer_radius_as_filled_dots(self):
        self.set_dot_values()
        self.page = self.dots + SOURCES
        radii = {}
        for tag, attrs in MarkupCollector(self.output()).elements:
            if tag == 'circle':
                radii.setdefault(attrs['class'], set()).add(Decimal(attrs['r']))
        self.assertEqual({name: len(values) for name, values in radii.items()},
                         {'dots-ring': 1, 'dots-solid': 1, 'dots-rest': 1})
        ring, = radii['dots-ring']
        solid, = radii['dots-solid']
        rest, = radii['dots-rest']
        css = (build.ROOT / 'assets/site.css').read_text(encoding='utf-8')
        stroke = Decimal(re.search(r'\.dots-ring\s*\{[^}]*stroke-width:\s*([\d.]+)', css)[1])
        self.assertEqual(ring + stroke / 2, solid)
        self.assertEqual(solid, rest)

    def test_guess_preserves_the_answer_and_keeps_configuration_in_attributes(self):
        self.page = self.guess + SOURCES
        markup = MarkupCollector(self.main_content(self.output()))
        controls = next(attrs for _, attrs in markup.elements if attrs.get('class') == 'guess-controls')
        self.assertIn('hidden', controls)
        self.assertEqual((float(controls['data-start']), controls['data-suffix'], controls['data-answer']),
                         (15, ' litres', '4 units'))
        self.assertEqual(controls['data-suffix-one'], ' litres')
        self.assertNotIn('15', markup.text)
        self.assertIn('How much?', markup.text)
        self.assertIn('The answer is 4 units', markup.text)
        self.assertIn(('div', {'class': 'guess-answer'}), markup.elements)
        self.assertIn(('label', {'for': 'estimate-range'}), markup.elements)
        self.assertIn(('input', {'id': 'estimate-range', 'type': 'range', 'aria-describedby': 'estimate-hint'}),
                      markup.elements)
        self.page = self.guess.replace('scale="linear"', 'scale="log"').replace('min="0"', 'min="1"').replace(' step="0.5"', '') + SOURCES
        self.page = self.page.replace('suffix=" litres"', 'suffix=" litres" suffix-one=" litre"')
        output = self.output()
        self.assertIn('data-scale="log"', output)
        self.assertIn('data-suffix-one=" litre"', output)

    def test_guess_checks_the_fact_scale_and_range(self):
        for old, new, error in (('min="0"', 'min="50"', 'min < max'),
                                ('start="15"', 'start="51"', 'start within the range'),
                                ('start="15"', 'start="NaN"', 'finite number'),
                                ('start="15"', 'start="15.1"', 'start must lie on the step grid'),
                                ('step="0.5"', 'step="0"', 'step must be positive'),
                                ('scale="linear"', 'scale="log"', 'log guess min must be positive'),
                                ('scale="linear"', 'scale="other"', 'scale must be'),
                                ('fact="second"', 'fact="missing"', 'unknown fact')):
            with self.subTest(attribute=old):
                self.assert_page_error(self.guess.replace(old, new, 1), error)

    def test_decimal_guess_step_is_measured_from_min(self):
        self.page = (self.guess.replace('min="0"', 'min="0.1"').replace('start="15"', 'start="0.3"')
                     .replace('step="0.5"', 'step="0.2"')) + SOURCES
        self.assertIn('data-start="0.3"', self.output())

    def test_guess_body_must_show_the_answer_fact(self):
        for body in ('The answer is unavailable', '<x-fact id="first"/>', '<x-period fact="second" value="2019"/>',
                     '<span data-src="two" data-fact="second"><em>Unavailable</em></span>'):
            with self.subTest(body=body):
                self.assert_page_error(self.guess.replace('<x-fact id="second"/>', body),
                                       'guess body must show its answer fact')
        for body in ('<span data-src="two" data-fact="second">4 units</span>',
                     '<x-stat fact="second" label="Actual amount"/>'):
            with self.subTest(body=body):
                self.page = self.guess.replace('<p id="answer">The answer is <x-fact id="second"/>.</p>', body) + SOURCES
                self.output()
        self.facts['first'].update(value=100, unit='units')
        self.facts['second'].update(value=4, unit='units')
        for body in ('<x-ratio a="second" b="first"/>', '<x-ratio a="first" b="second"/>'):
            with self.subTest(body=body):
                self.assert_page_error(
                    self.guess.replace('<p id="answer">The answer is <x-fact id="second"/>.</p>', body),
                    'guess body must show its answer fact')

    def test_picks_renders_radios_verdicts_answer_and_legend(self):
        self.page = '<h1 id="hook">How much?</h1>' + self.picks + SOURCES
        output = self.main_content(self.output())
        markup = MarkupCollector(output)
        self.assertIn(('div', {'class': 'picks', 'id': 'pick-share', 'role': 'radiogroup',
                               'aria-labelledby': 'hook'}), markup.elements)
        self.assertIn(('div', {'class': 'picks-live', 'aria-live': 'polite'}), markup.elements)
        self.assertEqual([attrs for tag, attrs in markup.elements if tag == 'input'], [
            {'type': 'radio', 'name': 'pick-share', 'id': f'pick-share-{index}', 'value': value}
            for index, value in enumerate(('2', '10', '25', '50'), 1)
        ])
        self.assertEqual([attrs['for'] for tag, attrs in markup.elements if tag == 'label'],
                         [f'pick-share-{n}' for n in range(1, 5)])
        self.assertIn('Lower &amp; try &lt;again&gt;.', output)
        self.assertIn('You guessed 2%. Good eye.', markup.text)
        for option, ratio in ((10, 6), (25, 15), (50, 29)):
            self.assertIn(f"You guessed {option}%. That's about {ratio} times too much.", markup.text)
            self.assertIn(f'Your guess: {option}%', markup.text)
        self.assertIn("All the data centres on Earth really use about 1.7% of the world's electricity.",
                      markup.text)
        self.assertIn('The real share', markup.text)
        self.assertIn('The whole block is all the electricity in the world.', markup.text)
        self.assertIn('For context, this other amount is 4 units', markup.text)
        self.assertIn('Guess again', markup.text)
        self.assertTrue(any(attrs['data-fact'] == 'share' for attrs, _ in markup.chips))

    def test_picks_requires_strictly_increasing_options(self):
        for options in ('2|25|10|50', '2|10|10.0|50'):
            with self.subTest(options=options):
                self.assert_page_error(self.picks.replace('2|10|25|50', options), 'strictly increasing order')

    def test_picks_requires_a_first_option_that_rounds_to_the_truth(self):
        markup = self.picks.replace('2|10|25|50', '10|25|50').replace('|Not even close.', '')
        self.assert_page_error(markup, 'first option divided by the truth must round to 1')

    def test_picks_puts_the_first_verdict_and_check_mark_in_the_same_block(self):
        self.page = self.picks.replace('Good eye.', "You're right.") + SOURCES
        output = self.main_content(self.output())
        blocks = re.findall(r'<div class="picks-verdict picks-right" data-pick="([^"]+)">(.*?)</div>',
                            output, re.DOTALL)
        self.assertEqual([pick for pick, _ in blocks], ['1'])
        verdict = MarkupCollector(blocks[0][1]).text
        self.assertIn('✓', verdict)
        self.assertIn("You're right.", verdict)
        self.assertIn('You guessed 2%. Good eye.', verdict)

    def test_picks_draws_equal_cells_column_by_column_and_the_exact_truth_area(self):
        self.page = self.picks + SOURCES
        markup = MarkupCollector(self.main_content(self.output()))
        svg, = [attrs for tag, attrs in markup.elements if tag == 'svg']
        self.assertEqual(svg['viewbox'], '0 0 400 160')
        self.assertEqual(svg['aria-hidden'], 'true')
        paths = [attrs['d'] for tag, attrs in markup.elements if tag == 'path']
        self.assertEqual(len(paths), 6)
        cells = [path.split('Z')[:-1] for path in paths]
        self.assertEqual([len(path) for path in cells], [100, 2, 10, 25, 50, 2])
        self.assertEqual(cells[0][:6], ['M1 1h18v30h-18', 'M1 33h18v30h-18', 'M1 65h18v30h-18',
                                       'M1 97h18v30h-18', 'M1 129h18v30h-18', 'M21 1h18v30h-18'])
        for guess in cells[1:-1]:
            self.assertEqual(guess, cells[0][:len(guess)])
        full, partial = cells[-1]
        self.assertEqual(full, cells[0][0])
        self.assertTrue(partial.startswith('M1 33h18v'))
        self.assertEqual((Decimal(30) + Decimal(partial.removeprefix('M1 33h18v').removesuffix('h-18'))) / 30,
                         Decimal('1.7'))

    def test_picks_blocks_have_no_glow_and_the_real_share_does_not_transform(self):
        css = (build.ROOT / 'assets/site.css').read_text(encoding='utf-8')
        rules = re.findall(r'([^{}]+)\{([^{}]*)\}', css)
        keyframes = re.findall(r'@keyframes\s+([\w-]+)\s*\{((?:[^{}]|\{[^{}]*\})*)\}', css)
        for name in ('picks-real', 'picks-guess', 'picks-base'):
            with self.subTest(name=name):
                declarations = [body for selector, body in rules if re.search(rf'\.{name}(?![\w-])', selector)]
                self.assertTrue(declarations)
                animations = ' '.join(re.findall(r'\banimation(?:-name)?\s*:\s*([^;]+)', ' '.join(declarations)))
                for variable in re.findall(r'var\(\s*(--[\w-]+)', animations):
                    animations += ' ' + ' '.join(re.findall(rf'{re.escape(variable)}\s*:\s*([^;}}]+)', css))
                frame_names = set(re.findall(r'[\w-]+', animations))
                applied = ' '.join(declarations + [body for frame, body in keyframes if frame in frame_names])
                self.assertNotRegex(applied, r'\b(?:filter|box-shadow)\s*:|\bdrop-shadow\s*\(')
                if name == 'picks-real':
                    self.assertNotRegex(applied, r'\btransform(?:-[\w-]+)?\s*:')

    def test_picks_needs_one_verdict_per_option(self):
        for verdicts in ('Good eye.', 'Good eye.||Much lower.|Not even close.'):
            with self.subTest(verdicts=verdicts):
                markup = re.sub(r'verdicts="[^"]*"', f'verdicts="{verdicts}"', self.picks)
                self.assert_page_error(markup, 'picks needs one verdict per option')

    def test_picks_checks_its_fact_display(self):
        self.assert_page_error(self.picks.replace('fact="share"', 'fact="unknown"'), 'unknown fact id')
        invalid_display = 'picks fact display must contain exactly one plain decimal followed by the suffix'
        for display, error in (('about half', invalid_display), ('about 1.7% or 2%', invalid_display),
                               ('about 1,7%', invalid_display), ('about 1.7 units', invalid_display),
                               ('about 0%', 'picks truth must be positive and at most 100')):
            with self.subTest(display=display):
                self.facts['share']['display'] = display
                self.assert_page_error(self.picks, error)

    def test_picks_rejects_below_truth_and_small_wrong_ratios(self):
        self.assert_page_error(self.picks.replace('2|10|25|50', '1|10|25|50'), 'below the truth')
        self.assert_page_error(self.picks.replace('2|10|25|50', '2|2.1|25|50'), 'round.*at least 2')

    def test_picks_needs_before_after_and_whole(self):
        for attr in ('before', 'after', 'whole'):
            with self.subTest(attr=attr):
                self.assert_page_error(re.sub(rf' {attr}="[^"]*"', '', self.picks), f"missing '{attr}' attribute")

    def test_picks_does_not_exempt_authored_numbers(self):
        for snippet in ('<p>Costs 42.</p>', '<div class="picks-options"><span>25%</span></div>',
                        '<p class="picks-line">That is about 15 times too much.</p>'):
            with self.subTest(snippet=snippet):
                self.assert_page_error(self.picks.replace('</x-picks>', snippet + '</x-picks>'), 'untagged number')
        self.assert_page_error(self.picks.replace('Good eye.', 'Exactly 2%.'), 'untagged number')

    def test_lint_rejects_invalid_picks_nonclaim_markers(self):
        self.page = '<h1 id="hook">How much?</h1>' + self.picks + SOURCES
        original = build.PageRenderer.picks_html
        option = '<span data-nonclaim="picks-option">2%</span>'
        ratio = '<strong data-nonclaim="picks-ratio">about 6 times too much</strong>'
        picks_start = '<div class="picks"'

        for case, before, after in (('wrong ratio', ratio, ratio.replace('about 6', 'about 99')),
                                    ('unknown option', option, option.replace('2%', '99%')),
                                    ('outside picks', picks_start, option + picks_start)):
            def changed(renderer, node, out):
                return original(renderer, node, out).replace(before, after, 1)

            with self.subTest(case=case), mock.patch.object(build.PageRenderer, 'picks_html', changed):
                self.assert_error('invalid nonclaim marker')

    def test_picks_checks_the_option_count_and_numbers(self):
        for options, error in (('2', 'two to four options'), ('2|5|10|25|50', 'two to four options'),
                               ('2|many|25|50', 'plain non-negative numbers'),
                               ('2|-2|25|50', 'plain non-negative numbers'),
                               ('2|10|25|101', 'at most 100')):
            with self.subTest(options=options):
                self.assert_page_error(self.picks.replace('2|10|25|50', options), error)

    def test_picks_rejects_nested_controls_and_duplicate_ids(self):
        for tag, nested in (('x-picks', self.picks), ('x-guess', self.guess)):
            with self.subTest(tag=tag):
                markup = self.picks.replace('</x-picks>', f'<div>{nested}</div></x-picks>')
                self.assert_page_error(markup, f'nested {tag} is not allowed inside x-picks')
        self.assert_page_error(self.picks + self.picks, "duplicate id 'pick-share'")


class SharedLinkTests(SiteFixture):
    def setUp(self):
        super().setUp()
        self.page_meta = self.site['pages'][0]
        self.image = 'assets/share.png'
        self.page_meta.update(share_title='Share this page', share_description='A useful summary',
                              share_image=self.image, share_image_alt='A chart')

    def write_png(self, width, height):
        def chunk(name, data):
            return struct.pack('>I', len(data)) + name + data + struct.pack('>I', zlib.crc32(name + data))

        header = chunk(b'IHDR', struct.pack('>2I5B', width, height, 1, 0, 0, 0, 0))
        pixels = chunk(b'IDAT', zlib.compress(bytes(((width + 7) // 8 + 1) * height)))
        (self.root / self.image).write_bytes(b'\x89PNG\r\n\x1a\n' + header + pixels + chunk(b'IEND', b''))

    def test_share_metadata_reads_the_png_dimensions(self):
        self.write_png(1200, 630)
        markup = {attrs.get('property', attrs.get('name')): attrs.get('content')
                  for tag, attrs in MarkupCollector(self.output()).elements if tag == 'meta'}
        self.assertEqual({key: markup[key] for key in ('og:title', 'og:description', 'og:image', 'og:image:alt',
                                                      'og:image:width', 'og:image:height', 'twitter:card')},
                         {'og:title': 'Share this page', 'og:description': 'A useful summary',
                          'og:image': 'https://example.org/assets/share.png', 'og:image:alt': 'A chart',
                          'og:image:width': '1200', 'og:image:height': '630', 'twitter:card': 'summary_large_image'})

    def test_share_fields_require_a_png_with_alt_and_figure_free_text(self):
        self.assert_error('share_image .*cannot be read', 'content/site.json')
        self.write(self.image, 'fake image')
        self.assert_error('invalid PNG header', 'content/site.json')
        self.write_png(1200, 600)
        self.assert_error('1200 x 630', 'content/site.json')
        self.write_png(1200, 630)
        alt = self.page_meta.pop('share_image_alt')
        self.assert_error('share_image needs share_image_alt', 'content/site.json')
        self.page_meta['share_image_alt'] = alt
        for field in ('share_title', 'share_description', 'share_image_alt'):
            with self.subTest(field=field):
                prior = self.page_meta[field]
                self.page_meta[field] = 'Two views'
                self.assert_error(f'{field} must contain no figures', 'content/site.json')
                self.page_meta[field] = prior
        self.page_meta['share_image'] = 'assets/../share.png'
        self.assert_error('PNG under assets/', 'content/site.json')

    def test_staged_references_check_og_images(self):
        self.write_png(1200, 630)
        self.write('assets/share.html', '<meta property="og:image" content="https://example.org/assets/share.png">')
        self.output()
        self.write('assets/share.html', '<meta property="og:image" content="https://example.org/assets/missing.png">')
        self.assert_error('unresolved internal reference', 'assets/share.html:1:')


class ClaimTests(SiteFixture):
    def test_inline_chips_use_source_list_positions_and_named_chips_keep_the_label(self):
        self.sources['one']['short'] = 'Research'
        self.page = (SOURCES + '<p><x-fact id="first"/> <x-src id="one" fact="third"/> '
                     '<x-src id="two" fact="second"/>.</p>'
                     '<x-result title="Result" stage="research" source="one" fact="first">'
                     '<p>Details.</p></x-result>')
        output = self.output()
        markup = MarkupCollector(output)
        self.assertEqual([text.strip() for _, text in markup.chips],
                         ['[1]', '[2]', 'Publisher One 2024'])
        self.assertIn('<span class="source-chip-bracket" aria-hidden="true"> [</span>1'
                      '<span class="source-chip-bracket" aria-hidden="true">]</span>', output)
        self.assertIn('100 units [1]', markup.text.replace('\u2060', ''))
        self.assertEqual([attrs.get('aria-label') for attrs, _ in markup.chips],
                         ['Source 1: Research 2024', 'Source 2: Publisher Two 2023', None])
        self.assertTrue(all('style' not in attrs for attrs, _ in markup.chips))
        self.assertEqual(markup.chips[0][0]['data-related-facts'], 'third')
        ids = [attrs['id'] for _, attrs in markup.elements if 'id' in attrs]
        for attrs, _ in markup.chips:
            self.assertEqual(attrs['href'], '#src-' + attrs['data-src'])
            self.assertEqual(ids.count(attrs['href'][1:]), 1)
            self.assertEqual(ids.count(attrs['aria-describedby']), 1)

    def test_lint_rejects_an_inline_chip_with_the_wrong_number(self):
        original = build.PageRenderer.chip
        self.page = '<h1>Example</h1>\n<p><x-fact id="first"/></p>' + SOURCES

        def wrong_number(renderer, *args, **kwargs):
            return original(renderer, *args, **kwargs).replace('</span>1<span', '</span>2<span')

        with mock.patch.object(build.PageRenderer, 'chip', wrong_number):
            self.assert_error('does not support this exact citation text', 'content/pages/index.html:2:')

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

    def test_sign_or_decimal_mark_cannot_change_a_sourced_number(self):
        for before in ('.', '-', '−', '+', ',', 'about -', '-.'):
            with self.subTest(before=before):
                self.assert_page_error(f'<p>{before}<x-fact id="first"/></p>', 'untagged number')
        self.assert_page_error('<p><x-period fact="first" value="2021"/>.<x-period fact="third" value="2023"/></p>',
                               'untagged number')
        for markup in ('<x-fact id="first"/>.', '<x-fact id="first"/>, and more', 'non-<x-fact id="first"/>',
                       'In <x-period fact="first" value="2021"/>, and <x-period fact="third" value="2023"/>.',
                       '<x-period fact="second" value="2019-2020"/>.',
                       '<x-period fact="first" value="2021"/>-<x-period fact="third" value="2023"/>'):
            with self.subTest(markup=markup):
                self.page = f'<p>{markup}</p>' + SOURCES
                self.output()

    def test_untagged_number_words_are_rejected(self):
        for word in ('one', 'fifth', 'million', 'twice', 'half', 'eighties', 'hundreds', 'thousands', 'millions',
                     'billions', 'trillions', 'dozens', 'halves', 'quarters', 'quadrillion', 'quadrillions', 'doubled',
                     'doubles', 'doubling', 'tripled', 'triples', 'tripling', 'quadruple', 'quadrupled', 'halved',
                     'tenfold', 'Hundredfold', 'TENFOLD'):
            with self.subTest(word=word):
                self.assert_page_error(f'<p>The study found {word} cases.</p>', 'untagged number')
        self.assert_page_error('<p>The study found se<em>ven</em> cases.</p>', 'untagged number')

    def test_percent_and_names_are_not_number_words(self):
        self.page = '<p>AlphaFold predicts a percent.</p>'
        self.output()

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

    def test_owner_rhetoric_nobody_needs_requires_tag(self):
        self.page = '<p><x-rhetoric>nobody needs</x-rhetoric></p>'
        self.output()
        self.assert_page_error('<p>nobody needs</p>', 'untagged number')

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


class QuantityTests(SiteFixture):
    def setUp(self):
        super().setUp()
        self.facts['second'].update(value=4, unit='units')
        self.page = '<x-bars title="Chart" unit="units"><x-bar fact="second" label="Row"/></x-bars>' + SOURCES

    def test_zero_disagrees_with_display(self):
        self.facts['second']['value'] = 0
        self.assert_error('does not match the value')
        self.facts['second']['display'] = '0 units'
        self.assertIn('width:0.000000%', self.output())

    def test_value_and_unit_must_appear_together(self):
        self.facts['second'].update(value=138, unit='TWh', display='138 TWh')
        self.page = self.page.replace('unit="units"', 'unit="TWh"')
        self.output()
        self.facts['second']['unit'] = 'tonnes of CO2'
        self.assert_error('one plain quantity in an accepted unit')
        self.facts['second']['note'] = 'Converted = 138 tonnes of CO2.'
        self.assert_error('one plain quantity in an accepted unit')
        self.facts['second']['display'] = '138 tonnes of CO2'
        self.page = self.page.replace('unit="TWh"', 'unit="tonnes of CO2"')
        self.assertIn('>138 tonnes of CO2</span>', self.output())

    def test_quantity_must_be_one_plain_number_even_with_a_calculation(self):
        fact = self.facts['second']
        fact.update(value=4, unit='TWh per year', year=2025, note='Calculated = 4 TWh.')
        self.page = self.page.replace('unit="units"', 'unit="TWh per year"')
        for display in ('up to 4 TWh', '≤ 4 TWh', '3–5 TWh', '3 to 5 TWh', '3 or 5 TWh', '3 TWh to 5 TWh', '4 TWh or less',
                        '−4 TWh', '-4 TWh', '+4 TWh', ',4 TWh', '.4 TWh', '1,00 TWh', '4TWh', '4 ^TWh', '4 TWh.',
                        '4 TWh/day', '4 TWhs', '4 TWh a year', '4 TWh (per day)', '4 TWh (4 TWh) (4 TWh)', '4  TWh', '4 TWh\n'):
            with self.subTest(display=display):
                fact['display'] = display
                self.assert_error('one plain quantity in an accepted unit', 'content/facts.json')
        for display in ('4 TWh', 'Nearly 4.0 TWh per year', '4 TWh (about 4 TWh)'):
            with self.subTest(display=display):
                fact['display'] = display
                self.output()
        for display in ('5 TWh', '3 TWh', '4 TWh (5 TWh)'):
            with self.subTest(display=display):
                fact['display'] = display
                self.assert_error('does not match the value')
        fact.update(unit='TWh', display='4 TWh per year')
        self.assert_error('one plain quantity in an accepted unit')

    def test_converted_quantities_match_the_value(self):
        fact = self.facts['second']
        fact.update(unit='billion litres per year', year=2025, note='Calculated = 4 billion litres.')
        self.page = self.page.replace('unit="units"', 'unit="billion litres per year"')
        for value, display in ((2010, 'about 2.0 trillion litres'), (11050, 'about 11 trillion litres'),
                               (41.1, '10.9 billion US gallons (about 41 billion litres)'),
                               (8290, 'about 8.3 trillion litres'), (126000, '126 billion cubic metres'),
                               (956.665, '2,621 million litres a day'), (41.149, '41.15 billion litres per year')):
            with self.subTest(value=value, display=display):
                fact.update(value=value, display=display)
                self.output()
        for value, display in ((2010, '2.1 trillion litres'), (41.1, '10.7 billion US gallons'),
                               (41.1, '10.9 billion US gallons (about 42 billion litres)'),
                               (126000, '127 billion cubic metres'), (956.665, '2,622 million litres a day'),
                               (41.149, '41.2 billion litres'), (41.149, '41.14 billion litres')):
            with self.subTest(value=value, display=display):
                fact.update(value=value, display=display)
                self.assert_error('does not match the value')
        for display in ('4 million to 7 million litres', '4 million litres per day', '4 litres',
                        '11 million litres a day per year'):
            with self.subTest(display=display):
                fact.update(value=4, display=display)
                self.assert_error('one plain quantity in an accepted unit')

    def test_annual_quantity_needs_a_single_year_or_an_annual_basis(self):
        fact = self.facts['second']
        fact.update(value=138, unit='TWh per year', display='138 TWh')
        self.page = self.page.replace('unit="units"', 'unit="TWh per year"')
        for year in ('2019-2020', '2019–2020', '2019-20', 'reference period not stated',
                     'since 2020', 'EPA page of 2016', '2020 (estimate)', 2020.0):
            with self.subTest(year=year):
                fact['year'] = year
                self.assert_error('needs an annual basis', 'content/facts.json')
        for year in ('2025', 2025, '2030 (projection)'):
            with self.subTest(year=year):
                fact['year'] = year
                self.output()
        fact['year'] = '2019-2020'
        for field, text in (('quote', 'Estimated usage per year.'), ('scope', 'Annualised estimate')):
            with self.subTest(field=field, text=text), mock.patch.dict(fact, {field: text}):
                self.output()
        fact.update(scope='Estimated use in one year over 365 days', note='Annual use per year.')
        self.assert_error('needs an annual basis', 'content/facts.json')

    def test_value_and_unit_are_required_only_for_plots_and_ratios(self):
        for name, value in (('unit', None), ('unit', ''), ('value', float('inf')), ('value', True)):
            with self.subTest(field=name, value=value):
                original = self.facts['second'][name]
                self.facts['second'][name] = value
                self.assert_error('finite number|non-empty unit')
                self.facts['second'][name] = original
        del self.facts['second']['value']
        self.assert_error('finite number')
        self.facts['second']['value'] = 4
        del self.facts['second']['unit']
        self.assert_error('non-empty unit')
        self.facts['second']['unit'] = 'units'
        self.page = '<p><x-fact id="second"/></p>' + SOURCES
        self.assert_error('only for a bar or ratio')
        del self.facts['second']['value']
        del self.facts['second']['unit']
        self.output()

    def test_digits_directly_after_a_letter_belong_to_a_name(self):
        self.facts['second'] = {key: value for key, value in self.facts['second'].items() if key not in ('unit', 'value')}
        self.page = '<p>AlphaFold20.</p>'
        self.assertIn('AlphaFold20.', self.output())
        for text in ('AlphaFold 20.', 'AlphaFold_20.'):
            with self.subTest(text=text):
                self.assert_page_error(f'<p>{text}</p>', 'untagged number')


class QuoteTests(SiteFixture):
    QUOTE = ('We go to the moon--a hard goal. Others will follow us. '
             'It’s a [...] challenge for “everyone” here.')

    def setUp(self):
        super().setUp()
        self.facts['first'].update(quote=self.QUOTE, evidence_type='excerpt',
                                   evidence_cuts={'start': False, 'middle': 1, 'end': False})
        self.sources['one'].update(short='Pub', author='Ann Author')

    def quote(self, text, cite='Ann Author'):
        return (f'<x-quote cite="{cite}" date="50 units" source="one" fact="first" '
                f'date-fact="third">{text}</x-quote>')

    def test_complete_passage_with_typographic_differences_passes(self):
        text = 'We go to the moon — a hard goal. Others <em>will</em>\n follow us. It\'s a … challenge for "everyone" here.'
        self.page = self.quote(text) + SOURCES
        markup = self.main_content(self.output())
        self.assertIn('We go to the moon, a hard goal.', markup)
        self.assertIn('It&#x27;s a [...] challenge', markup)
        self.assertIn('<footer><span>Excerpt</span>', markup)

    def test_quote_rejects_a_dash_before_a_digit(self):
        for text in ('was 10–20', 'was 10 — 20', 'was 10--20', 'was –5%', 'was — 5%', 'was −5%', 'was -5%',
                     'was --5%', 'was (-5%)', 'was –$5', 'was –.5%'):
            with self.subTest(text=text):
                self.facts['first'].update(quote=f'The reported change {text}.', evidence_type='sentence')
                self.assert_page_error(self.quote(self.facts['first']['quote']), 'not a dash before a digit')
                self.assert_page_error(self.quote('Other words.'), 'not a dash before a digit')

    def test_shown_quote_rejects_a_dash_split_over_inline_tags(self):
        self.facts['first'].update(quote='The reported range was 10, 20.', evidence_type='sentence')
        self.assert_page_error(self.quote('The reported range was <span>10</span><em>&ndash;</em>20.'),
                               'not a dash before a digit')

    def test_hyphens_inside_words_and_cuts_before_digits_stay_allowed(self):
        self.facts['third']['display'] = 'GPT-3.5 used a 615-MW plant [...] 20 times'
        text = 'The <x-fact id="third"/>.'
        self.facts['first']['quote'] = 'The GPT-3.5 used a 615-MW plant [...] 20 times.'
        self.page = self.quote(text).replace('50 units', self.facts['third']['display']) + SOURCES
        self.output()

    def test_dash_between_words_renders_as_a_comma(self):
        text = 'A hard goal–worth pursuing.'
        self.facts['first'].update(quote=text, evidence_type='sentence')
        self.page = self.quote(text) + SOURCES
        self.assertIn('A hard goal, worth pursuing.', self.main_content(self.output()))

    def test_quotation_cannot_cut_the_end(self):
        self.facts['first'].update(quote='The estimate holds only if demand is unchanged.', evidence_type='sentence')
        del self.facts['first']['evidence_cuts']
        self.assert_page_error(self.quote('The estimate holds'), 'does not match the registered quote')
        self.page = self.quote(self.facts['first']['quote']) + SOURCES
        self.assertIn('<footer><span>Quotation</span>', self.output())

    def test_excerpt_cannot_drop_or_change_words_or_markers(self):
        for text in (self.QUOTE.replace('moon', 'sun'), self.QUOTE.replace(' [...]', ''),
                     self.QUOTE.replace('We go to the moon--a hard goal. ', '')):
            with self.subTest(text=text):
                self.assert_page_error(self.quote(text), 'does not match the registered quote')

    def test_component_text_counts_as_shown_text(self):
        self.facts['first'].update(quote='The amount was 50 units.', evidence_type='sentence')
        self.page = self.quote('The amount was <x-fact id="third"/>.') + SOURCES
        self.assertRegex(self.output(), r'<a href="#src-one"><span [^>]+>50 units</span></a>')
        self.assert_page_error(self.quote('The amount was <x-fact id="first"/>.'), 'does not match')
        self.assert_page_error(self.quote('<x-limit title="Title">Others</x-limit>'), 'not allowed inside x-quote')

    def test_quote_needs_registered_words(self):
        self.facts['first'].update(evidence_type='table-data', evidence_locator='Table')
        self.assert_page_error(self.quote(self.QUOTE), 'needs a registered sentence or excerpt')
        del self.facts['first']['quote']
        self.facts['first']['evidence_type'] = 'source-only'
        self.assert_page_error(self.quote(self.QUOTE), 'needs a registered sentence or excerpt')

    def test_cite_must_be_named_in_the_source(self):
        for cite in ('Publisher', 'pub', 'Ann Author, Paper'):
            with self.subTest(cite=cite):
                self.page = self.quote(self.QUOTE, cite=cite) + SOURCES
                self.output()
        for cite in ('Bob Author', 'Ann Author, Other Work', 'Ann Auth', 'Ann Author,'):
            with self.subTest(cite=cite):
                self.assert_page_error(self.quote(self.QUOTE, cite=cite), 'is not named in source')
        self.sources['one']['author'] = ' '
        self.assert_error('author must be a non-empty string', 'content/sources.json')


class EvidenceTests(SiteFixture):
    def fact_item(self):
        return self.output().split('<li data-fact="first">', 1)[1].split('</li>', 1)[0]

    def assert_changed_proof_fails(self, proof):
        original = build.PageRenderer.fact_text

        def changed(renderer, fact_id, text, kind='display', tag='span'):
            return original(renderer, fact_id, text + ' Changed' if kind == proof else text, kind, tag)

        with mock.patch.object(build.PageRenderer, 'fact_text', changed):
            self.assert_error(f'does not support this exact {proof} text')

    def test_source_list_shows_the_period(self):
        self.assertRegex(self.fact_item(), r'First scope</span><p><span [^>]*data-proof="period">Period: 2021\.</span>')
        self.assert_changed_proof_fails('period')
        self.facts['first']['year'] = 'reference period not stated'
        item = self.fact_item()
        self.assertIn('>Reference period not stated.</span>', item)
        self.assertNotIn('Period:', item)
        fact = self.facts['first']
        del fact['quote']
        fact.update(year=2020, evidence_type='source-only', evidence_locator='Heading')
        self.assertIn('>Period: 2020.</span>', self.fact_item())

    def test_source_list_shows_the_note(self):
        self.assertNotIn('Our calculation', self.fact_item())
        fact = self.facts['first']
        fact['note'] = '2 x 50 = 100.'
        self.assertIn('data-proof="note">Our calculation: 2 x 50 = 100.</span></p></details>', self.fact_item())
        self.assert_changed_proof_fails('note')
        del fact['quote']
        fact.update(evidence_type='source-only', evidence_locator='Heading')
        item = self.fact_item()
        self.assertIn('data-proof="locator">Heading</span></p>', item)
        self.assertIn('data-proof="note">Our calculation: 2 x 50 = 100.</span>', item)
        self.assert_changed_proof_fails('locator')
        fact['note'] = ' '
        self.assert_error('note must be a non-empty string', 'content/facts.json')

    def test_secondary_source_is_named_as_such(self):
        text = ' This is a report of the original source.</p>'
        self.sources['one']['kind'] = 'primary'
        self.assertNotIn(text, self.output())
        self.sources['one']['kind'] = 'secondary (trade press)'
        self.assertIn(text, self.output())

    def test_sentence_and_excerpt_show_their_locator(self):
        fact = self.facts['first']
        fact['evidence_locator'] = 'Page 7.'
        self.assertIn('data-proof="locator">Page 7.</span>', self.fact_item())
        fact.update(evidence_type='excerpt', quote='[...] the verified end.', evidence_cuts={'start': True, 'middle': 0, 'end': False})
        self.assertIn('data-proof="locator">Page 7.</span>', self.fact_item())

    def test_future_publication_year_is_rejected(self):
        future = datetime.date.today().year + 1
        self.sources['one'].update(publication_year=future, date=str(future))
        self.assert_error('non-future year', 'content/sources.json')

    def test_excerpt_needs_every_cut_marked(self):
        fact = self.facts['first']
        fact.update(evidence_type='excerpt', quote='[...] the start [...] and middle [...]')
        self.assert_error('explicit cut markers')
        fact['evidence_cuts'] = {'start': True, 'middle': 1, 'end': True}
        self.assertIn('Show the source excerpt', self.output())
        for text in ('the start [...] and middle [...]', '[...] the start and middle [...]',
                     '[...] the start [...] and middle', '[...] the start ... and middle [...]'):
            with self.subTest(quote=text):
                fact['quote'] = text
                self.assert_error('excerpt cut marker')

    def test_excerpt_needs_words_outside_markers(self):
        fact = self.facts['first']
        fact.update(evidence_type='excerpt', quote='[...] [...] [...]',
                    evidence_cuts={'start': True, 'middle': 1, 'end': True})
        self.assert_error('excerpt needs at least three words')
        fact['quote'] = "[...] don't [...] stop [...]"
        self.assert_error('excerpt needs at least three words')
        fact['quote'] = '[...] the text [...] continues [...]'
        self.assertIn('Show the source excerpt', self.output())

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
    def chart(self, *facts):
        rows = ''.join(f'<x-bar fact="{fact}" label="Row"/>' for fact in facts)
        self.page = f'<x-bars title="Chart" unit="units">{rows}</x-bars>' + SOURCES

    def test_linear_bars_keep_scale(self):
        for key, value in (('first', 100), ('third', 50), ('second', 0)):
            self.facts[key].update(value=value, unit='units', display=f'{value} units')
        self.chart('first', 'third', 'second')
        output = self.output()
        bars = [attrs for _, attrs in MarkupCollector(output).elements
                if 'bar-fill' in attrs.get('class', '').split()]
        self.assertEqual([bar['style'] for bar in bars],
                         ['width:100.000000%', 'width:50.000000%', 'width:0.000000%'])
        self.assertEqual([bar['class'].split() for bar in bars], [['bar-fill', 'bar-muted']] * 3)
        self.assertIn('Linear scale, starting at zero.', output)

    def test_bar_labels_are_generated_with_four_significant_digits(self):
        self.chart('first')
        fact = self.facts['first']
        for value, display, label in (
                (12345, '12,345 units', 'about 12,340 units'),
                (0.00001230, '0.0000123 units', '0.0000123 units'),
                (4, 'nearly 4 units', 'about 4 units'),
                (4, 'around 4 units', 'about 4 units'),
                (4, 'about 4 units', 'about 4 units'),
                (4, 'close to 4 units', 'about 4 units')):
            with self.subTest(value=value, display=display):
                fact.update(value=value, display=display, unit='units')
                self.assertIn(f'data-proof="bar">{label}</span>', self.output())

    def test_unstyled_bar_tone_is_rejected(self):
        self.facts['first'].update(value=100, unit='units')
        self.page = '<x-bars title="Chart" unit="units"><x-bar fact="first" label="Row" tone="gold"/></x-bars>' + SOURCES
        self.output()
        self.assert_page_error(self.page.replace('gold', 'accent').replace(SOURCES, ''), "unknown bar tone 'accent'")

    def test_video_chip_follows_the_clipped_frame(self):
        self.page = '<x-video youtube="abcdefghijk" start="0" title="100 units" fact="first"/>' + SOURCES
        self.assertRegex(self.output(), r'<div class="video-item"><div class="video"><a class="video-poster".*?</a></div>'
                                        r'<a class="source-chip" [^>]*href="#src-one"[^>]*>Publisher One 2024</a></div>')

    def test_every_bar_has_its_scope_even_with_different_sources(self):
        self.chart('first', 'second')
        self.facts['first'].update(value=100, unit='units')
        self.facts['second'].update(value=4, unit='units')
        chart = self.output().split('</figure>', 1)[0]
        self.assertEqual(chart.count('class="stat-scope"'), 2)
        for key in ('first', 'second'):
            self.assertIn(f'data-fact="{key}" data-proof="scope">{self.facts[key]["scope"]}', chart)

    def test_unit_mismatch_is_rejected(self):
        self.chart('first', 'third')
        self.facts['first'].update(value=100, unit='units')
        self.facts['third'].update(value=50, unit='litres', display='50 litres')
        self.assert_error('bar canonical unit must match chart unit')
        self.facts['third'].update(unit='units', display='50 units')
        self.output()

    def test_ratio_rejects_unequal_units(self):
        self.page = '<x-ratio a="first" b="second"/>' + SOURCES
        self.facts['first'].update(value=100, unit='units')
        self.facts['second'].update(value=4, unit='litres', display='4 litres')
        self.facts['first']['display'] = 'at least 100 units'
        self.assert_error('one plain quantity in an accepted unit', 'content/facts.json')
        self.facts['first']['display'] = '100 units'
        self.assert_error('ratio facts must use the same unit')
        self.facts['second'].update(unit='units', display='4 units')
        self.assertIn('>about 25 times:</strong>', self.output())

    def test_ratio_formatting(self):
        self.page = '<x-ratio a="first" b="second" capitalise="yes"/>' + SOURCES
        self.facts['second'].update(value=1, unit='units', display='1 units')
        for value, label in ((1.25, '1.2'), (9.94, '9.9'), (10, '10'), (25.4, '25'), (1234, '1200')):
            with self.subTest(value=value):
                self.facts['first'].update(value=value, unit='units', display=f'{value:,} units')
                self.assertIn(f'>About {label} times:</strong>', self.output())

    def test_retired_component_options_are_rejected(self):
        self.assert_page_error('<x-fact id="first" chip="yes"/>', 'unknown x-fact attribute')
        self.assert_page_error('<x-fact id="first" variant="other"/>', 'unknown x-fact attribute')
        self.assert_page_error('<x-bars title="Chart" unit="units" scale="linear"/>', 'unknown x-bars attribute')
        self.page = '<p><x-fact id="first"/></p>' + SOURCES
        self.output()


class DistTests(SiteFixture):
    def setUp(self):
        super().setUp()
        self.save()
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

    def cli(self, *args):
        messages = io.StringIO()
        with contextlib.redirect_stderr(messages), contextlib.redirect_stdout(messages):
            return build.main(list(args)), messages.getvalue()

    def test_asset_versions_match_file_bytes(self):
        css = self.root / 'assets/site.css'
        js = self.root / 'assets/site.js'
        css.write_bytes(b'body {}\r\n')
        js.write_bytes(b'"use strict";\r\n')
        css_key = hashlib.sha256(css.read_bytes()).hexdigest()[:10]
        js_key = hashlib.sha256(js.read_bytes()).hexdigest()[:10]
        output = self.output()
        self.assertIn(f'<link rel="stylesheet" href="assets/site.css?v={css_key}">', output)
        self.assertIn(f'<script src="assets/site.js?v={js_key}" defer>', output)

    def test_stylesheet_change_only_updates_its_own_version(self):
        css = self.root / 'assets/site.css'
        old_key = hashlib.sha256(css.read_bytes()).hexdigest()[:10]
        js_key = hashlib.sha256((self.root / 'assets/site.js').read_bytes()).hexdigest()[:10]
        before = self.output()
        css.write_bytes(b'body { color: black; }')
        new_key = hashlib.sha256(css.read_bytes()).hexdigest()[:10]
        after = self.output()
        self.assertIn(f'href="assets/site.css?v={old_key}"', before)
        self.assertNotIn(f'href="assets/site.css?v={old_key}"', after)
        self.assertIn(f'href="assets/site.css?v={new_key}"', after)
        for output in (before, after):
            self.assertIn(f'src="assets/site.js?v={js_key}"', output)

    def test_lint_and_build_reject_missing_stylesheet(self):
        self.assertEqual(self.cli('--lint', '--strict')[0], 0)
        self.assertFalse(self.dist.exists())
        (self.root / 'assets/site.css').unlink()
        for args in (('--lint', '--strict'), ('--strict',)):
            with self.subTest(args=args):
                code, message = self.cli(*args)
                self.assertEqual(code, 1)
                self.assertIn("unresolved internal reference 'assets/site.css'", message)
        self.assertFalse(self.dist.exists())

    def test_missing_script_is_rejected(self):
        self.output()
        (self.root / 'assets/site.js').unlink()
        self.assert_error("unresolved internal reference 'assets/site.js'")

    def test_missing_srcset_candidate_and_poster_are_rejected(self):
        self.write('assets/nested/index.html', '<img srcset="../brand/mark.png 1x, missing.png 2x">')
        self.assert_error("unresolved internal reference 'missing.png'")
        self.write('assets/nested/index.html', '<img srcset="../brand/mark.png 1x, ../brand/mark.png 2x">')
        self.output()
        self.write('assets/nested/index.html', '<video poster="missing.png"></video>')
        self.assert_error("unresolved internal reference 'missing.png'")
        self.write('assets/nested/index.html', '<video poster="../brand/mark.png"></video>')
        self.output()

    def test_css_urls_are_resolved_relative_to_the_stylesheet(self):
        self.write('assets/sub/theme.css', '/* url(absent.png) */ body {background: URL("../brand/mark.png")}')
        self.output()
        self.write('assets/sub/theme.css', '/* url(absent.png) */ body {background: URL("../brand/missing.png")}')
        self.assert_error("unresolved internal reference '../brand/missing.png'")

    def test_staged_reference_schemes_are_checked_before_hosts(self):
        name = 'assets/nested/index.html'
        for markup in ('<a href="ftp://other.example/x">Open</a>',
                       '<a href="javascript:void(0)">Open</a>', '<a href="data:text/plain,hello">Open</a>',
                       '<img src="data:image/png;base64,AAAA">', '<img srcset="data:image/png;base64,AAAA 1x">',
                       '<link rel="icon" href="data:text/plain,hello">',
                       '<style>img { background: url(data:image/png;base64,AAAA); }</style>'):
            with self.subTest(markup=markup):
                self.write(name, markup)
                self.assert_error('invalid staged reference', name)
        self.write(name, '<a href="mailto:test@example.org">Mail</a>')
        self.assert_error('mailto URL', name)
        self.write(name, '<a href="http://example.org/corrections">Open</a>')
        self.assert_error('links to a redirect', name)
        self.write(name, '<link rel="icon" href="data:image/png;base64,AAAA">'
                   '<a href="mailto:?subject=The%20deal&amp;body=Agreed">Mail</a>'
                   '<a href="http://other.example/x">Open</a>')
        self.output()

    def test_absolute_same_host_and_directory_links_use_staged_files(self):
        self.write('assets/nested/index.html', '<p id="here">Target</p>')
        self.page = '<a href="https://EXAMPLE.org/assets/nested/#here">Open</a>'
        self.output()
        self.page = self.page.replace('/nested/', '/nested')
        self.assert_error('unresolved internal reference')
        self.page = '<a href="https://other.example/assets/nested#missing">Open</a>'
        self.output()

    def test_relative_reference_in_404_is_rejected(self):
        self.write('404.html', '<p><a href="/">Home</a></p>')
        self.output()
        self.write('404.html', '<p><a href="./">Home</a></p>')
        self.assert_error('relative reference in 404.html')

    def test_reference_cannot_leave_the_staged_folder(self):
        self.write('index.html', '<p>Outside</p>')
        self.page = '<a href="%2e%2e/index.html">Home</a>'
        self.assert_error('reference leaves the site')
        self.page = '<a href="./">Home</a>'
        self.output()

    def test_duplicate_ids_fail_in_static_html(self):
        self.write('assets/nested/index.html', '<p id="here">Target</p><p id="here">Again</p>')
        self.assert_error("duplicate id 'here'")
        self.write('assets/nested/index.html', '<p id="here">Target</p><p id="there">Again</p>')
        self.output()

    def test_symlinked_asset_file_is_rejected(self):
        self.output()
        (self.root / 'assets/link.png').symlink_to('brand/mark.png')
        self.assert_error('symlink is not allowed', 'assets/link.png')

    def test_symlinked_asset_folder_is_rejected(self):
        self.output()
        (self.root / 'assets/link').symlink_to('brand', target_is_directory=True)
        self.assert_error('symlink is not allowed', 'assets/link')

    def test_symlinked_static_entry_and_content_file_are_rejected(self):
        self.assertEqual(self.cli('--lint')[0], 0)
        for name in ('404.html', 'content/facts.json', 'content/pages/index.html'):
            with self.subTest(name=name):
                path = self.root / name
                target = path.with_suffix('.target')
                path.rename(target)
                path.symlink_to(target)
                code, message = self.cli('--lint')
                self.assertEqual(code, 1)
                self.assertIn(f'{name}:1: symlink is not allowed', message)
                path.unlink()
                target.rename(path)
        self.assertEqual(self.cli('--lint')[0], 0)

    def test_build_leaves_a_stale_report_untouched(self):
        self.write('build-report.json', 'old report')
        build.build_dist(strict=True)
        self.assertEqual((self.root / 'build-report.json').read_text(), 'old report')

    def test_report_only_option_is_removed(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as exc:
            build.main(['--report-only'])
        self.assertEqual(exc.exception.code, 2)
        self.assertEqual(self.cli('--lint')[0], 0)

    def test_dist_holds_exactly_the_public_files(self):
        self.write('dist/stale.html', 'stale')
        build.build_dist(strict=True)
        files = self.dist_files()
        self.assertEqual(set(files), {'index.html', 'corrections.html', 'assets/site.css', 'assets/site.js', 'assets/brand/mark.png',
                                      'robots.txt', 'sitemap.xml', 'llms.txt', '404.html', '_redirects',
                                      *(f'assets/brand/{name}' for name in WORDMARKS)})
        self.assertEqual(files['robots.txt'], (self.root / 'robots.txt').read_bytes())
        self.assertEqual(files['_redirects'], (self.root / '_redirects').read_bytes())
        self.assertFalse((self.root / 'build-report.json').exists())
        self.assertFalse((self.root / 'dist.previous').exists())

    def test_build_returns_only_the_unused_facts_and_sources_in_memory(self):
        files, report = self.build()
        self.assertEqual(set(files), {'index.html', 'corrections.html'})
        self.assertEqual(report, {'facts_unused': ['second', 'third'], 'sources_unused': ['two']})

    def test_failed_build_leaves_the_previous_dist_untouched(self):
        build.build_dist(strict=True)
        before = self.dist_files()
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

    def interrupted_build(self, names):
        rename = Path.rename

        def interrupted(path, target):
            if path.name in names:
                raise KeyboardInterrupt
            return rename(path, target)

        with mock.patch.object(Path, 'rename', interrupted), self.assertRaises(KeyboardInterrupt):
            build.build_dist(strict=True)

    def test_interrupted_swap_keeps_the_previous_dist(self):
        self.write('dist/old.html', 'old')
        self.interrupted_build(('new',))
        self.assertEqual(self.dist_files(), {'old.html': b'old'})
        self.assertFalse((self.root / 'dist.previous').exists())

    def test_failed_restore_keeps_the_previous_dist_for_the_next_run(self):
        self.write('dist/old.html', 'old')
        self.interrupted_build(('new', 'dist.previous'))
        self.assertFalse(self.dist.exists())
        self.assertEqual((self.root / 'dist.previous/old.html').read_text(), 'old')
        with mock.patch.object(build, 'build', side_effect=build.BuildError('stop')), self.assertRaises(build.BuildError):
            build.build_dist(strict=True)
        self.assertEqual(self.dist_files(), {'old.html': b'old'})

    def test_leftover_previous_dist_does_not_block_a_build(self):
        self.write('dist/old.html', 'old')
        self.write('dist.previous/older.html', 'older')
        build.build_dist(strict=True)
        self.assertIn('index.html', self.dist_files())
        self.assertFalse((self.root / 'dist.previous').exists())

    def test_second_build_stops_and_changes_nothing(self):
        self.write('dist.previous/old.html', 'old')
        with open(build.__file__, 'rb') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            code, message = self.cli('--strict')
        self.assertEqual(code, 1)
        self.assertIn('another build is running', message)
        self.assertFalse(self.dist.exists())
        self.assertTrue((self.root / 'dist.previous/old.html').exists())
        self.assertEqual(self.cli('--strict')[0], 0)

    def test_lock_is_held_during_the_whole_build(self):
        def nested(*args, **kwargs):
            build.build_dist()

        with mock.patch.object(build, 'build', nested), self.assertRaisesRegex(build.BuildError, 'another build is running'):
            build.build_dist()

    def test_links_in_published_text_files_are_resolved(self):
        base = self.site['base_url']
        for url, message in ((f'{base}correcitons', 'unresolved'), ('/correcitons', 'unresolved'),
                             (f'{base}corrections#missing', 'unresolved'), (f'{base}corrections.html', 'links to a redirect'),
                             (f'{base}index', 'links to a redirect'), ('http://example.org/', 'links to a redirect')):
            with self.subTest(url=url):
                self.write('llms.txt', f'[Example]({base})\n[Other]({url})\n')
                self.assert_error(message, 'llms.txt:2:')
        self.write('llms.txt', f'[Example]({base}) and {base}corrections#main, or {base}corrections.\n')
        self.output()
        for name, addition in (('robots.txt', f'# {base}correcitons\n'), ('sitemap.xml', f'<!-- {base}correcitons -->')):
            with self.subTest(file=name):
                original = (self.root / name).read_text()
                self.write(name, original + addition)
                self.assert_error('unresolved internal reference', name)
                self.write(name, original)

    def test_site_addresses_reject_each_mismatch(self):
        base = self.site['base_url']
        build.check_site_addresses(self.root, base)
        cases = (
            ('robots.txt', f'Sitemap: {base}sitemap.xml\n# other.itsmrmetaverse.com', 'robots.txt: unexpected host'),
            ('robots.txt', 'Sitemap: https://other.org/sitemap.xml', 'robots.txt: must have exactly one sitemap line'),
            ('sitemap.xml', '<urlset><url><loc>https://other.org/</loc></url></urlset>', 'sitemap.xml: unexpected address'),
            ('sitemap.xml', '<urlset></urlset>', 'sitemap.xml: addresses differ'),
            ('sitemap.xml', f'<urlset><loc>{base}</loc><loc>{base}corrections.html</loc></urlset>', 'sitemap.xml: addresses differ'),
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

    def test_leftover_old_host_is_rejected_in_every_published_file(self):
        for name in ('robots.txt', 'sitemap.xml', 'llms.txt', '404.html', 'assets/site.css', 'assets/site.js', 'assets/other.html'):
            for address in ('https://Compared-to-what.example/', 'https://compared%2Dto-what.example/'):
                with self.subTest(file=name, address=address):
                    path = self.root / name
                    original = path.read_text(encoding='utf-8') if path.exists() else ''
                    self.write(name, original + f'\n<!-- {address} -->')
                    self.assert_error('contains the old address', name)
                    self.write(name, original)
        self.page = '<p><a href="https://compared-to-what.example/">Old</a></p>'
        self.assert_error('contains the old address', 'index.html')

    def test_redirect_page_requires_its_own_destination(self):
        name = 'redirect/index.html'
        base = self.site['base_url']
        original = (self.root / name).read_text(encoding='utf-8')
        cases = (
            (original + '<!-- https://other.example/ -->', 'unexpected address'),
            (original + '<!-- https://compared-to-what.example/ -->', 'contains the old address'),
            (original + f'<img src="{base}other">', 'unexpected address'),
            (original + f'<a href="{base}&#39;other">Other</a>', 'unexpected address'),
            (original.replace(f'<link rel="canonical" href="{base}">', ''), 'canonical link'),
            (original.replace('<script>', '<!--').replace('</script>', '-->'), 'redirect script'),
            (original.replace('<script>', '<script type="application/json">'), 'redirect script'),
            (original.replace('<script>', '<script src="">'), 'redirect script'),
            (original.replace(f'<a href="{base}">Home</a>', '<p>Home</p>'), 'fallback link'),
        )
        for markup, message in cases:
            with self.subTest(message=message):
                self.write(name, markup)
                self.assert_address_error(f'{name}: .*{message}')


class NextBlockTests(unittest.TestCase):
    def test_built_index_has_two_next_cards_before_sources(self):
        class PageTree(HTMLParser):
            def __init__(self, markup):
                super().__init__()
                self.tree = TreeBuilder()
                self.feed(markup)
                self.close()
                self.root = self.tree.close()

            def handle_starttag(self, tag, attrs):
                self.tree.start(tag, dict(attrs))
                if tag in build.VOID_HTML:
                    self.tree.end(tag)

            def handle_startendtag(self, tag, attrs):
                self.tree.start(tag, dict(attrs))
                self.tree.end(tag)

            def handle_endtag(self, tag):
                self.tree.end(tag)

            def handle_data(self, data):
                self.tree.data(data)

        def with_class(element, name, tag='*'):
            return [child for child in element.iterfind(f'.//{tag}')
                    if name in child.get('class', '').split()]

        with tempfile.TemporaryDirectory() as output:
            build.build(build.ROOT, output, strict=True)
            output = Path(output)
            page = PageTree((output / 'index.html').read_text(encoding='utf-8')).root
            sections = page.findall('.//section')
            section_ids = [section.get('id') for section in sections]
            self.assertEqual(section_ids.count('next'), 1)
            self.assertIn('sources', section_ids)
            next_index = section_ids.index('next')
            self.assertLess(next_index, section_ids.index('sources'))

            next_section = sections[next_index]
            headings = next_section.findall('.//h2')
            self.assertEqual(len(headings), 1)
            self.assertIn('next-bridge', headings[0].get('class', '').split())
            self.assertTrue(''.join(headings[0].itertext()).strip())

            cards = with_class(next_section, 'next-card', 'a')
            self.assertCountEqual([card.get('href') for card in cards], [
                'https://billionaire-benefit.itsmrmetaverse.com/',
                'https://billionaire-benefit.itsmrmetaverse.com/billionaires-and-taxes',
            ])
            card_titles = []
            for card in cards:
                with self.subTest(href=card.get('href')):
                    images = card.findall('.//img')
                    self.assertEqual(len(images), 1)
                    self.assertEqual(images[0].get('alt'), '')
                    src = images[0].get('src', '')
                    self.assertTrue(src.endswith('.svg'), src)
                    self.assertTrue((output / src.lstrip('/')).is_file(), src)
                    titles = with_class(card, 'next-title')
                    self.assertEqual(len(titles), 1)
                    self.assertEqual(len(with_class(titles[0], 'key')), 1)
                    title = ' '.join(''.join(titles[0].itertext()).split())
                    self.assertTrue(title)
                    card_titles.append(title)
                    buttons = with_class(card, 'next-go')
                    self.assertEqual(len(buttons), 1)
                    self.assertTrue(''.join(buttons[0].itertext()).strip())
            self.assertEqual(len(set(card_titles)), 2)


if __name__ == '__main__':
    unittest.main()
