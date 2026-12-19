"""Derived semantic inputs for the administrator diagnostic only."""
import re
import unicodedata

from lexical_normalization import NUMBER_WORDS, ORDINALS, UNITS, normalized_tokens

REPRESENTATIONS = ('A', 'B', 'C')
CURRENT_ASK = dict(representation='B', allocation='relevance-first')
ALLOCATIONS = ('relevance-first', 'article-diversity')
EVIDENCE_BUDGETS = ('current', '12', '16', '24', '32')
SCOPE_WORDS = re.compile(
    r"\b(?:not|no|never|without|unless|except|if|only|cannot|\w+n['’]t|must|shall|may|"
    r"all|any|every|each|and|or|neither|nor|either|required|mandatory|optional|prohibited|"
    r"(?:in)?eligib(?:le|ility)|(?:un)?authorized|(?:dis)?qualified|"
    r"(?:mon|tues|wednes|thurs|fri|satur|sun)days?|"
    r"before|after|within|until|by|during|since|through|deadline|noon|midnight|"
    r"up to|prior to|at most|at least|earlier|later|fewer|greater|less|more|than|"
    r"minimum|maximum|between|under|over|above|below|beyond|equal|exceed(?:s|ed|ing)?)\b",
    re.I,
)
PROTECTED_SYMBOLS = {'<', '>', '<=', '>=', '=', '!=', '-'}
EXPLICIT_OBJECT = re.compile(r'\s+(?:my|your|his|her|its|our|their|this|that|these|those|the|a|an)\b', re.I)


def phrase_pattern(phrase):
    parts = re.split(r'[^\S\r\n]+', phrase.strip())
    return re.compile(r'(?<!\w)' + r'[^\S\r\n]+'.join(map(re.escape, parts)) + r'(?!\w)', re.I)


def has_arithmetic_symbol(text):
    # Include mathematical symbols and common ASCII operators even when
    # lexical tokenization discards them and both operands are words.
    # Comparators have established word equivalents in normalized_tokens.
    return any(char not in '<>=≤≥≠' and (unicodedata.category(char) == 'Sm' or char in '*/%^·')
               for char in text)


def protected_phrase(text, tokens):
    return bool(SCOPE_WORDS.search(' '.join(text.split())) or any(
        token in PROTECTED_SYMBOLS or any(word in NUMBER_WORDS or word in ORDINALS or word in UNITS
                                         or any(char.isdecimal() for char in word) for word in token.split())
        for token in tokens))


def normalized_question(question, glossary):
    occupied = [False] * len(question)
    replacements, retained = [], {}
    for term, meaning in sorted(glossary.items(), key=lambda pair: (-len(pair[0]), pair[0].casefold())):
        for match in phrase_pattern(term).finditer(question):
            start, end = match.span()
            if any(occupied[start:end]):
                continue
            occupied[start:end] = [True] * (end - start)
            before, after = normalized_tokens(match[0]), normalized_tokens(meaning)
            # A condition's subject and order can matter as much as its value.
            # Substitute a protected phrase only if its whole token sequence agrees.
            # Empty lexical tokens discard punctuation, including mathematical
            # operators. They cannot establish semantic equivalence.
            same_spelling = match[0].casefold() == meaning.casefold()
            if has_arithmetic_symbol(match[0]) or has_arithmetic_symbol(meaning):
                changed_condition = not same_spelling
            else:
                equivalent = before == after and ('' not in before or same_spelling)
                changed_condition = not equivalent and (
                    protected_phrase(match[0], before) or protected_phrase(meaning, after))
            # Keep the original wording when a literal replacement drops a
            # tense cue or supplies an object next to the question's own object.
            loses_past = term.lower().startswith('got ') and meaning.lower().startswith('being ')
            doubles_object = re.search(r'\banother\s+\w+[.!]?$', meaning, re.I) and EXPLICIT_OBJECT.match(question, end)
            if changed_condition or loses_past or doubles_object:
                retained[term] = meaning
            else:
                replacements.append((start, end, meaning))
    parts, cursor = [], 0
    for start, end, meaning in sorted(replacements):
        parts.extend((question[cursor:start], meaning))
        cursor = end
    parts.append(question[cursor:])
    return ''.join(parts), retained


def semantic_work(work, representation):
    """Leave the authenticated question and context object intact."""
    if representation == 'B':
        return work
    if representation == 'A':
        return dict(work, terminology={})
    original = work['question']
    question, retained = normalized_question(original, work.get('terminology', {}))
    prepared = dict(work, question=question, terminology=retained)
    return prepared
