import contextlib
import io
import json
import math
import tempfile
import unittest
from html.parser import HTMLParser
from pathlib import Path
from unittest import mock

import build


class ComponentCollector(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.chips = []
        self.bars = []
        self.current_chip = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        classes = attrs.get('class', '').split()
        if tag == 'a' and 'source-chip' in classes:
            self.current_chip = {'attrs': attrs, 'text': ''}
            self.chips.append(self.current_chip)
        if tag == 'span' and 'bar-fill' in classes:
            self.bars.append(attrs)

    def handle_data(self, data):
        if self.current_chip is not None:
            self.current_chip['text'] += data

    def handle_endtag(self, tag):
        if tag == 'a':
            self.current_chip = None


class SiteFixture(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        (self.root / 'content' / 'pages').mkdir(parents=True)
        self.facts = {
            'first': {'value': 100, 'display': '100 units', 'year': 2024, 'scope': 'First scope', 'source': 'one', 'quote': 'Exact first sentence.'},
            'second': {'value': 4, 'display': '4 units', 'year': '2023-2024', 'scope': 'Second scope', 'source': 'two', 'quote': 'Exact second sentence.'},
            'third': {'value': 50, 'display': '50 units', 'year': 2023, 'scope': 'Third scope', 'source': 'one', 'quote': 'Exact third sentence.'},
        }
        self.sources = {
            'one': {'publisher': 'Publisher One', 'title': 'First paper', 'date': '2024', 'url': 'https://example.org/one'},
            'two': {'publisher': 'Publisher Two', 'title': 'Second paper', 'date': '2023', 'url': 'https://example.org/two'},
            'unused': {'publisher': 'Unused', 'title': 'Unused paper', 'date': '2022', 'url': 'https://example.org/unused'},
        }
        self.site = {
            'title': 'Example', 'base_url': 'https://example.org/', 'booking_url': 'https://example.org/book',
            'description': 'Example description', 'disclaimer': 'Example disclaimer',
            'nav': [{'label': 'Home', 'href': 'index.html'}], 'footer_groups': [],
            'pages': [{'slug': 'index', 'file': 'index.html', 'title': 'Home', 'description': 'Description', 'nav_label': 'Home'}],
        }
        self.page = '<h1>Example</h1><p><x-fact id="first"/></p><x-sources/>'

    def tearDown(self):
        self.temp.cleanup()

    def save(self):
        for name, value in (('facts', self.facts), ('sources', self.sources), ('site', self.site)):
            (self.root / 'content' / f'{name}.json').write_text(json.dumps(value), encoding='utf-8')
        (self.root / 'content' / 'pages' / 'index.html').write_text(self.page, encoding='utf-8')

    def build(self, strict=False):
        self.save()
        return build.build(self.root, self.root / 'out', strict=strict)

    def assert_error(self, message):
        with self.assertRaises(build.BuildError) as err:
            self.build()
        self.assertIn(message, str(err.exception))
        return str(err.exception)

    def test_fact_renders_display_chip_and_scope(self):
        files, report = self.build()
        result = files['index.html']
        self.assertIn('100 units', result)
        self.assertIn('Publisher One 2024</a>', result)
        self.assertIn('href="#src-one"', result)
        self.assertIn('Publisher One, First paper, 2024, First scope', result)
        self.assertIn('Exact first sentence.', result)
        self.assertEqual(report['facts_used_per_page']['index'], ['first'])
        self.assertEqual(report['facts_unused'], ['second', 'third'])
        self.assertEqual(report['sources_unused'], ['two', 'unused'])

    def test_fact_display_override_keeps_source(self):
        self.page = '<h1>Example</h1><p><x-fact id="first" text="a different 100"/></p><x-sources/>'
        output = self.build()[0]['index.html']
        self.assertIn('a different 100', output)
        self.assertIn('Publisher One 2024', output)

    def test_cannot_hide_source_chip(self):
        self.page = '<x-fact id="first" chip="no"/><x-sources/>'
        self.assert_error('cannot hide its source chip')

    def test_unknown_fact_has_file_and_line(self):
        self.page = '<h1>Example</h1>\n<p>\n<x-fact id="missing"/>\n</p><x-sources/>'
        error = self.assert_error('unknown fact id')
        self.assertIn('content/pages/index.html:3:', error)

    def test_unknown_source_in_fact(self):
        self.facts['first']['source'] = 'missing'
        self.assert_error('unknown source id')

    def test_unknown_source_on_page(self):
        self.page = '<p>Claim <x-src id="missing" year="2025"/></p><x-sources/>'
        self.assert_error('unknown source id')

    def test_fact_without_year(self):
        del self.facts['first']['year']
        self.assert_error('missing year')

    def test_non_https_source_rejected(self):
        self.sources['one']['url'] = 'http://example.org'
        self.assert_error('https URL')

    def test_short_source_name_validation(self):
        for value in (None, '', '  ', 1, True, [], 'x' * 25):
            with self.subTest(value=value):
                self.sources['one']['short'] = value
                self.assert_error('short must be a non-empty string of at most 24 characters')
        self.sources['one']['short'] = 'x' * 24
        self.assertIn('x' * 24 + ' 2024</a>', self.build()[0]['index.html'])

    def test_short_names_are_inline_only_and_keep_full_accessible_labels(self):
        self.sources['one']['short'] = ' P & <O> '
        self.page = (
            '<p><x-fact id="first"/> <x-src id="one" year="2025"/> '
            '<x-src id="two" year="2023"/></p>'
            '<x-timeline><x-event year="2024" title="Event"><p><x-fact id="first"/></p></x-event></x-timeline>'
            '<x-limit title="Limit"><p><x-src id="one" year="2022"/></p></x-limit>'
            '<x-ratio a="first" b="second" text="sample"/>'
            '<x-stat fact="first" label="Stat"/>'
            '<x-bars title="Chart" unit="units"><x-bar fact="first" label="First"/></x-bars>'
            '<x-results><x-result title="Result" stage="research" source="one" year="2021">'
            '<p>Result text.</p></x-result></x-results><x-sources/>'
        )
        output = self.build()[0]['index.html']
        collector = ComponentCollector()
        collector.feed(output)
        chips = collector.chips
        self.assertEqual([chip['text'] for chip in chips], [
            'P & <O> 2024', 'P & <O> 2025', 'Publisher Two 2023',
            'P & <O> 2024', 'P & <O> 2022', 'P & <O> 2024',
            'Publisher Two 2023-2024', 'Publisher One 2024',
            'Publisher One 2024', 'Publisher One 2021',
        ])
        for chip in chips[:7]:
            self.assertIn('source-chip-inline', chip['attrs']['class'].split())
        for chip in chips[7:]:
            self.assertNotIn('source-chip-inline', chip['attrs']['class'].split())
        for chip in chips:
            attrs = chip['attrs']
            publisher = 'Publisher One' if attrs['data-src'] == 'one' else 'Publisher Two'
            self.assertEqual(attrs['href'], '#src-' + attrs['data-src'])
            self.assertIn(publisher, attrs['aria-label'])
            self.assertIn(chip['text'].split()[-1], attrs['aria-label'])
        self.assertIn('<li id="src-one"><p><strong>Publisher One</strong>', output)
        self.assertIn('P &amp; &lt;O&gt; 2024</a>', output)

    def test_untagged_number_has_file_line_and_text(self):
        self.page = '<h1>Example</h1>\n<p>\nThere are 42 apples.\n</p>'
        error = self.assert_error('untagged number')
        self.assertIn('content/pages/index.html:3:', error)
        self.assertIn('42 apples', error)

    def test_source_data_and_numbered_headings_are_allowed(self):
        self.page = '<h1>01 The example</h1><p data-src="demonstration">2024 is sourced.</p><x-sources/>'
        self.build()

    def test_heading_number_does_not_hide_other_numbers(self):
        self.page = '<h1>01 Example with 23 apples</h1>'
        self.assert_error('untagged number')

    def test_video_title_can_have_digits(self):
        self.page = '<h1>Example</h1><x-video youtube="NwM6s55no6U" start="686" title="Part 2"/>'
        self.build()

    def test_cycle_renders_semantic_steps_caption_and_return_for_each_size(self):
        steps = [
            '<x-step title="Demand">First <strong>step</strong>.</x-step>',
            '<x-step title="Orders">Next step.</x-step>',
            '<x-step title="Building">Another step.</x-step>',
            '<x-step title="Power">More power.</x-step>',
            '<x-step title="Return">Return to demand.</x-step>',
        ]
        for count in (3, 4, 5):
            with self.subTest(count=count):
                self.page = ('<x-cycle title="The flywheel" caption="Each turn feeds the next.">'
                             + ''.join(steps[:count]) + '</x-cycle>')
                output = self.build()[0]['index.html']
                figure = output.split('<figure class="cycle">', 1)[1].split('</figure>', 1)[0]
                self.assertIn('<h3>The flywheel</h3>', figure)
                self.assertIn(f'<ol class="cycle-steps" data-count="{count}" role="list">', figure)
                self.assertEqual(figure.count('<li class="cycle-step">'), count)
                self.assertEqual(figure.count('class="cycle-number"'), count)
                self.assertEqual(figure.count('class="cycle-arrow" aria-hidden="true"'), count)
                self.assertIn('<h4>Demand</h4>', figure)
                self.assertIn('First <strong>step</strong>.', figure)
                self.assertIn('<figcaption>Each turn feeds the next.</figcaption>', figure)
                self.assertIn('Then the cycle starts again at step one.', figure)
                self.assertIn('class="cycle-return" aria-hidden="true"', figure)

    def test_cycle_caption_is_optional_and_titles_are_escaped(self):
        self.page = ('<x-cycle title="Demand &amp; supply">'
                     '<x-step title="Demand &amp; supply">Text.</x-step>'
                     '<x-step title="Orders">Text.</x-step>'
                     '<x-step title="Building">Text.</x-step></x-cycle>')
        output = self.build()[0]['index.html']
        figure = output.split('<figure class="cycle">', 1)[1].split('</figure>', 1)[0]
        self.assertIn('<h3>Demand &amp; supply</h3>', figure)
        self.assertIn('<h4>Demand &amp; supply</h4>', figure)
        self.assertNotIn('<figcaption>', figure)

    def test_cycle_rejects_wrong_step_counts_and_non_step_children(self):
        step = '<x-step title="Step">Text.</x-step>'
        for children in (step * 2, step * 6, step * 3 + '<p>Not a step.</p>', step * 3 + 'stray text'):
            with self.subTest(children=children):
                self.page = '<x-cycle title="Wheel">' + children + '</x-cycle>'
                self.assert_error('x-cycle must contain only three to five x-step elements')

    def test_cycle_requires_titles_and_rejects_unknown_attributes(self):
        step = '<x-step title="Step">Text.</x-step>'
        cases = (
            ('<x-cycle>' + step * 3 + '</x-cycle>', "missing 'title' attribute"),
            ('<x-cycle title="Wheel"><x-step>Text.</x-step>' + step * 2 + '</x-cycle>', "missing 'title' attribute"),
            ('<x-cycle title="Wheel" extra="no">' + step * 3 + '</x-cycle>', 'unknown x-cycle attribute'),
            ('<x-cycle title="Wheel"><x-step title="Step" extra="no">Text.</x-step>' + step * 2 + '</x-cycle>', 'unknown x-step attribute'),
            (step, 'x-step must be inside x-cycle'),
        )
        for page, error in cases:
            with self.subTest(page=page):
                self.page = page
                self.assert_error(error)

    def test_cycle_step_titles_reject_digits_including_leading_and_encoded_digits(self):
        for title in ('1 Demand', 'Demand 2', 'Demand &#51;', 'Demand ４'):
            with self.subTest(title=title):
                self.page = (f'<x-cycle title="Wheel"><x-step title="{title}">Text.</x-step>'
                             '<x-step title="Orders">Text.</x-step>'
                             '<x-step title="Building">Text.</x-step></x-cycle>')
                self.assert_error('x-step title must not contain digits')

    def test_cycle_checks_step_body_digits(self):
        steps = ('<x-step title="Orders">Text.</x-step>'
                 '<x-step title="Building">Text.</x-step></x-cycle>')
        self.page = ('<x-cycle title="Wheel">\n<x-step title="Demand">\n'
                     'There are 42 units.</x-step>' + steps)
        error = self.assert_error('untagged number')
        self.assertIn('content/pages/index.html:3:', error)

    def test_cycle_facts_and_sources_use_inline_chips_and_appear_in_report(self):
        self.page = ('<x-cycle title="Wheel" caption="Each turn feeds the next.">'
                     '<x-step title="Demand">Demand is <x-fact id="first"/>.</x-step>'
                     '<x-step title="Orders">Orders follow <x-src id="two" year="2023"/>.</x-step>'
                     '<x-step title="Building"><em>Build</em> <x-fact id="second"/>.</x-step>'
                     '</x-cycle><x-sources/>')
        files, report = self.build()
        collector = ComponentCollector()
        collector.feed(files['index.html'])
        self.assertEqual([chip['text'] for chip in collector.chips],
                         ['Publisher One 2024', 'Publisher Two 2023', 'Publisher Two 2023-2024'])
        self.assertTrue(all('source-chip-inline' in chip['attrs']['class'].split() for chip in collector.chips))
        self.assertEqual(report['facts_used_per_page']['index'], ['first', 'second'])
        self.assertEqual(json.loads(files['build-report.json'])['facts_used_per_page']['index'], ['first', 'second'])
        written_report = json.loads((self.root / 'out' / 'build-report.json').read_text(encoding='utf-8'))
        self.assertEqual(written_report['facts_used_per_page']['index'], ['first', 'second'])
        self.assertEqual(report['facts_unused'], ['third'])
        self.assertEqual(report['sources_unused'], ['unused'])

    def test_nolint_requires_reason_and_reports_it(self):
        self.page = '<p data-nolint="">42</p>'
        self.assert_error('requires a reason')
        self.page = '<p data-nolint="Route number">42</p>'
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            self.build()
        self.assertIn('data-nolint: Route number', stderr.getvalue())

    def test_unknown_custom_tag_is_an_error(self):
        self.page = '<x-facct id="first"/>'
        self.assert_error('unknown custom tag')

    def test_dash_in_generated_content_and_attributes_fails(self):
        self.page = '<p>One — two</p>'
        self.assert_error('dash is not permitted')
        self.page = '<p title="One – two">Example</p>'
        self.assert_error('dash is not permitted')

    def test_prohibited_name_is_rejected_without_echoing_it(self):
        self.page = '<p>' + ' '.join(('Speakers', 'Academy')) + '</p>'
        error = self.assert_error('prohibited name')
        self.assertNotIn(' '.join(('Speakers', 'Academy')), error)

    def test_decoded_prohibited_name_in_unused_json_is_rejected(self):
        self.facts['second']['quote'] = ' '.join(('Speakers', 'Academy'))
        self.save()
        path = self.root / 'content' / 'facts.json'
        path.write_text(path.read_text(encoding='utf-8').replace('Speakers', r'\u0053peakers'), encoding='utf-8')
        with self.assertRaisesRegex(build.BuildError, 'prohibited name'):
            build.build(self.root, self.root / 'out')

    def test_prohibited_name_split_by_markup_is_rejected(self):
        self.page = '<p>Spe<strong>akers</strong> Academy</p>'
        self.assert_error('prohibited name')

    def test_missing_local_anchor_is_rejected(self):
        self.page = '<p><a href="#missing">Go</a></p>'
        self.assert_error('unresolved internal anchor')

    def test_cross_page_anchors_are_checked(self):
        self.site['pages'].append({'slug': 'more', 'file': 'more.html', 'title': 'More', 'description': 'More', 'nav_label': 'More'})
        (self.root / 'content' / 'pages' / 'more.html').write_text('<section id="details"><h1>More</h1></section>', encoding='utf-8')
        self.page = '<p><a href="more.html#details">Go</a></p>'
        self.build()
        self.page = '<p><a href="more.html#missing">Go</a></p>'
        self.assert_error('unresolved internal anchor')

    def test_main_shell_anchor_resolves(self):
        self.page = '<p><a href="#main">Go to main</a></p>'
        self.build()

    def test_sources_numbered_in_order_of_first_use_even_if_list_is_early(self):
        self.page = ('<h1>Example</h1><x-sources/><p><x-src id="two" year="2023"/> '
                     '<x-fact id="first"/> <x-fact id="second"/> <x-fact id="third"/></p>')
        output = self.build()[0]['index.html']
        self.assertIn('<ol class="source-list">', output)
        self.assertLess(output.index('<li id="src-two">'), output.index('<li id="src-one">'))
        self.assertEqual(output.count('<li id="src-one">'), 1)
        self.assertIn('Exact first sentence.', output)
        self.assertIn('Exact second sentence.', output)
        self.assertIn('Exact third sentence.', output)
        self.assertNotIn('id="src-unused"', output)

    def test_page_specific_sources(self):
        self.site['pages'].append({'slug': 'more', 'file': 'more.html', 'title': 'More', 'description': 'More', 'nav_label': 'More'})
        (self.root / 'content' / 'pages' / 'more.html').write_text('<p><x-fact id="second"/></p><x-sources/>', encoding='utf-8')
        files, report = self.build()
        self.assertIn('id="src-one"', files['index.html'])
        self.assertNotIn('id="src-two"', files['index.html'])
        self.assertIn('id="src-two"', files['more.html'])
        self.assertNotIn('id="src-one"', files['more.html'])
        self.assertEqual(report['facts_used_per_page']['more'], ['second'])

    def test_page_uses_default_meta_description(self):
        del self.site['pages'][0]['description']
        output = self.build()[0]['index.html']
        self.assertIn('<meta name="description" content="Example description">', output)

    def test_sources_list_is_required(self):
        self.page = '<p><x-fact id="first"/></p>'
        self.assert_error('must include x-sources')

    def test_html_escaping(self):
        self.facts['first']['display'] = '100 < 200 & "quoted"'
        self.facts['first']['quote'] = 'Exact <sentence> & "quoted".'
        self.facts['first']['scope'] = '<Scope & group>'
        self.sources['one']['publisher'] = 'A & B'
        self.sources['one']['title'] = '<Research>'
        self.site['title'] = '<Site & title>'
        output = self.build()[0]['index.html']
        self.assertIn('100 &lt; 200 &amp; &quot;quoted&quot;', output)
        self.assertIn('Exact &lt;sentence&gt; &amp; &quot;quoted&quot;.', output)
        self.assertIn('A &amp; B, &lt;Research&gt;, 2024, &lt;Scope &amp; group&gt;', output)
        self.assertIn('&lt;Site &amp; title&gt;', output)
        self.assertNotIn('<Research>', output)

    def test_ratio_renders_both_chips(self):
        self.page = '<x-ratio a="first" b="second" text="sample"/><x-sources/>'
        output = self.build()[0]['index.html']
        self.assertIn('about 25 times', output)
        self.assertIn('Publisher One 2024', output)
        self.assertIn('Publisher Two 2023-2024', output)

    def test_bar_output_uses_zero_based_linear_scale(self):
        self.page = ('<x-bars title="Chart" unit="units" scale="linear">'
                     '<x-bar fact="first" label="First" tone="gold"/>'
                     '<x-bar fact="third" label="Third" tone="muted"/>'
                     '</x-bars><x-sources/>')
        output = self.build()[0]['index.html']
        self.assertIn('<table class="bars-table">', output)
        self.assertIn('width:100.000000%', output)
        self.assertIn('width:50.000000%', output)
        self.assertIn('starting at zero', output)
        caption = output.split('<figcaption>', 1)[1].split('</figcaption>', 1)[0].lower()
        self.assertNotIn('logarithmic', caption)
        self.assertNotIn('log10', caption)

    def test_linear_bars_preserve_scale_with_minimum_for_positive_values(self):
        self.facts['second']['value'] = 0
        self.facts['third']['value'] = 0.25
        self.facts['tiny'] = {'value': 1e-12, 'display': 'tiny', 'year': 2024,
                              'scope': 'Tiny scope', 'source': 'one'}
        self.page = ('<x-bars title="Chart" unit="units" scale="linear">'
                     '<x-bar fact="first" label="Maximum"/>'
                     '<x-bar fact="third" label="Small"/>'
                     '<x-bar fact="tiny" label="Tiny"/>'
                     '<x-bar fact="second" label="Zero"/>'
                     '</x-bars><x-sources/>')
        collector = ComponentCollector()
        collector.feed(self.build()[0]['index.html'])
        maximum, small, tiny, zero = collector.bars
        self.assertEqual([bar['style'] for bar in collector.bars], [
            'width:100.000000%', 'width:0.250000%', 'width:0.000000%', 'width:0.000000%',
        ])
        for bar in (maximum, small, tiny):
            self.assertIn('bar-linear-positive', bar['class'].split())
        self.assertNotIn('bar-linear-positive', zero['class'].split())
        css = (Path(build.__file__).parent / 'assets' / 'site.css').read_text(encoding='utf-8')
        self.assertRegex(css, r'\.bar-linear-positive\s*\{[^}]*min-width:\s*3px\s*;')

    def test_numeric_value_is_only_required_for_a_chart_or_ratio(self):
        del self.facts['first']['value']
        self.build()
        self.page = '<x-bars title="Chart" unit="units"><x-bar fact="first" label="First"/></x-bars><x-sources/>'
        self.assert_error('bar value must be a finite number')

    def test_log_scale_is_labeled(self):
        self.page = ('<x-bars title="Chart" unit="units" scale="log">'
                     '<x-bar fact="first" label="First"/><x-bar fact="second" label="Second"/>'
                     '</x-bars><x-sources/>')
        output = self.build()[0]['index.html']
        self.assertIn('Logarithmic scale (log10 of 1 + value)', output)
        self.assertNotIn('bar-linear-positive', output)
        width = build.bar_width(4, 100, 'log')
        self.assertIn(f'width:{width:.6f}%', output)

    def test_sample_warnings_and_strict_error(self):
        self.facts['first']['sample'] = True
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            self.build()
        self.assertIn('SAMPLE FACTS', stderr.getvalue())
        self.assertIn('first', stderr.getvalue())
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaisesRegex(build.BuildError, 'sample facts remain'):
                self.build(strict=True)

    def test_check_detects_stale_and_obsolete_generated_output(self):
        self.save()
        build.build(self.root, self.root)
        with mock.patch.object(build, 'ROOT', self.root), contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(build.main(['--check']), 0)
            page = self.root / 'index.html'
            original = page.read_text(encoding='utf-8')
            page.write_text(original + 'stale', encoding='utf-8')
            self.assertEqual(build.main(['--check']), 1)
            page.write_text(original, encoding='utf-8')
            (self.root / 'obsolete.html').write_text('<!-- Generated by build.py. Edit content instead. -->', encoding='utf-8')
            self.assertEqual(build.main(['--check']), 1)

    def test_json_ld_escapes_script_ending(self):
        self.site['json_ld'] = {'name': '</script><img src=x>'}
        output = self.build()[0]['index.html']
        self.assertNotIn('</script><img src=x>', output)
        self.assertIn('\\u003c/script\\u003e', output)


class MathTests(unittest.TestCase):
    def test_ratio_rounding(self):
        cases = {2.25: '2.2', 9.91: '9.9', 10: '10', 1234: '1200', 0: '0.0'}
        for value, expected in cases.items():
            with self.subTest(value=value):
                self.assertEqual(build.format_ratio(value), expected)

    def test_linear_and_log_bar_scaling(self):
        self.assertEqual(build.bar_width(0, 100), 0)
        self.assertEqual(build.bar_width(25, 100), 25)
        self.assertEqual(build.bar_width(100, 100), 100)
        self.assertEqual(build.bar_width(0, 0), 0)
        self.assertAlmostEqual(build.bar_width(9, 99, 'log'), 50)
        self.assertAlmostEqual(build.bar_width(9, 99, 'log'), math.log1p(9) / math.log1p(99) * 100)
        with self.assertRaises(ValueError):
            build.bar_width(-1, 100)


if __name__ == '__main__':
    unittest.main()
