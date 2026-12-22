#!/usr/bin/env python3
"""Build the deployable site into dist/ using only Python's standard library."""
from __future__ import annotations

import argparse
import bisect
import datetime
import html
import json
import math
import posixpath
import re
import shutil
import sys
import tempfile
import xml.etree.ElementTree as ElementTree
from collections import OrderedDict
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

ROOT = Path(__file__).resolve().parent
DIST = ROOT / 'dist'
# Copied byte for byte from the repo root into dist/.
STATIC_FILES = ('assets', 'robots.txt', 'sitemap.xml', 'llms.txt', '404.html')
VOID_HTML = frozenset('area base br col embed hr img input link meta param source track wbr'.split())
VOID_CUSTOM = frozenset('x-fact x-period x-stat x-bar x-ratio x-video x-src x-sources'.split())
KNOWN_CUSTOM = VOID_CUSTOM | frozenset('x-bars x-quote x-result x-results x-timeline x-event x-cycle x-step x-limit x-changelog x-change x-cta x-section x-rhetoric'.split())
HTML_TAGS = frozenset('a article aside b blockquote br caption cite dd details div dl dt em figcaption figure h1 h2 h3 h4 h5 h6 hr i img li ol p section small span strong summary table tbody td tfoot th thead tr ul'.split())
GLOBAL_ATTRS = frozenset('id class title aria-label aria-hidden role data-src data-fact data-nonclaim data-nolint'.split())
HTML_ATTRS = {
    'a': frozenset(('href', 'rel')),
    'img': frozenset(('src', 'alt', 'width', 'height', 'loading')),
    'th': frozenset(('scope', 'colspan', 'rowspan')),
    'td': frozenset(('colspan', 'rowspan')),
}
CUSTOM_ATTRS = {
    'x-fact': {'id', 'variant', 'chip'}, 'x-period': {'fact', 'value'},
    'x-stat': {'fact', 'label', 'note', 'variant', 'label-fact', 'label-period', 'note-fact'},
    'x-bar': {'fact', 'label', 'tone', 'variant', 'label-period'}, 'x-bars': {'title', 'unit', 'scale', 'caption'},
    'x-ratio': {'a', 'b', 'text', 'capitalise'}, 'x-video': {'youtube', 'start', 'title', 'fact'},
    'x-quote': {'cite', 'date', 'kind', 'prefix-cut', 'source', 'fact', 'date-fact'}, 'x-result': {'title', 'stage', 'source', 'year', 'fact', 'title-fact'},
    'x-results': set(), 'x-timeline': set(), 'x-event': {'year', 'title', 'fact', 'title-fact'},
    'x-cycle': {'title', 'caption'}, 'x-step': {'title'}, 'x-limit': {'title'},
    'x-src': {'id', 'year', 'fact'}, 'x-sources': set(), 'x-changelog': set(),
    'x-change': {'date', 'item', 'item-display', 'before', 'now', 'item-fact'}, 'x-cta': set(),
    'x-section': {'id', 'label', 'title', 'ordinal', 'aliases'}, 'x-rhetoric': set(),
}
BLOCK_TAGS = frozenset('article aside blockquote caption dd details div dl dt figcaption figure h1 h2 h3 h4 h5 h6 hr li ol p section summary table tbody td tfoot th thead tr ul'.split())
BLOCK_CUSTOM = KNOWN_CUSTOM - frozenset(('x-fact', 'x-period', 'x-src', 'x-bar', 'x-change', 'x-step', 'x-rhetoric'))
MAX_LINE_BYTES = 12000
SOFT_LINE_BYTES = 1500
IDENTIFIER = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_-]*$')
VIDEO_ID = re.compile(r'^[A-Za-z0-9_-]{11}$')
FORBIDDEN = ' '.join(('speakers', 'academy'))


class BuildError(Exception):
    pass


def fail(path, line, message):
    raise BuildError(f'{path}:{line}: {message}')


def esc(value):
    return html.escape(str(value), quote=True).replace('\r', '&#13;')


def esc_attr(value):
    return esc(value).replace('\n', '&#10;').replace('\t', '&#9;')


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
        if any(part in ('.', '..') for part in decoded_parsed.path.split('/')):
            fail(path, line, f'{name} has an invalid local path')
    except (ValueError, UnicodeError):
        fail(path, line, f'{name} has an invalid URL or hostname')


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


def validate_evidence(key, fact, path, line):
    evidence = fact.get('quote')
    locator = fact.get('evidence_locator')
    if (isinstance(locator, str) and
            'exact supporting passage requires verification' in locator.casefold() and
            fact.get('evidence_status') != 'unverified'):
        fail(path, line, f'fact {key!r} has an unverified evidence locator')
    if fact.get('evidence_type') == 'source-only':
        if evidence is not None or not isinstance(fact.get('evidence_locator'), str) or not fact['evidence_locator'].strip():
            fail(path, line, f'fact {key!r} source-only evidence needs a locator and no invented quotation')
        if fact.get('evidence_status') not in (None, 'unverified'):
            fail(path, line, f'fact {key!r} has an invalid evidence status')
        return
    if not isinstance(evidence, str) or not evidence.strip():
        fail(path, line, f'fact {key!r} missing evidence')
    kind = fact.get('evidence_type')
    if fact.get('evidence_status') not in (None, 'unverified'):
        fail(path, line, f'fact {key!r} has an invalid evidence status')
    if fact.get('evidence_status') == 'unverified':
        if kind is not None:
            fail(path, line, f'fact {key!r} has an unverified evidence type')
        return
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
        text = evidence.strip()
        start, end = text.startswith('[...]'), text.endswith('[...]')
        middle = text.count('[...]') - int(start) - int(end)
        if (not (cuts['start'] or cuts['middle'] or cuts['end']) or start != cuts['start'] or
                end != cuts['end'] or middle != cuts['middle'] or '...' in text.replace('[...]', '') or
                '…' in text or (not end and not re.search(r'[.!?][\"\'”’)]*$', text))):
            fail(path, line, f'fact {key!r} has a missing or malformed excerpt cut marker')
    elif not isinstance(fact.get('evidence_locator'), str) or not fact['evidence_locator'].strip():
        fail(path, line, f'fact {key!r} needs a table or chart locator')


# A sign or a decimal or thousands mark directly before or inside a number belongs to it.
NUMBER_TOKEN = re.compile(r'(?:(?<!\w)[-−+.,]+)?\d+(?:[.,]\d+)*')
NUMBER_WORDS = re.compile(r'\b(?:zero|nobody|one|single|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|noughties|aughts|tens|teens|twenties|thirties|forties|fifties|sixties|seventies|eighties|nineties|hundred|thousand|million|billion|trillion|half|quarter|dozen|twice|double|triple|first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth)\b', re.I)

# Only generated, narrowly bounded spans can use these exceptions.  Values are
# checked again against their component and, for history, the preserved record.
NON_CLAIM_MARKERS = {
    'section-ordinal': ('span', re.compile(r'[1-9][0-9]?\.?')),
    'cycle-step': ('span', re.compile(r'(?:[1-5]|one)')),
    'correction-date': ('span', re.compile(r'\d{4}-\d{2}-\d{2}')),
    'superseded-claim': ('span', None),
    'owner-rhetoric': ('span', None),
}
OWNER_RHETORIC = frozenset(('one sentence', 'one sport', 'One sport', 'one country', 'every one of them',
                            'It represents our only realistic avenue to save our world from the pollution and destruction caused by the first 3 industrial revolutions.',
                            "Just look at the latest paper by Anthropic on what they expect AI's progress in terms of capabilities to be in 2027.",
                            'Superintelligence as early as Summer 2027.',
                            'the one Kennedy answered for space',
                            "within the next ten years. That's my forecast, not a fact yet",
                            'one of the safest', 'forty years', 'another forty years',
                            "Forty years of cures we didn't find and problems we didn't solve.",
                            'one thing', 'every one of these contracts'))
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


def validate_variants(key, fact, path, line):
    variants = fact.get('display_variants', {})
    if not isinstance(variants, dict):
        fail(path, line, f'fact {key!r} display variants must be an object')
    for name, variant in variants.items():
        identifier(name, path, line, 'variant')
        if (not isinstance(variant, dict) or not isinstance(variant.get('display'), str) or
                not variant['display'].strip() or not isinstance(variant.get('basis'), str) or
                not variant['basis'].strip()):
            fail(path, line, f'fact {key!r} variant {name!r} needs display and evidence basis')
        display = variant['display']
        if any(char.isnumeric() and char not in '0123456789' for char in display):
            fail(path, line, f'fact {key!r} variant has an unsupported numeric character')
        if 'value' not in variant:
            # A digit directly after a letter is part of a name, such as AlphaFold2.
            if re.search(r'(?<!\w)\d', display) or NUMBER_WORDS.search(display):
                fail(path, line, f'fact {key!r} variant {name!r} has an unsupported quantity')
            continue
        expected = number(fact.get('value'), path, line, f'fact {key!r} variant canonical value')
        proposed = number(variant['value'], path, line, f'fact {key!r} variant value')
        if not isinstance(fact.get('unit'), str) or not fact['unit'].strip():
            fail(path, line, f'fact {key!r} numeric variant needs a canonical unit')
        digits = variant.get('significant_digits')
        if digits is not None:
            if isinstance(digits, bool) or not isinstance(digits, int) or not 1 <= digits <= 12:
                fail(path, line, f'fact {key!r} variant has invalid significant digits')
            expected = round(expected, digits - 1 - math.floor(math.log10(abs(expected)))) if expected else 0
            if not re.search(r'\b(about|around|approximately)\b', display, re.I):
                fail(path, line, f'fact {key!r} rounded variant must be approximate')
        if not math.isclose(proposed, expected, rel_tol=1e-12, abs_tol=1e-12):
            fail(path, line, f'fact {key!r} variant has an unsupported quantity')
        # The unit goes first, because a unit can contain digits.
        number_text = re.sub(re.escape(fact['unit']), ' ', display, count=1, flags=re.I)
        token = re.compile(r'(?<![\d.])-?\d[\d,]*(?:\.\d+)?')
        values = token.findall(number_text)
        if (len(values) != 1 or re.search(r'\d', token.sub('', number_text)) or
                not math.isclose(float(values[0].replace(',', '')), proposed, rel_tol=1e-12, abs_tol=1e-12)):
            fail(path, line, f'fact {key!r} variant display has an unsupported quantity')
        if variant.get('unit') != fact.get('unit'):
            fail(path, line, f'fact {key!r} variant unit must match the canonical unit')
        if fact.get('unit') and fact['unit'].casefold() not in display.casefold():
            fail(path, line, f'fact {key!r} variant display must include its canonical unit')
        if NUMBER_WORDS.search(number_text):
            fail(path, line, f'fact {key!r} variant display has an unsupported number word')


def normalise_quote(text):
    """Remove differences in typography, not in wording."""
    text = text.translate(str.maketrans('‘’“”', '\'\'""'))
    text = re.sub(r'\s*(?:--|—|–)\s*', ', ', text)
    return ' '.join(text.split())


def whole_words(text):
    return re.compile(r'(?<!\w)' + re.escape(text) + r'(?!\w)')


def quote_error(shown, registered, kind, prefix_cut):
    """Say why the shown words are not a fair rendering of the registered quote."""
    # A registered omission stays visible as one character that shown text cannot match.
    registered = normalise_quote(registered.replace('[...]', '…')).strip('… ')
    pieces = [piece.strip() for piece in normalise_quote(shown).split('…')]
    if kind == 'quotation' and len(pieces) > 1:
        return 'a quotation cannot have an omission'
    end = 0
    for index, piece in enumerate(pieces):
        if not piece:
            return 'quoted text has an empty part'
        for match in whole_words(piece).finditer(registered, end):
            before = registered[:match.start()].replace('… ', '')
            if index and registered[end:match.start()].strip():
                break
            if not index and (prefix_cut or not before or before.endswith(('. ', '? ', '! '))):
                break
        else:
            return f'quoted text does not match the registered quote: {piece!r}'
        end = match.end()
    return None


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
    end: str = ''
    children: list = field(default_factory=list)


@dataclass
class Text:
    value: str
    line: int
    original: bool = True


class TemplateParser(HTMLParser):
    def __init__(self, path):
        super().__init__(convert_charrefs=False)
        self.path = path
        self.root = Node('', {}, 1)
        self.stack = [self.root]

    def checked_node(self, tag, attrs):
        line = self.getpos()[0]
        if tag.startswith('x-') and tag not in KNOWN_CUSTOM:
            fail(self.path, line, f'unknown custom tag <{tag}>')
        if tag not in HTML_TAGS and tag not in KNOWN_CUSTOM:
            fail(self.path, line, f'unknown or unsafe tag <{tag}>')
        if len(dict(attrs)) != len(attrs):
            fail(self.path, line, f'duplicate attribute on <{tag}>')
        allowed = CUSTOM_ATTRS[tag] if tag in KNOWN_CUSTOM else GLOBAL_ATTRS | HTML_ATTRS.get(tag, frozenset())
        for name, value in attrs:
            if name.startswith('on'):
                fail(self.path, line, f'event attribute {name!r} is not allowed')
            if name not in allowed:
                fail(self.path, line, f'unknown {tag} attribute {name!r}')
            if value is None:
                fail(self.path, line, f'{tag} attribute {name!r} requires a value')
            if name == 'data-nonclaim':
                fail(self.path, line, f'nonclaim marker {value!r} may only be emitted by the generator')
            check_atom(value, self.path, line, attribute=True)
            if name in ('href', 'src'):
                validate_url(value, self.path, line, name)
        return Node(tag, dict(attrs), line)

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
        self.stack[-1].children.append(Text(data, self.getpos()[0]))

    def handle_entityref(self, name):
        self.stack[-1].children.append(Text(html.unescape(f'&{name};'), self.getpos()[0], False))

    def handle_charref(self, name):
        self.stack[-1].children.append(Text(html.unescape(f'&#{name};'), self.getpos()[0], False))

    def handle_comment(self, data):
        pass

    def handle_decl(self, decl):
        fail(self.path, self.getpos()[0], 'declarations are not allowed in templates')

    def handle_pi(self, data):
        fail(self.path, self.getpos()[0], 'processing instructions are not allowed in templates')

    def unknown_decl(self, data):
        fail(self.path, self.getpos()[0], 'declarations are not allowed in templates')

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
        self.line_has_content = False
        self.line_bytes = 0
        self.last_char = ''

    def add(self, text, line, original=False):
        if text:
            first_line = text.split('\n', 1)[0]
            trailing_space = self.last_char in (' ', '\t') and text.startswith('<')
            safe_join = trailing_space or (self.last_char == '>' and text[0] in ' \t\r')
            if (safe_join and self.line_bytes + len(first_line.encode('utf-8')) > SOFT_LINE_BYTES):
                if trailing_space:
                    # Replace existing whitespace, preserving both its visual role and source span.
                    start, source_line, source_original, previous = self.spans[-1]
                    trimmed = previous.rstrip(' \t')
                    replacement = trimmed + '\n'
                    self.parts[-1] = replacement
                    self.spans[-1] = (start, source_line, source_original, replacement)
                    self.length += len(replacement) - len(previous)
                    self.line_bytes = 0
                    self.line_has_content = False
                    self.last_char = '\n'
                else:
                    self._append('\n', line, False)
            self._append(text, line, original)

    def _append(self, text, line, original):
        self.parts.append(text)
        self.spans.append((self.length, line, original, text))
        self.length += len(text)
        if '\n' in text:
            self.line_has_content = bool(text.rsplit('\n', 1)[1].strip(' \t\r'))
            self.line_bytes = len(text.rsplit('\n', 1)[1].encode('utf-8'))
        else:
            self.line_bytes += len(text.encode('utf-8'))
            if text.strip(' \t\r'):
                self.line_has_content = True
        self.last_char = text[-1]

    def boundary(self, line):
        if self.line_has_content:
            self.add('\n', line)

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
        history_file = self.root / 'content' / 'correction-history.json'
        self.correction_history = self.read_json('correction-history.json') if history_file.is_file() else {}
        if not isinstance(self.correction_history, dict):
            fail('content/correction-history.json', 1, 'expected a JSON object')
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
            elif isinstance(value, str) and key in ('@context', '@id', 'url', 'sameAs', 'contentUrl', 'thumbnailUrl', 'image', 'logo'):
                validate_url(value, 'content/site.json', 1, f'json_ld {key}')

        check_ld_urls(ld)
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
            if source.get('publication_year_status') not in (None, 'unverified'):
                fail('content/sources.json', line, f'source {key!r} has an invalid publication year status')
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
            if 'value' in fact:
                number(fact['value'], 'content/facts.json', line, f'fact {key!r} value')
            if 'note' in fact and (not isinstance(fact['note'], str) or not fact['note'].strip()):
                fail('content/facts.json', line, f'fact {key!r} note must be a non-empty string')
            validate_evidence(key, fact, 'content/facts.json', line)
            validate_variants(key, fact, 'content/facts.json', line)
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
        for field_name in ('base_url', 'booking_url'):
            validate_url(self.site[field_name], 'content/site.json', 1, field_name, external_only=True)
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
        self.section_count = 0

    def fact(self, key, line):
        if key not in self.data.facts:
            fail(self.path, line, f'unknown fact id {key!r}')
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
        return source

    def chip(self, key, line, inline=False, fact_id=None):
        source = self.source(key, line)
        if not fact_id:
            fail(self.path, line, f'source {key!r} needs an associated fact id')
        fact = self.fact(fact_id, line)
        if fact['source'] != key:
            fail(self.path, line, f'fact {fact_id!r} does not belong to source {key!r}')
        year = source['publication_year'] if source['publication_year'] is not None else 'undated'
        if source.get('publication_year_status') == 'unverified':
            year = f'{year} (unverified)'
        chip_class = 'source-chip source-chip-inline' if inline else 'source-chip'
        name = source.get('short', source['publisher']).strip() if inline else source['publisher']
        visible_label = f'{name} {year}'
        # Uppercasing can expand characters, so size the mobile fallback from the displayed text.
        chip_size = f' style="--source-chip-length:{len(visible_label.upper()) + 1}"' if inline else ''
        return (f'<a class="{chip_class}"{chip_size} data-src="{esc_attr(key)}" data-fact="{esc_attr(fact_id)}" data-proof="citation" href="#src-{esc_attr(key)}" '
                f'aria-describedby="cite-{esc_attr(key)}">'
                f'{esc(visible_label)}</a>')

    def fact_chip(self, fact, line, inline=False):
        fact_id = next(key for key, value in self.data.facts.items() if value is fact)
        chips = [self.chip(fact['source'], line, inline=inline, fact_id=fact_id)]
        for dependency in fact.get('dependencies', []):
            dependent_fact = self.data.facts[dependency]
            if dependent_fact['source'] != fact['source']:
                chips.append(self.chip(dependent_fact['source'], line, inline=inline, fact_id=dependency))
        return ' '.join(chips)

    def fact_text(self, fact_id, text, proof='display', tag='span'):
        fact = self.data.facts[fact_id]
        return (f'<{tag} data-src="{esc_attr(fact["source"])}" data-fact="{esc_attr(fact_id)}" '
                f'data-proof="{esc_attr(proof)}">{esc(text)}</{tag}>')

    def display(self, fact, attrs, line):
        variant = attrs.get('variant')
        if variant is None:
            return fact['display']
        if variant not in fact.get('display_variants', {}):
            fail(self.path, line, f'unsupported fact display variant {variant!r}')
        return fact['display_variants'][variant]['display']

    def period_text(self, fact_id, period, line):
        fact = self.fact(fact_id, line)
        if period not in reference_period_values(fact):
            fail(self.path, line, f'period {period!r} does not match fact {fact_id!r}')
        return self.fact_text(fact_id, period, 'reference-period')

    def label_text(self, fact_id, label, attrs, line):
        period = attrs.get('label-period')
        if period is None:
            return esc(label)
        if not period or label.count(period) != 1:
            fail(self.path, line, 'label period must appear exactly once in the label')
        before, after = label.split(period)
        return esc(before) + self.period_text(fact_id, period, line) + esc(after)

    def shown_text(self, node):
        """The words a reader sees inside a node, without source chips."""
        parts = []
        for child in node.children:
            if isinstance(child, Text):
                parts.append(child.value)
            elif child.tag == 'x-fact':
                fact = self.fact(require(child.attrs, 'id', self.path, child.line), child.line)
                parts.append(self.display(fact, child.attrs, child.line))
            elif child.tag == 'x-period':
                parts.append(require(child.attrs, 'value', self.path, child.line))
            elif child.tag.startswith('x-') and child.tag not in ('x-src', 'x-rhetoric'):
                fail(self.path, child.line, f'<{child.tag}> is not allowed inside x-quote')
            else:
                space = ' ' if child.tag in BLOCK_TAGS or child.tag == 'br' else ''
                parts.append(space + self.shown_text(child) + space)
        return ''.join(parts)

    def check_quote(self, node, fact, cite, kind):
        if not fact.get('quote') or fact.get('evidence_type') not in ('sentence', 'excerpt'):
            fail(self.path, node.line, f'x-quote fact {node.attrs["fact"]!r} needs a registered sentence or excerpt')
        error = quote_error(self.shown_text(node), fact['quote'], kind, node.attrs.get('prefix-cut') == 'yes')
        if error:
            fail(self.path, node.line, error)
        source = self.data.sources[fact['source']]
        names = [normalise_quote(source.get(name, '')).casefold() for name in ('publisher', 'title', 'short', 'author')]
        for part in cite.split(','):
            part = normalise_quote(part).casefold()
            if not part or not any(whole_words(part).search(name) for name in names):
                fail(self.path, node.line, f'x-quote cite {part!r} is not named in source {fact["source"]!r}')

    def render_children(self, node, out):
        for child in node.children:
            self.render(child, out)

    def render(self, node, out):
        if isinstance(node, Text):
            out.add(esc(node.value), node.line, original=node.original)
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
            out.add(f'<{tag}{attributes}>', line)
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
            display = self.display(fact, attrs, line)
            add(f'<span class="inline-fact">{self.fact_text(attrs["id"], display)} {self.fact_chip(fact, line, inline=True)}</span>')
        elif tag == 'x-period':
            add(self.period_text(attr('fact'), attr('value'), line))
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
            add(f'<article class="stat"><p class="stat-value">{self.fact_text(attrs["fact"], self.display(fact, attrs, line))}</p>'
                f'<h3>{label_markup}</h3><p class="stat-note">{note_markup}</p>'
                f'{self.fact_chip(fact, line)}<p class="stat-scope">{self.fact_text(attrs["fact"], fact["scope"], "scope")}</p></article>')
        elif tag == 'x-bars':
            title, unit, scale = attr('title'), attr('unit'), attrs.get('scale') or 'linear'
            if scale not in ('linear', 'log'):
                fail(self.path, line, 'bar scale must be linear or log')
            rows = [c for c in node.children if isinstance(c, Node) and c.tag == 'x-bar']
            if not rows or any(isinstance(c, Node) and c.tag != 'x-bar' or isinstance(c, Text) and c.value.strip() for c in node.children):
                fail(self.path, line, 'x-bars must contain only one or more x-bar rows')
            values = []
            sources = set()
            for row in rows:
                f = self.fact(require(row.attrs, 'fact', self.path, row.line), row.line)
                sources.add(f['source'])
                val = number(f.get('value'), self.path, row.line, 'bar value')
                if f.get('unit') != unit:
                    fail(self.path, row.line, 'bar canonical unit must match chart unit')
                if unit.casefold() not in self.display(f, row.attrs, row.line).casefold():
                    fail(self.path, row.line, 'bar display must include the chart unit')
                if val < 0:
                    fail(self.path, row.line, 'bar values must not be negative')
                values.append(val)
            maximum = max(values)
            caption = attrs.get('caption') or ''
            scale_text = 'Logarithmic scale (log10 of 1 + value).' if scale == 'log' else 'Linear scale, starting at zero.'
            unit_markup = f'<span data-proof="unit">{esc(unit)}</span>' if unit in CHART_UNIT_LABELS else esc(unit)
            add(f'<figure class="chart"><figcaption><h3>{esc(title)}</h3>'
                f'<p>{esc(caption)} <span data-proof="algorithm">{esc(scale_text)}</span> Unit: {unit_markup}.</p></figcaption>'
                '<table class="bars-table"><thead><tr><th scope="col">Comparison</th><th scope="col">Value and source</th></tr></thead><tbody>')
            for row, value in zip(rows, values):
                f = self.fact(row.attrs['fact'], row.line)
                label = require(row.attrs, 'label', self.path, row.line)
                label_markup = self.label_text(row.attrs['fact'], label, row.attrs, row.line)
                tone = row.attrs.get('tone') or 'muted'
                if tone not in ('gold', 'muted', 'accent'):
                    fail(self.path, row.line, f'unknown bar tone {tone!r}')
                width = bar_width(value, maximum, scale)
                minimum_class = ' bar-linear-positive' if scale == 'linear' and value > 0 else ''
                # A shared source does not mean every row has the same scope.
                scope = (f'<p class="stat-scope">{self.fact_text(row.attrs["fact"], f["scope"], "scope")}</p>'
                         if len(sources) == 1 else '')
                out.boundary(row.line)
                out.add(f'<tr><th scope="row">{label_markup}</th><td><div class="bar-track" aria-hidden="true">'
                        f'<span class="bar-fill bar-{esc_attr(tone)}{minimum_class}" style="width:{width:.6f}%"></span></div>'
                        f'<span class="bar-value">{self.fact_text(row.attrs["fact"], self.display(f, row.attrs, row.line))}</span> {self.fact_chip(f, row.line)}{scope}</td></tr>', row.line)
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
            capitalise = attrs.get('capitalise', 'no')
            if capitalise not in ('yes', 'no'):
                fail(self.path, line, 'ratio capitalise must be yes or no')
            prefix = 'About' if capitalise == 'yes' else 'about'
            suffix = f' {esc(attrs.get("text"))}' if attrs.get('text') else ''
            periods = (f' (Source periods: {self.period_text(attrs["a"], str(a["year"]), line)}'
                       f' and {self.period_text(attrs["b"], str(b["year"]), line)}.)')
            add(f'<p class="ratio"><strong data-src="{esc_attr(a["source"])}" data-fact="{esc_attr(attrs["a"])}" data-fact-b="{esc_attr(attrs["b"])}" data-proof="ratio">{prefix} {format_ratio(result)} times:</strong>{suffix}{periods} '
                f'{self.fact_chip(a, line, inline=True)} {self.fact_chip(b, line, inline=True)}</p>')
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
                video_chip = self.fact_chip(video_fact, line, inline=True)
            else:
                title_markup = esc(title)
                video_chip = ''
            add(f'<div class="video"><a class="video-poster" href="{esc_attr(url)}" '
                f'data-youtube="{esc_attr(video)}" data-start="{esc_attr(start)}" aria-label="Play: {esc_attr(title)}">'
                f'<img src="https://i.ytimg.com/vi/{esc_attr(video)}/hqdefault.jpg" alt="" loading="lazy">'
                f'<span class="video-play" aria-hidden="true">▶</span><span class="video-title">{title_markup}</span></a>{video_chip}</div>')
        elif tag == 'x-quote':
            cite, date = attr('cite'), attr('date')
            source, quote_fact_id, date_fact_id = attr('source'), attr('fact'), attr('date-fact')
            quote_fact = self.fact(quote_fact_id, line)
            date_fact = self.fact(date_fact_id, line)
            if quote_fact['source'] != source or date_fact['source'] != source or date_fact['display'] != date:
                fail(self.path, line, 'quotation source and date must match their registered facts')
            kind = attrs.get('kind', 'quotation')
            if kind not in ('quotation', 'excerpt') or attrs.get('prefix-cut', 'no') not in ('yes', 'no'):
                fail(self.path, line, 'x-quote has an invalid quotation kind or prefix cut')
            if attrs.get('prefix-cut') == 'yes' and kind != 'excerpt':
                fail(self.path, line, 'only an excerpt can have a prefix cut')
            self.check_quote(node, quote_fact, cite, kind)
            marker = '<span aria-label="Omitted beginning">[...]</span> ' if attrs.get('prefix-cut') == 'yes' else ''
            label = 'Excerpt' if kind == 'excerpt' else 'Quotation'
            wrap(f'<blockquote class="pull-quote"><div>{marker}',
                 f'</div><footer><span>{label}</span> <cite>{esc(cite)}</cite> '
                 f'{self.fact_text(date_fact_id, date)} {self.chip(source, line, fact_id=quote_fact_id)}</footer></blockquote>')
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
                title_markup = self.fact_text(attrs['title-fact'], title)
            else:
                title_markup = esc(title)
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
                title_markup = self.fact_text(attrs['title-fact'], title)
            else:
                title_markup = esc(title)
            wrap(f'<li class="timeline-event"><p class="timeline-year">{self.fact_text(event_fact_id, year)} '
                 f'{self.fact_chip(event_fact, line, inline=True)}</p><h3>{title_markup}</h3><div>', '</div></li>')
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
                out.boundary(step.line)
                out.add(f'<li class="cycle-step"><div class="cycle-step-heading">'
                        f'<span class="cycle-number" data-nonclaim="cycle-step" aria-hidden="true">{index}</span>'
                        f'<h4>{esc(step_title)}</h4></div><div class="cycle-body">', step.line)
                self.render_children(step, out)
                out.add('</div><span class="cycle-arrow" aria-hidden="true"></span></li>', step.line)
            add('</ol><span class="cycle-return" aria-hidden="true"></span></div>'
                '<p class="cycle-return-note">Then the cycle starts again at step <span class="cycle-return-number" data-nonclaim="cycle-step">one</span>.</p>')
            if attrs.get('caption'):
                add(f'<figcaption>{esc(attrs["caption"])}</figcaption>')
            add('</figure>')
        elif tag == 'x-step':
            fail(self.path, line, 'x-step must be inside x-cycle')
        elif tag == 'x-limit':
            wrap(f'<aside class="limit"><h3>{esc(attr("title"))}</h3><div>', '</div></aside>')
        elif tag == 'x-src':
            source_id = attr('id')
            self.source(source_id, line)
            add(self.chip(source_id, line, inline=True, fact_id=attr('fact')))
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
                date, item, before = (require(row.attrs, key, self.path, row.line)
                                      for key in ('date', 'item', 'before'))
                display_item = row.attrs.get('item-display', item)
                if display_item != item:
                    british_item = item.replace('data centers', 'data centres').replace('Data centers', 'Data centres').replace('Data-center', 'Data-centre')
                    if display_item != british_item:
                        fail(self.path, row.line, 'correction item display must preserve the historical item apart from spelling')
                if row.attrs.get('item-fact'):
                    item_fact = self.fact(row.attrs['item-fact'], row.line)
                    if item_fact['display'] != display_item:
                        fail(self.path, row.line, 'correction item must match its registered fact display')
                    item_markup = (self.fact_text(row.attrs['item-fact'], display_item) + ' ' +
                                   self.fact_chip(item_fact, row.line, inline=True))
                else:
                    item_markup = esc(display_item)
                has_body = any(not isinstance(child, Text) or child.value.strip() for child in row.children)
                if has_body == ('now' in row.attrs):
                    fail(self.path, row.line, 'x-change needs either a now attribute or independently rendered Now content')
                if re.fullmatch(r'\d{4}-\d{2}-\d{2}', date):
                    try:
                        datetime.date.fromisoformat(date)
                    except ValueError:
                        fail(self.path, row.line, 'invalid correction date')
                    date_markup = f'<span class="correction-date" data-nonclaim="correction-date">{esc(date)}</span>'
                else:
                    date_markup = esc(date)
                slug = Path(self.path).stem
                record = {'date': date, 'item': item, 'before': before}
                history = self.data.correction_history.get(slug, [])
                if record in history:
                    before_markup = f'<span class="correction-before" data-nonclaim="superseded-claim">{esc(before)}</span>'
                else:
                    before_markup = esc(before)
                out.boundary(row.line)
                out.add(f'<tr><td data-label="Date">{date_markup}</td><td data-label="Item">{item_markup}</td>'
                        f'<td data-label="Before">{before_markup}</td><td data-label="Now">', row.line)
                if has_body:
                    self.render_children(row, out)
                else:
                    out.add(esc(row.attrs['now']), row.line)
                out.add('</td></tr>', row.line)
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
            self.section_count += 1
            ordinal = attrs.get('ordinal')
            if ordinal is not None and ordinal != 'yes':
                fail(self.path, line, 'section ordinal must be generated, not supplied as a value')
            if ordinal == 'yes' and self.section_count > 99:
                fail(self.path, line, 'section ordinal exceeds the supported range')
            prefix = (f'<span class="section-ordinal" data-nonclaim="section-ordinal">{self.section_count}</span> '
                      if ordinal == 'yes' else '')
            label = attr('label')
            # This exact label uses "first" for priority, not a measured ordinal.
            label_markup = ('Context <span data-nonclaim="owner-rhetoric">first</span>'
                            if label == 'Context first' else esc(label))
            wrap(f'<section class="section" id="{esc_attr(sec_id)}">{aliases}<div class="container"><p class="eyebrow">{label_markup}</p><h2>{prefix}{esc(attr("title"))}</h2>', '</div></section>')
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
            year = source['publication_year']
            # A registry date may describe an update or a reference period instead.
            date = (source['date'] if year is not None and
                    re.fullmatch(rf'{year}(?:-\d{{2}}(?:-\d{{2}})?)?', source['date'])
                    else str(year) if year is not None else 'undated')
            if source.get('publication_year_status') == 'unverified':
                date += ' (unverified)'
            supporting_link = (f' <a href="{esc_attr(source["supporting_url"])}">Author-uploaded copy</a>.'
                               if source.get('supporting_url') else '')
            quotes_original = (' This is a report of the original source.'
                               if str(source.get('kind')).startswith('secondary') else '')
            result.append(f'<li id="src-{esc_attr(source_id)}"><p id="cite-{esc_attr(source_id)}"><strong>{self.fact_text(first_id, source["publisher"], "publisher")}</strong>. '
                          f'<a href="{esc_attr(source["url"])}">{self.fact_text(first_id, source["title"], "source-title")}</a>. '
                          f'{self.fact_text(first_id, date, "publication-date")}.{supporting_link}{quotes_original}</p>')
            if facts:
                result.append('<ul class="source-facts">')
                for fid, fact in facts:
                    scope = (f'{self.fact_text(fid, fact["scope"], "scope")}'
                             f'<p>{self.fact_text(fid, period_label(fact), "period")}</p>')
                    note = f'<p>{self.fact_text(fid, note_label(fact), "note")}</p>' if 'note' in fact else ''
                    if fact.get('evidence_status') == 'unverified' or fact['evidence_type'] == 'source-only':
                        result.append(f'<li data-fact="{esc_attr(fid)}">{scope}{note}</li>')
                        continue
                    kind = fact['evidence_type']
                    labels = {'sentence': 'Show the exact sentence', 'excerpt': 'Show the source excerpt',
                              'table-data': 'Show the table data', 'chart-data': 'Show the chart data'}
                    label = 'Show the timeline data' if kind == 'table-data' and fact.get('evidence_format') == 'timeline' else labels[kind]
                    locator = (f'<p>{self.fact_text(fid, fact["evidence_locator"], "locator")}</p>' if fact.get('evidence_locator') else '')
                    quote_attr = (' data-source-evidence="true"'
                                  if kind in ('sentence', 'excerpt') and any(char in fact['quote'] for char in '—–')
                                  else '')
                    result.append(f'<li data-fact="{esc_attr(fid)}">{scope}<details><summary>{esc(label)}</summary>{locator}<p{quote_attr}>{self.fact_text(fid, fact["quote"], "evidence")}</p>{note}</details></li>')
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
    renderer.section_count = 0
    output = Emitter()
    renderer.render_children(tree, output)
    return path, renderer, output


class BodyLint(HTMLParser):
    """Audit the full document without letting annotations cover siblings."""
    def __init__(self, path, emitter, data, rendered):
        super().__init__(convert_charrefs=True)
        self.path, self.emitter, self.data, self.rendered = path, emitter, data, rendered
        self.body_offset = rendered.index(emitter.finish())
        self.starts = [0] + [m.end() for m in re.finditer('\n', rendered)]
        self.root = {'tag': '', 'attrs': {}, 'children': [], 'where': (path, 1)}
        self.stack = [self.root]
        self.warnings = []
        self.claims = []
        self.errors = []

    def where(self):
        line, col = self.getpos()
        absolute = self.starts[line - 1] + col
        offset = absolute - self.body_offset
        return (self.path, self.emitter.origin(offset)) if 0 <= offset < self.emitter.length else ('content/site.json', 1)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        path, line = self.where()
        if 'data-src' in attrs and attrs['data-src'] not in self.data.sources:
            fail(path, line, f'unknown source id {attrs["data-src"]!r}')
        if 'data-src' in attrs and 'data-fact' not in attrs:
            fail(path, line, f'source {attrs["data-src"]!r} has no associated fact')
        if 'data-fact' in attrs and attrs['data-fact'] not in self.data.facts:
            fail(path, line, f'unknown fact id {attrs["data-fact"]!r}')
        if 'data-src' in attrs and 'data-fact' in attrs:
            if self.data.facts[attrs['data-fact']]['source'] != attrs['data-src']:
                fail(path, line, 'data-src does not match data-fact')
        if 'data-nolint' in attrs:
            reason = attrs['data-nolint']
            if not reason or not reason.strip():
                fail(path, line, 'data-nolint requires a reason')
            self.warnings.append(f'{path}:{line}: data-nolint does not exempt factual numbers: {reason.strip()}')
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
        self.stack[-1]['children'].append((data, self.where()))

    def authorised_leaf(self, node, parents):
        tag, attrs, children = node['tag'], node['attrs'], node['children']
        path, line = node['where']
        if any(isinstance(child, dict) for child in children):
            if 'data-nonclaim' in attrs or 'data-proof' in attrs:
                fail(path, line, 'nonclaim and generated proof must contain text only')
            return False
        value = ''.join(child[0] for child in children)
        marker = attrs.get('data-nonclaim')
        if marker is not None:
            rule = NON_CLAIM_MARKERS.get(marker)
            classes = attrs.get('class', '').split()
            valid = bool(rule and tag == rule[0])
            if valid and marker == 'cycle-step':
                valid = (('cycle-number' in classes and re.fullmatch(r'[1-5]', value)) or
                         ('cycle-return-number' in classes and value == 'one'))
            elif valid and marker == 'section-ordinal':
                valid = 'section-ordinal' in classes and bool(rule[1].fullmatch(value)) and bool(parents and parents[-1]['tag'] == 'h2')
            elif valid and marker == 'correction-date':
                valid = ('correction-date' in classes and bool(rule[1].fullmatch(value)) and
                         bool(parents and parents[-1]['attrs'].get('data-label') == 'Date'))
            elif valid and marker == 'superseded-claim':
                history = self.data.correction_history.get(Path(self.path).stem, [])
                valid = ('correction-before' in classes and bool(parents and parents[-1]['attrs'].get('data-label') == 'Before') and
                         any(isinstance(record, dict) and record.get('before') == value for record in history))
            elif valid and marker == 'owner-rhetoric':
                valid = value in OWNER_RHETORIC
                if not valid and value == 'first' and parents:
                    parent = parents[-1]
                    siblings = parent['children']
                    valid = (parent['tag'] == 'p' and parent['attrs'].get('class') == 'eyebrow' and
                             len(siblings) == 2 and isinstance(siblings[0], tuple) and
                             siblings[0][0] == 'Context ' and siblings[1] is node)
            if not valid:
                fail(path, line, f'invalid nonclaim marker {marker!r}')
            return True
        proof = attrs.get('data-proof')
        if proof == 'algorithm':
            if tag != 'span' or value not in ('Linear scale, starting at zero.', 'Logarithmic scale (log10 of 1 + value).'):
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
        variants = [item['display'] for item in fact.get('display_variants', {}).values()]
        year = source['publication_year']
        date = (source['date'] if year is not None and re.fullmatch(rf'{year}(?:-\d{{2}}(?:-\d{{2}})?)?', source['date'])
                else str(year) if year is not None else 'undated')
        if source.get('publication_year_status') == 'unverified':
            date += ' (unverified)'
        citation_year = str(year) if year is not None else 'undated'
        if source.get('publication_year_status') == 'unverified':
            citation_year += ' (unverified)'
        citation_name = source.get('short', source['publisher']).strip() if 'source-chip-inline' in attrs.get('class', '').split() else source['publisher']
        expected = {
            None: [fact['display'], *variants], 'display': [fact['display'], *variants],
            'scope': [fact['scope']], 'evidence': [fact.get('quote')],
            'locator': [fact.get('evidence_locator')], 'publisher': [source['publisher']],
            'source-title': [source['title']], 'publication-date': [date],
            'period': [period_label(fact)], 'note': [note_label(fact)] if 'note' in fact else [],
            'reference-period': list(reference_period_values(fact)),
            'citation': [f'{citation_name} {citation_year}'],
        }
        if proof == 'ratio':
            other = attrs.get('data-fact-b')
            if other not in self.data.facts:
                fail(path, line, 'ratio needs a second registered fact')
            a, b = fact.get('value'), self.data.facts[other].get('value')
            if not isinstance(a, (int, float)) or not isinstance(b, (int, float)) or b <= 0:
                fail(path, line, 'ratio needs valid fact values')
            valid = value in (f'about {format_ratio(a / b)} times:', f'About {format_ratio(a / b)} times:')
            self.claims.append({'claim': value, 'facts': [fact_id, other],
                                'sources': [source_id, self.data.facts[other]['source']]})
        else:
            valid = proof in expected and value in expected[proof]
            if proof == 'citation':
                valid = valid and tag == 'a' and attrs.get('href') == '#src-' + source_id
            if proof in (None, 'display', 'reference-period'):
                self.claims.append({'claim': value, 'facts': [fact_id], 'sources': [source_id]})
        if not valid:
            fail(path, line, f'fact {fact_id!r} does not support this exact {proof or "claim"} text')
        return True

    def finish(self, collect_errors=False):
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
                if match is None:
                    continue
                # Adjacent sourced fragments cannot combine into a new sourced number.
                owners = {owner for _, owner in offsets[match.start():match.end()]}
                if len(owners) == 1 and None not in owners:
                    continue
                candidates.append((match.start(), match.end()))
            candidates += [(i, i + 1) for i, c in enumerate(text)
                           if c.isnumeric() and not c.isdecimal() and not offsets[i][1]]
            if candidates:
                if collect_errors:
                    for start, end in sorted(set(candidates)):
                        path, line = offsets[start][0]
                        self.errors.append({'path': path, 'line': line, 'match': text[start:end],
                                            'context': text.strip()})
                else:
                    start, _ = min(candidates)
                    path, line = offsets[start][0]
                    fail(path, line, f'untagged number: {text.strip()!r}')
            pieces.clear()

        def visit(node, parents):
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
            try:
                authorised = self.authorised_leaf(node, parents)
            except BuildError as exc:
                if not collect_errors:
                    raise
                path, line = node['where']
                self.errors.append({'path': path, 'line': line, 'match': '', 'context': str(exc)})
                authorised = False
            for child in node['children']:
                if isinstance(child, dict):
                    visit(child, parents + [node])
                else:
                    pieces.append((child[0], child[1], id(node) if authorised else None))
            if is_block:
                flush()
        visit(self.root, [])
        flush()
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
        validate_url(item['href'], 'content/site.json', 1, 'nav href')
        current = ' aria-current="page"' if item['href'] == page_filename(page['slug']) else ''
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
  <meta name="description" content="{esc_attr(page.get('description') or site['description'])}">
  <link rel="canonical" href="{esc_attr(canonical)}">
  <meta name="theme-color" content="#04060A">
  <meta property="og:type" content="website">
  <meta property="og:site_name" content="{esc_attr(site['title'])}">
  <meta property="og:title" content="{esc_attr(title)}">
  <meta property="og:description" content="{esc_attr(page.get('description') or site['description'])}">
  <meta property="og:url" content="{esc_attr(canonical)}">
  <link rel="icon" href="{esc_attr(icon)}" type="image/svg+xml">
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
  <a class="booking" href="{esc_attr(site['booking_url'])}">Book a keynote</a>
</div><nav class="site-nav" aria-label="Main navigation">{nav_markup}</nav></header>
<main id="main">{body}</main>
<footer class="site-footer"><div class="container-wide footer-grid"><div><p class="footer-title">{esc(site['title'])}</p><p>By Aragorn Meulendijks, Future Historian</p></div>{footer_markup}</div>
<div class="container-wide footer-meta"><p>{esc(site['disclaimer'])}</p><p><a href="corrections.html">Read the corrections record.</a></p></div></footer>
</body>
</html>
'''


def compact_report_json(value):
    """Keep JSON tokens intact and break only between complete members or items."""
    if isinstance(value, dict):
        return '{' + ',\n '.join(json.dumps(key, ensure_ascii=False) + ': ' + compact_report_json(item)
                                for key, item in value.items()) + '}'
    if isinstance(value, list):
        return '[' + ',\n '.join(compact_report_json(item) for item in value) + ']'
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(',', ':'))


def build(root=ROOT, output_dir=None, strict=False, report_only=False):
    if report_only and strict:
        raise BuildError('report-only is diagnostic and cannot be combined with strict acceptance')
    root = Path(root)
    output_dir = Path(output_dir) if output_dir is not None else root
    data = Data(root)
    output_dir.mkdir(parents=True, exist_ok=True)
    report = {'facts_used_per_page': {}, 'claim_fact_sources_per_page': {}, 'lint_errors_per_page': {},
              'facts_unused': [], 'sources_unused': [],
              'evidence_unverified': [], 'evidence_unverified_unused': [],
              'publication_year_unverified': [], 'publication_year_unverified_unused': []}
    all_facts, all_sources = set(), set()
    files = {}
    audits = {}
    warnings = []
    for page in data.site['pages']:
        path, renderer, emitter = render_page(data, page)
        rendered = site_shell(data, page, emitter.finish())
        text_parser = ShellDashLint(path)
        text_parser.feed(rendered)
        lint = BodyLint(path, emitter, data, rendered)
        warnings.extend(lint.finish(collect_errors=report_only))
        check_line_lengths(rendered, 'content/site.json', path, emitter)
        if FORBIDDEN in html.unescape(rendered).casefold():
            fail(path, 1, 'prohibited name in generated output')
        text_check = VisibleText()
        text_check.feed(rendered)
        if contains_prohibited(''.join(text_check.parts)):
            fail(path, 1, 'prohibited name in generated output')
        filename = page_filename(page['slug'])
        files[filename] = rendered
        audit = AnchorAudit(path, emitter, rendered)
        audit.feed(rendered)
        audit.close()
        audits[filename] = audit
        report['facts_used_per_page'][page['slug']] = list(renderer.facts)
        report['claim_fact_sources_per_page'][page['slug']] = lint.claims
        report['lint_errors_per_page'][page['slug']] = lint.errors
        all_facts.update(renderer.facts)
        all_sources.update(renderer.sources)
    check_anchors(audits, data.site['base_url'])
    report['facts_unused'] = sorted(set(data.facts) - all_facts)
    report['sources_unused'] = sorted(set(data.sources) - all_sources)
    report['evidence_unverified'] = sorted(key for key in all_facts if data.facts[key].get('evidence_status') == 'unverified')
    report['evidence_unverified_unused'] = sorted(key for key in set(data.facts) - all_facts
                                                  if data.facts[key].get('evidence_status') == 'unverified')
    report['publication_year_unverified'] = sorted(key for key in all_sources
        if data.sources[key].get('publication_year_status') == 'unverified')
    report['publication_year_unverified_unused'] = sorted(key for key in set(data.sources) - all_sources
        if data.sources[key].get('publication_year_status') == 'unverified')
    report['publication_year_unverified_details'] = {
        key: {'publication_year': data.sources[key]['publication_year'],
              'status': 'unverified', 'note': data.sources[key].get('publication_year_note', '')}
        for key in report['publication_year_unverified'] + report['publication_year_unverified_unused']
    }
    if report['evidence_unverified']:
        warnings.append('EVIDENCE NOT VERIFIED: ' + ', '.join(report['evidence_unverified']))
    if report['evidence_unverified_unused']:
        warnings.append('UNUSED EVIDENCE NOT VERIFIED: ' + ', '.join(report['evidence_unverified_unused']))
    if report['publication_year_unverified']:
        warnings.append('PUBLICATION YEAR NOT VERIFIED: ' + ', '.join(report['publication_year_unverified']))
    sample_facts = sorted(fid for fid, fact in data.facts.items() if fact.get('sample') is True)
    if sample_facts:
        warnings.append('SAMPLE FACTS (replace before publishing): ' + ', '.join(sample_facts))
    report['sample_facts'] = sample_facts
    for warning in warnings:
        print(f'warning: {warning}', file=sys.stderr)
    if strict and sample_facts:
        raise BuildError('strict lint failed: sample facts remain')
    if strict and report['publication_year_unverified']:
        raise BuildError('strict lint failed: unverified publication year for used sources: ' +
                         ', '.join(report['publication_year_unverified']))
    if strict and report['evidence_unverified']:
        raise BuildError('strict lint failed: unverified evidence for used facts: ' +
                         ', '.join(report['evidence_unverified']))
    files['build-report.json'] = compact_report_json(report) + '\n'
    check_line_lengths(files['build-report.json'], 'build-report.json')
    written = {'build-report.json': files['build-report.json']} if report_only else files
    for filename, contents in written.items():
        (output_dir / filename).write_text(contents, encoding='utf-8')
    return written, report


def check_line_lengths(contents, default_path, body_path=None, emitter=None):
    body_offset = contents.index(emitter.finish()) if emitter is not None else -1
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
                fail(body_path, emitter.origin(origin), f'generated line exceeds {MAX_LINE_BYTES} bytes')
            fail(default_path, 1, f'generated line exceeds {MAX_LINE_BYTES} bytes')
        offset += len(line) + 1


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
        self.source_evidence = False

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        for _, value in attrs:
            if value and ('—' in value or '–' in value):
                fail(self.path, self.getpos()[0], 'dash is not permitted in generated text')
        if tag in ('script', 'style'):
            self.skip += 1
        if tag == 'p' and attributes.get('data-source-evidence') == 'true':
            self.source_evidence = True

    def handle_endtag(self, tag):
        if tag in ('script', 'style') and self.skip:
            self.skip -= 1
        if tag == 'p' and self.source_evidence:
            self.source_evidence = False

    def handle_data(self, data):
        if not self.skip and not self.source_evidence and ('—' in data or '–' in data):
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
        if tag == 'a' and href:
            self.links.append((href, path, line))

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)


def check_anchors(audits, base_url):
    base = urlsplit(base_url)
    base_path = base.path.rstrip('/')
    for filename, audit in audits.items():
        for href, path, line in audit.links:
            link = urlsplit(href)
            if link.netloc and (link.hostname.lower(), link.port or 443) != (base.hostname.lower(), base.port or 443):
                continue
            # An absolute address without a path means the root, not the current page.
            target = unquote(link.path) or ('/' if link.netloc else '')
            if not link.fragment and not target.endswith(('.html', '/')):
                continue
            if target.startswith('/') and base_path:
                if target != base_path and not target.startswith(base_path + '/'):
                    fail(path, line, f'unresolved internal path {href!r}')
                target = target[len(base_path):]
                if not target:
                    target = '/'
            if not target:
                target = filename
            elif target.endswith('/'):
                target = posixpath.normpath(target.lstrip('/') + 'index.html')
            else:
                target = posixpath.normpath(target.lstrip('/'))
            fragment = unquote(link.fragment)
            if target not in audits or (fragment and fragment not in audits[target].ids):
                fail(path, line, f'unresolved internal anchor {href!r}')


def check_site_addresses(root, base_url):
    """Require every hand-written file to use the site's one address."""
    root = Path(root)
    base = base_url.rstrip('/') + '/'
    host = urlsplit(base).hostname

    def read(name):
        try:
            return (root / name).read_text(encoding='utf-8')
        except (OSError, UnicodeError) as exc:
            raise BuildError(f'{name}: cannot be read: {exc}') from exc

    texts = {name: read(name) for name in ('robots.txt', 'sitemap.xml', 'llms.txt', 'CNAME', '404.html')}
    for name, text in texts.items():
        if 'compared-to-what.' in text.casefold():
            raise BuildError(f'{name}: contains the old address compared-to-what.')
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
    expected = {base if page['slug'] == 'index' else base + page_filename(page['slug']) for page in pages}
    if set(locs) != expected:
        raise BuildError('sitemap.xml: addresses differ from the pages in site.json: ' +
                         ', '.join(sorted(set(locs) ^ expected)))
    if texts['CNAME'].strip() != host:
        raise BuildError(f'CNAME: must contain exactly {host!r}')
    if base not in texts['llms.txt']:
        raise BuildError(f'llms.txt: must contain {base!r}')
    redirect = f'/* {base}:splat 301'
    if read('redirect/_redirects').splitlines() != [redirect]:
        raise BuildError(f'redirect/_redirects: must be exactly one line: {redirect!r}')


def copy_static_files(root, output_dir):
    for name in STATIC_FILES:
        source = Path(root) / name
        if name == 'assets' and source.is_dir():
            shutil.copytree(source, Path(output_dir) / name)
        elif name != 'assets' and source.is_file():
            shutil.copyfile(source, Path(output_dir) / name)
        else:
            raise BuildError(f'{name}: missing static file or folder')


def site_base_url(root):
    return json.loads((Path(root) / 'content/site.json').read_text(encoding='utf-8'))['base_url']


def build_dist(strict=False):
    """Build beside dist/ and swap it in only after everything passed."""
    previous = DIST.with_name(DIST.name + '.previous')
    if previous.exists() and not DIST.exists():
        previous.rename(DIST)
    with tempfile.TemporaryDirectory(prefix='datacenterphobia-', dir=DIST.parent) as tmp:
        fresh, report = Path(tmp) / 'new', Path(tmp) / 'build-report.json'
        files, _ = build(ROOT, fresh, strict=strict)
        check_site_addresses(ROOT, site_base_url(ROOT))
        copy_static_files(ROOT, fresh)
        # The report is a diagnostic file and must not be public.
        (fresh / 'build-report.json').replace(report)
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
        report.replace(ROOT / 'build-report.json')
        if previous.exists():
            shutil.rmtree(previous)
    return [name for name in files if name != 'build-report.json']


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--lint', action='store_true', help='validate without writing dist/')
    mode.add_argument('--report-only', action='store_true', help='write build-report.json without generating HTML')
    parser.add_argument('--strict', action='store_true', help='reject sample facts and used facts with unverified evidence')
    args = parser.parse_args(argv)
    try:
        if args.report_only:
            _, report = build(ROOT, ROOT, strict=args.strict, report_only=True)
            print('Diagnostic report written; no HTML generated.')
            if (any(report['lint_errors_per_page'].values()) or report['evidence_unverified'] or
                    report['publication_year_unverified'] or report['sample_facts']):
                print('error: diagnostic report contains unresolved acceptance blockers', file=sys.stderr)
                return 1
        elif args.lint:
            with tempfile.TemporaryDirectory(prefix='datacenterphobia-') as tmp:
                build(ROOT, tmp, strict=args.strict)
            check_site_addresses(ROOT, site_base_url(ROOT))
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
