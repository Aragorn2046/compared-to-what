#!/usr/bin/env python3
"""Build the site using only Python's standard library."""
from __future__ import annotations

import argparse
import bisect
import html
import json
import math
import posixpath
import re
import sys
import tempfile
from collections import OrderedDict
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

ROOT = Path(__file__).resolve().parent
VOID_HTML = frozenset('area base br col embed hr img input link meta param source track wbr'.split())
VOID_CUSTOM = frozenset('x-fact x-stat x-bar x-ratio x-video x-src x-sources x-change'.split())
KNOWN_CUSTOM = VOID_CUSTOM | frozenset('x-bars x-quote x-result x-results x-timeline x-event x-cycle x-step x-limit x-changelog x-cta x-section'.split())
IDENTIFIER = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_-]*$')
VIDEO_ID = re.compile(r'^[A-Za-z0-9_-]{11}$')
FORBIDDEN = ' '.join(('speakers', 'academy'))


class BuildError(Exception):
    pass


def fail(path, line, message):
    raise BuildError(f'{path}:{line}: {message}')


def esc(value):
    return html.escape(str(value), quote=True)


def require(attrs, name, path, line):
    value = attrs.get(name)
    if value is None or not value.strip():
        fail(path, line, f'missing {name!r} attribute')
    return value


def identifier(value, path, line, kind):
    if not isinstance(value, str) or not IDENTIFIER.fullmatch(value):
        fail(path, line, f'invalid {kind} identifier: {value!r}')
    return value


def has_value(value):
    return value is not None and not isinstance(value, bool) and (not isinstance(value, str) or bool(value.strip()))


def contains_prohibited(value):
    if isinstance(value, str):
        return FORBIDDEN in html.unescape(value).casefold()
    if isinstance(value, dict):
        return any(contains_prohibited(key) or contains_prohibited(item) for key, item in value.items())
    if isinstance(value, list):
        return any(contains_prohibited(item) for item in value)
    return False


def number(value, path, line, name):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        fail(path, line, f'{name} must be a finite number')
    try:
        if not math.isfinite(value):
            raise ValueError
    except (OverflowError, ValueError):
        fail(path, line, f'{name} must be a finite number')
    return value


def format_ratio(value):
    """Use two significant figures for ratios >= 10, else one decimal."""
    if not math.isfinite(value) or value < 0:
        raise ValueError('ratio must be finite and non-negative')
    if value >= 10:
        rounded = round(value, 1 - math.floor(math.log10(value)))
        return f'{rounded:.0f}'
    return f'{value:.1f}'


def bar_width(value, maximum, scale='linear'):
    if value < 0 or maximum < 0 or value > maximum:
        raise ValueError('bar values must be non-negative and no greater than the maximum')
    if scale not in ('linear', 'log'):
        raise ValueError('unknown scale')
    if maximum == 0:
        return 0.0
    if scale == 'log':
        return math.log1p(value) / math.log1p(maximum) * 100
    return value / maximum * 100


@dataclass
class Node:
    tag: str
    attrs: dict[str, str | None]
    line: int
    raw: str = ''
    end: str = ''
    children: list = field(default_factory=list)


@dataclass
class Text:
    value: str
    line: int


class TemplateParser(HTMLParser):
    def __init__(self, path):
        super().__init__(convert_charrefs=False)
        self.path = path
        self.root = Node('', {}, 1)
        self.stack = [self.root]

    def handle_starttag(self, tag, attrs):
        line = self.getpos()[0]
        if tag.startswith('x-') and tag not in KNOWN_CUSTOM:
            fail(self.path, line, f'unknown custom tag <{tag}>')
        if len(dict(attrs)) != len(attrs):
            fail(self.path, line, f'duplicate attribute on <{tag}>')
        node = Node(tag, dict(attrs), line, self.get_starttag_text())
        self.stack[-1].children.append(node)
        if tag not in VOID_HTML and tag not in VOID_CUSTOM:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        line = self.getpos()[0]
        if tag.startswith('x-') and tag not in KNOWN_CUSTOM:
            fail(self.path, line, f'unknown custom tag <{tag}>')
        if len(dict(attrs)) != len(attrs):
            fail(self.path, line, f'duplicate attribute on <{tag}>')
        self.stack[-1].children.append(Node(tag, dict(attrs), line, self.get_starttag_text(), ''))

    def handle_endtag(self, tag):
        line = self.getpos()[0]
        if tag in VOID_CUSTOM:
            return
        if len(self.stack) == 1 or self.stack[-1].tag != tag:
            fail(self.path, line, f'unexpected closing tag </{tag}>')
        self.stack.pop().end = f'</{tag}>'

    def handle_data(self, data):
        self.stack[-1].children.append(Text(data, self.getpos()[0]))

    def handle_entityref(self, name):
        self.handle_data(f'&{name};')

    def handle_charref(self, name):
        self.handle_data(f'&#{name};')

    def handle_comment(self, data):
        self.handle_data(f'<!--{data}-->')

    def handle_decl(self, decl):
        self.handle_data(f'<!{decl}>')

    def close(self):
        super().close()
        if len(self.stack) != 1:
            node = self.stack[-1]
            fail(self.path, node.line, f'unclosed <{node.tag}>')


class Emitter:
    def __init__(self):
        self.parts = []
        self.spans = []
        self.length = 0

    def add(self, text, line, original=False):
        if text:
            self.parts.append(text)
            self.spans.append((self.length, line, original, text))
            self.length += len(text)

    def finish(self):
        return ''.join(self.parts)

    def origin(self, offset):
        starts = [span[0] for span in self.spans]
        i = bisect.bisect_right(starts, offset) - 1
        if i < 0:
            return 1
        start, line, original, text = self.spans[i]
        return line + (text[:offset - start].count('\n') if original else 0)


class Data:
    def __init__(self, root):
        self.root = Path(root)
        self.json_text = {}
        self.facts = self.read_json('facts.json')
        self.sources = self.read_json('sources.json')
        self.site = self.read_json('site.json')
        for name, value in (('facts', self.facts), ('sources', self.sources), ('site', self.site)):
            if not isinstance(value, dict):
                fail(f'content/{name}.json', 1, 'expected a JSON object')
        self.validate()

    def read_json(self, filename):
        path = self.root / 'content' / filename
        try:
            text = path.read_text(encoding='utf-8')
            self.json_text[filename] = text
            if FORBIDDEN in html.unescape(text).casefold():
                fail(f'content/{filename}', 1, 'prohibited name in content')
            data = json.loads(text)
            if contains_prohibited(data):
                fail(f'content/{filename}', 1, 'prohibited name in content')
            return data
        except (OSError, UnicodeError) as exc:
            fail(f'content/{filename}', 1, str(exc))
        except json.JSONDecodeError as exc:
            fail(f'content/{filename}', exc.lineno, f'invalid JSON: {exc.msg}')

    def validate(self):
        for key, source in self.sources.items():
            line = self.key_line('sources.json', key)
            identifier(key, 'content/sources.json', line, 'source')
            if not isinstance(source, dict):
                fail('content/sources.json', line, f'source {key!r} must be an object')
            for field_name in ('publisher', 'title', 'date', 'url'):
                if not isinstance(source.get(field_name), str) or not source[field_name].strip():
                    fail('content/sources.json', line, f'source {key!r} missing {field_name}')
            if 'short' in source and (not isinstance(source['short'], str)
                                      or not source['short'].strip() or len(source['short']) > 24):
                fail('content/sources.json', line, f'source {key!r} short must be a non-empty string of at most 24 characters')
            parsed = urlsplit(source['url'])
            if parsed.scheme != 'https' or not parsed.netloc:
                fail('content/sources.json', line, f'source {key!r} must use an https URL')
        for key, fact in self.facts.items():
            line = self.key_line('facts.json', key)
            identifier(key, 'content/facts.json', line, 'fact')
            if not isinstance(fact, dict):
                fail('content/facts.json', line, f'fact {key!r} must be an object')
            for field_name in ('display', 'year', 'scope', 'source'):
                if not has_value(fact.get(field_name)):
                    fail('content/facts.json', line, f'fact {key!r} missing {field_name}')
            for field_name in ('display', 'scope', 'source'):
                if not isinstance(fact[field_name], str):
                    fail('content/facts.json', line, f'fact {key!r} {field_name} must be a string')
            if not isinstance(fact['year'], (str, int, float)) or isinstance(fact['year'], bool):
                fail('content/facts.json', line, f'fact {key!r} has an invalid year')
            if isinstance(fact['year'], (int, float)):
                number(fact['year'], 'content/facts.json', line, f'fact {key!r} year')
            if fact['source'] not in self.sources:
                fail('content/facts.json', line, f'fact {key!r} has unknown source id {fact["source"]!r}')
            if 'value' in fact:
                number(fact['value'], 'content/facts.json', line, f'fact {key!r} value')
        for field_name in ('title', 'base_url', 'booking_url', 'description', 'disclaimer'):
            if not isinstance(self.site.get(field_name), str) or not self.site[field_name].strip():
                fail('content/site.json', 1, f'missing {field_name}')
        for field_name in ('base_url', 'booking_url'):
            parsed = urlsplit(self.site[field_name])
            if parsed.scheme != 'https' or not parsed.netloc:
                fail('content/site.json', 1, f'{field_name} must use an https URL')
        pages = self.site.get('pages')
        if not isinstance(pages, list) or not pages:
            fail('content/site.json', 1, 'pages must be a non-empty list')
        slugs = set()
        for page in pages:
            if not isinstance(page, dict):
                fail('content/site.json', 1, 'each page must be an object')
            for name in ('slug', 'file', 'title', 'nav_label'):
                if not isinstance(page.get(name), str) or not page[name].strip():
                    fail('content/site.json', 1, f'page missing {name}')
            if 'description' in page and not isinstance(page['description'], str):
                fail('content/site.json', 1, 'page description must be a string')
            slug = identifier(page['slug'], 'content/site.json', 1, 'page')
            if slug in slugs:
                fail('content/site.json', 1, f'duplicate page slug {slug!r}')
            slugs.add(slug)
            file = Path(page['file'])
            if file.is_absolute() or len(file.parts) != 1 or file.suffix != '.html':
                fail('content/site.json', 1, f'invalid page file {page["file"]!r}')
        if 'index' not in slugs:
            fail('content/site.json', 1, 'an index page is required')

    def key_line(self, filename, key):
        text = self.json_text[filename]
        match = re.search(re.escape(json.dumps(key, ensure_ascii=False)) + r'\s*:', text)
        return text.count('\n', 0, match.start()) + 1 if match else 1


class PageRenderer:
    def __init__(self, data, path):
        self.data = data
        self.path = path
        self.facts = OrderedDict()
        self.sources = OrderedDict()
        self.source_count = 0

    def fact(self, key, line):
        if key not in self.data.facts:
            fail(self.path, line, f'unknown fact id {key!r}')
        fact = self.data.facts[key]
        self.facts.setdefault(key, fact)
        self.source(fact['source'], line)
        return fact

    def source(self, key, line):
        if key not in self.data.sources:
            fail(self.path, line, f'unknown source id {key!r}')
        source = self.data.sources[key]
        self.sources.setdefault(key, source)
        return source

    def chip(self, key, year, scope, line, inline=False):
        source = self.source(key, line)
        detail = f'{source["publisher"]}, {source["title"]}, {year}'
        if scope:
            detail += f', {scope}'
        chip_class = 'source-chip source-chip-inline' if inline else 'source-chip'
        name = source.get('short', source['publisher']).strip() if inline else source['publisher']
        # Uppercasing can expand characters, so size the mobile fallback from the displayed text.
        chip_size = f' style="--source-chip-length:{len(f"{name} {year}".upper()) + 1}"' if inline else ''
        return (f'<a class="{chip_class}"{chip_size} data-src="{esc(key)}" href="#src-{esc(key)}" '
                f'title="{esc(detail)}" aria-label="Source: {esc(detail)}">'
                f'{esc(name)} {esc(year)}</a>')

    def fact_chip(self, fact, line, inline=False):
        return self.chip(fact['source'], fact['year'], fact['scope'], line, inline=inline)

    def render_children(self, node, out):
        for child in node.children:
            self.render(child, out)

    def render(self, node, out):
        if isinstance(node, Text):
            out.add(node.value, node.line, original=True)
            return
        tag, attrs, line = node.tag, node.attrs, node.line
        if not tag.startswith('x-'):
            out.add(node.raw, line, original=True)
            self.render_children(node, out)
            out.add(node.end, line)
            return
        def attr(name):
            return require(attrs, name, self.path, line)
        def add(text):
            out.add(text, line)
        def wrap(start, end):
            add(start)
            self.render_children(node, out)
            add(end)
        if tag == 'x-fact':
            if 'chip' in attrs and attrs['chip'] != 'yes':
                fail(self.path, line, 'x-fact cannot hide its source chip')
            fact = self.fact(attr('id'), line)
            display = attrs.get('text') if attrs.get('text') is not None else fact['display']
            add(f'<span class="inline-fact" data-src="{esc(fact["source"])}">{esc(display)} {self.fact_chip(fact, line, inline=True)}</span>')
        elif tag == 'x-stat':
            fact = self.fact(attr('fact'), line)
            add(f'<article class="stat" data-src="{esc(fact["source"])}"><p class="stat-value">{esc(fact["display"])}</p>'
                f'<h3>{esc(attr("label"))}</h3><p class="stat-note">{esc(attrs.get("note") or "")}</p>'
                f'{self.fact_chip(fact, line)}<p class="stat-scope">{esc(fact["scope"])}</p></article>')
        elif tag == 'x-bars':
            title, unit, scale = attr('title'), attr('unit'), attrs.get('scale') or 'linear'
            if scale not in ('linear', 'log'):
                fail(self.path, line, 'bar scale must be linear or log')
            rows = [c for c in node.children if isinstance(c, Node) and c.tag == 'x-bar']
            if not rows or any(isinstance(c, Node) and c.tag != 'x-bar' or isinstance(c, Text) and c.value.strip() for c in node.children):
                fail(self.path, line, 'x-bars must contain only one or more x-bar rows')
            values = []
            for row in rows:
                f = self.fact(require(row.attrs, 'fact', self.path, row.line), row.line)
                val = number(f.get('value'), self.path, row.line, 'bar value')
                if val < 0:
                    fail(self.path, row.line, 'bar values must not be negative')
                values.append(val)
            maximum = max(values)
            caption = attrs.get('caption') or ''
            scale_text = 'Logarithmic scale (log10 of 1 + value).' if scale == 'log' else 'Linear scale, starting at zero.'
            add(f'<figure class="chart" data-src="chart"><figcaption><h3>{esc(title)}</h3>'
                f'<p>{esc(caption)} {esc(scale_text)} Unit: {esc(unit)}.</p></figcaption>'
                '<table class="bars-table"><thead><tr><th scope="col">Comparison</th><th scope="col">Value and source</th></tr></thead><tbody>')
            for row, value in zip(rows, values):
                f = self.fact(row.attrs['fact'], row.line)
                label = require(row.attrs, 'label', self.path, row.line)
                tone = row.attrs.get('tone') or 'muted'
                if tone not in ('gold', 'muted', 'accent'):
                    fail(self.path, row.line, f'unknown bar tone {tone!r}')
                width = bar_width(value, maximum, scale)
                minimum_class = ' bar-linear-positive' if scale == 'linear' and value > 0 else ''
                add(f'<tr><th scope="row">{esc(label)}</th><td><div class="bar-track" aria-hidden="true">'
                    f'<span class="bar-fill bar-{esc(tone)}{minimum_class}" style="width:{width:.6f}%"></span></div>'
                    f'<span class="bar-value">{esc(f["display"])}</span> {self.fact_chip(f, row.line)}</td></tr>')
            add('</tbody></table></figure>')
        elif tag == 'x-bar':
            fail(self.path, line, 'x-bar must be inside x-bars')
        elif tag == 'x-ratio':
            a = self.fact(attr('a'), line)
            b = self.fact(attr('b'), line)
            numerator = number(a.get('value'), self.path, line, 'ratio numerator')
            denominator = number(b.get('value'), self.path, line, 'ratio denominator')
            if numerator < 0 or denominator <= 0:
                fail(self.path, line, 'ratio needs a non-negative numerator and positive denominator')
            result = numerator / denominator
            if not math.isfinite(result):
                fail(self.path, line, 'ratio is too large to display')
            suffix = f' {esc(attrs.get("text"))}' if attrs.get('text') else ''
            add(f'<p class="ratio" data-src="ratio"><strong>about {format_ratio(result)} times</strong>{suffix} '
                f'{self.fact_chip(a, line, inline=True)} {self.fact_chip(b, line, inline=True)}</p>')
        elif tag == 'x-video':
            video, start, title = attr('youtube'), attr('start'), attr('title')
            if not VIDEO_ID.fullmatch(video) or not start.isdecimal():
                fail(self.path, line, 'video needs a valid YouTube id and a non-negative start in seconds')
            url = f'https://www.youtube.com/watch?v={video}&t={start}s'
            add(f'<div class="video"><a class="video-poster" href="{esc(url)}" '
                f'data-youtube="{esc(video)}" data-start="{esc(start)}" aria-label="Play: {esc(title)}">'
                f'<img src="https://i.ytimg.com/vi/{esc(video)}/hqdefault.jpg" alt="" loading="lazy">'
                f'<span class="video-play" aria-hidden="true">▶</span><span class="video-title" data-src="video">{esc(title)}</span></a></div>')
        elif tag == 'x-quote':
            cite, date = attr('cite'), attr('date')
            wrap('<blockquote class="pull-quote" data-src="quotation"><div>',
                 f'</div><footer><cite>{esc(cite)}</cite> <span>{esc(date)}</span></footer></blockquote>')
        elif tag == 'x-result':
            title, stage, source, year = attr('title'), attr('stage'), attr('source'), attr('year')
            labels = {'deployed': 'In use', 'approved': 'Approved', 'trials': 'In trials', 'research': 'Research'}
            if stage not in labels:
                fail(self.path, line, f'unknown result stage {stage!r}')
            chip = self.chip(source, year, title, line)
            wrap(f'<article class="result" data-src="{esc(source)}"><p class="eyebrow">{labels[stage]}</p><h3>{esc(title)}</h3><div>',
                 f'</div>{chip}</article>')
        elif tag == 'x-results':
            wrap('<div class="results-grid">', '</div>')
        elif tag == 'x-timeline':
            wrap('<ol class="timeline">', '</ol>')
        elif tag == 'x-event':
            year, title = attr('year'), attr('title')
            wrap(f'<li class="timeline-event"><p class="timeline-year" data-src="timeline">{esc(year)}</p><h3>{esc(title)}</h3><div>', '</div></li>')
        elif tag == 'x-cycle':
            unknown = attrs.keys() - {'title', 'caption'}
            if unknown:
                fail(self.path, line, f'unknown x-cycle attribute {sorted(unknown)[0]!r}')
            title = attr('title')
            steps = [child for child in node.children if isinstance(child, Node) and child.tag == 'x-step']
            if (not 3 <= len(steps) <= 5 or
                    any(isinstance(child, Node) and child.tag != 'x-step' or
                        isinstance(child, Text) and child.value.strip() for child in node.children)):
                fail(self.path, line, 'x-cycle must contain only three to five x-step elements')

            add(f'<figure class="cycle"><h3>{esc(title)}</h3><div class="cycle-diagram">'
                f'<ol class="cycle-steps" data-count="{len(steps)}" role="list">')
            for index, step in enumerate(steps, 1):
                unknown = step.attrs.keys() - {'title'}
                if unknown:
                    fail(self.path, step.line, f'unknown x-step attribute {sorted(unknown)[0]!r}')
                step_title = require(step.attrs, 'title', self.path, step.line)
                if re.search(r'\d', step_title):
                    fail(self.path, step.line, 'x-step title must not contain digits')
                out.add(f'<li class="cycle-step"><div class="cycle-step-heading">'
                        f'<span class="cycle-number" data-src="cycle-number" aria-hidden="true">{index}</span>'
                        f'<h4>{esc(step_title)}</h4></div><div class="cycle-body">', step.line)
                self.render_children(step, out)
                out.add('</div><span class="cycle-arrow" aria-hidden="true"></span></li>', step.line)
            add('</ol><span class="cycle-return" aria-hidden="true"></span></div>'
                '<p class="cycle-return-note">Then the cycle starts again at step one.</p>')
            if attrs.get('caption'):
                add(f'<figcaption>{esc(attrs["caption"])}</figcaption>')
            add('</figure>')
        elif tag == 'x-step':
            fail(self.path, line, 'x-step must be inside x-cycle')
        elif tag == 'x-limit':
            wrap(f'<aside class="limit"><h3>{esc(attr("title"))}</h3><div>', '</div></aside>')
        elif tag == 'x-src':
            add(self.chip(attr('id'), attr('year'), '', line, inline=True))
        elif tag == 'x-sources':
            self.source_count += 1
            if self.source_count > 1:
                fail(self.path, line, 'only one x-sources list is allowed per page')
            add(self.sources_html())
        elif tag == 'x-changelog':
            rows = [c for c in node.children if isinstance(c, Node) and c.tag == 'x-change']
            if not rows or any(isinstance(c, Node) and c.tag != 'x-change' or isinstance(c, Text) and c.value.strip() for c in node.children):
                fail(self.path, line, 'x-changelog must contain only one or more x-change rows')
            add('<div class="changelog"><table><thead><tr><th>Date</th><th>Item</th><th>Before</th><th>Now</th></tr></thead><tbody>')
            for row in rows:
                cells = [(label, require(row.attrs, key, self.path, row.line)) for key, label in
                         (('date', 'Date'), ('item', 'Item'), ('before', 'Before'), ('now', 'Now'))]
                add('<tr data-src="changelog">' + ''.join(f'<td data-label="{label}">{esc(value)}</td>' for label, value in cells) + '</tr>')
            add('</tbody></table></div>')
        elif tag == 'x-change':
            fail(self.path, line, 'x-change must be inside x-changelog')
        elif tag == 'x-cta':
            def count_links(parent):
                return sum((child.tag == 'a') + count_links(child) for child in parent.children if isinstance(child, Node))
            links = count_links(node)
            if links > 2:
                fail(self.path, line, 'x-cta allows up to two buttons')
            wrap('<div class="cta">', '</div>')
        elif tag == 'x-section':
            sec_id = identifier(attr('id'), self.path, line, 'section')
            wrap(f'<section class="section" id="{esc(sec_id)}"><div class="container"><p class="eyebrow">{esc(attr("label"))}</p><h2>{esc(attr("title"))}</h2>', '</div></section>')

    def sources_html(self):
        result = ['<section class="section sources" id="sources" data-src="sources"><div class="container"><p class="eyebrow">Evidence</p><h2>Sources</h2><ol class="source-list">']
        for source_id, source in self.sources.items():
            result.append(f'<li id="src-{esc(source_id)}"><p><strong>{esc(source["publisher"])}</strong>. '
                          f'<a href="{esc(source["url"])}" rel="noopener">{esc(source["title"])}</a>. {esc(source["date"])}.</p>')
            facts = [(fid, fact) for fid, fact in self.facts.items() if fact['source'] == source_id]
            if facts:
                result.append('<ul class="source-facts">')
                for _, fact in facts:
                    quote_text = fact.get('quote') or 'No exact sentence supplied.'
                    result.append(f'<li><span>{esc(fact["scope"])}</span><details><summary>Show the exact sentence</summary><p>{esc(quote_text)}</p></details></li>')
                result.append('</ul>')
            result.append('</li>')
        result.append('</ol></div></section>')
        return '\n'.join(result)


def parse_page(data, page):
    path = f'content/pages/{page["file"]}'
    try:
        text = (data.root / path).read_text(encoding='utf-8')
    except (OSError, UnicodeError) as exc:
        fail(path, 1, str(exc))
    if FORBIDDEN in html.unescape(text).casefold():
        fail(path, 1, 'prohibited name in content')
    parser = TemplateParser(path)
    parser.feed(text)
    parser.close()
    return path, parser.root


def render_page(data, page):
    path, tree = parse_page(data, page)
    renderer = PageRenderer(data, path)
    # The first pass collects references even when the source list appears earlier.
    first = Emitter()
    renderer.render_children(tree, first)
    if renderer.sources and renderer.source_count != 1:
        fail(path, 1, 'a page with sources must include x-sources')
    renderer.source_count = 0
    output = Emitter()
    renderer.render_children(tree, output)
    return path, renderer, output


class BodyLint(HTMLParser):
    def __init__(self, path, emitter):
        super().__init__(convert_charrefs=True)
        self.path = path
        self.emitter = emitter
        self.body = emitter.finish()
        self.starts = [0] + [m.end() for m in re.finditer('\n', self.body)]
        self.stack = []
        # The main landmark belongs to the shell, outside this body fragment.
        self.ids = {'main': 1}
        self.anchors = []
        self.warnings = []

    def line(self):
        line, col = self.getpos()
        offset = self.starts[min(line - 1, len(self.starts) - 1)] + col
        return self.emitter.origin(offset)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        line = self.line()
        if 'id' in attrs:
            if attrs['id'] in self.ids:
                fail(self.path, line, f'duplicate id {attrs["id"]!r}')
            self.ids[attrs['id']] = line
        href = attrs.get('href') or ''
        if href.startswith('#') and len(href) > 1:
            self.anchors.append((unquote(href[1:]), line))
        if 'data-nolint' in attrs:
            reason = attrs['data-nolint']
            if not reason or not reason.strip():
                fail(self.path, line, 'data-nolint requires a reason')
            self.warnings.append(f'{self.path}:{line}: data-nolint: {reason.strip()}')
        if tag not in VOID_HTML:
            self.stack.append((tag, 'data-src' in attrs or 'data-nolint' in attrs or tag in ('script', 'style'), tag in ('h1', 'h2', 'h3', 'h4', 'h5', 'h6')))

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in VOID_HTML:
            self.stack.pop()

    def handle_endtag(self, tag):
        if self.stack and self.stack[-1][0] == tag:
            self.stack.pop()

    def handle_data(self, data):
        line = self.line()
        if '—' in data or '–' in data:
            offset = min(i for i, char in enumerate(data) if char in '—–')
            fail(self.path, line + data[:offset].count('\n'), f'dash is not permitted in generated text: {data.strip()!r}')
        if any(suppressed for _, suppressed, _ in self.stack):
            return
        candidate = data
        if any(heading for _, _, heading in self.stack):
            candidate = re.sub(r'^\s*\d{1,2}(?=\s|[.)]|$)[.)]?\s*', '', candidate, count=1)
        match = re.search(r'\d', candidate)
        if match:
            offset = len(data) - len(candidate) + match.start()
            fail(self.path, line + data[:offset].count('\n'), f'untagged number: {data.strip()!r}')

    def finish(self):
        self.feed(self.body)
        self.close()
        for anchor, line in self.anchors:
            if anchor not in self.ids:
                fail(self.path, line, f'unresolved internal anchor #{anchor}')
        return self.warnings


def page_filename(slug):
    return 'index.html' if slug == 'index' else f'{slug}.html'


def site_shell(data, page, body):
    site = data.site
    base = site['base_url'].rstrip('/') + '/'
    canonical = base if page['slug'] == 'index' else base + page_filename(page['slug'])
    title = f'{page["title"]} | {site["title"]}'
    svg = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"><rect width="64" height="64" rx="8" fill="#04060A"/><text x="32" y="46" text-anchor="middle" font-family="sans-serif" font-size="45" fill="#FAD38D">?</text></svg>'
    icon = 'data:image/svg+xml,' + quote(svg, safe='')
    nav_items = site.get('nav', [])
    if not isinstance(nav_items, list):
        fail('content/site.json', 1, 'nav must be a list')
    nav = []
    for item in nav_items:
        if not isinstance(item, dict) or not item.get('label') or not item.get('href'):
            fail('content/site.json', 1, 'nav items need label and href')
        current = ' aria-current="page"' if item['href'] == page_filename(page['slug']) else ''
        nav.append(f'<a href="{esc(item["href"])}"{current}>{esc(item["label"])}</a>')
    groups = []
    if not isinstance(site.get('footer_groups', []), list):
        fail('content/site.json', 1, 'footer_groups must be a list')
    for group in site.get('footer_groups', []):
        if not isinstance(group, dict) or not group.get('title') or not isinstance(group.get('links'), list):
            fail('content/site.json', 1, 'footer groups need a title and links')
        links = []
        for link in group['links']:
            if not isinstance(link, dict) or not link.get('label') or not link.get('href'):
                fail('content/site.json', 1, 'footer links need a label and href')
            links.append(f'<li><a href="{esc(link["href"])}">{esc(link["label"])}</a></li>')
        groups.append(f'<div><h3>{esc(group["title"])}</h3><ul>{"".join(links)}</ul></div>')
    ld = dict(site.get('json_ld', {}))
    ld.setdefault('@context', 'https://schema.org')
    ld.setdefault('@type', 'WebSite')
    ld.setdefault('name', site['title'])
    ld.setdefault('url', base)
    json_ld = json.dumps(ld, ensure_ascii=False, sort_keys=True).replace('&', '\\u0026').replace('<', '\\u003c').replace('>', '\\u003e')
    return f'''<!doctype html>
<!-- Generated by build.py. Edit content instead. -->
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{esc(title)}</title>
  <meta name="description" content="{esc(page.get('description') or site['description'])}">
  <link rel="canonical" href="{esc(canonical)}">
  <meta name="theme-color" content="#04060A">
  <meta property="og:type" content="website">
  <meta property="og:site_name" content="{esc(site['title'])}">
  <meta property="og:title" content="{esc(title)}">
  <meta property="og:description" content="{esc(page.get('description') or site['description'])}">
  <meta property="og:url" content="{esc(canonical)}">
  <link rel="icon" href="{esc(icon)}" type="image/svg+xml">
  <link rel="preconnect" href="https://fonts.googleapis.com">
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
  <link href="https://fonts.googleapis.com/css2?family=Kode+Mono:wght@400;500&amp;family=Manrope:wght@400;500;600;700&amp;family=Orbitron:wght@500;600;700&amp;display=swap" rel="stylesheet">
  <link rel="stylesheet" href="assets/site.css">
  <script type="application/ld+json">{json_ld}</script>
  <script src="assets/site.js" defer></script>
</head>
<body>
<a class="skip-link" href="#main">Skip to content</a>
<header class="site-header"><div class="header-main container-wide">
  <a class="brand" href="index.html"><picture>
    <source media="(min-width: 900px)" srcset="assets/brand/wordmark-v31-fade-name-800.png">
    <source media="(min-width: 660px)" srcset="assets/brand/wordmark-small-fade-40px.png">
    <source media="(min-width: 560px)" srcset="assets/brand/wordmark-small-fade-32px.png">
    <img src="assets/brand/wordmark-small-fade-24px.png" width="239" height="30" alt="Aragorn">
  </picture></a>
  <a class="booking" href="{esc(site['booking_url'])}">Book a keynote</a>
</div><nav class="site-nav" aria-label="Main navigation">{''.join(nav)}</nav></header>
<main id="main">{body}</main>
<footer class="site-footer"><div class="container-wide footer-grid"><div><p class="footer-title">{esc(site['title'])}</p><p>By Aragorn Meulendijks, Future Historian</p></div>{''.join(groups)}</div>
<div class="container-wide footer-meta"><p>{esc(site['disclaimer'])}</p><p>Corrections welcome.</p></div></footer>
</body>
</html>
'''


def build(root=ROOT, output_dir=None, strict=False):
    root = Path(root)
    output_dir = Path(output_dir) if output_dir is not None else root
    data = Data(root)
    output_dir.mkdir(parents=True, exist_ok=True)
    report = {'facts_used_per_page': {}, 'facts_unused': [], 'sources_unused': []}
    all_facts, all_sources = set(), set()
    files = {}
    audits = {}
    warnings = []
    for page in data.site['pages']:
        path, renderer, emitter = render_page(data, page)
        warnings.extend(BodyLint(path, emitter).finish())
        rendered = site_shell(data, page, emitter.finish())
        if FORBIDDEN in html.unescape(rendered).casefold():
            fail(path, 1, 'prohibited name in generated output')
        text_check = VisibleText()
        text_check.feed(rendered)
        if contains_prohibited(''.join(text_check.parts)):
            fail(path, 1, 'prohibited name in generated output')
        # The shell is generated from content too and must follow the writing rule.
        text_parser = ShellDashLint(path)
        text_parser.feed(rendered)
        filename = page_filename(page['slug'])
        files[filename] = rendered
        audit = AnchorAudit(path, emitter, rendered)
        audit.feed(rendered)
        audit.close()
        audits[filename] = audit
        report['facts_used_per_page'][page['slug']] = list(renderer.facts)
        all_facts.update(renderer.facts)
        all_sources.update(renderer.sources)
    check_anchors(audits, data.site['base_url'])
    report['facts_unused'] = sorted(set(data.facts) - all_facts)
    report['sources_unused'] = sorted(set(data.sources) - all_sources)
    sample_facts = sorted(fid for fid, fact in data.facts.items() if fact.get('sample') is True)
    if sample_facts:
        warnings.append('SAMPLE FACTS (replace before publishing): ' + ', '.join(sample_facts))
    for warning in warnings:
        print(f'warning: {warning}', file=sys.stderr)
    if strict and sample_facts:
        raise BuildError('strict lint failed: sample facts remain')
    files['build-report.json'] = json.dumps(report, indent=2, ensure_ascii=False) + '\n'
    for filename, contents in files.items():
        (output_dir / filename).write_text(contents, encoding='utf-8')
    return files, report


class VisibleText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ('script', 'style'):
            self.skip += 1

    def handle_endtag(self, tag):
        if tag in ('script', 'style') and self.skip:
            self.skip -= 1

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data)


class ShellDashLint(HTMLParser):
    def __init__(self, path):
        super().__init__(convert_charrefs=True)
        self.path = path
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        for _, value in attrs:
            if value and ('—' in value or '–' in value):
                fail(self.path, self.getpos()[0], 'dash is not permitted in generated text')
        if tag in ('script', 'style'):
            self.skip += 1

    def handle_endtag(self, tag):
        if tag in ('script', 'style') and self.skip:
            self.skip -= 1

    def handle_data(self, data):
        if not self.skip and ('—' in data or '–' in data):
            fail(self.path, self.getpos()[0], 'dash is not permitted in generated text')


class AnchorAudit(HTMLParser):
    """Collect anchors from the full shell and map body links to source lines."""
    def __init__(self, path, emitter, rendered):
        super().__init__(convert_charrefs=True)
        self.path = path
        self.emitter = emitter
        self.rendered = rendered
        self.body_offset = rendered.index(emitter.finish())
        self.starts = [0] + [m.end() for m in re.finditer('\n', rendered)]
        self.ids = set()
        self.links = []

    def location(self):
        line, col = self.getpos()
        offset = self.starts[line - 1] + col - self.body_offset
        if 0 <= offset < self.emitter.length:
            return self.path, self.emitter.origin(offset)
        return 'content/site.json', 1

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        path, line = self.location()
        if 'id' in attrs:
            if attrs['id'] in self.ids:
                fail(path, line, f'duplicate id {attrs["id"]!r}')
            self.ids.add(attrs['id'])
        href = attrs.get('href') or ''
        if '#' in href:
            self.links.append((href, path, line))

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)


def check_anchors(audits, base_url):
    base = urlsplit(base_url)
    base_path = base.path.rstrip('/')
    for filename, audit in audits.items():
        for href, path, line in audit.links:
            link = urlsplit(href)
            if not link.fragment:
                continue
            if link.netloc and (link.scheme, link.netloc) != (base.scheme, base.netloc):
                continue
            if link.scheme and not link.netloc:
                continue
            target = unquote(link.path)
            if target.startswith('/') and base_path and (target == base_path or target.startswith(base_path + '/')):
                target = target[len(base_path):]
            if not target:
                target = filename
            elif target.endswith('/'):
                target = posixpath.normpath(target.lstrip('/') + '/index.html')
            else:
                target = posixpath.normpath(target.lstrip('/'))
            fragment = unquote(link.fragment)
            if target not in audits or fragment not in audits[target].ids:
                fail(path, line, f'unresolved internal anchor {href!r}')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--lint', action='store_true', help='validate without writing generated files')
    mode.add_argument('--check', action='store_true', help='check generated files are up to date')
    parser.add_argument('--strict', action='store_true', help='treat sample facts as errors')
    args = parser.parse_args(argv)
    try:
        if args.lint or args.check:
            with tempfile.TemporaryDirectory(prefix='compared-to-what-') as tmp:
                files, _ = build(ROOT, tmp, strict=args.strict)
                if args.check:
                    stale = [name for name, expected in files.items()
                             if not (ROOT / name).is_file() or (ROOT / name).read_bytes() != expected.encode('utf-8')]
                    for candidate in ROOT.glob('*.html'):
                        if candidate.name not in files and '<!-- Generated by build.py. Edit content instead. -->' in candidate.read_text(encoding='utf-8'):
                            stale.append(candidate.name + ' (obsolete)')
                    if stale:
                        raise BuildError('generated output is stale: ' + ', '.join(stale))
                    print('Generated output is current.')
                else:
                    print('Lint passed.')
        else:
            files, _ = build(ROOT, ROOT, strict=args.strict)
            print('Built: ' + ', '.join(files))
    except (BuildError, OSError, UnicodeError) as exc:
        print(f'error: {exc}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
