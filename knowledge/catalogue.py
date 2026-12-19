"""Reviewed document catalogue with explicit scope and a verified manifest.

No network, provider, user authentication, answer generation or live publication.
Trusted callers supply current scope, date and manifest digest. Never expose the
trusted scope or clock as client-controlled parameters in a future integration.
"""
from __future__ import annotations

from bisect import bisect_right
from collections import Counter
from dataclasses import dataclass, replace
from itertools import accumulate
from functools import cached_property
from datetime import date, timedelta
from hashlib import sha256
import json
from math import log1p, sqrt
from pathlib import Path
import re
import unicodedata
from types import MappingProxyType

ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,95}\Z')
HEX = re.compile(r'[0-9a-f]{64}\Z')
FILE = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,95}\.md\Z')
LABEL_COMPONENT = r'(?:[A-Z]*[0-9]+[A-Z]*|[IVXLCDM]+|[A-Z])'
CLAUSE_LABEL = rf'(?:[A-Z0-9]+\.[0-9]+|{LABEL_COMPONENT})(?:[.-]{LABEL_COMPONENT})*'
REFERENCE_TOKEN = (
    r'[\w§][^\s()\[\]{}<>,;:!?"“”‘’]*(?::[^\s()\[\]{}<>,;:!?"“”‘’]+)*'
    r'(?:\([^\n)]*(?:\)|$)|[ \t]+\((?!as[ \t]+amended\))[^\n)]*(?:\)|$)'
    r'|[ \t]*\[[^\]\n]*(?:\]|$)|[ \t]*\{[^}\n]*(?:\}|$)'
    r'|[ \t]*<[^>\n]*(?:>|$)|[ \t]+[./:#-][\w./:#-]+)*[^\s()\[\]{}<>,;:!?"“”‘’]*'
)
EXPLICIT_REFERENCE = re.compile(
    rf'\b(article|clause|section|paragraph|chapter|part|title)\s+({REFERENCE_TOKEN})', re.I
)
QUERY_TAIL = re.compile(r'(?:\([a-z0-9]+\)(?:[ \t]*\([a-z0-9]+\))*|'
                        + REFERENCE_TOKEN + r'|[\[({][^\s,;!?]+)', re.I)
QUERY_REFERENCE = re.compile(
    rf'\b((?:sub[- ]?)?(?:articles?|clauses?|sections?|paragraphs?)|chapters?|parts?|titles?)\s+({QUERY_TAIL.pattern})',
    re.I)
QUERY_CONNECTOR = r'(?:and/or|and|or|with|against|plus|versus|vs\.?)'
QUERY_CONNECTOR_END = r'(?=\s|$|[,.!?;:…)\]”’])'
QUERY_JOIN = re.compile(
    rf'\s*(?:[,;]\s*(?:{QUERY_CONNECTOR}{QUERY_CONNECTOR_END})?'
    rf'|\b{QUERY_CONNECTOR}{QUERY_CONNECTOR_END}|&)\s*', re.I)
UNREAD_LOCATOR = re.compile(r'(?:[\[({]|[ \t]+(?:[0-9]+(?:\.[0-9]+)+\b|\([a-z0-9]+(?:\)|[ \t]*$)))', re.I)
QUERY_RANGE = re.compile(r'(?:[ \t]+(?:to|through)\b[ \t]*|[ \t]*[–—-][ \t]*)', re.I)
NUMERIC_LABEL = re.compile(r'(?:[0-9]+\.)*[0-9]+\Z')
UNITS = {alias: name for name, aliases in (
    ('second', 'sec secs second seconds'), ('minute', 'min mins minute minutes'),
    ('hour', 'h hr hrs hour hours'), ('day', 'day days'), ('week', 'wk wks week weeks'),
    ('month', 'mo mos month months'), ('year', 'yr yrs year years'),
    ('kilometre', 'km kilometer kilometers kilometre kilometres'),
    ('metre', 'meter meters metre metres'), ('kilogram', 'kg kilogram kilograms'),
    ('gram', 'g gram grams'), ('pound', 'lb lbs pound pounds'),
    ('litre', 'liter liters litre litres'), ('percent', '% percent percentage'),
) for alias in aliases.split()}
# Match a complete numeric measure at the start of ordinary prose. The same
# unit vocabulary is used for lexical preparation in the provider.
MEASURE_NUMBER = r'[+-]?(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)(?:[ \t]*/[ \t]*[0-9]+)?'
MEASURE_UNIT = '(?:' + '|'.join(sorted(map(re.escape, UNITS), key=len, reverse=True)) + ')'
MEASURE_PREFIX = re.compile(
    rf'^\s*(?:{MEASURE_NUMBER}(?:[ \t-]*{MEASURE_UNIT})?\s*'
    rf'(?:,\s*(?:and|or)?|\band\b|\bor\b|\bto\b|\bthrough\b|[-–—])\s*)*'
    rf'(?P<last>{MEASURE_NUMBER}[ \t-]*{MEASURE_UNIT})(?!\w)', re.I)
PRINTED_LABEL = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]*(?:\([A-Za-z0-9]+\))*\Z')
SPAN_FIELDS = frozenset({'chars', 'label', 'group'})
NAVIGATION_GROUPS = ('contents-', 'index-')
HEADING_GROUPS = ('article-', 'section-', 'chapter-', 'part-', 'title-', 'subsection-',
                  'heading-', 'appendix-', 'addendum-', 'supplement-')
STRUCTURAL_PREFIX = re.compile(
    r'^(?:(?:article|section|subsection|chapter|part|title|appendix|addendum|supplement)'
    r'[ \t]+(?:[0-9]+[A-Z]?|[IVXLCDM]+|[A-Z]))(?:[ \t.:–—-]+|\r?\n|$)', re.I)
TITLE_WORD = re.compile(r"[A-Za-z]+(?:[’'][A-Za-z]*)?")
TITLE_CONNECTORS = {'a', 'an', 'and', 'at', 'by', 'for', 'from', 'in', 'of', 'on', 'or', 'the', 'to', 'with'}
RULE_WORDS = {'cannot', 'entitled', 'except', 'may', 'must', 'payable', 'prohibited', 'required',
              'shall', 'unless', 'will'}
FOLLOWING_QUALIFICATION = re.compile(
    r'^(?:(?:however\s+)?(?P<conditional>except|provided|unless|notwithstanding|subject\s+to)\b|however\b|'
    r'(?:this|these|the preceding|the foregoing)\s+(?:rules?|provisions?|requirements?|'
    r'conditions?|sections?|paragraphs?|clauses?)\b|'
    r'(?:[\w-]+\s+){0,3}(?:exceptions?|qualifications?|limitations?)\b)', re.I)
BARE_LOCATOR = re.compile(rf'{CLAUSE_LABEL}(?:[ \t]*\([A-Z0-9]+\))*', re.I)
WORDS = re.compile(r'[a-z][a-z0-9]+', re.I)
STOP = set('a an and are as at be by can could does for from how i in is it me my of on or should that the their this to was what when where which who will with would you your article clause section say says'.split())
MAX_EVIDENCE = 12
MAX_PUBLISHED_EVIDENCE = 32
TABLE_CAUTION = 'Verify extracted PDF table headings and values against the original before using them.'
CROSS_REFERENCE_CAUTION = (' Some explicit cross-references in these passages could not be resolved '
                           'unambiguously within the permitted source revision. Those references '
                           'have not been supplied; do not describe the evidence as complete.')
OPTIONAL_OMISSION = {
    'evidence_limit': ' An optional evidence bundle was omitted at the passage count limit.',
    'required_source_unavailable': ' An optional evidence bundle was omitted because a required source was unavailable.',
    'response_size': ' An optional evidence bundle was omitted at the response size limit.',
}
TEXT_REFERENCE = re.compile(r'\b(?:(articles?)|(?:sub[- ]?)?(?:paragraphs?|clauses?))\s+', re.I)
TEXT_LABEL = re.compile(CLAUSE_LABEL + r'(?:[ \t]*\([A-Z0-9]+\))*(?![\w/\[({]|\.[A-Z0-9])', re.I)
CONTAINED_RANGE = re.compile(
    r'[ \t]*(?:to\b|through\b|[–—-])[ \t]*(?:([a-z0-9]+(?:\.[0-9]+)*)[ \t]*)?'
    r'\((?a:([a-z]))\)(?:[ \t]+inclusive\b)?(?![\w(])', re.I)
RANGE_START = re.compile(r'([a-z0-9]+(?:\.[0-9]+)*)[ \t]*\(([a-z])\)\Z', re.I | re.ASCII)
OPERATIVE_POINTER = re.compile(
    r'\b(?:unless|notwithstanding|except(?:\s+as\s+(?:provided|stated)(?:\s+in)?)?|subject\s+to|'
    r'(?:in accordance with|in the application of|governed by|provided by|'
    r'as provided (?:by|in)|conditions? (?:in|of)))\b[^.!?]{0,90}\Z', re.I)
BROAD_POINTER = re.compile(r'\b(?:articles?|addend(?:um|a)|appendi(?:x|ces)|supplements?)\s+'
                           r'(?:nos?\.\s*)?' + LABEL_COMPONENT + r'(?!\w|\.[0-9]|[ \t]*\()', re.I)
UNSUPPORTED_SECTION_POINTER = re.compile(r'\bsections?\s+' + CLAUSE_LABEL + r'\b', re.I)
PRECEDING_PROVISION = re.compile(
    r'^(?:(?:except|provided)(?:\s+that)?\s+|however[,\s]+)?'
    r'the (?:preceding|foregoing) (?:paragraph|clause|provision)\b', re.I)
RELATIVE_SOURCE = re.compile(
    r'\s+(?:of|in|under)\s+(?!(?:this|the same)\s+)[^,.;:\n]{0,60}'
    r'\b(?:article|chapter|section|agreement|contract|memorandum|policy|manual|addendum|appendix)\b', re.I)
ARTICLE_DEFINITION_SCOPE = re.compile(r'^in the application of this article\s*:', re.I)
ARTICLE_DEFINITION_TERM = re.compile(r'\b(?:shall mean|in computing|when calculating)\b', re.I)
ARTICLE_EXCLUSION = re.compile(
    r'(?:this article (?:shall not apply|will not apply|does not apply|is inapplicable)|'
    r'the provisions of this article (?:shall not apply|will not apply|do not apply))\b', re.I)
ENCLOSING_POINTER = re.compile(r'\bthis\s+(?:article|addendum|appendix|supplement)\b', re.I)
OPERATIVE_AFTER = re.compile(r'\s+(?:(?:also|still|instead|expressly)\s+)?(?:governs?|appl(?:y|ies)|'
                             r'provides? (?:the |an? )?(?:conditions?|exceptions?)|'
                             r'(?:for|contains?) (?:the |an? )?(?:conditions?|exceptions?))\b', re.I)
TEXT_DOTTED_ARTICLE = re.compile(r'[A-Z0-9]+\.[0-9]', re.I)
TEXT_LIST = re.compile(r'(?:\s*,\s*(?:(?:and|or)\s+)?|\s+(?:and|or)\s+)', re.I)
REFERENCE_BOUNDARY = re.compile(r'[.!?](?:\s+|$)|\n[ \t\r]*\n')
OPENING_CLAUSE_END = re.compile(r'[,;:]|(?<!\bno)(?<!\bnos)[.!?](?:\s+|$)|\n[ \t\r]*\n', re.I)
LOCAL_SOURCE = re.compile(r'\b(?:this|same|present)\s+(?:collective\s+)?'
                          r'(?:agreement|contract|policy|code|rules?|handbook|manual)\b', re.I)
SOURCE_QUALIFIER = re.compile(r'\b(?:agreements?|contracts?|memorandums?|memoranda|awards?|'
                              r'appendices|appendix|addend(?:a|ums?)|supplements?|schedules?|polic(?:y|ies)|codes?|rules?|handbooks?|manuals?)\b', re.I)
PASSAGE_SOURCE_QUALIFIER = re.compile(r'\b(?:agreements?|contracts?|memorandums?|memoranda|'
                                      r'awards?|appendices|appendix|addend(?:a|ums?)|supplements?|schedules?|codes?|handbooks?|manuals?)\b', re.I)


INTERROGATIVE = r'(?:what|when|where|which|who|why|how|can|could|do|does|is|are|will|would|may|should)\b'
ISSUE_BOUNDARY = re.compile(r'\?\s+(?:(?:separately[,]?|and)\s+)?(?=\w)|[.!]\s+separately[,]?\s+(?=\w)|'
                            r'(?:,?\s+and|;)\s+(?=' + INTERROGATIVE + ')', re.I)


DIRECT_LOOKUP = re.compile(
    r'\s*(?:(?:(?:(?:can|could|would) you )?(?:please )?(?:look up|read|quote|open|explain|show(?: me)?)'
    r'|what about)\s+(?P<object>.+?)|what (?:do|does) (?P<what>.+?) (?:say|provide|require|mean))[?!. ]*\Z', re.I)


def locator_clause(value):
    literal = value.strip().rstrip('.?!')
    return bool(literal and (literal.isupper() or any(c.isdigit() for c in literal))
                and (re.fullmatch(REFERENCE_TOKEN, literal) or bare_locator_request(literal)))


def lookup_object(value):
    lookup = DIRECT_LOOKUP.fullmatch(value)
    if lookup:
        operand = lookup['object'] or lookup['what']
        if locator_clause(operand) and not MEASURE_PREFIX.match(operand):
            return operand
    return None


def independent_issues(question):
    """Identify explicit top-level clauses before deciding which routes apply."""
    boundaries = list(ISSUE_BOUNDARY.finditer(question))
    if not boundaries:
        return ()
    clauses = []
    start = 0
    for match in boundaries:
        clauses.append(question[start:match.start()].strip())
        start = match.end()
    clauses.append(question[start:].strip())
    for prefix, boundary, tail in zip(clauses, boundaries, clauses[1:]):
        if (prefix.count('(') != prefix.count(')') or prefix.count('[') != prefix.count(']')
                or prefix.count('"') % 2 or prefix.count('“') != prefix.count('”')):
            return ()
        separate = 'separately' in boundary[0].casefold()
        question_cue = re.search if separate else re.match
        if not (question_cue(INTERROGATIVE, tail, re.I) or locator_clause(tail) or lookup_object(tail)):
            return ()
        if len(WORDS.findall(prefix)) < 2 and not locator_clause(prefix):
            return ()
        conditional = re.match(r'(?:if|unless|provided|when|while)\b', prefix, re.I)
        dependent = (re.match(INTERROGATIVE + r'\s+(?:that|it|this|then)\b', tail, re.I)
                     or re.search(r'\bdo (?:that|this|it)\s*[?.!]*$', tail, re.I))
        shared_condition = (conditional and '?' not in boundary[0]
                            and not re.search(r'\b(?:if|unless|when|provided|while)\b', tail, re.I))
        if not separate and (shared_condition or dependent):
            return ()
    return tuple(clauses)


def looks_like_locator(token):
    return (BARE_LOCATOR.fullmatch(token) or token.isupper()
            or any(c.isdigit() or c in '§/([{_<' for c in token))


def bare_locator_request(question):
    """Disambiguate a compact measure that also looks like a provision label."""
    question = question.strip().rstrip('.,;?!').rstrip()
    pos = 0
    while operand := QUERY_TAIL.match(question, pos):
        label = operand[0]
        shorthand = pos and re.fullmatch(r'(?:[ \t]*\([a-z0-9]+\))+', label, re.I)
        if not (BARE_LOCATOR.fullmatch(label) or shorthand):
            return False
        if operand.end() == len(question):
            return True
        separator = QUERY_JOIN.match(question, operand.end()) or QUERY_RANGE.match(question, operand.end())
        if not separator:
            return False
        pos = separator.end()
        explicit = QUERY_REFERENCE.match(question, pos)
        if explicit and looks_like_locator(explicit[2]):
            return True
    return False


class CatalogueError(ValueError):
    pass


def require(condition, message='Invalid catalogue or request'):
    if not condition:
        raise CatalogueError(message)


def ident(value):
    require(type(value) is str and ID.fullmatch(value) is not None)
    return value


def digest(value):
    require(type(value) is str and HEX.fullmatch(value) is not None)
    return value


def fields(value, keys):
    require(type(value) is dict and set(value) == set(keys.split()), 'Unexpected fields')


def text(value, limit=200):
    require(type(value) is str and value.strip() and len(value) <= limit)
    return value


def ids(value, maximum=100):
    require(type(value) is list and len(value) <= maximum)
    result = tuple(ident(v) for v in value)
    require(len(result) == len(set(result)), 'Duplicate identifier')
    return result


def day(value):
    if value is None:
        return None
    require(type(value) is str and len(value) == 10, 'Invalid effective date')
    try:
        result = date.fromisoformat(value)
    except ValueError as exc:
        raise CatalogueError('Invalid effective date') from exc
    require(result.isoformat() == value)
    return result


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, 'Duplicate JSON key')
        result[key] = value
    return result


def read_pinned(root, filename, expected, *, limit=1_000_000):
    require(type(filename) is str and (filename == 'catalogue.json' or FILE.fullmatch(filename)), 'Invalid source filename')
    target = root / filename
    require(not target.is_symlink() and target.is_file(), 'Missing or unsafe source')
    require(target.stat().st_size <= limit, 'Source too large')
    data = target.read_bytes()
    require(len(data) <= limit and sha256(data).hexdigest() == digest(expected), 'Source digest mismatch')
    return data


def words(value):
    return {w.lower() for w in WORDS.findall(value)} - STOP


def line_offsets(lines):
    return list(accumulate(map(len, lines), initial=0))


def span_lines(offsets, start, end):
    return [bisect_right(offsets, start), bisect_right(offsets, end-1)]


def checked_chars(chars, offsets, lines):
    require(type(chars) is list and len(chars) == 2 and all(type(n) is int for n in chars),
            'Invalid character span')
    start, end = chars
    require(0 <= start < end <= offsets[-1] and span_lines(offsets, start, end) == lines,
            'Character span disagrees with source lines')
    return start, end


def printed_label(value):
    require(type(value) is str and len(value) <= 96 and PRINTED_LABEL.fullmatch(value), 'Invalid printed label')
    return value


@dataclass(frozen=True)
class Scope:
    """Trusted scope, not a browser request. No implicit audience inheritance."""
    collections: frozenset[str]
    audiences: frozenset[str]
    document: str | None = None

    def __post_init__(self):
        if self.document is not None:
            ident(self.document)
        for group in (self.collections, self.audiences):
            require(type(group) is frozenset and len(group) <= 100)
            for value in group:
                ident(value)


@dataclass(frozen=True)
class Passage:
    document: str
    revision: str
    locator: str
    title: str
    excerpt: str
    file_hash: str
    excerpt_hash: str
    collections: tuple[str, ...]
    audiences: tuple[str, ...]
    applicability: tuple[tuple[str, tuple[str, ...]], ...]
    state: str
    authority: str
    start: date | None
    end: date | None
    first_line: int
    last_line: int
    references: tuple[str, ...]
    chars: tuple[int, int] | None = None
    label: str | None = None
    group: str | None = None

    @property
    def citation_id(self):
        return self.revision + ':' + self.locator

    def public(self):
        return {'citation_id': self.citation_id, 'document_id': self.document, 'revision_id': self.revision,
                'title': self.title, 'locator': self.locator, 'excerpt': self.excerpt,
                'file_sha256': self.file_hash, 'excerpt_sha256': self.excerpt_hash,
                'line_start': self.first_line, 'line_end': self.last_line,
                'authority': self.authority,
                'effective_from': self.start.isoformat() if self.start else None,
                'effective_to': self.end.isoformat() if self.end else None}


PAGE_MARKER = re.compile(r"^<!--\s*Page ([1-9][0-9]*)\s*-->$")
FOLIO = re.compile(r'(?:[0-9]{1,8}|(?=[IVXLCDM])M{0,4}(?:CM|CD|D?C{0,3})(?:XC|XL|L?X{0,3})(?:IX|IV|V?I{0,3}))\Z', re.I)
MARKDOWN = re.compile(r'^#{1,6}[ \t]+')
HEADING_WORD = re.compile(r"[^\W\d_]+(?:[’'][^\W\d_]*)?")
SCOPE = re.compile(r'^(?:seniority\s+)?(?:districts?|regions?|jurisdictions?)\s+\b', re.I)
LEVELS = {
    'title': 1, 'part': 2, 'chapter': 3, 'article': 4, 'section': 4,
    'appendix': 4, 'addendum': 4, 'supplement': 4,
    'scope': 5, 'subsection': 6, 'heading': 6,
}
CONNECTORS = TITLE_CONNECTORS | {'as', 'but', 'into', 'is', 'under', 'upon', 'when'}


@dataclass(frozen=True)
class Heading:
    carrier: str
    occurrence: str
    start: int
    end: int
    text: str
    level: int

    def public(self, pages):
        return dict(citation_id=self.carrier, occurrence=self.occurrence,
                    chars=[self.start, self.end], text=self.text, physical_pages=pages)


def title_line(line):
    """Return readable title text only for a standalone, supported shape."""
    marker = MARKDOWN.match(line)
    title = line[marker.end():] if marker else line
    # Normalize only for classification. Provenance always uses the original
    # code points, including combining marks, in the published extraction.
    shape = unicodedata.normalize('NFC', title).removesuffix(':')
    if (not shape or len(title) > 160 or not shape[0].isalpha()
            or any(not c.isalnum() and c not in " \t’'&/–—()-" and unicodedata.category(c) != 'Mn'
                   for c in shape)):
        return None
    if title.count('(') != title.count(')') or re.search(r'\([^()]*\(', title):
        return None
    words = HEADING_WORD.findall(re.sub(r'\b[0-9]+(?:st|nd|rd|th)\b', '', shape, flags=re.I))
    if not words or len(words) > 20 or {word.lower() for word in words} & RULE_WORDS:
        return None
    parts = re.split(r'\s+[–—-]\s+', shape, maxsplit=1)
    checked = HEADING_WORD.findall(parts[1]) if len(parts) == 2 and parts[0][0].isupper() else words
    if marker or (title[0].isupper() and (len(words) == 2 or all(
            word[0].isupper() or word.lower() in CONNECTORS or word in {'st', 'nd', 'rd', 'th'}
            for word in checked))):
        return title
    return None


def _gap_is_furniture(source, start, end, folios):
    gap = source[start:end]
    if not gap.strip():
        return True
    offset = start
    for raw in gap.splitlines(keepends=True):
        line = raw.strip()
        if line and not PAGE_MARKER.fullmatch(line) and offset + len(raw) - len(raw.lstrip()) not in folios:
            return False
        offset += len(raw)
    return True


def _page_folios(source):
    folios = set()
    offset, prior_number, prior_marker = 0, None, False
    for raw in source.splitlines(keepends=True):
        line = raw.strip()
        if line:
            marker = PAGE_MARKER.fullmatch(line) is not None
            number = offset + len(raw) - len(raw.lstrip()) if FOLIO.fullmatch(line) else None
            if marker and prior_number is not None:
                folios.add(prior_number)
            if prior_marker and number is not None:
                folios.add(number)
            prior_number, prior_marker = number, marker
        offset += len(raw)
    return folios


def _lines(parts, source, folios):
    separated = True
    last_end = None
    for p in parts:
        offset = p.chars[0]
        if last_end is not None and offset > last_end:
            separated = True
        last_end = p.chars[1]
        for raw in p.excerpt.splitlines(keepends=True):
            line = raw.strip()
            start = offset + len(raw) - len(raw.lstrip())
            end = offset + len(raw)
            # A continuation can cut through a line. A fragment is never a
            # verified title, even when its last words happen to look like one.
            whole = (offset == 0 or source[offset - 1] in '\r\n') and (
                end == len(source) or raw.endswith(('\n', '\r')) or source[end] in '\r\n')
            if line and not (PAGE_MARKER.fullmatch(line) or start in folios):
                yield p, start, line, separated, whole
                separated = False
            else:
                separated = True
            offset = end


def _heading(row, kind, *, structural=False):
    p, start, line, _, whole = row
    if not whole:
        return None
    marker = MARKDOWN.match(line)
    start += marker.end() if marker else 0
    clean = MARKDOWN.sub('', line)
    title = title_line(line)
    if structural and (prefix := STRUCTURAL_PREFIX.match(clean)):
        suffix = clean[prefix.end():]
        # A base occurrence may start with both a designator and operative
        # prose on one line. Project only the verified designator in that case.
        title = clean if not suffix or title_line(suffix) else prefix[0].rstrip(' .:\t–—-')
    if not title or len(title) > 160:
        return None
    return Heading(p.citation_id, p.group, start, start + len(title), title, LEVELS[kind])


def _tail(rows):
    if not rows or not rows[-1][3]:
        return None
    line = MARKDOWN.sub('', rows[-1][2])
    return _heading(rows[-1], 'scope' if SCOPE.match(line) else 'heading')


def _append(path, heading):
    return [h for h in path if h.level < heading.level] + [heading]


# Section headings can enclose a series of articles. Keep that hierarchy
# available for preparation without changing the established local paths.
ENCLOSING_LEVELS = {'title': 1, 'part': 2, 'chapter': 3, 'section': 4}
SEPARATE_MATERIAL = ('appendix-', 'addendum-', 'supplement-', 'front_matter-', *NAVIGATION_GROUPS)


def enclosure_level(text):
    clean = MARKDOWN.sub('', text.strip())
    if not STRUCTURAL_PREFIX.match(clean) or not title_line(clean):
        return None
    return ENCLOSING_LEVELS.get(clean.split()[0].lower())


def trim_enclosures(headings, lines):
    for line in lines:
        if (level := enclosure_level(line)) is not None:
            headings = [h for h in headings if h.level < level]
    return headings


class SourceStructure:
    def __init__(self, catalogue):
        self.paths = {}
        self.introductions = {}
        self.enclosures = {}
        self.direct_titles = {}
        self.boundaries = set()
        path = []
        previous = None
        previous_parent = None
        enclosing = []
        for group, parts in sorted(catalogue._group_index.items(), key=lambda entry:
                                   (entry[0][0], entry[1][0].chars[0])):
            rev, name = group
            first = parts[0]
            if previous is None or previous.revision != rev:
                source = read_pinned(catalogue._root, catalogue._source_paths[rev],
                                     first.file_hash, limit=5 * 1024 * 1024).decode('utf-8')
                folios = _page_folios(source)
            if (previous is None or previous.revision != rev or previous.authority != first.authority
                    or previous.chars[1] > first.chars[0] or name.startswith(SEPARATE_MATERIAL)):
                enclosing = []
            elif enclosing:
                gap = source[previous.chars[1]:first.chars[0]]
                enclosing = trim_enclosures(enclosing, gap.splitlines())
            if (previous is None or previous.revision != rev or previous.authority != first.authority
                    or previous.chars[1] > first.chars[0]
                    or not _gap_is_furniture(source, previous.chars[1], first.chars[0], folios)):
                path, previous_parent = [], None
            # A base group can resume after several operative occurrences.
            # Its later pieces are not headings preceding its first child.
            prefix = [first]
            for part in parts[1:]:
                if not _gap_is_furniture(source, prefix[-1].chars[1], part.chars[0], folios):
                    break
                prefix.append(part)
            previous = prefix[-1]
            rows = list(_lines(prefix, source, folios))
            if not rows:
                continue
            kind = name.split('-', 1)[0]
            if kind in ENCLOSING_LEVELS:
                level = ENCLOSING_LEVELS[kind]
                enclosing = [h for h in enclosing if h.level < level]
                if (enclosure := _heading(rows[0], kind, structural=True)) and enclosure_level(rows[0][2])==level:
                    enclosing.append(enclosure)
                    if len(rows)>1 and STRUCTURAL_PREFIX.fullmatch(MARKDOWN.sub('', rows[0][2])):
                        if subtitle := _heading(rows[1], kind):
                            enclosing.append(subtitle)
            remainder = rows[1:] if kind in ENCLOSING_LEVELS else rows
            trailing = _tail(rows) if kind=='paragraph' and len(rows)>1 else None
            next_level = enclosure_level(trailing.text) if trailing and len(prefix)==len(parts) else None
            if next_level is not None:
                # A trailing section designator starts after the occurrence that carries it.
                remainder = remainder[:-1]
            enclosing = trim_enclosures(enclosing, (row[2] for row in remainder if row[4]))
            for part in prefix:
                self.enclosures[part.citation_id] = tuple(enclosing)
            if next_level is not None:
                enclosing = _append(enclosing, replace(trailing, level=next_level))
            if name.startswith(HEADING_GROUPS):
                if heading := _heading(rows[0], kind, structural=True):
                    path = _append(path, heading)
                    direct = [heading]
                    # An article designator and its descriptive title often occupy
                    # separate lines. Both are exact ranges, in the same level.
                    if len(rows) > 1 and STRUCTURAL_PREFIX.fullmatch(MARKDOWN.sub('', rows[0][2])):
                        if subtitle := _heading(rows[1], kind):
                            path.append(subtitle)
                            direct.append(subtitle)
                    self.direct_titles[group] = tuple(direct)
                    used = {h.start for h in path}
                    if len(rows) > 1 and (trailing := _tail(rows)) and trailing.start not in used:
                        path = _append(path, trailing)
                else:
                    path = [h for h in path if h.level < LEVELS[kind]]
                previous_parent = group
                continue
            if not name.startswith('paragraph-'):
                path, previous_parent = [], None
                continue
            parent = catalogue._structural_parent(parts, catalogue.passages)
            if parent != previous_parent and parent is not None:
                path = [h for h in path if h.level <= 4 and catalogue.passages[h.carrier].group == parent[1]]
            previous_parent = parent
            if parent is not None:
                for p in prefix:
                    self.paths[p.citation_id] = tuple(path)
            # A title-shaped boundary with uncertain wording clears the leaf.
            # Recognized internal headings may change scope inside this occurrence.
            for row in rows[1:]:
                scoped = SCOPE.match(MARKDOWN.sub('', row[2]))
                if row[3] and (scoped or MARKDOWN.match(row[2]) or _heading(row, 'heading')):
                    self.boundaries.add(group)
                    if trailing is None or row[1] != rows[-1][1]:
                        level = LEVELS['scope' if scoped else 'heading']
                        path = [h for h in path if h.level < level]
                        for p in prefix:
                            self.paths[p.citation_id] = tuple(path)
            if trailing and len(prefix) == len(parts):
                self.introductions[group] = trailing
                path = _append(path, trailing)

    def path(self, key, allowed):
        titles = self.paths.get(key, ())
        # The boundary can exist without its carrier being available. Stop at
        # that boundary rather than publishing text or guessing its subgroup.
        result = []
        for heading in titles:
            if heading.carrier not in allowed:
                break
            result.append(heading)
        return tuple(result)

    def governing_path(self, key, allowed, parent=None):
        enclosing = self.enclosures.get(key, ())
        result = []
        for heading in enclosing:
            if heading.carrier not in allowed:
                return tuple(result)
            result.append(heading)
        direct = self.direct_titles.get(parent, ())
        if all(h.carrier in allowed for h in direct):
            result.extend(direct)
        result.extend(self.path(key, allowed))
        # A local heading and an enclosing section can point to the same source span.
        return tuple({(h.carrier,h.start,h.end):h for h in result}.values())

    def search_text(self, passage, allowed):
        """Derived discovery text with the previous occurrence's title moved forward."""
        body = passage.excerpt
        trailing = self.introductions.get((passage.revision, passage.group))
        if trailing and trailing.carrier == passage.citation_id:
            start = body.rfind('\n', 0, trailing.start - passage.chars[0]) + 1
            body = body[:start].rstrip()
        return '\n\n'.join(dict.fromkeys([*(h.text for h in self.path(passage.citation_id, allowed)), body]))


class Catalogue:
    """Immutable-by-convention offline snapshot of an explicitly reviewed catalogue."""

    def __init__(self, root: Path, manifest_hash: str, *, allow_real=False, evidence_budget=MAX_EVIDENCE, _draft_manifest=None):
        require(type(evidence_budget) is int and MAX_EVIDENCE <= evidence_budget <= MAX_PUBLISHED_EVIDENCE
                and (allow_real or evidence_budget == MAX_EVIDENCE), 'Invalid evidence budget')
        self.evidence_budget = evidence_budget
        require(root.is_dir() and not root.is_symlink(), 'Invalid catalogue directory')
        try:
            raw_manifest = _draft_manifest
            if raw_manifest is None:
                raw_manifest = read_pinned(root, 'catalogue.json', manifest_hash,
                                           limit=4_000_000)
            else:
                require(allow_real and type(raw_manifest) is bytes and len(raw_manifest) <= 4_000_000
                        and sha256(raw_manifest).hexdigest() == manifest_hash, 'Invalid draft manifest')
            manifest = json.loads(raw_manifest, object_pairs_hook=unique_object)
        except (UnicodeError, json.JSONDecodeError) as exc:
            raise CatalogueError('Invalid manifest') from exc
        schema = manifest.get('schema_version')
        fields(manifest, 'schema_version synthetic_only dimensions collections documents replacements'
               + (' document_replacements' if schema in (2, 3) else ''))
        require(type(schema) is int and schema in (1, 2, 3)
                and manifest['synthetic_only'] is False and allow_real is True, 'Expected a reviewed document catalogue')
        self.warning = ('Establish applicability from the cited source wording. Qualify conclusions when '
                        'the available evidence is insufficient. A standalone subsection heading at the '
                        'end of a passage introduces the text that follows it in source order. ' + TABLE_CAUTION)
        require(type(manifest['dimensions']) is dict and len(manifest['dimensions']) <= 6)
        dimensions = {}
        for key, options in manifest['dimensions'].items():
            dimensions[ident(key)] = ids(options, 24)
            require(dimensions[key])
        self.dimensions = MappingProxyType(dimensions)
        require(type(manifest['collections']) is list and 1 <= len(manifest['collections']) <= 50)
        collections = {}
        for entry in manifest['collections']:
            fields(entry, 'id applicability')
            key = ident(entry['id'])
            require(key not in collections, 'Duplicate collection')
            collections[key] = self._criteria(entry['applicability'])
        self.collections = MappingProxyType(collections)
        require(type(manifest['documents']) is list and 1 <= len(manifest['documents']) <= 100)
        passages = {}
        revisions = set()
        source_paths = {}
        for doc in manifest['documents']:
            fields(doc, 'document revision title path sha256 collections audiences applicability state authority effective_from effective_to passages'
                   + (' edition_from' if schema == 3 and 'edition_from' in doc else '')
                   + (' edition_before' if schema == 3 and 'edition_before' in doc else ''))
            document = ident(doc['document'])
            revision = ident(doc['revision'])
            require(revision not in revisions, 'Duplicate revision')
            revisions.add(revision)
            title = text(doc['title'])
            sources = ids(doc['collections'], 50)
            audiences = ids(doc['audiences'], 50)
            require(sources and audiences and set(sources) <= set(collections))
            applicability = self._criteria(doc['applicability'])
            state = doc['state']
            require(state in ('published', 'draft', 'withdrawn'))
            draft_view = _draft_manifest is not None
            require(not draft_view or state == 'draft', 'Draft outline requires draft source')
            authority = ident(doc['authority'])
            require(authority in ('normative', 'interpretive', 'unavailable') and not (state == 'published' and authority == 'unavailable'), 'Invalid authority')
            start, end = day(doc['effective_from']), day(doc['effective_to'])
            require(start is None or end is None or start <= end)
            try:
                raw = read_pinned(root, doc['path'], doc['sha256'], limit=5 * 1024 * 1024).decode('utf-8')
            except UnicodeError as exc:
                raise CatalogueError('Invalid source text') from exc
            # Preserve exact line endings and excerpt bytes, no guessed PDF pages.
            lines = raw.splitlines(keepends=True)
            source_paths[revision] = doc['path']
            require(type(doc['passages']) is list and 1 <= len(doc['passages']) <= 1000)
            span_format = isinstance(doc['passages'][0], dict) and 'chars' in doc['passages'][0]
            offsets = line_offsets(lines)
            ranges = []
            groups = {}
            for clause in doc['passages']:
                fields(clause, ('locator lines sha256 references chars label group' if span_format else 'locator lines sha256 references')
                       + (' replaced_before' if schema == 3 and 'replaced_before' in clause else ''))
                cutoff = day(clause['replaced_before']) if 'replaced_before' in clause else None
                require('replaced_before' not in clause or cutoff is not None and cutoff > date.min and
                        (start is None or cutoff > start), 'Invalid passage replacement cutoff')
                effective_end = min(end or date.max, cutoff - timedelta(days=1)) if cutoff else end
                locator = ident(clause['locator'])
                span = clause['lines']
                require(type(span) is list and len(span) == 2 and all(type(n) is int for n in span))
                first, last = span
                require(1 <= first <= last <= len(lines) and (draft_view or last-first <= 200))
                chars = label = group = None
                if span_format:
                    chars = checked_chars(clause['chars'], offsets, span)
                    label = None if clause['label'] is None else printed_label(clause['label'])
                    group = ident(clause['group'])
                    require(groups.setdefault(group, label) == label, 'Inconsistent continuation labels')
                start_char, end_char = chars or (offsets[first-1], offsets[last])
                ranges.append((start_char, end_char))
                excerpt = raw[start_char:end_char]
                text(excerpt, len(raw) if draft_view else 12_000)
                require(sha256(excerpt.encode('utf-8')).hexdigest() == digest(clause['sha256']), 'Excerpt digest mismatch')
                refs = clause['references']
                require(type(refs) is list and len(refs) <= MAX_EVIDENCE and all(type(r) is str and len(r) <= 193 for r in refs) and len(refs) == len(set(refs)))
                passage = Passage(document, revision, locator, title, excerpt, doc['sha256'], clause['sha256'], sources, audiences, applicability, state, authority, start, effective_end, first, last, tuple(refs), chars, label, group)
                require(passage.citation_id not in passages and len(passages) < 10000)
                passages[passage.citation_id] = passage
            ranges.sort()
            require(all(left[1] <= right[0] for left, right in zip(ranges, ranges[1:])), 'Overlapping excerpt ranges')
        for p in passages.values():
            for ref in p.references:
                require(ref in passages, 'Dangling reviewed reference')
        self.passages = MappingProxyType(passages)
        printed_index, group_index = {}, {}
        for p in passages.values():
            printed_index.setdefault((p.revision, (p.label or p.locator).casefold()), []).append(p)
            if p.group:
                group_index.setdefault((p.revision, p.group), []).append(p)
        self._printed_index = MappingProxyType({key:tuple(items) for key,items in printed_index.items()})
        self._group_index = MappingProxyType({key:tuple(sorted(items, key=lambda p:p.chars or (0,0)))
                                             for key,items in group_index.items()})
        by_revision = {}
        for key, parts in self._group_index.items():
            by_revision.setdefault(key[0], []).append((parts[0].chars[0], key))
        self._neighbours = {}
        for groups in by_revision.values():
            ordered = [key for _, key in sorted(groups)]
            for i, key in enumerate(ordered):
                previous = ordered[i-1] if i else None
                following = ordered[i+1] if i+1 < len(ordered) else None
                self._neighbours[key] = previous, following
        self._root = root
        self._source_paths = MappingProxyType(source_paths)
        require(type(manifest['replacements']) is list and len(manifest['replacements']) <= 200)
        replacements = {}
        for edge in manifest['replacements']:
            fields(edge, 'predecessor successor effective_from')
            old, new = edge['predecessor'], edge['successor']
            require(type(old) is str and type(new) is str and old in passages and new in passages and old != new and old not in replacements, 'Invalid or conflicting replacement')
            old_p, new_p = passages[old], passages[new]
            when = day(edge['effective_from'])
            # Reviewed full-passage substitution only. Same applicability and collection
            # prevents a partial group replacement from suppressing another group's rule.
            require(when is not None and when > date.min and new_p.start == when and (old_p.start is None or old_p.start < when), 'Invalid replacement boundary')
            require(set(old_p.collections) == set(new_p.collections) and old_p.applicability == new_p.applicability, 'Replacement changes scope')
            require(old_p.state != 'draft' and new_p.state != 'draft', 'Draft cannot establish replacement')
            require(old_p.authority == 'normative' and new_p.authority == 'normative', 'Non-normative replacement')
            replacements[old] = (new, when)
        # Strictly increasing effective dates also preclude cycles. Validate explicitly.
        for origin in replacements:
            seen = set()
            node = origin
            while node in replacements:
                require(node not in seen, 'Replacement cycle')
                seen.add(node)
                node = replacements[node][0]
        self.edition_starts, self.edition_ends = self._editions(manifest)
        # Compare versions by printed locator. Within a span-based revision,
        # continuations and repeated labels may coexist.
        versions = {}
        for key, p in passages.items():
            if p.state != 'published':
                continue
            first = max(p.start or date.min, self.edition_starts.get(p.revision, date.min))
            last = p.end or date.max
            if p.revision in self.edition_ends:
                last = min(last, self.edition_ends[p.revision] - timedelta(days=1))
            if key in replacements:
                last = min(last, replacements[key][1] - timedelta(days=1))
            if last < first:
                continue
            label = (p.label or p.locator).casefold()
            intervals = versions.setdefault((p.document, label), {})
            version = p.revision if p.chars is not None else key
            first, end = intervals.get(version, (first, last))
            intervals[version] = (first, max(end, last))
        for versions_by_revision in versions.values():
            intervals = sorted(versions_by_revision.values())
            require(all(left[1] < right[0] for left, right in zip(intervals, intervals[1:])), 'Overlapping unretired document revisions')
        self.replacements = MappingProxyType(replacements)
        self.manifest_hash = manifest_hash

    @staticmethod
    def _editions(manifest):
        if manifest['schema_version'] == 1:
            return {}, {}
        docs = {row['revision']: row for row in manifest['documents']}
        positions = {revision: i for i, revision in enumerate(docs)}
        starts, ends = {}, {}
        for rev, doc in docs.items():
            for name, dates in (('edition_from', starts), ('edition_before', ends)):
                if name in doc:
                    at = day(doc[name])
                    require(at is not None and at > date.min and
                            at >= (day(doc['effective_from']) or date.min), 'Invalid retained edition boundary')
                    dates[rev] = at
        edges = manifest['document_replacements']
        require(type(edges) is list and len(edges) < len(docs), 'Invalid document replacements')
        for edge in edges:
            fields(edge, 'predecessor successor effective_from')
            old, new = ident(edge['predecessor']), ident(edge['successor'])
            require(old in docs and new in docs and positions[old] < positions[new]
                    and old not in ends and new not in starts, 'Conflicting document replacement')
            prior, successor = docs[old], docs[new]
            require(prior['document'] == successor['document']
                    and set(prior['collections']) == set(successor['collections'])
                    and set(prior['audiences']) == set(successor['audiences'])
                    and prior['applicability'] == successor['applicability']
                    and all(doc['state'] != 'draft' and doc['authority'] == 'normative'
                            for doc in (prior, successor)), 'Document replacement changes authority or scope')
            when = day(edge['effective_from'])
            require(when is not None and when > date.min
                    and when >= (day(prior['effective_from']) or date.min)
                    and when >= (day(successor['effective_from']) or date.min)
                    and when <= (day(successor['effective_to']) or date.max), 'Invalid document replacement date')
            starts[new] = ends[old] = when
        require(all(starts.get(old, date.min) <= cutoff for old, cutoff in ends.items()),
                'Document replacement dates are out of order')
        roots = [doc['document'] for revision, doc in docs.items() if revision not in starts]
        require(len(roots) == len(set(roots)), 'Disconnected document editions')
        # Deleted intermediate editions may leave separated date ranges in a
        # family. Validate the ranges even when no live edge joins them.
        families = {}
        for rev, doc in docs.items():
            families.setdefault(doc['document'], []).append((starts.get(rev, date.min), ends.get(rev), positions[rev]))
        for intervals in families.values():
            ordered = sorted(intervals, key=lambda interval: (interval[0], interval[2]))
            require(all(left[1] is not None and left[1] <= right[0]
                        for left, right in zip(ordered, ordered[1:])), 'Overlapping document editions')
        return MappingProxyType(starts), MappingProxyType(ends)

    def _edition_eligible(self, passage, at):
        return (at >= self.edition_starts.get(passage.revision, date.min)
                and (passage.revision not in self.edition_ends or at < self.edition_ends[passage.revision]))

    def _criteria(self, value):
        require(type(value) is dict)
        result = []
        for key, selections in sorted(value.items()):
            require(key in self.dimensions)
            choices = ids(selections, 24)
            require(choices and set(choices) <= set(self.dimensions[key]))
            result.append((key, tuple(sorted(choices))))
        return tuple(result)

    def resolve(self, scope, context, at, selected=None):
        require(type(scope) is Scope and type(at) is date and context == {}, 'Invalid trusted research inputs')
        require(scope.collections <= set(self.collections), 'Unknown trusted collection')
        if selected is not None:
            if type(selected) is not str or selected not in scope.collections:
                return 'no_match', None
            permitted = {selected}
        else:
            permitted = scope.collections
        if not permitted:
            return 'no_match', None
        if len(permitted) != 1 or any(self.collections[key] for key in permitted):
            return 'clarification_required', None
        return 'selected', next(iter(permitted))

    def _latest(self, key, at):
        while key in self.replacements and at >= self.replacements[key][1]:
            key = self.replacements[key][0]
        return key

    def _allowed(self, scope, collection, context, at):
        # Supersession is evaluated BEFORE audience/visibility filtering. An unavailable
        # successor must never resurrect stale text. Withdrawal/expiry is not revival.
        return {key: p for key, p in self.passages.items()
                if collection in p.collections and collection in scope.collections
                and (scope.document is None or p.document == scope.document)
                and p.state == 'published' and set(p.audiences) & scope.audiences
                and not p.applicability
                and (p.start is None or p.start <= at) and (p.end is None or at <= p.end)
                and self._edition_eligible(p, at)
                and self._latest(key, at) == key
                and not (p.group or '').startswith(NAVIGATION_GROUPS)}

    def _closure_reason(self, keys, allowed, at, *, enforce_budget=True):
        queue = list(keys)
        ordered = []
        seen = set()
        while queue:
            key = self._latest(queue.pop(0), at)
            if key in seen:
                continue
            if key not in allowed:
                return None, 'required_source_unavailable'
            if enforce_budget and len(ordered) >= self.evidence_budget:
                return None, 'evidence_limit'
            seen.add(key)
            ordered.append(key)
            queue.extend(allowed[key].references)
        return ordered, None

    @staticmethod
    def _text_references(passage, excerpt=None, *, enclosing=None, expressions=None):
        """Conservative navigation from numbered provisions, never scope or authority.

        Broad article references and unnumbered definition blocks are deliberately
        not expanded. A foreign/unclear source qualifier applies to the entire
        sentence, including every member of a plural reference list. The optional
        expressions list receives the spans and labels of recognized lists.
        """
        if not passage.chars or not (passage.group or '').startswith('paragraph-'):
            return (), False
        labels, incomplete = [], False
        excerpt = passage.excerpt if excerpt is None else excerpt
        unqualified = LOCAL_SOURCE.sub(lambda m: ' ' * len(m[0]), excerpt)
        # A named source can introduce a multi-sentence quotation. Keep that
        # safeguard for subsequent references, and check each reference's own
        # sentence for a qualifier following the label or list.
        attribution = PASSAGE_SOURCE_QUALIFIER.search(unqualified)
        boundaries = list(REFERENCE_BOUNDARY.finditer(excerpt))
        if any(OPERATIVE_POINTER.search(excerpt[max(0, match.start()-110):match.start()])
               or OPERATIVE_AFTER.match(excerpt, match.end()) for match in BROAD_POINTER.finditer(excerpt)):
            incomplete = True
        spans = []
        for reference in TEXT_REFERENCE.finditer(excerpt):
            label = TEXT_LABEL.match(excerpt, reference.end())
            if not label:
                incomplete = True
                continue
            start = max((b.end() for b in boundaries if b.end() <= reference.start()), default=0)
            stop = next((b.end() for b in boundaries if b.start() >= label.end()), len(excerpt))
            if ((attribution and attribution.start() < reference.start())
                    or SOURCE_QUALIFIER.search(unqualified[start:stop])):
                if not reference[1] or TEXT_DOTTED_ARTICLE.match(label[0]):
                    incomplete = True
                continue
            members = []
            coordinated = False
            while label:
                end = label.end()
                contained = CONTAINED_RANGE.match(excerpt, end, stop)
                if contained:
                    end = contained.end()
                if re.match(r'\s*(?:[\[({/#]|(?:to|through)\b|[-–—])', excerpt[end:stop], re.I):
                    incomplete = True
                    break
                if contained:
                    first = RANGE_START.fullmatch(label[0])
                    base = first[1].casefold() if first else None
                    repeated = contained[1]
                    if (not reference[1] and base and (not repeated or repeated.casefold() == base)
                            and enclosing and enclosing(base, first[2].casefold(), contained[2].casefold())):
                        labels.append(base)
                        if expressions is not None:
                            members.append((base, end))
                    else:
                        incomplete = True
                elif not reference[1] or TEXT_DOTTED_ARTICLE.match(label[0]):
                    normalized = ''.join(label[0].split()).casefold()
                    labels.append(normalized)
                    if expressions is not None:
                        members.append((normalized, end))
                separator = TEXT_LIST.match(excerpt, end, stop)
                if not separator:
                    break
                label = TEXT_LABEL.match(excerpt, separator.end(), stop)
                if not label:
                    if re.match(r'\s*[\[({]', excerpt[separator.end():stop]):
                        incomplete = True
                elif len(label[0]) == 1 and label[0].islower():
                    # "and a ..." is prose, not an inferred reference to A.
                    incomplete = True
                    break
                elif expressions is not None:
                    coordinated |= separator[0].strip() != ','
            if members:
                spans.append((reference.start(), members[-1][1], tuple(label for label, _ in members),
                              coordinated))
        if expressions is not None:
            # A bare comma between repeated designators can also begin prose.
            # Include those commas when a coordinator confirms the enumeration.
            pending = []
            for start, end, members, coordinated in spans:
                separator = TEXT_LIST.fullmatch(excerpt, pending[-1][1], start) if pending else None
                if separator and (coordinated or separator[0].strip() != ','):
                    members = tuple(label for _, _, labels in pending for label in labels) + members
                    start = pending[0][0]
                    pending.clear()
                elif not separator:
                    expressions.extend(pending)
                    pending.clear()
                pending.append((start, end, members))
            expressions.extend(pending)
        return tuple(dict.fromkeys(labels)), incomplete

    def _requested_locators(self, question, locator, allowed):
        """Parse explicit expressions before considering keyword retrieval."""
        requested, ranges = {}, []
        end_of_expression = 0

        def add(label, kind):
            requested.setdefault(label, set()).update([kind] if kind else [])

        def normalize(raw, previous=''):
            label = ''.join(raw.rstrip('.').split()).casefold()
            if label.startswith('(') and previous:
                head, *suffix = previous.split('(')
                retained = suffix[:-label.count('(')]
                label = head + ''.join('(' + part for part in retained) + label
            return label

        def designator(value):
            kind = value.lower().rstrip('s').replace(' ','').replace('-','')
            return {'subparagraph':'paragraph','subclause':'clause'}.get(kind,kind)

        # A compact citation may be the complete object of a lookup question.
        # Require citation syntax so ordinary quantities and prose stay intact.
        question = lookup_object(question) or question

        # A leading standalone label can introduce a bare list or range.
        bare_start = QUERY_TAIL.match(question.lstrip())
        expressions = [(m.start(),m.end(),designator(m[1]),m[2])
                       for m in QUERY_REFERENCE.finditer(question)]
        measure = MEASURE_PREFIX.match(question)
        if measure and BARE_LOCATOR.fullmatch(measure['last']):
            label = measure['last'].casefold()
            nested = re.match(r'[ \t]*\([a-z0-9]+\)', question[measure.end():], re.I)
            if bare_locator_request(question) and (nested or any(
                    (p.label or p.locator).casefold() == label for p in allowed.values())):
                measure = None
        if not measure and bare_start and looks_like_locator(bare_start[0]):
            offset = len(question)-len(question.lstrip())
            end = offset+bare_start.end()
            if QUERY_JOIN.match(question,end) or QUERY_RANGE.match(question,end):
                # A bare sequence of numbers may express quantities in prose.
                # Dots alone cannot distinguish a decimal from a provision label.
                separator = QUERY_JOIN.match(question, end) or QUERY_RANGE.match(question, end)
                first = normalize(bare_start[0])
                if not NUMERIC_LABEL.fullmatch(first) or QUERY_REFERENCE.match(question, separator.end()):
                    expressions.insert(0, (offset, end, '', bare_start[0]))
                else:
                    tail = question[separator.end():].strip().rstrip('.,;?!')
                    while operand := QUERY_TAIL.match(tail):
                        label = normalize(operand[0])
                        if not BARE_LOCATOR.fullmatch(label):
                            break
                        rest = tail[operand.end():]
                        if not NUMERIC_LABEL.fullmatch(label) or not rest.strip():
                            expressions.insert(0, (offset, end, '', bare_start[0]))
                            break
                        connector = QUERY_JOIN.match(tail, operand.end()) or QUERY_RANGE.match(tail, operand.end())
                        if not connector:
                            break
                        if QUERY_REFERENCE.match(tail, connector.end()):
                            expressions.insert(0, (offset, end, '', bare_start[0]))
                            break
                        tail = tail[connector.end():]
        for start, end, kind, raw in expressions:
            if start < end_of_expression:
                continue
            if not looks_like_locator(raw):
                continue
            label = normalize(raw)
            compact_range = re.fullmatch(r'([0-9.]+)[–—-]([0-9.]+)', label)
            if compact_range:
                label = compact_range[1]
                end = start + question[start:end].index(compact_range[0]) + len(label)
            if not BARE_LOCATOR.fullmatch(label):
                return {}, [], 'unsupported_range' if re.search(r'[–—-]', raw) else 'unsupported_locator'
            add(label, kind)
            while separator := (QUERY_RANGE.match(question, end) or QUERY_JOIN.match(question, end)):
                is_range = QUERY_RANGE.fullmatch(separator[0]) is not None
                prefix = QUERY_REFERENCE.match(question, separator.end())
                token = QUERY_TAIL.match(question, separator.end()) if prefix is None else None
                if not prefix and (not token or not looks_like_locator(token[0])):
                    # Ordinary prose after a clause is fine. An unfinished range
                    # or unsupported sublabel must leave the whole request free.
                    if is_range or question[separator.end():].startswith(('(', '[', '{')):
                        return {}, [], 'unsupported_range' if is_range else 'unsupported_locator'
                    if 'and/or' in separator[0].lower():
                        return {}, [], 'incomplete_locator_expression'
                    break
                next_kind = designator(prefix[1]) if prefix else kind
                value = normalize(prefix[2] if prefix else token[0], label)
                operand_end = (prefix or token).end()
                if UNREAD_LOCATOR.match(question, operand_end):
                    return {}, [], 'unsupported_range' if is_range else 'incomplete_locator_expression'
                if not BARE_LOCATOR.fullmatch(value):
                    return {}, [], 'unsupported_range' if is_range else 'unsupported_locator'
                if is_range:
                    left, _, first = label.rpartition('.')
                    right, _, last = value.rpartition('.')
                    if (kind != next_kind or left != right or not NUMERIC_LABEL.fullmatch(label)
                            or not NUMERIC_LABEL.fullmatch(value) or not 0 < int(last)-int(first) < self.evidence_budget
                            or first != str(int(first)) or last != str(int(last))):
                        return {}, [], 'unsupported_range'
                    labels = [f'{left}.{i}' if left else str(i) for i in range(int(first),int(last)+1)]
                    for item in labels:
                        add(item, kind)
                    literal = compact_range[0] if compact_range and '-' in compact_range[0] else None
                    ranges.append((labels,literal,kind))
                    compact_range = None
                else:
                    add(value,next_kind)
                kind, label = next_kind, value
                end = operand_end
            if UNREAD_LOCATOR.match(question, end):
                return {}, [], 'incomplete_locator_expression'
            end_of_expression = end

        bare = question.strip().rstrip('.,;?!')
        if not measure and not requested and re.fullmatch(REFERENCE_TOKEN, bare, re.I) and (
                bare.isupper() or any(c.isdigit() for c in bare)):
            bare = normalize(bare)
            if not BARE_LOCATOR.fullmatch(bare):
                return {}, [], 'unsupported_locator'
            add(bare, '')
        if locator is not None:
            if not PRINTED_LABEL.fullmatch(locator):
                return {}, [], 'unsupported_locator'
            add(locator.casefold(), '')
        return requested, ranges, None

    def _exact_targets(self, label, kinds, visible, at):
        aliases = {label} | {f'{kind}-{label}' for kind in kinds}
        initial = {p.citation_id for p in visible if (p.label or p.locator).casefold() in aliases}
        designators = {'paragraph' if kind == 'clause' else kind for kind in kinds}
        designated = {key for key in initial if (self.passages[key].group or '').rsplit('-',1)[0] in designators}
        initial = designated or initial
        groups = {(self.passages[key].revision, self.passages[key].group or key) for key in initial}
        if designators <= {'paragraph'}:
            base = label.rsplit('(', 1)[0]
            revisions = {p.revision for p in visible if (p.label or p.locator).casefold() == base}
            if base != label or len(groups) > 1:
                variants = {key for revision in revisions for key in (self._variant_targets(revision,label) or ())}
                if variants:
                    if len(revisions) != 1 or (initial and initial != variants):
                        return [], False, 'ambiguous_locator'
                    return sorted(variants, key=lambda key:self.passages[key].chars), True, None
        # Old and new passages can carry the same label. A reviewed edge
        # may merge those aliases into one current occurrence.
        current = [self.passages[self._latest(key,at)] for key in initial]
        occurrences = {(p.revision,p.group or p.citation_id) for p in current}
        if len(occurrences) != 1:
            return [], False, 'ambiguous_locator' if occurrences else 'locator_not_found'
        return sorted(initial,key=lambda key:(self.passages[key].chars or (0,0),key)), False, None

    def _split_locator_variants(self, revision, label):
        """Recognize separately indexed, adjacent explicit subparagraphs.

        A repeated label alone is never enough. Every part must be
        source-located, in the same revision and under the same stored heading.
        The printed text must distinguish all occurrences by a unique leading
        parenthetical sublabel. Do not infer district applicability here.
        """
        matches = self._printed_index.get((revision, label), ())
        groups = {}
        for p in matches:
            if not p.chars or not (p.group or '').startswith('paragraph-'):
                return None
            groups.setdefault(p.group, []).append(p)
        if len(groups) < 2:
            return None
        variants, heading, positions = {}, None, []
        pattern = re.compile(r'\s*' + re.escape(label) +
                             r'\s*\(([a-z0-9]+)\)(?=\s|[.,;:–—-]|$)', re.I)
        for group, items in sorted(groups.items(), key=lambda item:min(p.chars for p in item[1])):
            parts = self._group_index[(revision, group)]
            if set(parts) != set(items):
                return None
            parent = tuple(sorted(ref for ref in parts[0].references
                                  if self.passages[ref].revision == revision
                                  and (self.passages[ref].group or '').startswith('article-')))
            if not parent or (heading is not None and parent != heading):
                return None
            if any(tuple(sorted(p.references)) != tuple(sorted(parts[0].references)) for p in parts):
                return None
            heading = parent
            m = pattern.match(''.join(p.excerpt for p in parts))
            if not m or m[1].casefold() in variants:
                return None
            variants[m[1].casefold()] = [p.citation_id for p in parts]
            positions.append(parts[0].chars[0])
        # Refuse a coincidental repeated label separated by another provision.
        all_positions = sorted(parts[0].chars[0] for (rev, group), parts in self._group_index.items()
                               if rev == revision and parts[0].chars)
        if [pos for pos in all_positions if positions[0] <= pos <= positions[-1]] != positions:
            return None
        return variants

    def _variant_targets(self, revision, label):
        nested = re.fullmatch(r'(.+)\(([a-z0-9]+)\)', label, re.I)
        if nested:
            variants = self._split_locator_variants(revision, nested[1])
            return variants.get(nested[2].casefold()) if variants else None
        variants = self._split_locator_variants(revision, label)
        return [key for keys in variants.values() for key in keys] if variants else None

    def _encloses_subparagraphs(self, source, label, first, last, allowed):
        """Verify a lettered range inside one eligible same-revision occurrence."""
        if ord(last) <= ord(first) or ord(last) - ord(first) > 15:
            return False
        matches = self._printed_index.get((source.revision, label), ())
        groups = {(p.revision, p.group) for p in matches}
        if len(groups) != 1:
            return False
        if any(self._printed_index.get((source.revision, f'{label}({chr(n)})'))
               for n in range(ord(first), ord(last)+1)):
            return False
        parts = self._group_index.get(next(iter(groups)), ())
        if (not parts or any(p.citation_id not in allowed or p.authority != source.authority for p in parts)
                or any(a.chars[1] != b.chars[0] for a, b in zip(parts, parts[1:]))):
            return False
        body = re.sub(r'^\s*' + re.escape(label) + r'(?=\s)\s*', '',
                      ''.join(p.excerpt for p in parts), count=1, flags=re.I)
        markers = re.findall(r'^([ \t]*)\((?a:([a-z]))\)(?=\s|$)', body, re.M | re.I)
        if not markers:
            return False
        # Prefer the least indented list. Ambiguous repeated letters, gaps
        # or interleaved runs at that level cannot establish containment.
        indent = min(len(space.expandtabs()) for space, _ in markers)
        letters = [letter.casefold() for space, letter in markers if len(space.expandtabs()) == indent]
        expected = [chr(n) for n in range(ord(first), ord(last)+1)]
        return (all(letters.count(letter) == 1 for letter in expected)
                and letters[letters.index(first):letters.index(last)+1] == expected)

    def _resolve_printed_reference(self, source, label, allowed, at):
        """Resolve a printed label to the complete authorized target."""
        matches = [p for p in self._printed_index.get((source.revision, label), ())
                   if not (p.group or '').startswith(NAVIGATION_GROUPS)]
        groups = {(p.revision, p.group or p.citation_id) for p in matches}
        targets = list(dict.fromkeys(self._latest(p.citation_id, at) for p in matches))
        # A split printed subparagraph family must be verified from the source.
        originals = (self._variant_targets(source.revision, label)
                     if len(groups) != 1 or '(' in label else None)
        variants = list(dict.fromkeys(self._latest(k, at) for k in originals)) if originals else None
        if variants and (any(k not in allowed for k in variants)
                         or (matches and set(originals) != {p.citation_id for p in matches})):
            return None
        if len(groups) != 1 or not targets or any(k not in allowed for k in targets):
            if not variants:
                return None
            targets = variants
        return self._with_group_parts(targets, allowed, at)

    def _evidence_closure(self, keys, allowed, at):
        """Keep complete applicable provisions and their bounded local dependencies."""
        included, reason = self._closure_reason(keys, allowed, at)
        if included is None:
            return included, False, reason
        processed, incomplete = set(), False
        while pending := [key for key in included if key not in processed]:
            for key in pending:
                if key in processed:
                    continue
                processed.add(key)
                source = allowed[key]
                # A source qualifier or printed label can cross a continuation
                # boundary. Parse the complete retained occurrence together.
                parts = self._group_index.get((source.revision, source.group), (source,))
                processed.update(p.citation_id for p in parts)
                if any(p.citation_id not in allowed for p in parts):
                    incomplete = True
                    continue
                labels, unclear = self._text_references(
                    source, ''.join(p.excerpt for p in parts),
                    enclosing=lambda label, first, last:
                        self._encloses_subparagraphs(source, label, first, last, allowed))
                incomplete |= unclear
                for label in labels:
                    parts = self._resolve_printed_reference(source, label, allowed, at)
                    if parts is None:
                        incomplete = True
                        continue
                    combined, reason = self._closure_reason(included + parts, allowed, at)
                    if combined is None:
                        return None, incomplete, reason
                    included = combined
        return included, incomplete, None

    @cached_property
    def structure(self):
        return SourceStructure(self)

    def _structural_parent(self, parts, allowed):
        # Intake records the source heading that owns each numbered passage.
        parents = {(p.revision, p.group) for part in parts for ref in part.references
                   if (p := allowed.get(ref)) and p.revision == part.revision and p.chars
                   and (p.group or '').startswith(HEADING_GROUPS) and p.chars[0] < part.chars[0]}
        return next(iter(parents)) if len(parents) == 1 else None

    def structural_headings(self, keys, *, requested=()):
        """Identify referenced title-only records for evidence accounting."""
        selected = {key: self.passages[key] for key in keys}
        referenced = {ref for owner in selected.values() if owner.chars for ref in owner.references
                      if (parent := selected.get(ref)) and parent.revision == owner.revision and parent.chars
                      and parent.chars[1] <= owner.chars[0]}
        excluded = set(requested)
        return [key for key, passage in selected.items()
                if key in referenced and key not in excluded and self._title_only_heading(passage)]

    def _title_only_heading(self, passage):
        if (not (passage.group or '').startswith(HEADING_GROUPS)
                or len(self._group_index[(passage.revision, passage.group)]) != 1):
            return False
        # Chunker base records can contain real text before or between
        # paragraphs. Only recognize a single title with an optional number.
        title = re.sub(r'^#{1,6}[ \t]+', '', passage.excerpt.strip())
        title = STRUCTURAL_PREFIX.sub('', title, count=1).strip()
        if ('\n' in title or not re.fullmatch(r"[A-Z][A-Za-z \t’'&/–—-]*", title)
                or len(title) > 120):
            return False
        tokens = TITLE_WORD.findall(title)
        return (all(word[0].isupper() or word in TITLE_CONNECTORS for word in tokens)
                and not {word.lower() for word in tokens} & RULE_WORDS)

    def _heading_context(self, ranked, allowed, question):
        """Prefer an exact topic heading and its immediate following provisions.

        Only an exact sequence of at least two meaningful topic words qualifies.
        This is navigation within eligible passages, not inferred applicability.
        """
        intent = {'requirement', 'requirements', 'provide', 'provides', 'mean', 'means',
                  'explain', 'definition', 'definitions', 'please'}
        def topic(value):
            return tuple(w for w in re.findall(r'[a-z][a-z0-9]+|\d+(?:[.,]\d+)*', value.lower())
                         if w not in STOP | intent)
        query = topic(question)
        if len(query) < 2 or len(set(query)) < 2:
            return []
        anchors, seen = [], set()
        for _, key in ranked:
            p = allowed[key]
            if (p.authority != 'normative' or not p.chars or
                    not (p.group or '').startswith('paragraph-')):
                continue
            parts = self._group_index[(p.revision, p.group)]
            if (p.revision,p.group) in seen or any(part.citation_id not in allowed for part in parts):
                continue
            seen.add((p.revision,p.group))
            heading = self.structure.introductions.get((p.revision, p.group))
            if not heading or topic(heading.text) != query:
                continue
            parent = self._structural_parent(parts, allowed)
            if not parent:
                continue
            context = [key]
            following = self._group_index.get(self._neighbours[(p.revision, p.group)][1], ())
            # This passage introduces the named heading. Take its first provision;
            # any further context must qualify under the normal surrounding rules.
            if (following and all(part.citation_id in allowed for part in following)
                    and self._structural_parent(following, allowed) == parent
                    and heading in self.structure.path(following[0].citation_id, allowed)):
                context.append(following[0].citation_id)
            anchors.append(context)
        return anchors

    def _keyword_candidates(self, ranked, allowed, query, limit):
        # Preserve the existing lexical route, while reserving coverage for up to
        # two relevant normative documents. This does not establish that either
        # controls a conflict: only reviewed replacement edges do that.
        preferred = ranked
        if ranked and ranked[0][0] == -len(query):
            preferred = [(score, key) for score, key in ranked if score == -len(query)]
        normative, documents = [], set()
        for _, key in ranked:
            p = allowed[key]
            if p.authority == 'normative' and p.document not in documents:
                normative.append(key)
                documents.add(p.document)
                if len(normative) == min(2, limit):
                    break
        ordered = ([preferred[0][1]] if preferred and limit > 1 else []) + normative
        ordered += [key for _, key in preferred]
        candidates, groups = [], set()
        for key in ordered:
            p = allowed[key]
            occurrence = (p.revision, p.group) if p.group else key
            if occurrence not in groups:
                groups.add(occurrence)
                candidates.append(key)
                if len(candidates) == limit:
                    break
        return candidates

    def _mixed_candidates(self, remainder, allowed, limit, at, trace=None):
        """Rank a bounded shortlist for the ordinary component before protecting it."""
        query, ranked = self._rank_keywords(remainder, allowed)
        # An independent protected root must contribute operative text.
        ranked = [(score, key) for score, key in ranked if not self._title_only_heading(allowed[key])]
        candidates = self._keyword_candidates(ranked, allowed, query, limit)
        if len(candidates) < 2:
            return candidates

        # All candidates have positive raw overlap. Reward rarer question
        # terms and penalize matches spread across a long unrelated provision.
        frequency = Counter(term for p in allowed.values() for term in query & words(p.excerpt))
        weights = {term: log1p(len(allowed) / count) for term, count in frequency.items()}
        scores = {}
        for key in candidates:
            parts = self._with_group_parts([key], allowed, at)
            terms = words(''.join(allowed[part].excerpt for part in parts if part in allowed))
            scores[key] = sum(weights[term] for term in sorted(query & terms)) / sqrt(len(query) + len(terms))
        ordered = sorted(candidates, key=lambda key: (allowed[key].authority != 'normative', -scores[key]))
        if trace is not None:
            trace['mixed_partner_candidates'] = [
                dict(seed=key, raw_position=candidates.index(key) + 1, support=round(scores[key], 6))
                for key in ordered]
        winner = ordered[0]
        remaining = sorted((key for key in candidates if key != winner),
                           key=lambda key: allowed[key].authority != 'normative')
        return [winner, *remaining]

    def occurrence_groups(self, *, headings=False):
        """The paged source pickers share canonical occurrence grouping and order."""
        groups = {}
        excluded = NAVIGATION_GROUPS if headings else (*NAVIGATION_GROUPS, *HEADING_GROUPS)
        for passage in self.passages.values():
            if (passage.group or '').startswith(excluded):
                continue
            key = (passage.revision, passage.group or passage.citation_id)
            groups.setdefault(key, []).append(passage)
        result = {}
        for parts in groups.values():
            parts.sort(key=lambda passage: passage.chars or (passage.first_line, passage.last_line))
            result[parts[0].citation_id] = parts
        return result

    def _with_group_parts(self, keys, allowed, at):
        groups = {(allowed[key].revision, allowed[key].group) for key in keys
                  if allowed[key].group}
        if not groups:
            return keys
        parts = {}
        for p in self.passages.values():
            occurrence = (p.revision, p.group)
            if occurrence in groups:
                parts.setdefault(occurrence, []).append((p.chars, self._latest(p.citation_id, at)))
        ordered = {group: [key for _, key in sorted(items)] for group, items in parts.items()}
        return list(dict.fromkeys(part for key in keys for part in
                                  ordered.get((allowed[key].revision, allowed[key].group), [key])))

    @staticmethod
    def _provision_text(parts):
        label = re.escape(parts[0].label)
        excerpt = ''.join(part.excerpt for part in parts).lstrip()
        return re.sub(rf'^(?:(?:clause|paragraph)\s+)?{label}(?=[\s.:–—-])[\s.:–—-]*',
                      '', excerpt, flags=re.I)

    def _neighbour_relationship(self, left, right, parent, allowed, at):
        left_label, right_label = left[0].label.casefold(), right[0].label.casefold()
        text = self._provision_text(right)
        relative = PRECEDING_PROVISION.match(text)
        if (right_label.startswith((left_label+'(', left_label+'.'))
                or (relative and not RELATIVE_SOURCE.match(text, relative.end()))):
            return 'qualification'

        text = re.sub(r'^however,\s+', 'However ', text, flags=re.I)
        expressions = []
        right_refs, _ = self._text_references(right[0], text, expressions=expressions)
        boundary = next((m for m in OPENING_CLAUSE_END.finditer(text)
                         if not any(start <= m.start() < end for start, end, _ in expressions)), None)
        opening_end = boundary.start() if boundary else len(text)
        opening = text[:opening_end]
        after_opening = text[boundary.end():].lstrip() if boundary and boundary[0] == ',' else ''

        left_text = self._provision_text(left)
        if parent[1].startswith('article-'):
            if ARTICLE_EXCLUSION.match(text) or ARTICLE_EXCLUSION.match(after_opening):
                return 'qualification'
            if ARTICLE_DEFINITION_SCOPE.match(left_text) and ARTICLE_DEFINITION_TERM.search(left_text):
                return 'qualification'

        qualification = FOLLOWING_QUALIFICATION.match(text)
        if qualification:
            conditional = qualification['conditional']
            attempted_target = (
                relative or BROAD_POINTER.search(opening) or ENCLOSING_POINTER.search(opening)
                or UNSUPPORTED_SECTION_POINTER.search(opening)
                or any(conditional or TEXT_LABEL.match(opening, ref.end())
                       for ref in TEXT_REFERENCE.finditer(opening))
                or (conditional and PASSAGE_SOURCE_QUALIFIER.search(opening)))
            if not attempted_target:
                if not conditional:
                    return 'related'
                # Repeated wording is useful for late context once ranked
                # independent roots have had their chance to fit.
                lead = WORDS.findall(left_text.lower())
                body = WORDS.findall(after_opening.lower())
                phrases = {pair for pair in zip(lead, lead[1:]) if not STOP.intersection(pair)}
                if not phrases.isdisjoint(zip(body, body[1:])):
                    return 'related'

        if left_label in right_refs:
            target = self._resolve_printed_reference(right[0], left_label, allowed, at)
            if target and set(target) == {part.citation_id for part in left}:
                # A resolved citation can be part of the following clause.
                # Give priority only to an expression ending at the first
                # comma. Longer lists still use the same mandatory reader.
                first = OPENING_CLAUSE_END.search(text)
                if qualification and first and first[0] == ',' and any(
                        end <= first.start() and not text[end:first.start()].strip()
                        and left_label in labels for _, end, labels in expressions):
                    return 'qualification'
                return 'related'
        left_refs, _ = self._text_references(left[0], ''.join(part.excerpt for part in left))
        shared = set(left_refs).intersection(right_refs) - {left_label, right_label}
        if any(self._resolve_printed_reference(right[0], label, allowed, at) for label in shared):
            return 'related'
        return None

    def _surrounding_offers(self, key, allowed, at, *, kind=None):
        """Identify eligible source relationships without allocating evidence space."""
        p = allowed[key]
        occurrence = (p.revision, p.group)
        parts = self._group_index.get(occurrence)
        if not parts or not (parent := self._structural_parent(parts, allowed)):
            return
        for previous, neighbour in zip((True, False), self._neighbours[occurrence]):
            adjacent = self._group_index.get(neighbour)
            if (not adjacent
                    or any(part.citation_id not in allowed or part.authority != p.authority for part in adjacent)
                    or self._structural_parent(adjacent, allowed) != parent):
                continue
            left, right = (adjacent, parts) if previous else (parts, adjacent)
            if (left[-1].chars[1] > right[0].chars[0]
                    or (left[0].revision, left[0].group) in self.structure.boundaries):
                continue
            relationship = self._neighbour_relationship(left, right, parent, allowed, at)
            if relationship and (kind is None or kind == relationship):
                yield adjacent, relationship

    def _with_surrounding_context(self, seeds, included, allowed, at, fits, *, kind=None):
        """Admit optional neighbours only as complete, fitting bundles."""
        for key in seeds:
            if len(included) == self.evidence_budget:
                break
            for adjacent, _ in self._surrounding_offers(key, allowed, at, kind=kind):
                parts = [part.citation_id for part in adjacent]
                if parts[0] in included or len(included) == self.evidence_budget:
                    continue
                added, incomplete, _ = self._evidence_closure(included + parts, allowed, at)
                if added and fits(added, incomplete):
                    included = added
        return included

    @staticmethod
    def _rank_keywords(question, allowed, *, terms=words, excerpts=None):
        query = terms(question)
        ranked = []
        for key, passage in allowed.items():
            if (passage.group or '').startswith('subsection-'):
                continue
            overlap = len(query & terms(passage.excerpt if excerpts is None else excerpts[key]))
            if overlap:
                ranked.append((-overlap, key))
        ranked.sort()
        return query, ranked

    def retrieve(self, scope, context, at, question, selected=None, locator=None, limit=4,
                 *, include_surrounding=True, evidence_fits=None, _keyword_selection=None, _trace=None):
        text(question, 4000)
        require(type(limit) is int and 1 <= limit <= 8)
        if locator is not None:
            text(locator, 96)
        status, collection = self.resolve(scope, context, at, selected)
        result = {'status': status if status != 'selected' else 'no_match', 'collection': None,
                  'as_of': at.isoformat(), 'warning': self.warning, 'evidence': []}
        if collection is None:
            if status == 'clarification_required':
                candidates = {selected} if selected in scope.collections else scope.collections
                result['reason'] = ('retired_applicability' if any(self.collections[key] for key in candidates)
                                    else 'ambiguous_collection')
            return result
        allowed = self._allowed(scope, collection, context, at)
        required = []
        optional = []
        variant_selection = False
        heading_context = []
        requested, ranges, reason = self._requested_locators(question,locator,allowed)
        issues = independent_issues(question)
        remainder = ()
        if issues and not reason:
            # A bare locator can be recognizable only within its own question.
            # Preserve full-request refusals and every requested identifier.
            ordinary = []
            for issue in issues:
                labels, spans, reason = self._requested_locators(issue, None, allowed)
                if reason:
                    break
                if not labels:
                    ordinary.append(issue)
                for label, kinds in labels.items():
                    requested.setdefault(label, set()).update(kinds)
                for span in spans:
                    if span not in ranges:
                        ranges.append(span)
            if requested:
                remainder = tuple(ordinary)
        if _trace is not None and (requested or reason):
            _trace.update(route='exact', requested_locators=list(requested))
        if reason:
            result['status'] = ('clarification_required'
                                if reason in ('multiple_locators','incomplete_locator_expression')
                                else 'unresolved_reference')
            result['reason'] = reason
            return result
        if requested:
            visible = [p for p in self.passages.values()
                       if collection in p.collections and p.state == 'published'
                       and set(p.audiences) & scope.audiences and not p.applicability
                       and (p.start is None or p.start <= at)
                       and self._edition_eligible(p, at)
                       and not (p.group or '').startswith(NAVIGATION_GROUPS)
                       and (p.end is None or p.end >= at or self._latest(p.citation_id,at)!=p.citation_id)]
            active_ranges = []
            for labels,literal,kind in ranges:
                literal_targets = self._exact_targets(literal,{kind} if kind else set(),visible,at)[0] if literal else []
                if not literal_targets:
                    active_ranges.append(labels)
                    continue
                recognized = [self._exact_targets(label,requested[label],visible,at)[0] for label in labels]
                if all(recognized) or len(ranges)!=1 or set(labels)!=set(requested):
                    result.update(status='clarification_required',reason='ambiguous_range')
                    return result
                requested = {literal:{kind} if kind else set()}
            entries = {}
            for label, kinds in requested.items():
                originals, variant, reason = self._exact_targets(label,kinds,visible,at)
                if reason:
                    if reason == 'ambiguous_locator':
                        result['status'] = 'clarification_required'
                    else:
                        result['status'] = 'unresolved_reference'
                    result['reason'] = 'unsupported_range' if any(label in span for span in active_ranges) else reason
                    return result
                entries[label] = originals
                variant_selection |= variant
                # Expand all original continuation parts before mapping each
                # through its reviewed replacement, then check current scope.
                for key in originals:
                    p = self.passages[key]
                    required.extend(self._latest(part.citation_id,at) for part in
                                    self._group_index.get((p.revision,p.group),(p,)))
            for span in active_ranges:
                origins = [self.passages[entries[label][0]] for label in span]
                positions = [p.chars[0] if p.chars else p.first_line for p in origins]
                if len({p.revision for p in origins}) != 1 or positions != sorted(set(positions)):
                    result.update(status='unresolved_reference',reason='unsupported_range')
                    return result
                if all(p.group for p in origins):
                    designator = origins[0].group.rsplit('-',1)[0]
                    siblings = [group[0].chars[0] for (rev,_),group in self._group_index.items()
                                if rev == origins[0].revision and group[0].group.rsplit('-',1)[0] == designator
                                and positions[0] <= group[0].chars[0] <= positions[-1]]
                    parents = {tuple(ref for ref in p.references if (self.passages[ref].group or '').startswith('article-'))
                               for p in origins}
                    if sorted(siblings) != positions or len(parents) != 1:
                        result.update(status='unresolved_reference',reason='unsupported_range')
                        return result
            if any(key not in allowed for key in required):
                result.update(status='clarification_required',reason='required_source_unavailable')
                return result
            context_keys = {key for key in required if allowed[key].group and
                            not allowed[key].group.startswith('paragraph-')}
            required += [key for key,p in allowed.items() if p.chars and context_keys.intersection(p.references)
                         and key not in required]
            if len(remainder) > 1:
                return dict(result, status='clarification_required', reason='mixed_issue_limit')
            if remainder:
                # Reserve the same positive independent occurrence in the
                # standalone and indexed readers before allocating extras.
                partners = self._mixed_candidates(remainder[0], allowed, limit, at, _trace)
                if _trace is not None:
                    _trace.update(route='mixed', mixed_direct_candidates=list(required),
                                  mixed_issue_anchor=partners[0] if partners else None)
                if partners == []:
                    closure, incomplete, reason = self._evidence_closure(self._with_group_parts(required, allowed, at), allowed, at)
                    if reason:
                        return dict(result, status='scope_too_broad' if reason == 'evidence_limit' else 'clarification_required',
                                    reason=reason)
                    return result
                if partners:
                    required.append(partners[0])
                if partners and _keyword_selection is not None:
                    _, ranked = self._rank_keywords(question, allowed)
                    if _trace is not None:
                        _trace['required_candidates'] = required
                    return _keyword_selection(self, result, collection, question, ranked, allowed, at,
                                              include_surrounding, evidence_fits, required=required, issues=remainder, mixed_anchor=partners[0])
                optional = partners[1:] if partners else []
        else:
            query, ranked = self._rank_keywords(question, allowed)
            if _trace is not None:
                _trace['lexical_terms'] = sorted(query)
            if include_surrounding:
                anchors = self._heading_context(ranked, allowed, question)
                if len(anchors) > 1:
                    if _trace is not None:
                        _trace.update(route='heading', heading_candidates=anchors)
                    result.update(status='clarification_required',reason='ambiguous_heading')
                    return result
                if anchors:
                    # The first ID identifies the title carrier. Only its
                    # following provision is operative under this verified title.
                    heading_context = anchors[0][1:]
                    if not heading_context:
                        if _trace is not None:
                            _trace.update(route='heading', heading_candidates=anchors)
                        result.update(status='no_match', reason='heading_content_unavailable')
                        return result
            if heading_context:
                if _trace is not None:
                    _trace.update(route='heading', heading_seeds=heading_context)
                # The exact topic anchor and following groups replace weaker
                # same-document keyword seeds. Retain normative coverage of
                # other relevant documents, without increasing the item limit.
                anchor = heading_context[0]
                candidates = [anchor]
                docs = {allowed[anchor].document}
                for normative_only in (True, False):
                    for _, key in ranked:
                        p = allowed[key]
                        if len(candidates) >= limit:
                            break
                        if p.document not in docs and (not normative_only or p.authority == 'normative'):
                            candidates.append(key)
                            docs.add(p.document)
                            if normative_only:
                                break  # anchor + one other normative document
                required = heading_context
                optional = candidates[1:]
            elif _keyword_selection is not None:
                if _trace is not None:
                    _trace['route'] = 'hybrid'
                return _keyword_selection(self, result, collection, question, ranked, allowed, at,
                                          include_surrounding, evidence_fits, **({'issues': issues} if len(issues) == 2 else {}))
            else:
                candidates = self._keyword_candidates(ranked, allowed, query, limit)
                # A tied top tier is meaningful alternative evidence. Lower
                # scoring lexical candidates are additions, not dependencies.
                scores = {key:score for score,key in ranked}
                required = [key for key in candidates if scores[key] == ranked[0][0]]
                if evidence_fits:
                    normative = [key for key in candidates if allowed[key].authority == 'normative']
                    if normative:
                        # Keep the lexical top tier among normative sources, or
                        # reserve the first normative bundle when commentary
                        # alone matched that tier. Try the other normative
                        # bundles before spending the remainder on commentary.
                        required = [key for key in required if key in normative] or normative[:1]
                    optional = [key for key in dict.fromkeys(normative + candidates) if key not in required]
                else:
                    required = candidates

        omissions = set()

        def fits(keys, incomplete):
            if evidence_fits is None:
                return True
            warning = self.warning + (CROSS_REFERENCE_CAUTION if incomplete else '')
            if optional or remainder:
                # Any skipped bundle can contribute a diagnostic. Reserve
                # space for all categories before admitting optional evidence.
                warning += ''.join(OPTIONAL_OMISSION.values())
            return evidence_fits(dict(result,status='candidate_evidence',collection=collection,
                                      warning=warning,evidence=[allowed[key].public() for key in keys]))

        expanded = self._with_group_parts(required, allowed, at)
        closure, incomplete, reason = self._evidence_closure(
            expanded, allowed, at)
        if _trace is not None:
            _trace.update(required_candidates=required, optional_candidates=optional, bundle_decisions=[])
            if closure is None:
                _trace['required_omission'] = reason
        if closure and not fits(closure,incomplete):
            if _trace is not None:
                _trace['required_omission'] = 'response_size'
            result.update(status='scope_too_broad',reason='evidence_limit')
            return result
        if closure:
            for key in optional:
                parts = self._with_group_parts([key],allowed,at)
                bundle, _, reason = self._evidence_closure(parts, allowed, at)
                if bundle is None:
                    omissions.add(reason)
                    if _trace is not None:
                        _trace['bundle_decisions'].append(dict(seed=key, decision=reason))
                    continue
                added, uncertain, reason = self._evidence_closure(closure+bundle,allowed,at)
                if added is None:
                    omissions.add(reason)
                elif not fits(added,uncertain):
                    omissions.add('response_size')
                    reason = 'response_size'
                else:
                    closure, incomplete = added, uncertain
                if _trace is not None:
                    _trace['bundle_decisions'].append(dict(seed=key, decision=reason or 'selected'))
            if include_surrounding and not variant_selection:
                closure = self._with_surrounding_context(required, closure, allowed, at, fits)
                closure, incomplete, reason = self._evidence_closure(closure, allowed, at)
            if incomplete:
                result['warning'] += CROSS_REFERENCE_CAUTION
            result['warning'] += ''.join(message for reason,message in OPTIONAL_OMISSION.items()
                                         if reason in omissions)
            result.update(status='candidate_evidence', collection=collection, evidence=[allowed[key].public() for key in closure])
        elif required:
            result['status'] = 'scope_too_broad' if remainder and reason == 'evidence_limit' else 'clarification_required'
            result['reason'] = reason or 'evidence_limit'
        return result

    def reopen(self, scope, context, at, collection, citation_id):
        status, resolved = self.resolve(scope, context, at, collection)
        if status != 'selected' or resolved != collection or type(citation_id) is not str or len(citation_id) > 193:
            return None
        allowed = self._allowed(scope, collection, context, at)
        # Exact citation identity, never silently redirect to a replacement revision.
        if not self.citation_available(citation_id, allowed, at):
            return None
        return self._reopen_passage(allowed[citation_id])

    def citation_available(self, citation_id, allowed, at):
        return citation_id in allowed and bool(self._closure_reason(
            [citation_id], allowed, at, enforce_budget=False)[0])

    def _reopen_passage(self, passage, sources=None):
        if sources is None:
            sources = {}
        try:
            if passage.revision not in sources:
                limit = 5 * 1024 * 1024
                raw = read_pinned(self._root, self._source_paths[passage.revision],
                                  passage.file_hash, limit=limit).decode('utf-8')
                sources[passage.revision] = (raw, line_offsets(raw.splitlines(keepends=True)))
            raw, offsets = sources[passage.revision]
            start, end = passage.chars or (offsets[passage.first_line - 1], offsets[passage.last_line])
            if raw[start:end] != passage.excerpt:
                return None
        except (OSError, UnicodeError, CatalogueError):
            return None
        return passage.public()

    def _referenced_context(self, keys, allowed, at):
        return {self._latest(ref, at) for key in keys if allowed[key].group
                for ref in allowed[key].references
                if not (self.passages[ref].group or '').startswith('paragraph-')}

    def validate_evidence(self, scope, context, at, collection, evidence):
        if type(evidence) is not list or not 1 <= len(evidence) <= self.evidence_budget:
            return False
        seen = set()
        status, resolved = self.resolve(scope, context, at, collection)
        if status != 'selected' or resolved != collection:
            return False
        allowed = self._allowed(scope, collection, context, at)
        sources = {}
        for item in evidence:
            if type(item) is not dict or type(item.get('citation_id')) is not str:
                return False
            key = item['citation_id']
            canonical = self._reopen_passage(allowed[key], sources) if key in allowed else None
            if key in seen or canonical is None or item != canonical:
                return False
            seen.add(key)
        context_keys = self._referenced_context(seen, allowed, at)
        # A cited heading supplies context without pulling in its whole structural group.
        closure = self._evidence_closure(self._with_group_parts(seen - context_keys, allowed, at), allowed, at)[0]
        return closure is not None and set(closure) == seen
