"""Deterministic lexical tokens for the experimental hybrid search option."""

from fractions import Fraction
from itertools import groupby
import re
import unicodedata

from catalogue import STOP, UNITS

EXISTING = 'existing'
NORMALIZED = 'normalized-v1'
LEXICAL_REPRESENTATIONS = (EXISTING, NORMALIZED)

FRACTIONS = dict(zip('¼½¾⅐⅑⅒⅓⅔⅕⅖⅗⅘⅙⅚⅛⅜⅝⅞',
                     ('1/4','1/2','3/4','1/7','1/9','1/10','1/3','2/3','1/5','2/5','3/5','4/5',
                      '1/6','5/6','1/8','3/8','5/8','7/8')))
SMALL = {word: value for value, word in enumerate(
    'zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen'.split())}
TENS = dict(zip('twenty thirty forty fifty sixty seventy eighty ninety'.split(), range(20, 100, 10)))
ORDINALS = {word: value for value, word in enumerate(
    'first second third fourth fifth sixth seventh eighth ninth tenth eleventh twelfth thirteenth fourteenth fifteenth sixteenth seventeenth eighteenth nineteenth twentieth'.split(), 1)}
ORDINALS.update({word[:-1] + 'ieth': value for word, value in TENS.items()})
PLURALS = {word + 's': word for word in (
    'employee', 'worker', 'member', 'provision', 'contract', 'notice', 'requirement',
    'exception', 'condition', 'qualification', 'procedure', 'assignment', 'rule',
    'benefit', 'payment', 'second', 'minute', 'hour', 'day', 'week', 'month', 'year',
)} | {'policies': 'policy', 'vacancies': 'vacancy'}
LOCATOR_CUES = frozenset(('article', 'paragraph', 'section', 'subsection', 'clause',
                          'articles', 'paragraphs', 'sections', 'subsections', 'clauses', 'art', 'para', 'sec'))
COMPARISONS = (
    (('no', 'more', 'than'), '<='), (('not', 'more', 'than'), '<='),
    (('no', 'less', 'than'), '>='), (('not', 'less', 'than'), '>='),
    (('at', 'least'), '>='), (('at', 'most'), '<='),
    (('more', 'than'), '>'), (('less', 'than'), '<'),
)
SYMBOLS = frozenset(('>=', '<=', '!=', '=', '<', '>', '+', '-', '$', '£', '€', '¥', '°'))
CLOCK = re.compile(r'[0-9]{1,2}:[0-9]{2}(?::[0-9]{2})?\b')
TRANSLATION = str.maketrans({'\u00a0': ' ', '\u2007': ' ', '\u202f': ' ', '’': "'", '‘': "'", '‐': '-', '‑': '-', '−': '-',
                             '⁄': '/', '∕': '/', '≥': '>=', '≤': '<=', '≠': '!='})
LOCATOR_PART = r'[ \t]*\([a-z0-9]+\)'
IDENTIFIER = re.compile(r'[^\W\d_][\w-]*(?:\.[0-9]+)+(?:(?:' + LOCATOR_PART + r'))*')
LOCATOR_SPACING = re.compile(r'[ \t]+(?=\()')
WORD = r"[^\W\d_]\w*(?:'[^\W\d_]\w*)*"
# Lex the entire numeric spelling before interpreting it. Repeated slashes,
# dashes or fraction glyphs stay together even when the value is ambiguous.
DECIMAL = r'(?:[0-9]+(?:[.,][0-9]+)*|\.[0-9]+)'
GLYPHS = '[' + ''.join(FRACTIONS) + ']'
NUMERIC_PART = rf'(?:{DECIMAL}(?:[ \t]*{GLYPHS}+)?|{GLYPHS}+)'
NUMERIC = (rf'[+-]?(?:[0-9]+[ \t]+(?=[0-9]+[ \t]*/))?{NUMERIC_PART}'
           rf'(?:[ \t]*[/–—-][ \t]*{NUMERIC_PART})*'
           rf'(?:(?:{LOCATOR_PART})+|(?:st|nd|rd|th)\b)?')
NUMBER = re.compile(NUMERIC)
# Capture the entire numeric restatement, including signed and mixed fractions.
NUMERAL_START = r'0-9.' + ''.join(FRACTIONS)
PARENTHETICAL_NUMBER = rf'\([ \t]*[+-]?[{NUMERAL_START}][{NUMERAL_START},/–— \t-]*\)'
SOURCE_MARKER = rf'(?:\((?:[a-z]|[ivxlcdm]+)\)|{PARENTHETICAL_NUMBER})'
NESTED_LABEL = rf'[0-9]+(?:\.[0-9]+)*[a-z]+(?:{LOCATOR_PART})+'
ITEM = re.compile(rf'\r?\n[ \t]*\r?\n|>=|<=|!=|{CLOCK.pattern}|{NESTED_LABEL}|{NUMERIC}|{IDENTIFIER.pattern}|{SOURCE_MARKER}|{WORD}|[^\s]')
LETTER_HYPHEN = re.compile(r'(?<=[^\W\d_])-(?=[^\W\d_])')
UNIT_HYPHEN = re.compile(r'(?<=[0-9' + ''.join(FRACTIONS) + r'])-(?=(?:' +
                         '|'.join(re.escape(alias) for alias in UNITS if alias.isalpha()) + r')\b)')
ORDINAL = re.compile(r'([0-9]+)(st|nd|rd|th)\Z')
DETACHED_MINUS = {'minus', 'negative', '-'}
CARDINAL_VALUE = re.compile(r'[+-]?[0-9]+(?:/[0-9]+)?')
GROUPED = re.compile(r'[0-9]{1,3}(?:,[0-9]{3})+(?:\.[0-9]+)?\Z')


def fold(text):
    # Fold width and decimal digits without turning superscripts into ordinary
    # digits or losing accents. Compatibility folding would merge e.g. m² and m2.
    chars = []
    for char in unicodedata.normalize('NFC', text):
        width = unicodedata.decomposition(char).split()
        if width and width[0] in ('<wide>', '<narrow>'):
            char = unicodedata.normalize('NFKC', char)
        digit = unicodedata.decimal(char, None)
        chars.append(char if digit is None else str(digit))
    return unicodedata.normalize('NFC', ''.join(chars).casefold()).translate(TRANSLATION)


def ordinal(number):
    suffix = 'th' if 11 <= number % 100 <= 13 else {1:'st', 2:'nd', 3:'rd'}.get(number % 10, 'th')
    return f'{number}{suffix}'


MAGNITUDES = {'hundred', 'thousand', 'million', 'billion', 'trillion'}
NUMBER_WORDS = SMALL.keys() | TENS.keys() | MAGNITUDES | {
    'point', 'half', 'halves', 'quarter', 'quarters', 'hundredth', 'thousandth',
    'millionth', 'billionth',
}


def small_cardinal(words):
    if len(words) == 1:
        word = words[0]
        if re.fullmatch(r'[0-9]{1,12}', word):
            return int(word)
        return SMALL.get(word, TENS.get(word))
    if len(words) == 2 and words[0] in TENS and 0 < SMALL.get(words[1], 0) < 10:
        return TENS[words[0]] + SMALL[words[1]]
    return None


def small_ordinal(items):
    if len(items) == 1:
        return ORDINALS.get(items[0])
    if len(items) == 2 and items[0] in TENS and 0 < ORDINALS.get(items[1], 0) < 10:
        return TENS[items[0]] + ORDINALS[items[1]]
    return None


def written_integer(items):
    whole = small_cardinal(items)
    if whole is not None:
        return str(whole)
    order = small_ordinal(items)
    if order is not None:
        return ordinal(order)

    hundreds = 1 if items[0] == 'a' else small_cardinal(items[:1])
    if len(items) >= 2 and hundreds is not None and 0 < hundreds < 10:
        if items[1:] == ['hundredth']:
            return ordinal(100 * hundreds)
        if items[1] == 'hundred':
            tail = items[2:]
            if not tail:
                return str(100 * hundreds)
            if tail[0] == 'and':
                tail = tail[1:]
            rest = small_cardinal(tail)
            if rest is not None and rest < 100:
                return str(100 * hundreds + rest)
            order = small_ordinal(tail)
            if order is not None:
                return ordinal(100 * hundreds + order)

    return None


def written_value(items):
    integer = written_integer(items)
    if integer is not None:
        return integer
    if len(items) >= 4 and items[-3:-1] in (['and', 'a'], ['and', 'one']) and items[-1] in ('half', 'quarter'):
        whole = written_integer(items[:-3])
        if whole is not None and whole.isdecimal():
            return str(int(whole) + Fraction(1, 2 if items[-1] == 'half' else 4))
    if items in (['half'], ['half', 'a'], ['half', 'an']):
        return '1/2'
    if items in (['quarter'], ['quarter', 'a'], ['quarter', 'an']):
        return '1/4'
    if items[0] in SMALL:
        denominator = None
        if len(items) == 2:
            denominator = {'half': 2, 'halves': 2, 'quarter': 4, 'quarters': 4}.get(items[1])
        elif len(items) == 4 and items[2:] in (['of', 'a'], ['of', 'an']):
            denominator = ORDINALS.get(items[1].rstrip('s'))
        if denominator and denominator > 1:
            return str(Fraction(SMALL[items[0]], denominator))
    return None


def numeric_part(word):
    return word in NUMBER_WORDS or word in ORDINALS or NUMBER.fullmatch(word) is not None


def fraction_tail(items):
    if not items:
        return False
    first = items[0]
    if NUMBER.fullmatch(first) and ('/' in first or first[-1] in FRACTIONS):
        return True
    if len(items) == 2:
        last = items[1]
        return (first == 'a' and (last in ('half', 'quarter') or last in ORDINALS)
                or numeric_part(first) and (last in ('half', 'quarter', 'halves', 'quarters') or last in ORDINALS
                    or last.endswith('s') and last[:-1] in ORDINALS))
    return False


def number_end(items, start):
    """Find the end of a numeric expression before deciding whether it is supported."""
    end = start + 1
    first = items[start]
    following = items[end:end + 3]
    if NUMBER.fullmatch(first) and not (
            following and (following[0] in MAGNITUDES or following[0] == 'point'
                           or following[0] == 'and' and fraction_tail(following[1:]))):
        return end
    has_magnitude = first in MAGNITUDES
    while end < len(items):
        word = items[end]
        previous = items[end - 1]
        following = items[end + 1:end + 3]
        if word in UNITS and not (word == 'second' and following and following[0] in UNITS):
            break
        if (numeric_part(word) or word.endswith('s') and word[:-1] in ORDINALS
                and (fraction_tail([previous, word]) or following in (['of', 'a'], ['of', 'an']))):
            has_magnitude |= word in MAGNITUDES
        elif word in ('and', ','):
            # A magnitude may continue across either a comma or ", and".
            comma_and = has_magnitude and items[end:end + 2] == [',', 'and']
            if comma_and:
                following = items[end + 2:end + 4]
            fraction_continues = (word == 'and' or comma_and) and fraction_tail(following)
            magnitude_continues = has_magnitude and following and (
                numeric_part(following[0]) or
                len(following) == 2 and following[0] == 'a' and following[1] in MAGNITUDES)
            if not (fraction_continues or magnitude_continues):
                break
            if comma_and:
                end += 1
        elif word in ('a', 'an') and previous in ('and', ',', 'of', 'half', 'quarter'):
            pass
        elif (word == 'of' and len(following) == 2 and following[0] in ('a', 'an')
              and following[1] in UNITS and (previous.rstrip('s') in ORDINALS
                  or previous in ('half', 'halves', 'quarter', 'quarters'))):
            pass
        else:
            break
        end += 1
    return end


def complete_number(items, start):
    first = items[start]
    if '(' in first:
        return None
    if not numeric_part(first) and not (first == 'a' and start + 1 < len(items) and items[start + 1] in MAGNITUDES):
        return None
    end = number_end(items, start)
    return items[start:end], end


def number_value(parts, *, has_unit):
    if len(parts) == 1 and NUMBER.fullmatch(parts[0]):
        token = parts[0]
        if match := ORDINAL.fullmatch(token):
            if len(match[1]) <= 20:
                candidate = ordinal(int(match[1]))
                return candidate if candidate.endswith(match[2]) else None
            return None
        return quantity(token, has_unit=has_unit)
    return written_value(parts)


def measured_operand(items, index):
    # Attach a detached sign to the operand before comparing any restatement.
    negative = items[index] in DETACHED_MINUS
    start = index + 1 if negative else index
    if start == len(items):
        return None
    expression = complete_number(items, start)
    if expression is None:
        return None
    parts, end = expression
    value = number_value(parts, has_unit=True)
    if negative:
        value = '-' + value if value and re.fullmatch(r'[0-9]+(?:/[0-9]+)?', value) else None
    if (end + 1 < len(items) and re.fullmatch(PARENTHETICAL_NUMBER, items[end])
            and (items[end + 1] in UNITS or items[end + 1] == 'or')):
        numeral = items[end][1:-1].strip()
        if not NUMBER.fullmatch(numeral) or quantity(numeral, has_unit=True) != value:
            value = None
        end += 1
    return parts, end, value


def quantity_terms(items, index):
    expression = measured_operand(items, index)
    if expression is None:
        return None
    parts, end, value = expression
    following = items[end] if end < len(items) else ''
    unit = UNITS.get(following)
    if following == 'or' and end + 1 < len(items) and (not index or items[index - 1] != 'or'):
        alternative = measured_operand(items, end + 1)
        if alternative:
            _, finish, other = alternative
            shared_unit = UNITS.get(items[finish]) if finish < len(items) else None
            if shared_unit and items[finish + 1:finish + 2] != ['or']:
                # A leading detached minus can qualify the whole alternative.
                if items[index] not in DETACHED_MINUS and all(
                        v is not None and CARDINAL_VALUE.fullmatch(v) for v in (value, other)):
                    left, right = (f'{v} {shared_unit}' for v in (value, other))
                    return ((left,) if left == right else (left, 'or', right)), finish + 1
                return (' '.join(items[index:finish + 1]),), finish + 1
    if unit:
        token = f'{value} {unit}' if value is not None else ' '.join(items[index:end + 1])
        finish = end + 1
        # Also recognize a complete restatement with the unit inside parentheses.
        if items[finish:finish + 1] == ['('] and finish + 1 < len(items):
            repeat = measured_operand(items, finish + 1)
            if repeat:
                _, stop, repeated = repeat
                if stop + 1 < len(items) and items[stop] in UNITS and items[stop + 1] == ')':
                    finish = stop + 2
                    if value is None or repeated != value or UNITS[items[stop]] != unit:
                        token = ' '.join(items[index:finish])
        return (token,), finish
    if end != index + len(parts):
        return (' '.join(items[index:end]),), end
    value = number_value(parts, has_unit=False)
    first = parts[0]
    if first == 'one' or (first == 'second' and index and items[index - 1] in ('a', 'an', 'per', 'each', 'every')):
        if len(parts) == 1:
            value = first
    if value is None or (len(parts) > 1 and not ORDINAL.fullmatch(value) and small_cardinal(parts) is None):
        value = ' '.join(parts)
    return (value,), end


def quantity(raw, *, has_unit, locator=False):
    if locator:
        return f'{raw} (literal)' if '/' in raw else raw
    if len(raw) > 40:
        return raw
    sign = raw[0] if raw.startswith(('+', '-')) else ''
    value = raw[len(sign):]
    if value[-1:] in FRACTIONS:
        whole = value[:-1].rstrip()
        if not whole or whole.isascii() and whole.isdecimal():
            return sign + str(Fraction(FRACTIONS[value[-1]]) + int(whole or '0'))
        return raw
    if GROUPED.fullmatch(value) and ('.' in value or value.count(',') > 1):
        value = value.replace(',', '')
    if value.isascii() and value.isdecimal():
        return sign + str(int(value)) if has_unit else sign + value
    if has_unit:
        decimal = re.fullmatch(r'[0-9]*\.[0-9]+', value)
        fraction = re.fullmatch(r'(?:(\d+)[ \t]+)?(\d+)[ \t]*/[ \t]*(\d+)', value)
        if decimal:
            return sign + str(Fraction(value))
        if fraction and int(fraction[3]) and (fraction[1] is None or int(fraction[2]) < int(fraction[3])):
            return sign + str(Fraction(int(fraction[2]), int(fraction[3])) + int(fraction[1] or '0'))
    # Preserve a lone comma, an unqualified dotted identifier or slash form.
    literal = sign + value
    return f'{literal} (literal)' if '/' in literal and not has_unit else literal


def normalized_tokens(text):
    # Empty entries mark punctuation boundaries for exact glossary phrases.
    items = ITEM.findall(UNIT_HYPHEN.sub(' ', LETTER_HYPHEN.sub(' ', fold(text))))
    result = []
    index = 0
    while index < len(items):
        raw = items[index]
        if '(' in raw and raw != '(':
            result.append(LOCATOR_SPACING.sub('', raw))
            index += 1
            continue
        comparison = next(((phrase, symbol) for phrase, symbol in COMPARISONS
                           if tuple(items[index:index + len(phrase)]) == phrase), None)
        if comparison:
            phrase, symbol = comparison
            result.append(symbol)
            index += len(phrase)
            continue
        before = items[index - 1] if index else ''
        locator = before in LOCATOR_CUES or (index >= 2 and before == '.' and items[index - 2] in LOCATOR_CUES)
        if not locator and (prepared := quantity_terms(items, index)):
            tokens, index = prepared
            result.extend(tokens)
            continue
        if NUMBER.fullmatch(raw):
            token = quantity(raw, has_unit=False, locator=locator)
        elif raw == 'cannot' or raw.endswith("n't"):
            verb = {'cannot':'can', "can't":'can', "won't":'will', "shan't":'shall'}.get(raw, raw[:-3])
            result.extend((verb, 'not'))
            index += 1
            continue
        elif raw not in SYMBOLS and not (re.fullmatch(WORD, raw) or IDENTIFIER.fullmatch(raw) or CLOCK.fullmatch(raw)):
            token = ''
        else:
            token = PLURALS.get(raw, raw)
        result.append(token)
        index += 1
    return tuple(result)


def search_terms(tokens):
    return {token for token in tokens if token and token not in STOP}


def phrase_sequences(expansions, tokenize=normalized_tokens):
    # Parenthetical alternatives and sentence punctuation separate phrases.
    phrases = set()
    for expansion in expansions:
        for nonempty, part in groupby(tokenize(expansion), bool):
            if nonempty and len(phrase := tuple(part)) > 1:
                phrases.add(phrase)
    return phrases
