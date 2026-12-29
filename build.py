#!/usr/bin/env python3
"""Build the deployable site into dist/ using only Python's standard library."""
from __future__ import annotations

import argparse
import bisect
import contextlib
import datetime
import fcntl
import html
import json
import math
import re
import shutil
import sys
import tempfile
import xml.etree.ElementTree as ElementTree
from collections import OrderedDict
from dataclasses import dataclass, field
from decimal import Decimal
from fractions import Fraction
from hashlib import sha256
from html.parser import HTMLParser
from stat import S_ISDIR, S_ISLNK, S_ISREG
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

ROOT = Path(__file__).resolve().parent
DIST = ROOT / 'dist'
# Copied byte for byte from the repo root into dist/.
STATIC_FILES = ('assets', 'robots.txt', 'sitemap.xml', 'llms.txt', '404.html', '_redirects')
VOID_HTML = frozenset('area base br col embed hr img input link meta param source track wbr'.split())
VOID_CUSTOM = frozenset('x-fact x-period x-stat x-bar x-ratio x-video x-src x-sources x-include x-dots'.split())
HTML_TAGS = frozenset('a article aside b blockquote br caption cite dd details div dl dt em figcaption figure h1 h2 h3 h4 h5 h6 hr i img li ol p section small span strong summary table tbody td tfoot th thead tr ul'.split())
GLOBAL_ATTRS = frozenset('id class title aria-label aria-hidden role data-src data-fact data-nonclaim'.split())
HTML_ATTRS = {
    'a': frozenset(('href', 'rel')),
    'details': frozenset(('name', 'open')),
    'img': frozenset(('src', 'alt', 'width', 'height', 'loading')),
    'th': frozenset(('scope', 'colspan', 'rowspan')),
    'td': frozenset(('colspan', 'rowspan')),
}
CUSTOM_ATTRS = {
    'x-fact': {'id'}, 'x-period': {'fact', 'value'},
    'x-stat': {'fact', 'label', 'note', 'label-fact', 'label-period', 'note-fact'},
    'x-bar': {'fact', 'label', 'tone', 'label-period'}, 'x-bars': {'title', 'key', 'unit', 'caption'},
    'x-ratio': {'a', 'b', 'text', 'capitalise'}, 'x-video': {'youtube', 'start', 'title', 'fact'},
    'x-quote': {'cite', 'date', 'source', 'fact', 'date-fact'}, 'x-result': {'title', 'key', 'stage', 'source', 'fact', 'title-fact'},
    'x-results': set(), 'x-timeline': set(), 'x-event': {'year', 'title', 'key', 'fact', 'title-fact'},
    'x-cycle': {'title', 'key', 'caption'}, 'x-step': {'title', 'key'}, 'x-limit': {'title', 'key'},
    'x-src': {'id', 'fact'}, 'x-sources': set(), 'x-changelog': set(),
    'x-change': {'date', 'item', 'item-display', 'before', 'now', 'item-fact'}, 'x-cta': set(),
    'x-section': {'id', 'label', 'title', 'key', 'aliases'}, 'x-rhetoric': set(),
    'x-include': {'name'},
    'x-dots': {'whole', 'part', 'sub', 'count', 'whole-label', 'part-label', 'sub-label', 'columns'},
    'x-guess': {'id', 'question', 'key', 'hint', 'fact', 'min', 'max', 'start', 'step', 'scale', 'suffix', 'suffix-one'},
    'x-picks': {'id', 'labelledby', 'options', 'suffix', 'verdicts', 'fact', 'before', 'after', 'whole'},
}
BLOCK_TAGS = frozenset('article aside blockquote caption dd details div dl dt figcaption figure h1 h2 h3 h4 h5 h6 hr li ol p section summary table tbody td tfoot th thead tr ul'.split())
KNOWN_CUSTOM = CUSTOM_ATTRS.keys()
BLOCK_CUSTOM = KNOWN_CUSTOM - frozenset(('x-fact', 'x-period', 'x-src', 'x-bar', 'x-change', 'x-step', 'x-rhetoric'))
MAX_LINE_BYTES = 12000
SOFT_LINE_BYTES = 1500
IDENTIFIER = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_-]*$')
VIDEO_ID = re.compile(r'^[A-Za-z0-9_-]{11}$')
PICK_OPTION = re.compile(r'[0-9]+(?:\.[0-9]+)?')
FORBIDDEN = ''.join(('speakers', 'academy'))


class BuildError(Exception):
    pass


def fail(path, line, message):
    raise BuildError(f'{path}:{line}: {message}')


def esc(value):
    return html.escape(str(value), quote=True).replace('\r', '&#13;')


def esc_attr(value):
    return esc(value).replace('\n', '&#10;').replace('\t', '&#9;')


def heading_html(title, node):
    key = node.attrs.get('key')
    if key is None:
        return esc(title)
    parts, plain = [], []
    previous_start = end = 0
    where = node.path, node.line
    boundary = re.compile(r'\b')
    for phrase in key.split('|'):
        if not phrase.strip():
            fail(*where, 'key phrase must not be empty')
        start = title.find(phrase)
        if start == -1:
            fail(*where, f'key phrase {phrase!r} does not occur in the title')
        if title.find(phrase, start + 1) != -1:
            fail(*where, f'key phrase {phrase!r} occurs more than once in the title')
        stop = start + len(phrase)
        if not boundary.match(title, start) or not boundary.match(title, stop):
            fail(*where, f'key phrase {phrase!r} must start and end at a word boundary')
        if start < previous_start:
            fail(*where, 'key phrases must follow title order')
        if start < end:
            fail(*where, 'key phrases must not overlap')
        gap = title[end:start]
        plain.append(gap)
        parts.extend((esc(gap), f'<span class="key">{esc(phrase)}</span>'))
        previous_start, end = start, stop
    plain.append(title[end:])
    if not any(char.isalpha() or char.isdigit() for char in ''.join(plain)):
        fail(*where, 'key phrases must not cover the whole title')
    parts.append(esc(plain[-1]))
    return ''.join(parts)


def check_atom(value, path, line, source_newlines=False, attribute=False):
    try:
        parts = (esc_attr(value) if attribute else esc(value)).split('\n')
        for offset, part in enumerate(parts):
            if len(part.encode('utf-8')) > MAX_LINE_BYTES:
                fail(path, line + (offset if source_newlines else 0), f'text or attribute exceeds {MAX_LINE_BYTES} bytes')
    except UnicodeError:
        fail(path, line, 'text cannot be encoded as UTF-8')


def validate_url(value, path, line, name='URL', external_only=False):
    if not isinstance(value, str) or not value:
        fail(path, line, f'{name} must be a non-empty URL')
    try:
        decoded = unquote(value, errors='strict')
        if (any(char.isspace() or ord(char) < 32 or 127 <= ord(char) <= 159 for char in value)
                or any(ord(char) < 32 or 127 <= ord(char) <= 159 for char in decoded)
                or '\\' in decoded or re.search(r'%(?![0-9a-fA-F]{2})', value)):
            fail(path, line, f'{name} contains whitespace, controls or invalid URL characters')
        parsed = urlsplit(value)
        decoded_parsed = urlsplit(decoded)
        if parsed.scheme:
            if (parsed.scheme.lower() != 'https' or not parsed.hostname or
                    parsed.username is not None or parsed.password is not None or
                    not value[len(parsed.scheme):].startswith('://')):
                fail(path, line, f'{name} must use an https URL with a hostname')
            host = parsed.hostname.encode('idna').decode('ascii')
            if (':' not in host and
                    (len(host) > 253 or any(not re.fullmatch(r'[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?', label)
                                             for label in host.rstrip('.').split('.')))):
                fail(path, line, f'{name} has an invalid URL hostname')
            parsed.port  # Accessing the property also validates the port.
            return
        if external_only:
            fail(path, line, f'{name} must use an https URL with a hostname')
        if (parsed.netloc or decoded_parsed.scheme or decoded_parsed.netloc or
                decoded.startswith('//') or not (parsed.path or parsed.fragment)):
            fail(path, line, f'{name} has an invalid local URL')
    except (ValueError, UnicodeError):
        fail(path, line, f'{name} has an invalid URL or hostname')


def validate_mailto(value, path, line):
    fields = value[8:].split('&') if value[:8].lower() == 'mailto:?' else []
    pairs = [field.partition('=') for field in fields]
    if len(pairs) == 2 and {key for key, _, _ in pairs} == {'subject', 'body'}:
        try:
            for key, separator, encoded in pairs:
                if not separator or not re.fullmatch(r'(?:[A-Za-z0-9._~-]|%[0-9a-fA-F]{2})*', encoded):
                    break
                decoded = unquote(encoded, errors='strict')
                compact = decoded.replace('\r', '').replace('\n', '') if key == 'body' else decoded
                if any(ord(char) < 32 or 127 <= ord(char) <= 159 for char in compact):
                    break
                check_figure_free(decoded, path, f'mailto {key}', line)
                if contains_prohibited(decoded):
                    fail(path, line, f'prohibited name in mailto {key}')
            else:
                return
        except UnicodeError:
            pass
    fail(path, line, 'mailto URL needs no recipient and exactly percent-encoded subject and body fields')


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
    if isinstance(value, dict):
        return any(contains_prohibited(key) or contains_prohibited(item) for key, item in value.items())
    if isinstance(value, list):
        return any(contains_prohibited(item) for item in value)
    if not isinstance(value, str):
        return False
    def decode(text):
        return html.unescape(unquote(html.unescape(text))).casefold()

    tags = re.compile(r"""<!--.*?-->|</?[a-z](?:"[^"]*"|'[^']*'|[^'">])*>""", re.I | re.S)
    decoded = decode(value)
    return any(FORBIDDEN in ''.join(filter(str.isalnum, text))
               for text in (decoded, tags.sub('', decoded), decode(tags.sub('', value))))


def number(value, path, line, name):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        fail(path, line, f'{name} must be a finite number')
    try:
        if not math.isfinite(value):
            raise ValueError
    except (OverflowError, ValueError):
        fail(path, line, f'{name} must be a finite number')
    return value


def validate_evidence(key, fact, path, line):
    evidence, kind = fact.get('quote'), fact.get('evidence_type')
    if kind == 'source-only':
        if evidence is not None or not isinstance(fact.get('evidence_locator'), str) or not fact['evidence_locator'].strip():
            fail(path, line, f'fact {key!r} source-only evidence needs a locator and no invented quotation')
        return
    if not isinstance(evidence, str) or not evidence.strip():
        fail(path, line, f'fact {key!r} missing evidence')
    if kind not in ('sentence', 'excerpt', 'table-data', 'chart-data'):
        fail(path, line, f'fact {key!r} has an invalid or missing evidence type')
    if kind == 'sentence':
        if '[...]' in evidence or '...' in evidence or '…' in evidence or not re.search(r'[.!?][\"\'”’)]*$', evidence.strip()):
            fail(path, line, f'fact {key!r} sentence evidence must end as a complete sentence')
    elif kind == 'excerpt':
        cuts = fact.get('evidence_cuts')
        if (not isinstance(cuts, dict) or set(cuts) != {'start', 'middle', 'end'} or
                not isinstance(cuts['start'], bool) or not isinstance(cuts['end'], bool) or
                isinstance(cuts['middle'], bool) or not isinstance(cuts['middle'], int) or cuts['middle'] < 0):
            fail(path, line, f'fact {key!r} excerpt needs explicit cut markers')
        text = show_cuts(evidence).strip()
        words = re.findall(r"\b(?:\d+(?:[,.]\d+)+|[^\W_]+(?:[’'-][^\W_]+)*)\b", text)
        if len(words) < 3:
            fail(path, line, f'fact {key!r} excerpt needs at least three words')
        start, end = text.startswith('[...]'), text.endswith('[...]')
        middle = text.count('[...]') - int(start) - int(end)
        if (not (cuts['start'] or cuts['middle'] or cuts['end']) or start != cuts['start'] or
                end != cuts['end'] or middle != cuts['middle'] or '...' in text.replace('[...]', '') or
                (not end and not re.search(r'[.!?][\"\'”’)]*$', text))):
            fail(path, line, f'fact {key!r} has a missing or malformed excerpt cut marker')
    elif not isinstance(fact.get('evidence_locator'), str) or not fact['evidence_locator'].strip():
        fail(path, line, f'fact {key!r} needs a table or chart locator')


# A sign or a decimal or thousands mark directly before or inside a number belongs to it.
NUMBER_TOKEN = re.compile(r'(?<![^\W\d_])(?<!\d)[-−+.,]*\d+(?:[.,]\d+)*')
# A capital F inside a word marks a name such as AlphaFold, not a multiple such as tenfold.
NUMBER_WORDS = re.compile(r'\b(?:zero|nobody|one|single|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|noughties|aughts|tens|teens|twenties|thirties|forties|fifties|sixties|seventies|eighties|nineties|hundreds?|thousands?|millions?|billions?|trillions?|quadrillions?|half|halves|halved|quarters?|dozens?|twice|double[sd]?|doubling|triple[sd]?|tripling|quadruple[sd]?|(?-i:[A-Za-z][a-z]+fold|[A-Z]+FOLD)|first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth)\b', re.I)

OWNER_RHETORIC = frozenset(('one sentence', 'one sport', 'One sport', 'one country', 'every one of them',
                            'It represents our only realistic avenue to save our world from the pollution and destruction caused by the first 3 industrial revolutions.',
                            "Just look at the latest paper published by Anthropic on where AI's progress in terms of capabilities could be in 2027.",
                            'Superintelligence as early as Summer 2027.',
                            'the one Kennedy answered for space',
                            "within the next ten years. That's my forecast, not a fact yet",
                            'one of the safest', 'forty years', 'another forty years',
                            "Forty years of cures we didn't find and problems we didn't solve.",
                            'one thing', 'every one of these contracts', 'nobody needs'))
CHART_UNIT_LABELS = frozenset(('billion litres per year',))


def reference_period_values(fact):
    """Only permit the registered period or its explicitly stated year/range."""
    period = str(fact['year'])
    return {period, *re.findall(r'(?<!\d)\d{4}(?:[-–]\d{2,4})?(?!\d)', period)}


def period_label(fact):
    if fact['year'] == 'reference period not stated':
        return 'Reference period not stated.'
    return f'Period: {fact["year"]}.'


def note_label(fact):
    return f'Our calculation: {fact["note"]}'


def citation_label(source, short=False):
    name = source.get('short', source['publisher']).strip() if short else source['publisher']
    year = source['publication_year'] if source['publication_year'] is not None else 'undated'
    return f'{name} {year}'


def dots_area(start, stop, columns):
    parts = []
    while start < stop:
        row, column = divmod(start, columns)
        height = (stop - start) // columns if not column else 0
        width, height = (columns, height) if height else (min(columns - column, stop - start), 1)
        parts.append(f'M{column * 10} {row * 10}h{width * 10}v{height * 10}h-{width * 10}z')
        start += width * height
    return ''.join(parts)


def chart_quantity(fact):
    value = Decimal(str(fact['value']))
    rounded = Decimal(format(value, '.4g'))
    text = format(rounded, ',f')
    if '.' in text:
        text = text.rstrip('0').rstrip('.')
    return text if rounded else '0', rounded != value


APPROXIMATION = r'(?:about|around|nearly|close to) '
# Accepted wording per chart unit, with the factor that converts it to that unit.
UNIT_PHRASES = {'billion litres per year': {
    'billion litres': '1', 'trillion litres': '1000', 'billion cubic metres': '1000',
    'billion US gallons': '3.785411784', 'million litres a day': '0.365'}}


def validate_quantity(fact, key, path, line):
    if not {'value', 'unit'}.intersection(fact):
        return
    unit = fact.get('unit')
    if not isinstance(unit, str) or not unit.strip():
        fail(path, line, f'fact {key!r} needs a non-empty unit')
    value = Decimal(str(number(fact.get('value'), path, line, f'fact {key!r} value')))
    words = unit.removesuffix(' per year')
    factors = UNIT_PHRASES.get(unit, {words: '1'})
    suffix = '(?:(?<! a day) per year)?' if words != unit else ''
    quantity = (rf'(?i:{APPROXIMATION})?((?:[0-9]{{1,3}}(?:,[0-9]{{3}})+|[0-9]+)(?:\.[0-9]+)?) '
                rf'({"|".join(map(re.escape, factors))}){suffix}')
    match = re.fullmatch(rf'{quantity}(?: \({quantity}\))?', fact['display'])
    if not match:
        fail(path, line, f'fact {key!r} display must be one plain quantity in an accepted unit')

    def half_unit(amount):
        return Decimal(5).scaleb(min(amount.as_tuple().exponent, 0) - 1)

    for text, phrase in (match.group(1, 2), match.group(3, 4)):
        if text is None:
            continue
        shown, factor = Decimal(text.replace(',', '')), Decimal(factors[phrase])
        # Strictly less: a whole number must not match the next whole number.
        if abs(shown * factor - value) >= half_unit(shown) * factor + half_unit(value):
            fail(path, line, f'fact {key!r} display {text!r} does not match the value at its shown precision')
    if words != unit:
        year = fact['year']
        if type(year) is not int and not re.fullmatch(r'[0-9]{4}(?: \(projection\))?', str(year)) and not any(
                re.search(r'\b(?:per\s+year|annual\w*)\b', fact.get(field) or '', re.I)
                for field in ('quote', 'scope')):
            fail(path, line, f'fact {key!r} needs an annual basis')


def bar_text(fact):
    value, rounded = chart_quantity(fact)
    approximate = rounded or re.match(APPROXIMATION, fact['display'], re.I)
    return f'{"about " if approximate else ""}{value} {fact["unit"]}'


def show_cuts(text):
    return text.replace('…', '[...]')


def quote_dashes(text):
    return re.sub(r'\s*(?:--|—|–)\s*', ', ', text)


def normalise_quote(text):
    text = show_cuts(text).translate(str.maketrans('‘’“”', '\'\'""'))
    text = quote_dashes(text)
    return ' '.join(text.split())


def ratio_text(a, b, capitalise, path, line):
    if a.get('unit') != b.get('unit'):
        fail(path, line, 'ratio facts must use the same unit')
    numerator = number(a.get('value'), path, line, 'ratio numerator')
    denominator = number(b.get('value'), path, line, 'ratio denominator')
    if numerator < 0 or denominator <= 0:
        fail(path, line, 'ratio needs a non-negative numerator and positive denominator')
    try:
        value = numerator / denominator
    except OverflowError:
        fail(path, line, 'ratio is too large to display')
    if not math.isfinite(value):
        fail(path, line, 'ratio is too large to display')
    prefix = 'About' if capitalise else 'about'
    digits = f'{value:.2g}' if value >= 10 else f'{value:.1f}'
    return f'{prefix} {Decimal(digits):f} times:'


def check_figure_free(text, path, field, line=1):
    if any(char.isnumeric() for char in text) or NUMBER_WORDS.search(text):
        fail(path, line, f'{field} must contain no figures')


def picks_cells(value):
    full = int(value)
    partial = (value - full) * 30
    heights = ['30'] * full
    if partial:
        heights.append(f'{partial:f}')
    cells = []
    for index, height in enumerate(heights):
        column, row = divmod(index, 5)
        cells.append(f'M{1 + column * 20} {1 + row * 32}h18v{height}h-18Z')
    return ''.join(cells)


def share_image_size(root, image):
    site_path = 'content/site.json'
    parts = image.split('/') if isinstance(image, str) else []
    if (len(parts) < 2 or parts[0] != 'assets' or Path(image).suffix.lower() != '.png'
            or any(part in ('', '.', '..') for part in parts) or '\\' in image):
        fail(site_path, 1, 'share_image must name a PNG under assets/')
    path = root
    try:
        for part in parts:
            path /= part
            mode = path.lstat().st_mode
            if S_ISLNK(mode):
                fail(site_path, 1, f'share_image {image!r} cannot use a symlink')
        if not S_ISREG(mode):
            fail(site_path, 1, f'share_image {image!r} must be a regular file')
        with path.open('rb') as file:
            header = file.read(33)
    except (OSError, ValueError):
        fail(site_path, 1, f'share_image {image!r} cannot be read')
    if len(header) != 33 or header[:16] != b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR':
        fail(site_path, 1, f'share_image {image!r} has an invalid PNG header')
    width = int.from_bytes(header[16:20], 'big')
    height = int.from_bytes(header[20:24], 'big')
    if (width, height) != (1200, 630):
        fail(site_path, 1, f'share_image {image!r} must be 1200 x 630')
    return width, height


@dataclass
class Node:
    tag: str
    attrs: dict[str, str | None]
    line: int
    path: str
    end: str = ''
    children: list = field(default_factory=list)


@dataclass
class Text:
    value: str
    line: int
    path: str
    original: bool = True


class TemplateParser(HTMLParser):
    def __init__(self, path, shared=False):
        super().__init__(convert_charrefs=False)
        self.path = path
        self.shared = shared
        self.root = Node('', {}, 1, path)
        self.stack = [self.root]

    def checked_node(self, tag, attrs):
        line = self.getpos()[0]
        if self.shared and tag == 'x-include':
            fail(self.path, line, 'nested x-include is not allowed')
        if tag not in HTML_TAGS and tag not in KNOWN_CUSTOM:
            kind = 'custom' if tag.startswith('x-') else 'or unsafe'
            fail(self.path, line, f'unknown {kind} tag <{tag}>')
        if len(dict(attrs)) != len(attrs):
            fail(self.path, line, f'duplicate attribute on <{tag}>')
        allowed = CUSTOM_ATTRS[tag] if tag in KNOWN_CUSTOM else GLOBAL_ATTRS | HTML_ATTRS.get(tag, frozenset())
        for name, value in attrs:
            if name.startswith('on'):
                fail(self.path, line, f'event attribute {name!r} is not allowed')
            if name not in allowed:
                fail(self.path, line, f'unknown {tag} attribute {name!r}')
            if value is None and (tag, name) == ('details', 'open'):
                value = ''
            if value is None:
                fail(self.path, line, f'{tag} attribute {name!r} requires a value')
            if name == 'data-nonclaim':
                fail(self.path, line, f'nonclaim marker {value!r} may only be emitted by the generator')
            check_atom(value, self.path, line, attribute=True)
            if tag == 'a' and name == 'href' and value.lower().startswith('mailto:'):
                validate_mailto(value, self.path, line)
            elif name in ('href', 'src'):
                validate_url(value, self.path, line, name)
        attrs = {name: '' if value is None else value for name, value in attrs}
        if tag != 'span' and 'door-note' in attrs.get('class', '').split():
            fail(self.path, line, 'door-note must be a span')
        return Node(tag, attrs, line, self.path)

    def handle_starttag(self, tag, attrs):
        node = self.checked_node(tag, attrs)
        self.stack[-1].children.append(node)
        if tag not in VOID_HTML and tag not in VOID_CUSTOM:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        node = self.checked_node(tag, attrs)
        if tag not in VOID_HTML and tag not in VOID_CUSTOM:
            node.end = f'</{tag}>'
        self.stack[-1].children.append(node)

    def handle_endtag(self, tag):
        line = self.getpos()[0]
        if tag in VOID_CUSTOM:
            return
        if len(self.stack) == 1 or self.stack[-1].tag != tag:
            fail(self.path, line, f'unexpected closing tag </{tag}>')
        self.stack.pop().end = f'</{tag}>'

    def handle_data(self, data):
        check_atom(data, self.path, self.getpos()[0], source_newlines=True)
        self.stack[-1].children.append(Text(data, self.getpos()[0], self.path))

    def handle_entityref(self, name):
        self.stack[-1].children.append(Text(html.unescape(f'&{name};'), self.getpos()[0], self.path, False))

    def handle_charref(self, name):
        self.stack[-1].children.append(Text(html.unescape(f'&#{name};'), self.getpos()[0], self.path, False))

    def handle_comment(self, data):
        pass

    def handle_decl(self, decl):
        fail(self.path, self.getpos()[0], 'declarations are not allowed in templates')

    def handle_pi(self, data):
        fail(self.path, self.getpos()[0], 'processing instructions are not allowed in templates')

    unknown_decl = handle_decl

    def close(self):
        super().close()
        if len(self.stack) != 1:
            node = self.stack[-1]
            fail(self.path, node.line, f'unclosed <{node.tag}>')


class Emitter:
    def __init__(self, path):
        self.path = path
        self.spans = []
        self.length = 0
        self.line_has_content = False
        self.line_bytes = 0
        self.last_char = ''
        self.picks_numbers = {}

    def add(self, text, line, original=False, path=None):
        if not text:
            return
        safe_join = ((self.last_char in (' ', '\t') and text.startswith('<')) or
                     (self.last_char == '>' and text[0] in ' \t\r'))
        if safe_join and self.line_bytes + len(text.split('\n', 1)[0].encode('utf-8')) > SOFT_LINE_BYTES:
            self._append('\n', line, False, path or self.path)
        self._append(text, line, original, path or self.path)

    def _append(self, text, line, original, path):
        self.spans.append((self.length, path, line, original, text))
        self.length += len(text)
        _, newline, tail = text.rpartition('\n')
        if newline:
            self.line_has_content = False
            self.line_bytes = 0
        self.line_bytes += len(tail.encode('utf-8'))
        self.line_has_content |= bool(tail.strip(' \t\r'))
        self.last_char = text[-1]

    def boundary(self, line, path=None):
        if self.line_has_content:
            self.add('\n', line, path=path)

    def finish(self):
        return ''.join(span[-1] for span in self.spans)

    def origin(self, offset):
        i = bisect.bisect_right(self.spans, offset, key=lambda span: span[0]) - 1
        if i < 0:
            return self.path, 1
        start, path, line, original, text = self.spans[i]
        return path, line + (text[:offset - start].count('\n') if original else 0)


class Data:
    def __init__(self, root):
        self.root = Path(root)
        content = self.root / 'content'
        files = list(regular_files(content))
        self.json_text = {}
        self.facts = self.read_json('facts.json')
        self.sources = self.read_json('sources.json')
        self.site = self.read_json('site.json')
        self.share_sizes = {}
        history_file = content / 'correction-history.json'
        self.correction_history = self.read_json('correction-history.json') if history_file.is_file() else {}
        if not isinstance(self.correction_history, dict):
            fail('content/correction-history.json', 1, 'expected a JSON object')
        for name, value in (('facts', self.facts), ('sources', self.sources), ('site', self.site)):
            if not isinstance(value, dict):
                fail(f'content/{name}.json', 1, 'expected a JSON object')
        for path in files:
            name = path.relative_to(content).as_posix()
            if path.suffix.casefold() == '.json' and name not in self.json_text:
                self.read_json(name)
        self.validate()

    def read_json(self, filename):
        path = self.root / 'content' / filename
        try:
            text = path.read_text(encoding='utf-8')
            self.json_text[filename] = text
            data = json.loads(text)
            if contains_prohibited(data):
                fail(f'content/{filename}', 1, 'prohibited name in content')
            return data
        except (OSError, UnicodeError) as exc:
            fail(f'content/{filename}', 1, str(exc))
        except json.JSONDecodeError as exc:
            fail(f'content/{filename}', exc.lineno, f'invalid JSON: {exc.msg}')

    def validate(self):
        def check_strings(value, path, line):
            if isinstance(value, str):
                check_atom(value, path, line)
            elif isinstance(value, dict):
                for key, item in value.items():
                    check_atom(key, path, line)
                    check_strings(item, path, line)
            elif isinstance(value, list):
                for item in value:
                    check_strings(item, path, line)

        check_strings(self.site, 'content/site.json', 1)
        ld = self.site.get('json_ld', {})
        if not isinstance(ld, dict):
            fail('content/site.json', 1, 'json_ld must be an object')

        def check_ld_urls(value, key=None):
            if isinstance(value, dict):
                for child_key, child in value.items():
                    check_ld_urls(child, child_key)
            elif isinstance(value, list):
                for child in value:
                    check_ld_urls(child, key)
            elif isinstance(value, str):
                if key != '@context':
                    check_figure_free(value, 'content/site.json', 'json_ld')
                if key in ('@context', '@id', 'url', 'sameAs', 'contentUrl', 'thumbnailUrl', 'image', 'logo'):
                    validate_url(value, 'content/site.json', 1, f'json_ld {key}')

        for key, source in self.sources.items():
            line = self.key_line('sources.json', key)
            check_atom(key, 'content/sources.json', line)
            check_strings(source, 'content/sources.json', line)
            identifier(key, 'content/sources.json', line, 'source')
            if not isinstance(source, dict):
                fail('content/sources.json', line, f'source {key!r} must be an object')
            for field_name in ('publisher', 'title', 'date', 'url'):
                if not isinstance(source.get(field_name), str) or not source[field_name].strip():
                    fail('content/sources.json', line, f'source {key!r} missing {field_name}')
            if 'publication_year' not in source:
                fail('content/sources.json', line, f'source {key!r} missing publication_year')
            publication_year = source['publication_year']
            if (publication_year is not None and
                    (isinstance(publication_year, bool) or not isinstance(publication_year, int)
                     or publication_year < 1 or publication_year > datetime.date.today().year)):
                fail('content/sources.json', line, f'source {key!r} publication_year must be null or a non-future year')
            if publication_year is not None:
                match = re.fullmatch(r'(\d{4})(?:-(\d{2})(?:-(\d{2}))?)?', source['date'])
                if not match or int(match.group(1)) != publication_year:
                    fail('content/sources.json', line, f'source {key!r} date must document publication_year')
                try:
                    published = datetime.date(publication_year, int(match.group(2) or 1), int(match.group(3) or 1))
                except ValueError:
                    fail('content/sources.json', line, f'source {key!r} has an invalid publication date')
                if published > datetime.date.today():
                    fail('content/sources.json', line, f'source {key!r} has a future publication date')
            for field_name in ('publisher', 'title'):
                check_atom(source[field_name], 'content/sources.json', line, attribute=True)
            if 'short' in source and (not isinstance(source['short'], str)
                                      or not source['short'].strip() or len(source['short']) > 24):
                fail('content/sources.json', line, f'source {key!r} short must be a non-empty string of at most 24 characters')
            if 'author' in source and (not isinstance(source['author'], str) or not source['author'].strip()):
                fail('content/sources.json', line, f'source {key!r} author must be a non-empty string')
            validate_url(source['url'], 'content/sources.json', line, f'source {key!r}', external_only=True)
            if 'supporting_url' in source:
                validate_url(source['supporting_url'], 'content/sources.json', line,
                             f'source {key!r} supporting URL', external_only=True)
        for key, fact in self.facts.items():
            line = self.key_line('facts.json', key)
            check_atom(key, 'content/facts.json', line)
            check_strings(fact, 'content/facts.json', line)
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
            for field_name in ('scope', 'year'):
                check_atom(fact[field_name], 'content/facts.json', line, attribute=True)
            if isinstance(fact['year'], (int, float)):
                number(fact['year'], 'content/facts.json', line, f'fact {key!r} year')
            if fact['source'] not in self.sources:
                fail('content/facts.json', line, f'fact {key!r} has unknown source id {fact["source"]!r}')
            if 'note' in fact and (not isinstance(fact['note'], str) or not fact['note'].strip()):
                fail('content/facts.json', line, f'fact {key!r} note must be a non-empty string')
            validate_evidence(key, fact, 'content/facts.json', line)
            validate_quantity(fact, key, 'content/facts.json', line)
            dependencies = fact.get('dependencies', [])
            if (not isinstance(dependencies, list) or
                    any(not isinstance(dep, str) or dep not in self.facts for dep in dependencies) or
                    len(dependencies) != len(set(dependencies))):
                fail('content/facts.json', line, f'fact {key!r} has invalid fact dependencies')
        def check_dependencies(key, visiting, visited):
            if key in visiting:
                fail('content/facts.json', self.key_line('facts.json', key), f'cyclic fact dependency {key!r}')
            if key in visited:
                return
            visiting.add(key)
            for dependency in self.facts[key].get('dependencies', []):
                check_dependencies(dependency, visiting, visited)
            visiting.remove(key)
            visited.add(key)
        visited = set()
        for key in self.facts:
            check_dependencies(key, set(), visited)
        for field_name in ('title', 'base_url', 'booking_url', 'description', 'disclaimer'):
            if not isinstance(self.site.get(field_name), str) or not self.site[field_name].strip():
                fail('content/site.json', 1, f'missing {field_name}')
        for field_name in ('title', 'description'):
            check_atom(self.site[field_name], 'content/site.json', 1, attribute=True)
            check_figure_free(self.site[field_name], 'content/site.json', field_name)
        for field_name in ('base_url', 'booking_url'):
            validate_url(self.site[field_name], 'content/site.json', 1, field_name, external_only=True)
        check_ld_urls({'url': self.site['base_url'], **ld})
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
            for name in ('title', 'description'):
                if page.get(name) is not None:
                    check_atom(page[name], 'content/site.json', 1, attribute=True)
                    check_figure_free(page[name], 'content/site.json', f'page {name}')
            for name in ('share_title', 'share_description', 'share_image_alt'):
                if name in page:
                    if not isinstance(page[name], str) or not page[name].strip():
                        fail('content/site.json', 1, f'page {name} must be a non-empty string')
                    check_atom(page[name], 'content/site.json', 1, attribute=True)
                    check_figure_free(page[name], 'content/site.json', f'page {name}')
            slug = identifier(page['slug'], 'content/site.json', 1, 'page')
            if slug in slugs:
                fail('content/site.json', 1, f'duplicate page slug {slug!r}')
            slugs.add(slug)
            if 'share_image' in page:
                if 'share_image_alt' not in page:
                    fail('content/site.json', 1, 'share_image needs share_image_alt')
                self.share_sizes[slug] = share_image_size(self.root, page['share_image'])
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
        self.page_path = path
        self.facts = OrderedDict()
        self.sources = OrderedDict()
        self.source_numbers = {}
        self.source_count = 0
        self.dots_count = 0
        self.quantities = set()
        self.in_quote = False

    def fact(self, key, line, path=None):
        if key not in self.data.facts:
            fail(path or self.path, line, f'unknown fact id {key!r}')
        fact = self.data.facts[key]
        self.facts.setdefault(key, fact)
        self.source(fact['source'], line)
        for dependency in fact.get('dependencies', []):
            self.fact(dependency, line)
        return fact

    def source(self, key, line):
        if key not in self.data.sources:
            fail(self.path, line, f'unknown source id {key!r}')
        source = self.data.sources[key]
        self.sources.setdefault(key, source)
        self.source_numbers.setdefault(key, len(self.sources))
        return source

    def chip(self, key, line, inline=False, fact_id=None, related=()):
        source = self.source(key, line)
        if not fact_id:
            fail(self.path, line, f'source {key!r} needs an associated fact id')
        fact = self.fact(fact_id, line)
        if fact['source'] != key:
            fail(self.path, line, f'fact {fact_id!r} does not belong to source {key!r}')
        chip_class = 'source-chip source-chip-inline' if inline else 'source-chip'
        visible_label = esc(citation_label(source))
        accessible = ''
        if inline:
            index = self.source_numbers[key]
            accessible = f' aria-label="{esc_attr(f"Source {index}: {citation_label(source, short=True)}")}"'
            visible_label = (f'<span class="source-chip-bracket" aria-hidden="true"> [</span>{index}'
                             '<span class="source-chip-bracket" aria-hidden="true">]</span>')
        evidence = f' data-related-facts="{esc_attr(" ".join(related))}"' if related else ''
        return (f'<a class="{chip_class}" data-src="{esc_attr(key)}" data-fact="{esc_attr(fact_id)}" data-proof="citation" href="#src-{esc_attr(key)}" '
                f'aria-describedby="cite-{esc_attr(key)}"{accessible}{evidence}>'
                f'{visible_label}</a>')

    def fact_ids(self, fact_id):
        return (fact_id, *self.data.facts[fact_id].get('dependencies', []))

    def chips(self, fact_ids, line, inline=True):
        groups = {}
        for key in fact_ids:
            group = groups.setdefault(self.data.facts[key]['source'], {})
            group[key] = None
        chips = [self.chip(source, line, inline, fact_id, related)
                 for source, (fact_id, *related) in groups.items()]
        if inline:
            return '<span class="source-chips">&#8288;' + '&#8288;'.join(chips) + '</span>'
        return ' '.join(chips)

    def fact_text(self, fact_id, text, proof='display', tag='span', *, heading=None):
        fact = self.data.facts[fact_id]
        content = esc(text) if heading is None else heading_html(text, heading)
        return (f'<{tag} data-src="{esc_attr(fact["source"])}" data-fact="{esc_attr(fact_id)}" '
                f'data-proof="{esc_attr(proof)}">{content}</{tag}>')

    def period_text(self, fact_id, period, line, path=None):
        fact = self.fact(fact_id, line, path)
        if period not in reference_period_values(fact):
            fail(path or self.path, line, f'period {period!r} does not match fact {fact_id!r}')
        return self.fact_text(fact_id, period, 'reference-period')

    def label_text(self, fact_id, label, attrs, line, path=None):
        period = attrs.get('label-period')
        if period is None:
            return esc(label)
        if not period or label.count(period) != 1:
            fail(path or self.path, line, 'label period must appear exactly once in the label')
        before, after = label.split(period)
        return esc(before) + self.period_text(fact_id, period, line, path) + esc(after)

    def shown_text(self, node):
        """The words a reader sees inside a node, without source chips."""
        parts = []
        for child in node.children:
            if isinstance(child, Text):
                parts.append(child.value)
            elif child.tag == 'x-fact':
                fact = self.fact(require(child.attrs, 'id', child.path, child.line), child.line, child.path)
                parts.append(fact['display'])
            elif child.tag == 'x-period':
                parts.append(require(child.attrs, 'value', child.path, child.line))
            elif child.tag.startswith('x-') and child.tag not in ('x-src', 'x-rhetoric'):
                fail(child.path, child.line, f'<{child.tag}> is not allowed inside x-quote')
            else:
                space = ' ' if child.tag in BLOCK_TAGS or child.tag == 'br' else ''
                parts.append(space + self.shown_text(child) + space)
        return ''.join(parts)

    def check_quote(self, node, fact, cite):
        if not fact.get('quote') or fact.get('evidence_type') not in ('sentence', 'excerpt'):
            fail(self.path, node.line, f'x-quote fact {node.attrs["fact"]!r} needs a registered sentence or excerpt')
        shown = self.shown_text(node)
        # Dashes are shown as commas, so a sign or range before a number would be lost.
        if any(re.search(r'(?:(?:--|[−–—])\s*|(?<!\w)-)[$€£]?[.,]?\d', text) for text in (fact['quote'], shown)):
            fail(self.path, node.line, 'a quotation needs words, not a dash before a digit')
        if normalise_quote(shown) != normalise_quote(fact['quote']):
            fail(self.path, node.line, 'quoted text does not match the registered quote')
        source = self.data.sources[fact['source']]
        names = [normalise_quote(source.get(name, '')).casefold() for name in ('publisher', 'title', 'short', 'author')]
        for part in cite.split(','):
            part = normalise_quote(part).casefold()
            if not part or not any(re.search(rf'(?<!\w){re.escape(part)}(?!\w)', name) for name in names):
                fail(self.path, node.line, f'x-quote cite {part!r} is not named in source {fact["source"]!r}')

    def render_children(self, node, out):
        citations = []
        for child, following in zip(node.children, node.children[1:] + [None]):
            if isinstance(child, Node) and child.tag == 'x-src':
                citations.append(child)
                continue
            if isinstance(child, Text) and isinstance(following, Node) and following.tag == 'x-src':
                if child.value.rstrip() != child.value:
                    child = Text(child.value.rstrip(), child.line, child.path, child.original)
                if not child.value:
                    continue
            if citations:
                self.render_citations(citations, out)
                citations.clear()
            self.render(child, out)
            if isinstance(child, Node) and child.tag == 'x-fact' and not self.in_quote:
                citations.append(child)
        if citations:
            self.render_citations(citations, out)

    def render_citations(self, citations, out):
        first = citations[0]
        fact_ids = []
        for node in citations:
            if node.tag == 'x-fact':
                fact_ids.extend(self.fact_ids(node.attrs['id']))
                continue
            source = require(node.attrs, 'id', node.path, node.line)
            fact_id = require(node.attrs, 'fact', node.path, node.line)
            if source not in self.data.sources:
                fail(node.path, node.line, f'unknown source id {source!r}')
            if self.fact(fact_id, node.line, node.path)['source'] != source:
                fail(node.path, node.line, f'fact {fact_id!r} does not belong to source {source!r}')
            fact_ids.append(fact_id)
        out.add(self.chips(fact_ids, first.line), first.line, path=first.path)

    def dots_html(self, node):
        attrs, line, path = node.attrs, node.line, node.path

        def bounded(key, low, high):
            value = require(attrs, key, path, line)
            if not re.fullmatch(r'[0-9]{2,4}', value) or not low <= int(value) <= high:
                fail(path, line, f'dots {key} must be an integer from {low} to {high}')
            return int(value)

        count, columns = bounded('count', 10, 1000), bounded('columns', 10, 50)
        if ('sub' in attrs) != ('sub-label' in attrs):
            fail(path, line, 'dots sub and sub-label must appear together')
        groups = ('whole', 'part', 'sub') if 'sub' in attrs else ('whole', 'part')
        values, units = [], set()
        for group in groups:
            key = require(attrs, group, path, line)
            fact = self.fact(key, line)
            value = number(fact.get('value'), path, line, f'dots {group} value')
            values.append(Fraction(str(value)))
            units.add(fact['unit'])
            self.quantities.add(key)
        whole, part, *subset = values
        sub = subset[0] if subset else 0
        if len(units) != 1:
            fail(path, line, 'dots facts must use the same unit')
        if not (0 <= sub <= part <= whole and whole > 0):
            fail(path, line, 'dots need 0 <= sub <= part <= whole and a positive whole')
        part_count, sub_count = round(part / whole * count), round(sub / whole * count)
        self.dots_count += 1
        prefix = f'dots-{self.dots_count}'
        tones = ('rest', 'ring' if subset else 'solid', 'solid')
        legend = []
        for group, tone, total in zip(groups, tones, (count, part_count, sub_count)):
            field = f'{group}-label'
            label = require(attrs, field, path, line)
            check_figure_free(label, path, field, line)
            swatch = f'<span class="dots-swatch dots-{tone}" aria-hidden="true"></span>' if group != 'whole' else ''
            legend.append(f'<li>{swatch}<span>'
                          f'<span data-nonclaim="dots-count">{total:,}</span> {esc(label)}'
                          f'{self.chips(self.fact_ids(attrs[group]), line)}</span></li>')
        patterns, shapes = [], []
        for tone, start, stop in zip(tones, (part_count, sub_count, 0), (count, part_count, sub_count)):
            if start == stop:
                continue
            pattern = f'{prefix}-{tone}'
            radius = '2.3' if tone == 'ring' else '3'
            patterns.append(f'<pattern id="{pattern}" width="10" height="10" patternUnits="userSpaceOnUse">'
                            f'<circle class="dots-{tone}" cx="5" cy="5" r="{radius}"/></pattern>')
            shapes.append(f'<path fill="url(#{pattern})" d="{dots_area(start, stop, columns)}"/>')
        rows = (count + columns - 1) // columns
        return (f'<figure class="chart dots"><svg viewBox="0 0 {columns * 10} {rows * 10}" role="img" '
                f'aria-labelledby="{prefix}-legend"><defs>{"".join(patterns)}</defs>{"".join(shapes)}</svg>\n'
                f'<figcaption id="{prefix}-legend"><ul class="dots-legend" role="list">\n'
                + '\n'.join(legend) + '\n</ul></figcaption></figure>')

    def guess_html(self, node):
        attrs, line, path = node.attrs, node.line, node.path
        guess_id = identifier(require(attrs, 'id', path, line), path, line, 'guess')
        question, hint = (require(attrs, key, path, line) for key in ('question', 'hint'))
        fact_id = require(attrs, 'fact', path, line)
        fact = self.fact(fact_id, line)
        scale = attrs.get('scale', 'linear')
        if scale not in ('linear', 'log'):
            fail(path, line, 'guess scale must be linear or log')
        values = {}
        for key in ('min', 'max', 'start', *(['step'] if scale == 'linear' else [])):
            value = require(attrs, key, path, line)
            if not re.fullmatch(r'[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?', value):
                fail(path, line, f'guess {key} must be a finite number')
            values[key] = number(float(value), path, line, f'guess {key}')
        minimum, maximum, start = (values[key] for key in ('min', 'max', 'start'))
        if minimum >= maximum or not minimum <= start <= maximum:
            fail(path, line, 'guess needs min < max and start within the range')
        if scale == 'linear':
            step = values['step']
            if step <= 0:
                fail(path, line, 'guess step must be positive')
            origin, initial, interval = (Fraction(str(value)) for value in (minimum, start, step))
            if (initial - origin) % interval:
                fail(path, line, 'guess start must lie on the step grid from min')
        if scale == 'log' and minimum <= 0:
            fail(path, line, 'log guess min must be positive')
        fact_attrs = {'x-fact': ('id',), 'x-stat': ('fact', 'label-fact', 'note-fact')}

        def shows_answer(parent):
            for child in parent.children:
                if not isinstance(child, Node) or child.tag == 'x-guess':
                    continue
                if any(child.attrs.get(key) == fact_id for key in fact_attrs.get(child.tag, ())):
                    return True
                if (child.tag == 'span' and child.attrs.get('data-fact') == fact_id
                        and all(isinstance(part, Text) for part in child.children)
                        and ''.join(part.value for part in child.children) == fact['display']):
                    return True
                if shows_answer(child):
                    return True
            return False

        if not shows_answer(node):
            fail(path, line, 'guess body must show its answer fact')
        config = ''.join(f' data-{key}="{value}"' for key, value in values.items())
        return (f'<section class="guess" id="{guess_id}" aria-labelledby="{guess_id}-question">\n'
                f'<h3 id="{guess_id}-question">{heading_html(question, node)}</h3>\n'
                f'<div class="guess-controls" hidden{config} data-scale="{scale}" '
                f'data-suffix="{esc_attr(attrs.get("suffix", ""))}" '
                f'data-suffix-one="{esc_attr(attrs.get("suffix-one", attrs.get("suffix", "")))}" '
                f'data-answer="{esc_attr(fact["display"])}">\n'
                f'<label for="{guess_id}-range">Your guess</label> <output for="{guess_id}-range"></output>\n'
                f'<p id="{guess_id}-hint">{esc(hint)}</p>\n'
                f'<input id="{guess_id}-range" type="range" aria-describedby="{guess_id}-hint">\n'
                '<button class="button" type="button">Show me</button></div><div class="guess-answer">')

    def picks_html(self, node, out):
        def check_children(parent):
            for child in parent.children:
                if isinstance(child, Node):
                    if child.tag in ('x-picks', 'x-guess'):
                        fail(child.path, child.line, f'nested {child.tag} is not allowed inside x-picks')
                    check_children(child)

        check_children(node)
        attrs, line, path = node.attrs, node.line, node.path
        picks_id = identifier(require(attrs, 'id', path, line), path, line, 'picks')
        labelledby = identifier(require(attrs, 'labelledby', path, line), path, line, 'picks labelledby')
        options = require(attrs, 'options', path, line).split('|')
        suffix = require(attrs, 'suffix', path, line)
        verdicts = require(attrs, 'verdicts', path, line).split('|')
        before, after, whole = (require(attrs, key, path, line) for key in ('before', 'after', 'whole'))
        if not 2 <= len(options) <= 4:
            fail(path, line, 'picks needs two to four options')
        if any(not PICK_OPTION.fullmatch(option) for option in options):
            fail(path, line, 'picks options must be plain non-negative numbers')
        if len(verdicts) != len(options) or any(not verdict.strip() for verdict in verdicts):
            fail(path, line, 'picks needs one verdict per option')
        values = [Decimal(option) for option in options]
        if any(value > 100 for value in values):
            fail(path, line, 'picks options must be at most 100')
        if any(left >= right for left, right in zip(values, values[1:])):
            fail(path, line, 'picks options must be in strictly increasing order')
        fact_id = require(attrs, 'fact', path, line)
        fact = self.fact(fact_id, line)
        display = fact['display']
        display_error = 'picks fact display must contain exactly one plain decimal followed by the suffix'
        numbers = list(NUMBER_TOKEN.finditer(display))
        if len(numbers) != 1 or not re.fullmatch(r'(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)', numbers[0][0]):
            fail(path, line, display_error)
        token = numbers[0]
        end = token.end() + len(suffix)
        rest = display[:token.start()] + ' ' + display[token.end():]
        if display[token.end():end] != suffix or any(char.isnumeric() for char in rest) or NUMBER_WORDS.search(rest):
            fail(path, line, display_error)
        truth = Decimal(token[0])
        if not 0 < truth <= 100:
            fail(path, line, 'picks truth must be positive and at most 100')
        if any(value < truth for value in values):
            fail(path, line, 'picks options cannot be below the truth')
        labels = [option + suffix for option in options]
        controls, results, paths, legend, ratio_lines = [], [], [], [], set()
        for index, (option, value, label, verdict) in enumerate(zip(options, values, labels, verdicts), 1):
            option_id = f'{picks_id}-{index}'
            controls.append(f'<input type="radio" name="{picks_id}" id="{option_id}" value="{option}">'
                            f'<label for="{option_id}" data-nonclaim="picks-option">{esc(label)}</label>\n')
            pick_label = f'<span data-nonclaim="picks-option">{esc(label)}</span>'
            ratio = int(Fraction(value) / Fraction(truth) + Fraction(1, 2))
            if index == 1:
                if ratio != 1:
                    fail(path, line, 'picks first option divided by the truth must round to 1')
                tone, mark = 'picks-right', '✓'
                line_end = ' Good eye.'
            else:
                if ratio < 2:
                    fail(path, line, f'picks ratio for {label} must round to at least 2')
                tone, mark = 'picks-wrong', '✕'
                ratio_line = f'about {ratio} times too much'
                ratio_lines.add(ratio_line)
                line_end = f' That\'s <strong data-nonclaim="picks-ratio">{ratio_line}</strong>.'
            results.append(f'<div class="picks-verdict {tone}" data-pick="{index}">'
                           f'<p class="picks-call"><span class="picks-mark" aria-hidden="true">{mark}</span>'
                           f'<span>{esc(verdict)}</span></p>'
                           f'<p class="picks-line">You guessed {pick_label}.{line_end}</p></div>\n')
            paths.append(f'<path class="picks-guess {tone}" data-pick="{index}" d="{picks_cells(value)}"/>\n')
            legend.append(f'<span class="picks-guess-key {tone}" data-pick="{index}">Your guess: {pick_label}</span>\n')
        out.picks_numbers[picks_id] = {'picks-option': set(labels), 'picks-ratio': ratio_lines}
        source_id = fact['source']
        fact_html = (f'<span class="picks-display" data-src="{esc_attr(source_id)}" data-fact="{esc_attr(fact_id)}" '
                     f'data-proof="picks-display">{esc(display[:token.start()])}'
                     f'<span class="picks-number">{esc(display[token.start():end])}</span>{esc(display[end:])}</span>')
        chips = self.chips(self.fact_ids(fact_id), line)
        after = after.strip()
        if not after.endswith(('.', '!', '?')):
            after += '.'
        return (f'<div class="picks" id="{picks_id}" role="radiogroup" aria-labelledby="{labelledby}">\n'
                f'<div class="picks-options">{"".join(controls)}</div>\n'
                '<div class="picks-live" aria-live="polite"><div class="picks-answer">\n'
                f'<div class="picks-summary">{"".join(results)}'
                f'<p class="picks-truth"><span class="picks-before">{esc(before.strip())} </span>{fact_html}'
                f'<span class="picks-after"> {esc(after)}{chips}</span></p></div>\n'
                '<div class="picks-detail"><figure class="picks-figure">\n'
                '<svg class="picks-grid" aria-hidden="true" viewBox="0 0 400 160" preserveAspectRatio="none">\n'
                f'<path class="picks-base" d="{picks_cells(Decimal(100))}"/>\n'
                f'{"".join(paths)}<path class="picks-real" d="{picks_cells(truth)}"/></svg>\n'
                f'<figcaption class="picks-legend">{"".join(legend)}'
                '<span class="picks-real-key">The real share</span> '
                f'<span class="picks-whole">{esc(whole)}</span></figcaption></figure>\n')

    def render(self, node, out):
        previous = self.path
        self.path = out.path = node.path
        try:
            self.render_node(node, out)
        finally:
            self.path = out.path = previous

    def render_node(self, node, out):
        if isinstance(node, Text):
            text = quote_dashes(show_cuts(node.value)) if self.in_quote else node.value
            out.add(esc(text), node.line, original=node.original)
            return
        tag, attrs, line = node.tag, node.attrs, node.line
        if tag in BLOCK_TAGS or tag in BLOCK_CUSTOM:
            out.boundary(line)
        if not tag.startswith('x-'):
            if 'data-src' in attrs:
                self.source(attrs['data-src'], line)
                fact_id = require(attrs, 'data-fact', self.path, line)
                if self.fact(fact_id, line)['source'] != attrs['data-src']:
                    fail(self.path, line, 'data-src does not match data-fact')
            elif 'data-fact' in attrs:
                fail(self.path, line, 'data-fact requires its data-src')
            attributes = ''.join(f' {name}="{esc_attr(value)}"' for name, value in attrs.items())
            start, end = f'<{tag}{attributes}>', node.end
            if tag == 'a' and attrs.get('href', '').lower().startswith('mailto:'):
                start = '<!--email_off-->' + start
                end += '<!--/email_off-->'
            out.add(start, line)
            self.render_children(node, out)
            out.add(end, line)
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
            fact = self.fact(attr('id'), line)
            display = self.fact_text(attrs['id'], fact['display'])
            if self.in_quote:
                add(f'<a href="#src-{esc_attr(fact["source"])}">{display}</a>')
            else:
                add(display)
        elif tag == 'x-period':
            add(self.period_text(attr('fact'), attr('value'), line))
        elif tag == 'x-dots':
            add(self.dots_html(node))
        elif tag == 'x-guess':
            wrap(self.guess_html(node), '</div></section>')
        elif tag == 'x-picks':
            wrap(self.picks_html(node, out), '</div></div></div>\n<p class="picks-again">Guess again</p></div>')
        elif tag == 'x-stat':
            fact = self.fact(attr('fact'), line)
            label = attr('label')
            if attrs.get('label-fact'):
                label_fact = self.fact(attrs['label-fact'], line)
                if label_fact['display'] != label:
                    fail(self.path, line, 'stat label must match its registered fact display')
                label_markup = self.fact_text(attrs['label-fact'], label)
            else:
                label_markup = self.label_text(attrs['fact'], label, attrs, line)
            note = attrs.get('note') or ''
            note_markup = esc(note)
            if 'note-fact' in attrs:
                note_fact_id = attr('note-fact')
                note_fact = self.fact(note_fact_id, line)
                if note_fact['display'] != note:
                    fail(self.path, line, 'stat note must match its registered fact display')
                if note_fact['source'] != fact['source']:
                    fail(self.path, line, 'stat note fact must share the stat source')
                note_markup = self.fact_text(note_fact_id, note)
            fact_ids = [key for name in ('fact', 'label-fact', 'note-fact') if attrs.get(name)
                        for key in self.fact_ids(attrs[name])]
            add(f'<article class="stat"><p class="stat-value">{self.fact_text(attrs["fact"], fact["display"])}'
                f'{self.chips(fact_ids, line)}</p>'
                f'<h3>{label_markup}</h3><p class="stat-note">{note_markup}</p>'
                f'<p class="stat-scope">{self.fact_text(attrs["fact"], fact["scope"], "scope")}</p></article>')
        elif tag == 'x-bars':
            title, unit = attr('title'), attr('unit')
            rows = [c for c in node.children if isinstance(c, Node) and c.tag == 'x-bar']
            if not rows or any(isinstance(c, Node) and c.tag != 'x-bar' or isinstance(c, Text) and c.value.strip() for c in node.children):
                fail(self.path, line, 'x-bars must contain only one or more x-bar rows')
            values = []
            for row in rows:
                fact_id = require(row.attrs, 'fact', row.path, row.line)
                f = self.fact(fact_id, row.line, row.path)
                self.quantities.add(fact_id)
                val = number(f.get('value'), row.path, row.line, 'bar value')
                if f.get('unit') != unit:
                    fail(row.path, row.line, 'bar canonical unit must match chart unit')
                if val < 0:
                    fail(row.path, row.line, 'bar values must not be negative')
                values.append(val)
            maximum = max(values)
            caption = attrs.get('caption') or ''
            unit_markup = f'<span data-proof="unit">{esc(unit)}</span>' if unit in CHART_UNIT_LABELS else esc(unit)
            add(f'<figure class="chart"><figcaption><h3>{heading_html(title, node)}</h3>'
                f'<p>{esc(caption)} <span data-proof="algorithm">Linear scale, starting at zero.</span> Unit: {unit_markup}.</p></figcaption>'
                '<table class="bars-table"><thead><tr><th scope="col">Comparison</th><th scope="col">Value and source</th></tr></thead><tbody>')
            for row, value in zip(rows, values):
                f = self.fact(row.attrs['fact'], row.line)
                label = require(row.attrs, 'label', row.path, row.line)
                label_markup = self.label_text(row.attrs['fact'], label, row.attrs, row.line, row.path)
                tone = row.attrs.get('tone') or 'muted'
                if tone not in ('gold', 'muted'):
                    fail(row.path, row.line, f'unknown bar tone {tone!r}')
                width = value / maximum * 100 if maximum else 0
                scope = f'<p class="stat-scope">{self.fact_text(row.attrs["fact"], f["scope"], "scope")}</p>'
                out.boundary(row.line, row.path)
                out.add(f'<tr><th scope="row">{label_markup}</th><td><div class="bar-track" aria-hidden="true">'
                        f'<span class="bar-fill bar-{esc_attr(tone)}" style="width:{width:.6f}%"></span></div>'
                        f'<span class="bar-value">{self.fact_text(row.attrs["fact"], bar_text(f), "bar")}'
                        f'{self.chips(self.fact_ids(row.attrs["fact"]), row.line)}</span>{scope}</td></tr>', row.line, path=row.path)
            add('</tbody></table></figure>')
        elif tag == 'x-bar':
            fail(self.path, line, 'x-bar must be inside x-bars')
        elif tag == 'x-ratio':
            a = self.fact(attr('a'), line)
            b = self.fact(attr('b'), line)
            self.quantities.update((attrs['a'], attrs['b']))
            capitalise = attrs.get('capitalise', 'no')
            if capitalise not in ('yes', 'no'):
                fail(self.path, line, 'ratio capitalise must be yes or no')
            text = ratio_text(a, b, capitalise == 'yes', self.path, line)
            suffix = f' {esc(attrs.get("text"))}' if attrs.get('text') else ''
            periods = (f' (Source periods: {self.period_text(attrs["a"], str(a["year"]), line)}'
                       f' and {self.period_text(attrs["b"], str(b["year"]), line)}.)')
            fact_ids = (*self.fact_ids(attrs['a']), *self.fact_ids(attrs['b']))
            add(f'<p class="ratio"><span class="ratio-value"><strong data-src="{esc_attr(a["source"])}" '
                f'data-fact="{esc_attr(attrs["a"])}" data-fact-b="{esc_attr(attrs["b"])}" data-proof="ratio">{text}</strong>'
                f'{self.chips(fact_ids, line)}</span>{suffix}{periods}</p>')
        elif tag == 'x-video':
            video, start, title = attr('youtube'), attr('start'), attr('title')
            if not VIDEO_ID.fullmatch(video) or not start.isdecimal():
                fail(self.path, line, 'video needs a valid YouTube id and a non-negative start in seconds')
            url = f'https://www.youtube.com/watch?v={video}&t={start}s'
            if attrs.get('fact'):
                video_fact = self.fact(attrs['fact'], line)
                if video_fact['display'] != title:
                    fail(self.path, line, 'video title must match its registered fact display')
                title_markup = self.fact_text(attrs['fact'], title)
                video_chip = self.chips(self.fact_ids(attrs['fact']), line, inline=False)
            else:
                title_markup = esc(title)
                video_chip = ''
            add(f'<div class="video-item"><div class="video"><a class="video-poster" href="{esc_attr(url)}" '
                f'data-youtube="{esc_attr(video)}" data-start="{esc_attr(start)}" aria-label="Play: {esc_attr(title)}">'
                f'<img src="https://i.ytimg.com/vi/{esc_attr(video)}/hqdefault.jpg" alt="" loading="lazy">'
                f'<span class="video-play" aria-hidden="true">▶</span><span class="video-title">{title_markup}</span></a></div>{video_chip}</div>')
        elif tag == 'x-quote':
            cite, date = attr('cite'), attr('date')
            source, quote_fact_id, date_fact_id = attr('source'), attr('fact'), attr('date-fact')
            quote_fact = self.fact(quote_fact_id, line)
            date_fact = self.fact(date_fact_id, line)
            if quote_fact['source'] != source or date_fact['source'] != source or date_fact['display'] != date:
                fail(self.path, line, 'quotation source and date must match their registered facts')
            self.check_quote(node, quote_fact, cite)
            label = 'Excerpt' if quote_fact['evidence_type'] == 'excerpt' else 'Quotation'
            self.in_quote = True
            wrap('<blockquote class="pull-quote"><div>',
                 f'</div><footer><span>{label}</span> <cite>{esc(cite)}</cite> '
                 f'{self.fact_text(date_fact_id, date)} {self.chip(source, line, fact_id=quote_fact_id)}</footer></blockquote>')
            self.in_quote = False
        elif tag == 'x-result':
            title, stage, source = attr('title'), attr('stage'), attr('source')
            labels = {'deployed': 'In use', 'approved': 'Approved', 'trials': 'In trials', 'research': 'Research'}
            if stage not in labels:
                fail(self.path, line, f'unknown result stage {stage!r}')
            chip = self.chip(source, line, fact_id=attr('fact'))
            if attrs.get('title-fact'):
                title_fact = self.fact(attrs['title-fact'], line)
                if title_fact['display'] != title:
                    fail(self.path, line, 'result title must match its registered fact display')
                title_markup = self.fact_text(attrs['title-fact'], title, heading=node)
            else:
                title_markup = heading_html(title, node)
            wrap(f'<article class="result"><p class="eyebrow">{labels[stage]}</p><h3>{title_markup}</h3><div>',
                 f'</div>{chip}</article>')
        elif tag == 'x-results':
            wrap('<div class="results-grid">', '</div>')
        elif tag == 'x-timeline':
            wrap('<ol class="timeline">', '</ol>')
        elif tag == 'x-event':
            year, title = attr('year'), attr('title')
            event_fact_id = attr('fact')
            event_fact = self.fact(event_fact_id, line)
            if event_fact['display'] != year:
                fail(self.path, line, 'event year must match its registered fact display')
            if attrs.get('title-fact'):
                title_fact = self.fact(attrs['title-fact'], line)
                if title_fact['display'] != title:
                    fail(self.path, line, 'event title must match its registered fact display')
                title_markup = self.fact_text(attrs['title-fact'], title, heading=node)
            else:
                title_markup = heading_html(title, node)
            wrap(f'<li class="timeline-event"><p class="timeline-year">{self.fact_text(event_fact_id, year)}'
                 f'{self.chips(self.fact_ids(event_fact_id), line)}</p><h3>{title_markup}</h3><div>', '</div></li>')
        elif tag == 'x-cycle':
            title = attr('title')
            steps = [child for child in node.children if isinstance(child, Node) and child.tag == 'x-step']
            if (not 3 <= len(steps) <= 5 or
                    any(isinstance(child, Node) and child.tag != 'x-step' or
                        isinstance(child, Text) and child.value.strip() for child in node.children)):
                fail(self.path, line, 'x-cycle must contain only three to five x-step elements')

            add(f'<figure class="cycle"><h3>{heading_html(title, node)}</h3><div class="cycle-diagram">'
                f'<ol class="cycle-steps" data-count="{len(steps)}" role="list">')
            for index, step in enumerate(steps, 1):
                step_title = require(step.attrs, 'title', step.path, step.line)
                if re.search(r'\d', step_title):
                    fail(step.path, step.line, 'x-step title must not contain digits')
                out.boundary(step.line, step.path)
                out.add(f'<li class="cycle-step"><div class="cycle-step-heading">'
                        f'<span class="cycle-number" data-nonclaim="cycle-step" aria-hidden="true">{index}</span>'
                        f'<h4>{heading_html(step_title, step)}</h4></div><div class="cycle-body">', step.line, path=step.path)
                self.render_children(step, out)
                out.add('</div><span class="cycle-arrow" aria-hidden="true"></span></li>', step.line, path=step.path)
            add('</ol><span class="cycle-return" aria-hidden="true"></span></div>'
                '<p class="cycle-return-note">Then the cycle starts again at step <span class="cycle-return-number" data-nonclaim="cycle-step">one</span>.</p>')
            if attrs.get('caption'):
                add(f'<figcaption>{esc(attrs["caption"])}</figcaption>')
            add('</figure>')
        elif tag == 'x-step':
            fail(self.path, line, 'x-step must be inside x-cycle')
        elif tag == 'x-limit':
            wrap(f'<aside class="limit"><h3>{heading_html(attr("title"), node)}</h3><div>', '</div></aside>')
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
                date, item, before = (require(row.attrs, key, row.path, row.line)
                                      for key in ('date', 'item', 'before'))
                display_item = row.attrs.get('item-display', item)
                if display_item != item:
                    british_item = item.replace('data centers', 'data centres').replace('Data centers', 'Data centres').replace('Data-center', 'Data-centre')
                    if display_item != british_item:
                        fail(row.path, row.line, 'correction item display must preserve the historical item apart from spelling')
                if row.attrs.get('item-fact'):
                    item_fact = self.fact(row.attrs['item-fact'], row.line, row.path)
                    if item_fact['display'] != display_item:
                        fail(row.path, row.line, 'correction item must match its registered fact display')
                    item_markup = (self.fact_text(row.attrs['item-fact'], display_item) +
                                   self.chips(self.fact_ids(row.attrs['item-fact']), row.line))
                else:
                    item_markup = esc(display_item)
                has_body = any(not isinstance(child, Text) or child.value.strip() for child in row.children)
                if has_body == ('now' in row.attrs):
                    fail(row.path, row.line, 'x-change needs either a now attribute or independently rendered Now content')
                if re.fullmatch(r'\d{4}-\d{2}-\d{2}', date):
                    try:
                        datetime.date.fromisoformat(date)
                    except ValueError:
                        fail(row.path, row.line, 'invalid correction date')
                    date_markup = f'<span class="correction-date" data-nonclaim="correction-date">{esc(date)}</span>'
                else:
                    date_markup = esc(date)
                slug = Path(self.page_path).stem
                record = {'date': date, 'item': item, 'before': before}
                history = self.data.correction_history.get(slug, [])
                if record in history:
                    before_markup = f'<span class="correction-before" data-nonclaim="superseded-claim">{esc(before)}</span>'
                else:
                    before_markup = esc(before)
                out.boundary(row.line, row.path)
                out.add(f'<tr><td data-label="Date">{date_markup}</td><td data-label="Item">{item_markup}</td>'
                        f'<td data-label="Before">{before_markup}</td><td data-label="Now">', row.line, path=row.path)
                if has_body:
                    self.render_children(row, out)
                else:
                    out.add(esc(row.attrs['now']), row.line, path=row.path)
                out.add('</td></tr>', row.line, path=row.path)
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
            aliases = ''.join(f'<span class="anchor-alias" id="{esc_attr(identifier(alias, self.path, line, "section alias"))}"></span>'
                              for alias in (attr('aliases').split() if 'aliases' in attrs else ()))
            label = attr('label')
            # This exact label uses "first" for priority, not a measured ordinal.
            label_markup = ('Context <span data-nonclaim="owner-rhetoric">first</span>'
                            if label == 'Context first' else esc(label))
            wrap(f'<section class="section" id="{esc_attr(sec_id)}">{aliases}<div class="container"><p class="eyebrow">{label_markup}</p><h2>{heading_html(attr("title"), node)}</h2>', '</div></section>')
        elif tag == 'x-rhetoric':
            phrase = ''.join(child.value for child in node.children if isinstance(child, Text))
            if any(not isinstance(child, Text) for child in node.children) or phrase not in OWNER_RHETORIC:
                fail(self.path, line, 'owner rhetoric must match an allowed exact phrase')
            add(f'<span data-nonclaim="owner-rhetoric">{esc(phrase)}</span>')

    def sources_html(self):
        result = ['<section class="section sources" id="sources"><div class="container"><p class="eyebrow">Evidence</p><h2>Sources</h2><ol class="source-list">']
        for source_id, source in self.sources.items():
            facts = [(fid, fact) for fid, fact in self.facts.items() if fact['source'] == source_id]
            if not facts:
                fail(self.path, 1, f'source {source_id!r} has no associated fact')
            first_id = facts[0][0]
            date = source['date'] if source['publication_year'] is not None else 'undated'
            supporting_link = (f' <a href="{esc_attr(source["supporting_url"])}">Author-uploaded copy</a>.'
                               if source.get('supporting_url') else '')
            quotes_original = (' This is a report of the original source.'
                               if str(source.get('kind')).startswith('secondary') else '')
            result.append(f'<li id="src-{esc_attr(source_id)}"><p id="cite-{esc_attr(source_id)}"><strong>{self.fact_text(first_id, source["publisher"], "publisher")}</strong>. '
                          f'<a href="{esc_attr(source["url"])}">{self.fact_text(first_id, source["title"], "source-title")}</a>. '
                          f'{self.fact_text(first_id, date, "publication-date")}.{supporting_link}{quotes_original}</p>')
            result.append('<ul class="source-facts">')
            for fid, fact in facts:
                scope = (f'{self.fact_text(fid, fact["scope"], "scope")}'
                         f'<p>{self.fact_text(fid, period_label(fact), "period")}</p>')
                note = f'<p>{self.fact_text(fid, note_label(fact), "note")}</p>' if 'note' in fact else ''
                locator = (f'<p>{self.fact_text(fid, fact["evidence_locator"], "locator")}</p>' if fact.get('evidence_locator') else '')
                if fact['evidence_type'] == 'source-only':
                    result.append(f'<li data-fact="{esc_attr(fid)}">{scope}{locator}{note}</li>')
                    continue
                kind = fact['evidence_type']
                labels = {'sentence': 'Show the exact sentence', 'excerpt': 'Show the source excerpt',
                          'table-data': 'Show the table data', 'chart-data': 'Show the chart data'}
                label = 'Show the timeline data' if kind == 'table-data' and fact.get('evidence_format') == 'timeline' else labels[kind]
                quote_attr = (' data-source-evidence="true"'
                              if kind in ('sentence', 'excerpt') and any(char in fact['quote'] for char in '—–')
                              else '')
                result.append(f'<li data-fact="{esc_attr(fid)}">{scope}<details><summary>{esc(label)}</summary>{locator}<p{quote_attr}>{self.fact_text(fid, show_cuts(fact["quote"]), "evidence")}</p>{note}</details></li>')
            result.append('</ul>')
            result.append('</li>')
        result.append('</ol></div></section>')
        return '\n'.join(result)


def read_template(root, path, shared=False):
    try:
        file = root / path
        if shared:
            directory = root / 'content/shared'
            if directory.is_symlink():
                fail(path, 1, 'shared directory must not be a symlink')
            if not S_ISREG(file.lstat().st_mode):
                fail(path, 1, 'expected a regular file')
            directory = directory.resolve()
            if not directory.is_relative_to(root.resolve()) or not file.resolve().is_relative_to(directory):
                fail(path, 1, 'shared fragment must be inside content/shared under the build root')
        text = file.read_text(encoding='utf-8')
    except (OSError, UnicodeError) as exc:
        fail(path, 1, str(exc))
    if contains_prohibited(text):
        fail(path, 1, 'prohibited name in content')
    parser = TemplateParser(path, shared)
    parser.feed(text)
    parser.close()
    return parser.root


def expand_includes(root, node):
    children = []
    for child in node.children:
        if isinstance(child, Node) and child.tag == 'x-include':
            name = identifier(require(child.attrs, 'name', child.path, child.line), child.path, child.line, 'include')
            children.extend(read_template(root, f'content/shared/{name}.html', shared=True).children)
        else:
            if isinstance(child, Node):
                expand_includes(root, child)
            children.append(child)
    node.children = children


def render_page(data, page):
    path = f'content/pages/{page["file"]}'
    template = read_template(data.root, path)
    expand_includes(data.root, template)
    renderer = PageRenderer(data, path)
    # The first pass collects references even when the source list appears earlier.
    first = Emitter(path)
    renderer.render_children(template, first)
    if renderer.sources and renderer.source_count != 1:
        fail(path, 1, 'a page with sources must include x-sources')
    renderer.source_count = 0
    renderer.dots_count = 0
    output = Emitter(path)
    renderer.render_children(template, output)
    return path, renderer, output


class BodyLint(HTMLParser):
    """Audit the full document without letting annotations cover siblings."""
    def __init__(self, path, emitter, data, rendered):
        super().__init__(convert_charrefs=True)
        self.path, self.emitter, self.data, self.rendered = path, emitter, data, rendered
        self.body_offset = rendered.index('<main id="main">') + len('<main id="main">')
        self.starts = [0] + [m.end() for m in re.finditer('\n', rendered)]
        self.root = {'tag': '', 'attrs': {}, 'children': [], 'where': (path, 1)}
        self.stack = [self.root]
        self.source_numbers = {}

    def where(self, position=None):
        line, col = position or self.getpos()
        absolute = self.starts[line - 1] + col
        offset = absolute - self.body_offset
        return self.emitter.origin(offset) if 0 <= offset < self.emitter.length else ('content/site.json', 1)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        path, line = self.where()
        if any(value and ('—' in value or '–' in value) for value in attrs.values()):
            fail(path, line, 'dash is not permitted in generated text')
        if 'data-src' in attrs and attrs['data-src'] not in self.data.sources:
            fail(path, line, f'unknown source id {attrs["data-src"]!r}')
        if 'data-src' in attrs and 'data-fact' not in attrs:
            fail(path, line, f'source {attrs["data-src"]!r} has no associated fact')
        if 'data-fact' in attrs and attrs['data-fact'] not in self.data.facts:
            fail(path, line, f'unknown fact id {attrs["data-fact"]!r}')
        if 'data-src' in attrs and self.data.facts[attrs['data-fact']]['source'] != attrs['data-src']:
            fail(path, line, 'data-src does not match data-fact')
        if tag == 'a' and 'source-chip' in attrs.get('class', '').split() and attrs.get('data-proof') != 'citation':
            fail(path, line, 'source chips must be generated from registered facts')
        parent = self.stack[-1]
        if tag == 'li' and parent['tag'] == 'ol' and parent['attrs'].get('class') == 'source-list':
            source_id = attrs.get('id', '').removeprefix('src-')
            self.source_numbers[source_id] = 1 + sum(
                isinstance(child, dict) and child['tag'] == 'li' for child in parent['children'])
        node = {'tag': tag, 'attrs': attrs, 'children': [], 'where': (path, line)}
        self.stack[-1]['children'].append(node)
        if tag not in VOID_HTML:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in VOID_HTML:
            self.stack.pop()

    def handle_endtag(self, tag):
        if len(self.stack) > 1 and self.stack[-1]['tag'] == tag:
            self.stack.pop()

    def handle_data(self, data):
        where = self.where()
        if ('—' in data or '–' in data) and not any(
                node['tag'] in ('script', 'style') or node['attrs'].get('data-source-evidence') == 'true'
                for node in self.stack):
            fail(*where, 'dash is not permitted in generated text')
        self.stack[-1]['children'].append((data, where))

    def authorised_leaf(self, node, parents):
        tag, attrs, children = node['tag'], node['attrs'], node['children']
        path, line = node['where']
        marker, proof = attrs.get('data-nonclaim'), attrs.get('data-proof')
        classes = attrs.get('class', '').split()
        inline_citation = proof == 'citation' and 'source-chip-inline' in classes
        if inline_citation:
            for index, bracket in ((0, ' ['), (-1, ']')):
                child = children[index] if children else None
                if (not isinstance(child, dict) or child['tag'] != 'span' or
                        child['attrs'] != {'class': 'source-chip-bracket', 'aria-hidden': 'true'} or
                        [item[0] if isinstance(item, tuple) else None for item in child['children']] != [bracket]):
                    fail(path, line, 'invalid inline citation brackets')
            children = children[1:-1]
        if proof == 'picks-display':
            elements = [child for child in children if isinstance(child, dict)]
            if (tag != 'span' or classes != ['picks-display'] or len(elements) != 1
                    or elements[0]['tag'] != 'span' or elements[0]['attrs'] != {'class': 'picks-number'}
                    or any(isinstance(part, dict) for part in elements[0]['children'])):
                fail(path, line, 'invalid picks display proof')
            children = [part for child in children for part in
                        (child['children'] if isinstance(child, dict) else [child])]
        elif proof == 'display' and tag == 'span' and parents and parents[-1]['tag'] == 'h3':
            children = [part for child in children for part in
                        (child['children'] if isinstance(child, dict) and child['tag'] == 'span'
                         and child['attrs'] == {'class': 'key'} else [child])]
        if any(isinstance(child, dict) for child in children):
            if 'data-nonclaim' in attrs or 'data-proof' in attrs:
                fail(path, line, 'nonclaim and generated proof must contain text only')
            return False
        value = ''.join(child[0] for child in children)
        if marker is not None:
            if marker in ('picks-option', 'picks-ratio'):
                picks_id = next((parent['attrs'].get('id') for parent in reversed(parents)
                                 if parent['attrs'].get('class') == 'picks'), None)
                numbers = self.emitter.picks_numbers.get(picks_id, {}).get(marker, ())
                tags = ('label', 'span') if marker == 'picks-option' else ('strong',)
                if tag not in tags or value not in numbers:
                    fail(path, line, f'invalid nonclaim marker {marker!r}')
                return True
            if marker == 'cycle-step':
                valid = (('cycle-number' in classes and re.fullmatch(r'[1-5]', value)) or
                         ('cycle-return-number' in classes and value == 'one'))
            elif marker == 'dots-count':
                valid = re.fullmatch(r'0|[1-9][0-9]{0,2}|1,000', value)
            elif marker == 'correction-date':
                valid = ('correction-date' in classes and re.fullmatch(r'\d{4}-\d{2}-\d{2}', value) and
                         bool(parents and parents[-1]['attrs'].get('data-label') == 'Date'))
            elif marker == 'superseded-claim':
                history = self.data.correction_history.get(Path(self.path).stem, [])
                valid = ('correction-before' in classes and bool(parents and parents[-1]['attrs'].get('data-label') == 'Before') and
                         any(isinstance(record, dict) and record.get('before') == value for record in history))
            elif marker == 'owner-rhetoric':
                valid = value in OWNER_RHETORIC
                if not valid and value == 'first' and parents:
                    parent = parents[-1]
                    siblings = parent['children']
                    valid = (parent['tag'] == 'p' and parent['attrs'].get('class') == 'eyebrow' and
                             len(siblings) == 2 and isinstance(siblings[0], tuple) and
                             siblings[0][0] == 'Context ' and siblings[1] is node)
            else:
                valid = False
            if tag != 'span' or not valid:
                fail(path, line, f'invalid nonclaim marker {marker!r}')
            return True
        if proof == 'algorithm':
            if tag != 'span' or value != 'Linear scale, starting at zero.':
                fail(path, line, 'invalid generated chart algorithm')
            return True
        if proof == 'unit':
            if tag != 'span' or value not in CHART_UNIT_LABELS:
                fail(path, line, 'invalid generated chart unit')
            return True
        fact_id = attrs.get('data-fact')
        source_id = attrs.get('data-src')
        if not fact_id or not source_id:
            if proof:
                fail(path, line, 'generated proof needs a fact and source')
            return False
        fact, source = self.data.facts[fact_id], self.data.sources[source_id]
        year = source['publication_year']
        date = source['date'] if year is not None else 'undated'
        expected = {
            None: [fact['display']], 'display': [fact['display']], 'picks-display': [fact['display']],
            'scope': [fact['scope']],
            'evidence': [show_cuts(fact['quote'])] if fact.get('quote') else [],
            'locator': [fact.get('evidence_locator')], 'publisher': [source['publisher']],
            'source-title': [source['title']], 'publication-date': [date],
            'period': [period_label(fact)], 'note': [note_label(fact)] if 'note' in fact else [],
            'reference-period': list(reference_period_values(fact)),
        }
        if proof == 'citation':
            label = citation_label(source)
            valid = tag == 'a' and attrs.get('href') == '#src-' + source_id and 'source-chip' in classes
            if inline_citation:
                label = str(self.source_numbers.get(source_id, ''))
                valid = valid and bool(label) and attrs.get('aria-label') == f'Source {label}: {citation_label(source, short=True)}'
            related = attrs.get('data-related-facts', '').split()
            valid = (valid and len(set([fact_id, *related])) == len(related) + 1 and
                     all(self.data.facts.get(key, {}).get('source') == source_id for key in related))
            valid = valid and value == label
        elif proof == 'ratio':
            other = attrs.get('data-fact-b')
            if other not in self.data.facts:
                fail(path, line, 'ratio needs a second registered fact')
            valid = value == ratio_text(fact, self.data.facts[other], value.startswith('About'), path, line)
        else:
            if proof == 'bar' and 'value' in fact:
                expected['bar'] = [bar_text(fact)]
            valid = proof in expected and value in expected[proof]
        if not valid:
            fail(path, line, f'fact {fact_id!r} does not support this exact {proof or "claim"} text')
        return True

    def finish(self):
        self.feed(self.rendered)
        self.close()
        pieces = []

        def flush():
            if not pieces:
                return
            text = ''.join(part[0] for part in pieces)
            offsets = []
            for content, where, owner in pieces:
                path, line = where
                for char in content:
                    offsets.append(((path, line), owner))
                    if char == '\n':
                        line += 1
            matches = list(NUMBER_WORDS.finditer(text)) + list(NUMBER_TOKEN.finditer(text))
            candidates = []
            for match in matches:
                # Adjacent sourced fragments cannot combine into a new sourced number.
                owners = {owner for _, owner in offsets[match.start():match.end()]}
                if len(owners) == 1 and None not in owners:
                    continue
                candidates.append((match.start(), match.end()))
            candidates += [(i, i + 1) for i, c in enumerate(text)
                           if c.isnumeric() and not c.isdecimal() and not offsets[i][1]]
            if candidates:
                start, _ = min(candidates)
                path, line = offsets[start][0]
                fail(path, line, f'untagged number: {text.strip()!r}')
            pieces.clear()

        def visit(node, parents, proof_owner=None):
            tag = node['tag']
            if tag in ('script', 'style'):
                return
            if tag == 'head':
                for child in node['children']:
                    if isinstance(child, dict) and child['tag'] == 'title':
                        visit(child, parents + [node])
                flush()
                return
            is_block = tag in BLOCK_TAGS or tag in ('main', 'header', 'footer', 'nav', 'body')
            if is_block:
                flush()
            authorised = self.authorised_leaf(node, parents)
            owner = id(node) if authorised else proof_owner
            child_owner = owner if node['attrs'].get('data-proof') in ('display', 'picks-display') else None
            for child in node['children']:
                if isinstance(child, dict):
                    visit(child, parents + [node], child_owner)
                else:
                    pieces.append((child[0], child[1], owner))
            if is_block:
                flush()
        visit(self.root, [])
        flush()


def page_filename(slug):
    return f'{slug}.html'


def page_path(slug):
    return '' if slug == 'index' else slug


def site_shell(data, page, body, asset_urls):
    site = data.site
    base = site['base_url'].rstrip('/') + '/'
    path = page_path(page['slug'])
    canonical = base + path
    title = f'{page["title"]} | {site["title"]}'
    description = page.get('description') or site['description']
    share_image = ''
    if 'share_image' in page:
        width, height = data.share_sizes[page['slug']]
        image = base + quote(page['share_image'])
        share_image = (f'\n  <meta property="og:image" content="{esc_attr(image)}">\n'
                       f'  <meta property="og:image:width" content="{width}">\n'
                       f'  <meta property="og:image:height" content="{height}">\n'
                       f'  <meta property="og:image:alt" content="{esc_attr(page["share_image_alt"])}">\n'
                       '  <meta name="twitter:card" content="summary_large_image">')
    svg = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"><rect width="64" height="64" rx="8" fill="#04060A"/><text x="32" y="46" text-anchor="middle" font-family="sans-serif" font-size="45" fill="#FAD38D">?</text></svg>'
    icon = 'data:image/svg+xml,' + quote(svg, safe='')
    nav_items = site.get('nav', [])
    if not isinstance(nav_items, list):
        fail('content/site.json', 1, 'nav must be a list')
    nav = []
    for item in nav_items:
        if not isinstance(item, dict) or not item.get('label') or not item.get('href'):
            fail('content/site.json', 1, 'nav items need label and href')
        validate_url(item['href'], 'content/site.json', 1, 'nav href')
        current = ' aria-current="page"' if item['href'] in (path or './', canonical) else ''
        nav.append(f'<a href="{esc_attr(item["href"])}"{current}>{esc(item["label"])}</a>')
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
            validate_url(link['href'], 'content/site.json', 1, 'footer href')
            links.append(f'<li><a href="{esc_attr(link["href"])}">{esc(link["label"])}</a></li>')
        groups.append(f'<div><h3>{esc(group["title"])}</h3><ul>' + '\n'.join(links) + '</ul></div>')
    ld = dict(site.get('json_ld', {}))
    ld.setdefault('@context', 'https://schema.org')
    ld.setdefault('@type', 'WebSite')
    ld.setdefault('name', site['title'])
    ld.setdefault('url', base)
    json_ld = json.dumps(ld, ensure_ascii=False, sort_keys=True, indent=2).replace('&', '\\u0026').replace('<', '\\u003c').replace('>', '\\u003e')
    nav_markup = '\n'.join(nav)
    footer_markup = '\n'.join(groups)
    return f'''<!doctype html>
<!-- Generated by build.py. Edit content instead. -->
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{esc(title)}</title>
  <meta name="description" content="{esc_attr(description)}">
  <link rel="canonical" href="{esc_attr(canonical)}">
  <meta name="theme-color" content="#04060A">
  <meta property="og:type" content="website">
  <meta property="og:site_name" content="{esc_attr(site['title'])}">
  <meta property="og:title" content="{esc_attr(page.get('share_title', title))}">
  <meta property="og:description" content="{esc_attr(page.get('share_description', description))}">
  <meta property="og:url" content="{esc_attr(canonical)}">{share_image}
  <link rel="icon" href="{esc_attr(icon)}" type="image/svg+xml">
  <link rel="preconnect" href="https://fonts.googleapis.com">
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
  <link href="https://fonts.googleapis.com/css2?family=Kode+Mono:wght@400;500&amp;family=Manrope:wght@400;500;600;700&amp;family=Montserrat:wght@500;700&amp;display=swap" rel="stylesheet">
  <link rel="stylesheet" href="{asset_urls['site.css']}">
  <script type="application/ld+json">{json_ld}</script>
  <script src="{asset_urls['site.js']}" defer></script>
</head>
<body class="page-{esc_attr(page['slug'])}">
<a class="skip-link" href="#main">Skip to content</a>
<header class="site-header"><div class="header-main container-wide">
  <a class="brand" href="./"><picture>
    <source media="(min-width: 900px)" srcset="assets/brand/wordmark-v31-fade-name-800.png">
    <source media="(min-width: 660px)" srcset="assets/brand/wordmark-small-fade-40px.png">
    <source media="(min-width: 560px)" srcset="assets/brand/wordmark-small-fade-32px.png">
    <img src="assets/brand/wordmark-small-fade-24px.png" width="239" height="30" alt="Aragorn">
  </picture></a>
  <a class="booking" href="{esc_attr(site['booking_url'])}">Book a keynote</a>
</div><nav class="site-nav" aria-label="Main navigation">{nav_markup}</nav></header>
<main id="main">{body}</main>
<footer class="site-footer"><div class="container-wide footer-grid"><div><p class="footer-title">{esc(site['title'])}</p><p>By Aragorn Meulendijks, Future Historian</p></div>{footer_markup}</div>
<div class="container-wide footer-meta"><p>{esc(site['disclaimer'])}</p><p><a href="corrections">Read the corrections record.</a></p></div></footer>
</body>
</html>
'''


def build(root=ROOT, output_dir=None, strict=False):
    """Stage a site in an empty directory and validate the files as published."""
    if output_dir is None:
        with tempfile.TemporaryDirectory(prefix='datacenterphobia-') as tmp:
            return build(root, tmp, strict=strict)
    root, stage = Path(root), Path(output_dir)
    stage.mkdir(parents=True, exist_ok=True)
    if any(stage.iterdir()):
        fail(stage, 1, 'staging folder must be empty')
    data = Data(root)
    copy_static_files(root, stage, ('assets',))
    asset_urls = {}
    for asset in ('site.css', 'site.js'):
        url = f'assets/{asset}'
        path = stage / url
        asset_urls[asset] = f'{url}?v={sha256(path.read_bytes()).hexdigest()[:10]}' if path.is_file() else url
    all_facts, all_sources, quantities = set(), set(), set()
    files, origins = {}, {}
    for page in data.site['pages']:
        path, renderer, emitter = render_page(data, page)
        rendered = site_shell(data, page, emitter.finish(), asset_urls)
        lint = BodyLint(path, emitter, data, rendered)
        lint.finish()
        check_line_lengths(rendered, 'content/site.json', emitter)
        filename = page_filename(page['slug'])
        files[filename], origins[filename] = rendered, lint.where
        all_facts.update(renderer.facts)
        all_sources.update(renderer.sources)
        quantities.update(renderer.quantities)
    for key, fact in data.facts.items():
        if 'value' in fact and key not in quantities:
            fail('content/facts.json', data.key_line('facts.json', key),
                 f'fact {key!r} may have a value and unit only for a bar or ratio or a dots figure')
    copy_static_files(root, stage, (name for name in STATIC_FILES if name != 'assets'))
    for filename, contents in files.items():
        if (stage / filename).exists():
            fail(filename, 1, 'generated page conflicts with a static file')
        (stage / filename).write_text(contents, encoding='utf-8')
    check_references(stage, data.site['base_url'], origins)
    check_site_addresses(root, data.site['base_url'], stage)
    return files, {'facts_unused': sorted(set(data.facts) - all_facts),
                   'sources_unused': sorted(set(data.sources) - all_sources)}


def check_line_lengths(contents, default_path, emitter=None):
    body_offset = contents.index('<main id="main">') + len('<main id="main">') if emitter is not None else -1
    body_end = body_offset + emitter.length if emitter is not None else -1
    offset = 0
    for line in contents.split('\n'):
        try:
            oversized = len(line.encode('utf-8')) > MAX_LINE_BYTES
        except UnicodeError:
            fail(default_path, 1, 'output cannot be encoded as UTF-8')
        if oversized:
            if emitter is not None and offset < body_end and offset + len(line) > body_offset:
                origin = max(offset, body_offset) - body_offset
                fail(*emitter.origin(origin), f'generated line exceeds {MAX_LINE_BYTES} bytes')
            fail(default_path, 1, f'generated line exceeds {MAX_LINE_BYTES} bytes')
        offset += len(line) + 1


CSS_TOKEN = re.compile(r"""\/\*.*?\*/|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|(?<![\w-])url\(\s*(?:"((?:\\.|[^"\\])*)"|'((?:\\.|[^'\\])*)'|((?:\\.|[^\s)\\])*))\s*\)""", re.I | re.S)
CSS_ESCAPE = re.compile(r'\\(?:([0-9a-fA-F]{1,6})\s?|([^\n]))')
TEXT_SUFFIXES = {'.html', '.css', '.js', '.txt', '.xml'}
OLD_HOST = 'compared-to-what.'
URL_TEXT = re.compile(r"""(?:https?://|mailto:)[^\s<>()"']+""", re.I)


def css_links(text, line=1):
    for match in CSS_TOKEN.finditer(text):
        value = next((part for part in match.groups() if part is not None), None)
        if value is not None:
            value = CSS_ESCAPE.sub(lambda m: chr(min(int(m[1], 16), 0x10ffff)) if m[1] else m[2], value)
            yield value, (line + text.count('\n', 0, match.start()), 0), None


def srcset_links(text):
    # A URL can contain commas. A trailing comma or a descriptor ends a candidate.
    while text := text.lstrip(' \t\r\n\f,'):
        url = re.match(r'\S+', text)[0]
        yield url.rstrip(',')
        text = text[len(url):] if url.endswith(',') else text[len(url):].partition(',')[2]


class PublishedHTML(HTMLParser):
    def __init__(self, origin):
        super().__init__()
        self.origin = origin
        self.ids = set()
        self.links = []
        self.scripts = []
        self.visible = []
        self.hidden = set()

    def handle_starttag(self, tag, attrs):
        if tag in ('head', 'script', 'style', 'template'):
            self.hidden.add(tag)
        if tag == 'script':
            self.plain_script = not attrs
        attributes = dict(attrs)
        rel = (attributes.get('rel') or '').strip().casefold() if tag == 'link' else ''
        for name, value in attrs:
            value = value or ''
            if contains_prohibited(value):
                path, line = self.origin(self.getpos())
                fail(path, line, 'prohibited name in published attribute')
            if name == 'id':
                if value in self.ids:
                    fail(*self.origin(self.getpos()), f'duplicate id {value!r}')
                self.ids.add(value)
            if name in ('href', 'src', 'poster'):
                kind = (f'link {rel}' if tag == 'link' else tag) if name == 'href' else None
                self.links.append((value, self.getpos(), kind))
            elif name == 'content' and tag == 'meta' and attributes.get('property') == 'og:image':
                self.links.append((value, self.getpos(), 'og:image'))
            elif name == 'srcset':
                self.links.extend((url, self.getpos(), None) for url in srcset_links(value))
            elif name == 'style':
                self.links.extend(css_links(value, line=self.getpos()[0]))

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)

    def handle_endtag(self, tag):
        self.hidden.discard(tag)
        if tag in BLOCK_TAGS:
            self.visible.append(' ')

    def handle_data(self, data):
        if 'script' in self.hidden and self.plain_script:
            self.scripts.append(data)
        if 'style' in self.hidden:
            self.links.extend(css_links(data, line=self.getpos()[0]))
        if not self.hidden:
            self.visible.append(data)


def check_references(stage, base_url, origins):
    base = urlsplit(base_url)
    base_path = base.path.rstrip('/')
    files = {path.relative_to(stage).as_posix(): path for path in regular_files(stage)}
    ids, references = {}, []
    for name, path in files.items():
        suffix = path.suffix.casefold()
        if suffix not in TEXT_SUFFIXES:
            continue
        text = path.read_text(encoding='utf-8')
        if contains_prohibited(text):
            fail(name, 1, 'prohibited name in published text')
        if OLD_HOST in unquote(html.unescape(text)).casefold():
            fail(name, 1, f'contains the old address {OLD_HOST}')
        origin = origins.get(name, lambda pos: (name, pos[0]))
        if suffix == '.html':
            page = PublishedHTML(origin)
            page.feed(text)
            page.close()
            ids[name] = page.ids
            references.extend((name, url, origin(pos), kind) for url, pos, kind in page.links)
            if name == '404.html':
                check_figure_free(URL_TEXT.sub('', ''.join(page.visible)), name, 'visible text')
        elif suffix == '.css':
            references.extend((name, url, origin(pos), kind) for url, pos, kind in css_links(text))
        elif suffix in ('.txt', '.xml'):
            if name == 'llms.txt':
                check_figure_free(URL_TEXT.sub('', text), name, 'text')
            for match in re.finditer(r'(?<=\]\()[^\s)]+|' + URL_TEXT.pattern, text, re.I):
                url = html.unescape(match[0]) if suffix == '.xml' else match[0]
                references.append((name, url.rstrip('.,;:!?'), (name, text.count('\n', 0, match.start()) + 1), None))
    for name, url, (path, line), kind in references:
        try:
            link = urlsplit(url.strip())
        except ValueError:
            fail(path, line, f'invalid staged reference {url!r}')
        if link.scheme == 'data' and kind == 'link icon' and link.path.casefold().startswith('image/'):
            continue
        if link.scheme == 'mailto' and kind == 'a':
            validate_mailto(url, path, line)
            continue
        if link.scheme and link.scheme not in ('http', 'https'):
            fail(path, line, f'invalid staged reference {url!r}')
        if link.hostname and link.hostname.rstrip('.') != base.hostname.rstrip('.'):
            continue
        if link.scheme == 'http':
            fail(path, line, f'reference {url!r} links to a redirect')
        target = unquote(link.path) or ('/' if link.netloc else '')
        if name == '404.html' and not (link.netloc or link.path.startswith('/')):
            fail(path, line, f'relative reference in 404.html: {url!r}')
        if '\\' in target:
            fail(path, line, f'invalid staged reference {url!r}')
        if target.startswith('/') and base_path:
            if target != base_path and not target.startswith(base_path + '/'):
                fail(path, line, f'reference leaves the site: {url!r}')
            target = target[len(base_path):] or '/'
        parts = [] if target.startswith('/') else name.split('/')[:-1]
        for part in target.split('/'):
            if part == '..':
                if not parts:
                    fail(path, line, f'reference leaves the site: {url!r}')
                parts.pop()
            elif part and part != '.':
                parts.append(part)
        resolved = '/'.join(parts) if target else name
        if target.endswith('/'):
            resolved = '/'.join((*parts, 'index.html'))
        elif target:
            suffix = Path(resolved).suffix.casefold()
            if suffix == '.html' and resolved in ids:
                fail(path, line, f'reference {url!r} links to a redirect')
            if not suffix and resolved not in files:
                resolved += '.html'
                if Path(resolved).name == 'index.html' and resolved in ids:
                    fail(path, line, f'reference {url!r} links to a redirect')
        fragment = unquote(link.fragment)
        if resolved not in files or (fragment and fragment not in ids.get(resolved, ())):
            fail(path, line, f'unresolved internal reference {url!r}')


def check_site_addresses(root, base_url, stage=None):
    """Require every hand-written file to use the site's one address."""
    root = Path(root)
    origin = base_url.rstrip('/')
    base = origin + '/'
    host = urlsplit(base).hostname

    def read(name, folder=root):
        try:
            return (folder / name).read_text(encoding='utf-8')
        except (OSError, UnicodeError) as exc:
            raise BuildError(f'{name}: cannot be read: {exc}') from exc

    texts = {name: read(name, stage or root) for name in ('robots.txt', 'sitemap.xml', 'llms.txt', '404.html')}
    redirect_name = 'redirect/index.html'
    texts[redirect_name] = read(redirect_name)
    if OLD_HOST in unquote(html.unescape(texts[redirect_name])).casefold():
        raise BuildError(f'{redirect_name}: contains the old address {OLD_HOST}')
    for found in re.findall(r'[a-z0-9.-]+\.itsmrmetaverse\.com', texts['robots.txt'], re.I):
        if found.casefold() != host:
            raise BuildError(f'robots.txt: unexpected host {found!r}, expected {host!r}')
    sitemap_lines = [line for line in texts['robots.txt'].splitlines() if line.strip().casefold().startswith('sitemap:')]
    if sitemap_lines != [f'Sitemap: {base}sitemap.xml']:
        raise BuildError(f"robots.txt: must have exactly one sitemap line: 'Sitemap: {base}sitemap.xml'")
    try:
        locs = [(node.text or '').strip() for node in ElementTree.fromstring(texts['sitemap.xml'].encode('utf-8')).iter()
                if node.tag.rsplit('}', 1)[-1] == 'loc']
    except ElementTree.ParseError as exc:
        raise BuildError(f'sitemap.xml: invalid XML: {exc}') from exc
    for loc in locs:
        if not loc.startswith(base):
            raise BuildError(f'sitemap.xml: unexpected address {loc!r}, expected it under {base!r}')
    pages = json.loads(read('content/site.json'))['pages']
    expected = {base + page_path(page['slug']) for page in pages}
    if set(locs) != expected:
        raise BuildError('sitemap.xml: addresses differ from the pages in site.json: ' +
                         ', '.join(sorted(set(locs) ^ expected)))
    if base not in texts['llms.txt']:
        raise BuildError(f'llms.txt: must contain {base!r}')
    page = PublishedHTML(lambda pos: (redirect_name, pos[0]))
    redirect_text = texts[redirect_name]
    if contains_prohibited(redirect_text):
        fail(redirect_name, 1, 'prohibited name in published text')
    page.feed(redirect_text)
    page.close()
    links = {(url, kind) for url, _, kind in page.links}
    addresses = re.findall(r"""https?://[^\s<>"']+""", html.unescape(redirect_text), re.I)
    addresses.extend(url.strip() for url, _, _ in page.links if url.strip().lower().startswith(('http://', 'https://')))
    for address in addresses:
        if address not in (base, origin):
            raise BuildError(f'{redirect_name}: unexpected address {address!r}')
    if (base, 'link canonical') not in links:
        raise BuildError(f'{redirect_name}: must contain a canonical link to {base!r}')
    if (base, 'a') not in links:
        raise BuildError(f'{redirect_name}: must contain a fallback link to {base!r}')
    script = f"location.replace('{origin}' + location.pathname + location.search + location.hash)"
    if not any(text.strip().removesuffix(';') == script for text in page.scripts):
        raise BuildError(f'{redirect_name}: must contain the redirect script for {origin!r}')
    redirect = f'/* {base}:splat 301'
    if read('redirect/_redirects').splitlines() != [redirect]:
        raise BuildError(f'redirect/_redirects: must be exactly one line: {redirect!r}')


def regular_files(path):
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        fail(path, 1, 'missing file or folder')
    if S_ISLNK(mode):
        fail(path, 1, 'symlink is not allowed')
    if S_ISDIR(mode):
        for child in sorted(path.iterdir()):
            yield from regular_files(child)
    elif S_ISREG(mode):
        yield path
    else:
        fail(path, 1, 'expected a regular file')


def copy_static_files(root, stage, names):
    for name in names:
        source = root / name
        for path in regular_files(source):
            in_assets = path != source
            if in_assets != (name == 'assets'):
                fail(name, 1, 'unexpected static file or folder')
            destination = stage / path.relative_to(root)
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, destination)


@contextlib.contextmanager
def build_lock():
    with open(__file__, 'rb') as file:
        try:
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise BuildError('another build is running, nothing was changed') from None
        yield


@build_lock()
def build_dist(strict=False):
    """Build beside dist/ and swap it in only after everything passed."""
    previous = DIST.with_name(DIST.name + '.previous')
    if previous.exists() and not DIST.exists():
        previous.rename(DIST)
    with tempfile.TemporaryDirectory(prefix='datacenterphobia-', dir=DIST.parent) as tmp:
        fresh = Path(tmp) / 'new'
        files, _ = build(ROOT, fresh, strict=strict)
        if previous.exists():
            # Left over from a run that stopped after its swap: dist/ is complete.
            shutil.rmtree(previous)
        try:
            if DIST.exists():
                DIST.rename(previous)
            fresh.rename(DIST)
        except BaseException:
            if previous.exists() and not DIST.exists():
                previous.rename(DIST)
            raise
        if previous.exists():
            shutil.rmtree(previous)
    return list(files)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--lint', action='store_true', help='validate without writing dist/')
    parser.add_argument('--strict', action='store_true', help='accepted for compatibility, all checks always run')
    args = parser.parse_args(argv)
    try:
        if args.lint:
            build(ROOT, strict=args.strict)
            print('Lint passed.')
        else:
            pages = build_dist(strict=args.strict)
            print('Built in dist/: ' + ', '.join((*pages, *STATIC_FILES)))
    except (BuildError, OSError, UnicodeError) as exc:
        print(f'error: {exc}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
