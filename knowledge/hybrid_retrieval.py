"""Bounded hybrid candidate selection using canonical published dependencies."""
from collections import Counter
from functools import cache
from itertools import zip_longest
import math
import re

import semantic_diagnostics as semantic
from catalogue import (ARTICLE_EXCLUSION, Catalogue, CROSS_REFERENCE_CAUTION, MAX_EVIDENCE, MAX_PUBLISHED_EVIDENCE,
                       NAVIGATION_GROUPS, OPTIONAL_OMISSION, STOP, WORDS, words)
from lexical_normalization import EXISTING, NORMALIZED, normalized_tokens, phrase_sequences, search_terms
from openai_adapter import require
from openai_embeddings import vector_bytes

POOL = 96
CONTEXTUAL_CANDIDATES = POOL // 3
ARTICLE_FOCUS_WINDOW = 12
PROTECTED_FAMILY_OFFERS = 4
TRACE_MATCH_LIMIT = 12
EXISTING_SCORING = 'existing'
BM25 = 'bm25'
LEXICAL_SCORERS = (EXISTING_SCORING, BM25)
BALANCED = 'balanced'
FUSION_WEIGHTS = {BALANCED: (1, 1), 'lexical-first': (2, 1), 'semantic-first': (1, 2)}
ARTICLE_PROMOTIONS = ('on', 'off')
BM25_K1 = 1.2
BM25_B = 0.75


def readable_identifier(value):
    return re.sub(r'[-_]+', ' ', value)


def search_context(work):
    terminology = work.get('terminology', {})
    # Keep multiword expressions ahead of their shorter local aliases.
    for term in sorted(terminology, key=lambda item: (-len(item), item.casefold())):
        meaning = terminology[term]
        yield 'Glossary', f'{term}: {meaning}'


def occurrence(passage):
    return passage.revision, passage.group or passage.citation_id


def searchable(passage):
    return not (passage.group or '').startswith((*NAVIGATION_GROUPS, 'subsection-'))


def top(ranking, allowed):
    selected = {}
    for key in ranking:
        entry = allowed[key]
        if searchable(entry):
            selected.setdefault(occurrence(entry),key)
            if len(selected)==POOL:
                break
    return selected


def lexical_features(question, expansions, tokenize):
    if tokenize:
        terms = set().union(*(search_terms(tokenize(text)) for text in (question, *expansions)))
        phrases = {' '.join(phrase): '\0'.join(phrase)
                   for phrase in sorted(phrase_sequences(expansions, tokenize))}
    else:
        terms = words(' '.join([question, *expansions]))
        # Retain the original recognition of multiword glossary meanings.
        phrases = {}
        for meaning in expansions:
            for part in re.split(r'[()]', meaning):
                tokens = re.findall(r'\w+', part.casefold())
                if len(tokens) > 1:
                    phrase = ' '.join(tokens)
                    phrases[phrase] = phrase
    return terms, phrases


def lexical_input(question, terminology, representation):
    tokenize = normalized_tokens if representation == NORMALIZED else None
    terms, phrases = lexical_features(question, tuple((terminology or {}).values()), tokenize)
    base = search_terms(tokenize(question)) if tokenize else words(question)
    return dict(terms=sorted(base), weighted_terms=sorted(terms), glossary_phrases=sorted(phrases))


def match_detail(matched, weights):
    terms = sorted(matched, key=lambda term: (-weights[term], term))
    return dict(terms={term: weights[term] for term in terms[:TRACE_MATCH_LIMIT]},
                omitted_terms=max(0, len(terms) - TRACE_MATCH_LIMIT))


def lexical_weights(question, allowed, expansions=(), trace=None, *, tokenize=None, matches_out=None, excerpts=None):
    query, phrases = lexical_features(question, expansions, tokenize)
    matches = {}
    separator = '\0' if tokenize else ' '
    for key, passage in allowed.items():
        excerpt = passage.excerpt if excerpts is None else excerpts[key]
        tokens = tokenize(excerpt) if tokenize else None
        matched = query & (search_terms(tokens) if tokenize else words(excerpt))
        if phrases and matched:
            text = tokens if tokenize else re.findall(r'\w+', excerpt.casefold())
            search = separator + separator.join(text) + separator
            matched.update(phrase for phrase, pattern in phrases.items()
                           if separator + pattern + separator in search)
        matches[key] = matched
    frequency = Counter(word for terms in matches.values() for word in terms)
    term_weights = {word: math.log1p(len(allowed) / count) * (0.5 if word in phrases else 1)
                    for word, count in frequency.items()}
    if trace is not None:
        trace.update(terms=sorted(query), phrases=sorted(phrases), matched_term_weights=term_weights)
    if matches_out is not None:
        matches_out.update(matches)
    return {key: sum(term_weights[word] for word in sorted(terms))
            for key, terms in matches.items() if terms}


def weighted_occurrences(question, allowed, terminology=None, trace=None, *, tokenize=None, excerpts=None):
    term_trace = {} if trace is not None else None
    base_matches = {} if trace is not None else None
    weights = lexical_weights(question, allowed, tuple((terminology or {}).values()), term_trace,
                              tokenize=tokenize, matches_out=base_matches, excerpts=excerpts)
    candidates = top(sorted(weights, key=lambda key: (-weights[key], key)), allowed)
    if trace is not None:
        trace.update(base=term_trace, scores={key:weights[key] for key in candidates.values()})
    if trace is not None:
        trace['candidate_matches'] = {
            key: dict(base=match_detail(base_matches[key], term_trace['matched_term_weights']),
                      base_score=weights[key])
            for key in list(candidates.values())[:TRACE_MATCH_LIMIT]
        }
    return candidates


def bm25_occurrences(question, allowed, terminology=None, trace=None, *, tokenize=None, excerpts=None):
    expansions = tuple((terminology or {}).values())
    separator = '\0' if tokenize else ' '
    phrase_patterns = {}

    def features(query, meanings):
        terms, phrases = lexical_features(query, meanings, tokenize)
        for name, pattern in phrases.items():
            phrase_patterns[('phrase', name)] = re.compile(
                '(?=' + re.escape(separator + pattern + separator) + ')')
        return {('term', term) for term in terms} | {('phrase', name) for name in phrases}

    topical = features(question, expansions)
    wanted_terms = {text for kind, text in topical if kind == 'term'}

    # Passages counted here are the same eligible search units used by hybrid
    # selection, before occurrence deduplication and candidate truncation.
    lengths, frequencies = {}, {}
    for key, passage in allowed.items():
        if not searchable(passage):
            continue
        excerpt = passage.excerpt if excerpts is None else excerpts[key]
        tokens = tokenize(excerpt) if tokenize else WORDS.findall(excerpt.lower())
        terms = [term for term in tokens if term and term not in STOP]
        lengths[key] = len(terms)
        counts = Counter(('term', term) for term in terms if term in wanted_terms)
        if phrase_patterns:
            phrase_tokens = tokens if tokenize else re.findall(r'\w+', excerpt.casefold())
            text = separator + separator.join(phrase_tokens) + separator
            for feature, pattern in phrase_patterns.items():
                count = sum(1 for _ in pattern.finditer(text))
                if count:
                    counts[feature] = count
        frequencies[key] = counts

    document_count = len(lengths)
    average_length = sum(lengths.values()) / document_count if document_count else 0.0
    document_frequencies = Counter(feature for counts in frequencies.values() for feature in counts)
    idf = {feature: math.log1p((document_count - df + 0.5) / (df + 0.5))
           for feature, df in document_frequencies.items()}

    scores = {}
    details = {}
    for key, counts in frequencies.items():
        if not topical.intersection(counts):
            continue
        length_ratio = lengths[key] / average_length if average_length else 0.0
        norm = BM25_K1 * (1 - BM25_B + BM25_B * length_ratio)
        components = {feature: idf[feature] * (tf * (BM25_K1 + 1) / (tf + norm))
                      * (0.5 if feature[0] == 'phrase' else 1) for feature, tf in counts.items()}
        base = sum(components[feature] for feature in sorted(topical & counts.keys()))
        scores[key] = base
        if trace is not None:
            details[key] = components, base
    order = top(sorted(scores, key=lambda key: (-scores[key], key)), allowed)

    if trace is not None:
        def matches(key, features, components):
            ordered = sorted(features & components.keys(), key=lambda feature: (-components[feature], feature))
            return dict(matches=[dict(kind=kind, text=text, tf=frequencies[key][kind, text],
                                      df=document_frequencies[kind, text], idf=idf[kind, text],
                                      contribution=components[kind, text])
                                 for kind, text in ordered[:TRACE_MATCH_LIMIT]],
                        omitted_terms=max(0, len(ordered) - TRACE_MATCH_LIMIT))

        candidates = {}
        for key in list(order.values())[:TRACE_MATCH_LIMIT]:
            components, base = details[key]
            candidates[key] = dict(passage_length=lengths[key], base_score=base,
                base=matches(key, topical, components))
        trace.update(k1=BM25_K1, b=BM25_B, documents=document_count, average_length=average_length,
                     phrase_factor=0.5, scores={key: scores[key] for key in order.values()},
                     candidate_matches=candidates)
    return order

def definition_anchors(question, allowed):
    asked = re.fullmatch(r"\s*(?:define|what (?:is|does))\s+(.+?)[?.!]*\s*", question, re.I)
    if not asked:
        return []
    term = re.sub(r"^(?:an?|the)\s+|\s+mean$", "", asked[1].strip(), flags=re.I)
    term = " ".join(term.casefold().strip("\"'").split())
    if not term:
        return []
    pattern = re.compile(r"(?m)^\s*(?:[A-Z][.)]?\s+|\([a-z0-9]+\)\s+)?"
                         + re.escape(term).replace(r"\ ", r"[ \t]+") + r"\s*[:—–]", re.I)
    hits = {occurrence(p): key for key, p in allowed.items()
            if p.authority == 'normative' and pattern.search(p.excerpt)}
    return list(hits.values()) if len(hits) == 1 else []


def governing_article(passage, allowed):
    if (not passage.chars or passage.authority != 'normative'
            or not (passage.group or '').startswith('paragraph-')):
        return None
    parents = {occurrence(parent) for ref in passage.references
               if (parent := allowed.get(ref)) and parent.revision == passage.revision
               and (parent.group or '').startswith('article-') and parent.chars
               and parent.chars[0] < passage.chars[0]}
    return next(iter(parents)) if len(parents) == 1 else None


def leading_article(pool, allowed):
    """Find a single article with repeated strong provision matches."""
    strong = {}
    for rank, key in enumerate(pool[:ARTICLE_FOCUS_WINDOW]):
        passage = allowed[key]
        if article := governing_article(passage, allowed):
            strong.setdefault(article, {})[occurrence(passage)] = rank
    leaders = [(article, hits) for article, hits in strong.items()
               if len(hits) >= ARTICLE_FOCUS_WINDOW // 2 and min(hits.values()) < 4]
    return leaders[0] if len(leaders) == 1 else (None, {})


def article_candidates(pool, allowed, fused, weighted, trace=None, *, reserved=()):
    article, anchors = leading_article(pool, allowed)
    if article is None:
        return pool
    siblings = sorted((p for p in allowed.values() if governing_article(p, allowed) == article),
                      key=lambda p: p.chars)
    groups = list(dict.fromkeys(map(occurrence, siblings)))
    fused_ranks = {group: rank for rank, group in enumerate(fused)}
    topical = set(list(weighted)[:ARTICLE_FOCUS_WINDOW])
    gaps = []
    for left, middle, right in zip(groups, groups[1:], groups[2:]):
        if left in anchors and right in anchors and middle in topical and fused_ranks[middle] >= 8:
            neighbour = min((left, right), key=anchors.get)
            gaps.append((anchors[left] + anchors[right], fused_ranks[middle], neighbour, middle))
    if not gaps:
        return pool

    # Promote one locally supported gap with its strongest neighbour. Only this article's slots move.
    _, _, neighbour, middle = min(gaps)
    slots = [i for i, key in enumerate(pool) if governing_article(allowed[key], allowed) == article]
    neighbour, gap = fused[neighbour], fused[middle]
    remaining = [pool[i] for i in slots if pool[i] not in (neighbour, gap)]
    victim = None
    if gap not in pool:
        victim = next((key for key in reversed(remaining)
                       if occurrence(allowed[key]) not in reserved), None)
        if victim is None:
            if trace is not None:
                trace['promotion_priority'] = dict(stage='article_promotion', reason='no_unreserved_victim', role='optional',
                                                   seed=gap, before=None, after=None)
            return pool
        remaining.remove(victim)
    result = pool.copy()
    for slot, key in zip(slots, [neighbour, gap, *remaining]):
        result[slot] = key
    if trace is not None:
        trace['article_promotion'] = dict(article=article, neighbour=neighbour, gap=gap, previous_pool=pool)
        trace['promotion_priority'] = dict(stage='article_promotion', reason='weighted_article_gap', role='optional',
            seed=gap, before=pool.index(gap) + 1 if gap in pool else None, after=result.index(gap) + 1,
            supporting_seed=neighbour, supporting_before=pool.index(neighbour) + 1,
            supporting_after=result.index(neighbour) + 1,
            displaced=victim, displaced_before=pool.index(victim) + 1 if victim else None)
    return result


def semantic_scores(allowed, index, query_vector):
    q = vector_bytes(query_vector, index.config.dimensions)
    scored = []
    indexed_rows = dict(index.publication.rows)
    for key, passage in allowed.items():
        if not searchable(passage):
            continue
        require(indexed_rows.get(key) == passage.excerpt_hash and key in index.vectors,
                'embedding_index_source_changed')
        vector = vector_bytes(index.vectors[key], index.config.dimensions)
        similarity = math.fsum(x*y for x, y in zip(q, vector)) / math.hypot(*vector)
        scored.append((-similarity, key))
    return sorted(scored)


def rank_channels(ranked, allowed, index, query_vector, *, question, terminology,
                  trace, lexical_representation, lexical_scoring, scored, excerpts=None):
    if scored is None:
        scored = semantic_scores(allowed, index, query_vector)
    tokenize = cache(normalized_tokens) if lexical_representation == NORMALIZED else None
    semantic = top((key for _, key in scored), allowed)
    lexical_terms = search_terms(tokenize(question)) if tokenize else words(question)
    weighted_trace = {} if trace is not None else None
    if lexical_scoring == BM25:
        lexical = {}
        weighted = bm25_occurrences(question, allowed, terminology, weighted_trace, tokenize=tokenize, excerpts=excerpts)
        rankings = ((BM25, weighted, 1), ('semantic', semantic, 1))
    else:
        if tokenize or excerpts is not None:
            terms = (lambda text: search_terms(tokenize(text))) if tokenize else words
            _, ranked = Catalogue._rank_keywords(question, allowed, terms=terms, excerpts=excerpts)
        lexical = top((key for _, key in ranked), allowed)
        weighted = weighted_occurrences(question, allowed, terminology, weighted_trace, tokenize=tokenize, excerpts=excerpts)
        # The two legacy lexical rankings share the semantic ranking's weight.
        rankings = (('lexical', lexical, 0.5 if weighted else 1), ('weighted', weighted, 0.5), ('semantic', semantic, 1))

    if trace is not None:
        ranked_keys = set().union(*(ranking.values() for _, ranking, _ in rankings))
        semantic_keys = set(semantic.values())
        trace.update(lexical_terms=sorted(lexical_terms), lexical_scoring=lexical_scoring,
                     semantic_scores={key:-score for score,key in scored if key in semantic_keys},
                     ranked_sources={key:dict(label=allowed[key].label, title=allowed[key].title)
                                     for key in ranked_keys})
        if lexical_scoring == BM25:
            trace['bm25'] = weighted_trace
        else:
            matcher = (lambda excerpt: search_terms(tokenize(excerpt))) if tokenize else words
            overlap_weights = dict.fromkeys(lexical_terms, 1)
            lexical_keys = set(lexical.values())
            trace.update(weighted_lexical=weighted_trace,
                         lexical_matches={key: match_detail(lexical_terms & matcher(allowed[key].excerpt if excerpts is None else excerpts[key]),
                                                            overlap_weights)
                                          for key in list(lexical.values())[:TRACE_MATCH_LIMIT]},
                         lexical_scores={key:-score for score,key in ranked if key in lexical_keys})
    return rankings


def fuse_rankings(rankings, allowed, *, contextual=False, fusion_weight=BALANCED, article_aware=True,
                  reserve=True, trace=None):
    """Fuse the production channel lists and apply the existing bounded reserve and promotion."""
    channels = {name: ranking for name, ranking, _ in rankings}
    semantic = channels['semantic']
    lexical = channels.get('lexical', {})
    weighted = channels.get(BM25, channels.get('weighted', {}))
    lexical_weight, semantic_weight = FUSION_WEIGHTS[fusion_weight]
    weights = {name: weight * (semantic_weight if name == 'semantic' else lexical_weight)
               for name, _, weight in rankings}
    scores = {}
    for name, ranking, _ in rankings:
        for rank, group in enumerate(ranking, 1):
            scores[group] = scores.get(group, 0.0) + weights[name] / (60 + rank)
    groups = sorted(scores, key=lambda group: (-scores[group], group))
    fused = {group: semantic.get(group) or weighted.get(group) or lexical[group] for group in groups}
    # Protect single-channel matches within the same total pool size.
    weighted_slots = CONTEXTUAL_CANDIDATES if contextual else 4
    reserved = (list(lexical)[:4] + list(semantic)[:4] + list(weighted)[:weighted_slots]) if reserve else []
    chosen = set(reserved)
    for group in groups:
        if len(chosen) == POOL:
            break
        chosen.add(group)
    pool = [key for group, key in fused.items() if group in chosen]
    if trace is not None:
        trace.update(fusion=dict(rank_constant=60, weights=weights, article_promotion=article_aware,
                                 reserve=reserve, reserved=[fused[g] for g in dict.fromkeys(reserved)],
                                 reserved_only=[fused[g] for g in groups[POOL:] if g in chosen],
                                 pre_promotion=pool))
    if article_aware:
        pool = article_candidates(pool, allowed, fused, weighted, trace, reserved=set(reserved))
    return {**{name: list(ranking.values()) for name, ranking, _ in rankings}, 'hybrid': pool}


def candidate_rankings(ranked, allowed, index, query_vector, *, question, terminology=None,
                       trace=None, article_aware=True, lexical_representation=EXISTING,
                       lexical_scoring=EXISTING_SCORING, scored=None, fusion_weight=BALANCED,
                       channel_cache=None, channel_key=None, excerpts=None):
    cached = channel_cache.get(channel_key) if channel_cache is not None else None
    if cached is None:
        channel_trace = {} if trace is not None else None
        channels = rank_channels(ranked, allowed, index, query_vector, question=question,
                                 terminology=terminology, trace=channel_trace,
                                 lexical_representation=lexical_representation, lexical_scoring=lexical_scoring,
                                 scored=scored, excerpts=excerpts)
        if channel_cache is not None:
            channel_cache[channel_key] = (channels, channel_trace)
    else:
        channels, channel_trace = cached
    if trace is not None:
        trace.update(channel_trace)
    rankings = fuse_rankings(channels, allowed, contextual=bool(terminology),
                            fusion_weight=fusion_weight, article_aware=article_aware, trace=trace)
    if trace is not None:
        trace['rankings'] = rankings
    return rankings


def allocation_order(pool, allowed, *, anchors=(), relevance_first=True):
    def family(key):
        passage = allowed[key]
        return next((ref for ref in passage.references if ref in allowed and
                     allowed[ref].revision == passage.revision and allowed[ref].group and
                     not allowed[ref].group.startswith(('paragraph-', 'subsection-'))), key)

    primary, additional, contextual = [], [], []
    counts = Counter()
    _, leading = leading_article(pool, allowed) if relevance_first else (None, {})
    for key in pool:
        if allowed[key].authority != 'normative':
            contextual.append(key)
            continue
        parent = family(key)
        counts[parent] += 1
        # Strong provision matches keep their fused order within the first pass.
        # The usual diversity order still applies to the rest of the pool.
        keep_rank = bool(leading) and occurrence(allowed[key]) in leading
        (primary if counts[parent] <= 2 or keep_rank else additional).append(key)
    return list(dict.fromkeys([*anchors, *primary, *additional, *contextual]))


def related_exclusions(pool, allowed):
    """Find explicit same-article exclusions supported by multiple discovery hits."""
    parents = {}
    for key in pool[:ARTICLE_FOCUS_WINDOW]:
        passage = allowed[key]
        if parent := governing_article(passage, allowed):
            parents.setdefault(parent, set()).add(occurrence(passage))
    found = {}
    for key, p in allowed.items():
        article = governing_article(p, allowed)
        if len(parents.get(article, ())) < 2:
            continue
        # Strip only the verified printed label. Dropping an arbitrary word
        # could turn "If this article does not apply ..." into an exclusion.
        body = p.excerpt.lstrip()
        fields = body.split(None, 1)
        if p.label and len(fields) == 2 and fields[0].rstrip('.:').casefold() == p.label.casefold():
            body = fields[1]
        if ARTICLE_EXCLUSION.match(body):
            found.setdefault(article, []).append(key)
    return found


def issue_rankings(issues, allowed, terminology, *, tokenize=None, excerpts=None):
    result = []
    for issue in issues:
        terms = {term: meaning for term, meaning in (terminology or {}).items()
                 if re.search(r'(?<!\w)' + re.escape(term) + r'(?!\w)', issue, re.I)}
        result.append(bm25_occurrences(issue, allowed, terminology=terms, tokenize=tokenize,
                                       excerpts=excerpts))
    return result


def preferred_seeds(pool, allowed, issue_lists, *, exclusions, discovery, anchors=(), trace=None):
    found = related_exclusions(discovery, allowed) if exclusions else {}
    offers = [(key, 'definition_anchor', 'question') for key in anchors]
    issue_offers = [[(key, 'independent_issue', number) for key in list(row.values())[:4]]
                    for number, row in enumerate(issue_lists, 1)]
    offers.extend(offer for row in zip_longest(*issue_offers) for offer in row if offer is not None)

    preferred = offers.copy()
    for key in dict.fromkeys([*anchors, *pool]):
        preferred.append((key, 'ranked', None))
        exclusions_here = found.pop(governing_article(allowed[key], allowed), ())
        # When distinct exceptions compete, keep their independent retrieval order.
        if len(exclusions_here) == 1:
            offer = (exclusions_here[0], 'explicit_article_exclusion', key)
            preferred.append(offer)
            offers.append(offer)

    unique = {}
    for key, _, _ in preferred:
        unique.setdefault(occurrence(allowed[key]), key)
        if len(unique) == POOL:
            break
    result = list(unique.values())
    if trace is not None:
        prior = {key: position for position, key in enumerate(pool, 1)}
        final = {key: position for position, key in enumerate(result, 1)}
        prior_groups = {occurrence(allowed[key]): key for key in reversed(pool)}
        # Attribute newly occupied slots to free capacity, then to displaced
        # ranked seeds from the tail. A new representative uses its own slot.
        vacancies = iter([None] * max(0, POOL - len(prior_groups))
                         + [key for group, key in prior_groups.items() if group not in unique])
        changes = []
        introduced = set()
        for key, reason, origin in offers:
            group = occurrence(allowed[key])
            chosen = unique.get(group)
            former = prior_groups.get(group)
            victim = None
            if chosen == key and group not in introduced:
                if former != key:
                    victim = former or next(vacancies, None)
                introduced.add(group)
            changes.append(dict(stage='seed_priority', reason=reason, role='optional', origin=origin, seed=key,
                                before=prior.get(key), after=final.get(key),
                                disposition=('kept' if chosen == key else 'deduplicated' if chosen else 'seed_cap'),
                                displaced=victim, displaced_before=prior.get(victim)))
        trace['seed_priorities'] = changes
    return result


def prioritize_protected_families(cat, allowed, discovery, pool, protected, required, seed_priorities):
    """Move discovered relatives up the ordinary queue using canonical occurrence order."""
    @cache
    def family(group):
        parts = cat._group_index.get(group, ())
        if not (group[1].startswith('paragraph-') and parts and all(
                part.citation_id in allowed and part.authority == 'normative' for part in parts)):
            return None
        parent = cat._structural_parent(parts, cat.passages)
        if (parent and parent[1].startswith('article-') and
                cat._structural_parent(parts, allowed) == parent):
            return parent
        return None

    anchors, neighbours = {}, {}
    for key in protected:
        group = occurrence(allowed[key])
        parent = family(group)
        if parent is None:
            continue
        anchors.setdefault(parent, key)
        for nearby in cat._neighbours[group]:
            neighbours.setdefault((parent, nearby), key)
    if not anchors:
        return pool, []

    early = {row['seed'] for row in seed_priorities if row['disposition'] == 'kept'
             and row['reason'] in ('definition_anchor', 'independent_issue')}
    ordinary = {occurrence(allowed[key]): key for key in pool if key not in early and key not in required}
    adjacent, siblings = [], []
    for key in discovery:
        group = occurrence(allowed[key])
        seed = ordinary.pop(group, None)
        if seed is None or (parent := family(group)) not in anchors:
            continue
        if anchor := neighbours.get((parent, group)):
            adjacent.append(dict(seed=seed, anchor=anchor, family=parent, reason='adjacent'))
        else:
            siblings.append(dict(seed=seed, anchor=anchors[parent], family=parent, reason='sibling'))
    offers = (adjacent + siblings)[:PROTECTED_FAMILY_OFFERS]
    promoted = {row['seed']: row for row in offers}
    return [*(key for key in pool if key in early), *promoted,
            *(key for key in pool if key not in early and key not in promoted)], offers


def protected_family_trace(offers, baseline, selected, prior, evidence):
    def index(trace):
        return {row['seed']: (pos, row) for pos, row in enumerate(trace['bundle_decisions'], 1)}

    before, after = index(baseline), index(selected)
    for offer in offers:
        seed = offer['seed']
        position, decision = after[seed]
        outcome = decision['decision']
        marginal = decision.get('marginal_required_records', decision.get('refused_marginal_records'))
        offer.update(before=before[seed][0], after=position, decision=outcome,
                     required_bundle=decision.get('bundle'),
                     marginal_required_records=0 if outcome == 'already_covered' else marginal)
    kept = {row['citation_id'] for row in evidence['evidence']}
    return dict(offers=offers, displaced_roots=[key for key, (_, row) in before.items()
                 if row['decision'] == 'selected' and after[key][1]['decision'] != 'selected'],
                displaced_records=[row['citation_id'] for row in prior['evidence'] if row['citation_id'] not in kept])


def retrieve(reader, work, index, query_vector=None, *, evidence_budget=24, request_fits=None,
             trace=None, article_aware=True, relevance_first=True, lexical_representation=EXISTING,
             lexical_scoring=EXISTING_SCORING, ranking_cache=None, semantic_cache=None,
             fusion_weight=BALANCED, hybrid_evidence_budget=None, issue_aware=True,
             include_exclusions=True, scoped_lexical=False, bundle_strategy='greedy',
             qualification_timing='immediate', semantic_passes=None, semantic_run=None,
             protected_family_priority=False, protection_candidate_limit=semantic.PANEL, bind_evidence=None):
    """Trusted request context only; the browser supplies neither index nor vector."""
    require(hybrid_evidence_budget is None or (type(hybrid_evidence_budget) is int
            and MAX_EVIDENCE <= hybrid_evidence_budget <= MAX_PUBLISHED_EVIDENCE), 'invalid_evidence_budget')
    located_payload = None

    def semantic_payload(locate):
        nonlocal located_payload
        located_payload = locate

    def factory(directory, catalogue_digest, *, allow_real):
        require(directory.name=='snapshot-published-'+index.publication.snapshot and
                catalogue_digest==index.publication.catalogue_digest,'embedding_publication_changed')

        class HybridCatalogue(Catalogue):
            def retrieve(self,*args,**kwargs):
                result = super().retrieve(*args,**kwargs,_keyword_selection=select,_trace=trace)
                if trace is not None:
                    passages = [self.passages[item['citation_id']] for item in result['evidence']]
                    keys = [p.citation_id for p in passages]
                    selected = set(keys)
                    headings = set(self.structural_headings(keys, requested=trace.get('required_candidates', ())))
                    trace['evidence_counts'] = dict(substantive_passages=len(keys) - len(headings),
                                                    structural_headings=len(headings), total_records=len(keys))
                    trace['selected_structure'] = [dict(citation_id=p.citation_id, group=p.group,
                        structural_only=p.citation_id in headings,
                        selected_references=[ref for ref in p.references if ref in selected],
                        trailing_heading=(heading.text if (heading := self.structure.introductions.get(
                            (p.revision, p.group))) and heading.carrier == p.citation_id else None)) for p in passages]
                return result

        return HybridCatalogue(directory, catalogue_digest, allow_real=allow_real,
                               evidence_budget=evidence_budget)

    def select(cat,result,collection,question,ranked,allowed,at,surrounding,fits, *, required=(), issues=(), mixed_anchor=None):
        # Apply a diagnostic hybrid cap after direct lookup and authorization.
        if hybrid_evidence_budget is not None:
            cat.evidence_budget = hybrid_evidence_budget
        if not allowed:
            return result
        excerpts = ({key: cat.structure.search_text(p, allowed)
                     for key, p in allowed.items()} if scoped_lexical else None)

        protected_roots = required
        if required:
            # The catalogue pinned the complete direct lookup and the strongest
            # eligible independent remainder seed before dispatching this route.
            seeds = cat._with_group_parts(required, allowed, at)
            required, unresolved, reason = cat._evidence_closure(seeds, allowed, at)
            if required is None:
                status = 'scope_too_broad' if reason == 'evidence_limit' else 'clarification_required'
                return dict(result, status=status, reason=reason)
            if fits and not packet_fits(cat, result, collection, allowed, fits, required, unresolved):
                return dict(result, status='scope_too_broad', reason='evidence_limit')
        if query_vector is None:
            # Reached only after the existing collection, applicability, locator
            # and heading checks. Never used as a public evidence status.
            return dict(result,status='embedding_ready',collection=collection)
        # The caller keeps these dictionaries within one diagnostic request.
        # Resolve and verify source eligibility independently before looking up scores.
        score_key = (index.identity, query_vector, tuple(allowed)) if ranking_cache is not None else None
        channel_key = (score_key, lexical_representation, lexical_scoring, scoped_lexical)
        ranking_key = (channel_key, article_aware, fusion_weight)
        cached = ranking_cache.get(ranking_key) if ranking_cache is not None else None
        if cached is None:
            scored = None
            if semantic_cache is not None:
                scored = semantic_cache.get(score_key)
                if scored is None:
                    scored = semantic_cache[score_key] = semantic_scores(allowed, index, query_vector)
            ranked_trace = {} if trace is not None else None
            rankings = candidate_rankings(ranked, allowed, index, query_vector, question=question,
                                          terminology=work.get('terminology'),
                                          trace=ranked_trace, article_aware=article_aware,
                                          lexical_representation=lexical_representation, lexical_scoring=lexical_scoring,
                                          scored=scored, fusion_weight=fusion_weight,
                                          channel_cache=ranking_cache, channel_key=channel_key, excerpts=excerpts)
            if ranking_cache is not None:
                ranking_cache[ranking_key] = (rankings, ranked_trace)
        else:
            rankings, ranked_trace = cached
        if trace is not None:
            trace.update(ranked_trace)
        pool = rankings['hybrid']
        details = {} if trace is None else trace
        semantic_roots = guarded = family_anchors = ()
        if semantic_passes:
            def run(task, data, aliases, records):
                def verified():
                    rows = {row['citation_id']: row for parts in records.values() for row in parts}
                    refreshed = located_payload(dict(result, collection=collection, evidence=list(rows.values())))
                    sources = {row['citation_id']: row for row in refreshed['evidence']}
                    require(sources == rows, 'diagnostic_input_changed')
                    cache = {}
                    for key in rows:
                        part = allowed[key]
                        require(cat._reopen_passage(part, cache) == part.public(), 'diagnostic_input_changed')
                    return records

                return semantic_run(task, data, aliases, verified)

            context = semantic.request_context(work, located_payload(dict(result, collection=collection, evidence=[])),
                                               collection)
            if pool and 'protection' in semantic_passes:
                required, semantic_roots, guarded, family_anchors = semantic.protection(
                    cat, allowed, at, pool, required, run,
                    lambda keys, unresolved: packet_fits(cat, result, collection, allowed, fits, keys, unresolved),
                    lambda records: located_payload(dict(result, collection=collection, evidence=records))['evidence'],
                    context, candidate_limit=protection_candidate_limit)
        lists = issue_rankings(issues if required or issue_aware else (), allowed, work.get('terminology'),
                               tokenize=cache(normalized_tokens) if lexical_representation == NORMALIZED else None,
                               excerpts=excerpts)
        anchors = definition_anchors(question, allowed)
        discovery = pool
        ranked = allocation_order(discovery, allowed, relevance_first=relevance_first)
        baseline = preferred_seeds(ranked, allowed, lists, exclusions=include_exclusions,
                                   discovery=[key for key in rankings['hybrid'] if key in allowed], anchors=anchors,
                                   trace=details if protected_family_priority and family_anchors else trace)
        pool, offers = baseline, []
        if protected_family_priority and family_anchors:
            pool, offers = prioritize_protected_families(cat, allowed, discovery, baseline, family_anchors,
                                                         set(required), details['seed_priorities'])
        details['issue_candidates'] = [list(row.values())[:4] for row in lists]
        details['evidence_limit'] = cat.evidence_budget
        assembly = dict(required=required, strategy=bundle_strategy, issue_lists=lists,
                        protected_roots=(*protected_roots, *semantic_roots), qualification_timing=qualification_timing)
        # Measure displacement against the same native allocation before either packet is refined.
        if offers and trace is not None and pool != baseline:
            before = {}
            prior = select_bundles(cat, dict(result), collection, allowed, at, surrounding, fits,
                                   baseline, before, **assembly)
        evidence = select_bundles(cat, result, collection, allowed, at, surrounding, fits, pool, details,
                                  **assembly)
        if protected_family_priority and 'protection' in (semantic_passes or ()) and trace is not None:
            if offers:
                details['protected_family_priority'] = protected_family_trace(
                    offers, before if pool != baseline else details, details,
                    prior if pool != baseline else evidence, evidence)
            else:
                details['protected_family_priority'] = dict(offers=[], displaced_roots=[], displaced_records=[])
        if semantic_passes and evidence['status'] == 'candidate_evidence':
            before = len(evidence['evidence'])
            released = ()
            surviving = {}
            if 'refinement' in semantic_passes:
                prior = located_payload(evidence)
                evidence, released, surviving = semantic.refine(cat, allowed, at, evidence, prior['evidence'],
                    details['dependency_ownership'], protected_roots, semantic_roots, guarded, run, fits,
                    semantic.request_context(work, prior, collection))
                if released:
                    details['warning_before_refinement'] = prior['warning']
                    details['dependency_ownership_before_refinement'] = details.pop('dependency_ownership')
            details['semantic_allocation'] = dict(protected_roots=semantic_roots, guarded_roots=guarded,
                released_roots=released, surviving_root_closures=surviving,
                records_before_refinement=before, final_records=len(evidence['evidence']))
        return evidence

    options = {'_semantic_payload': semantic_payload} if semantic_passes else {}
    if bind_evidence is not None:
        options['_bind_evidence'] = bind_evidence
    result = reader.published_evidence(work, _catalogue_factory=factory, _request_fits=request_fits, **options)
    if trace is not None:
        trace.setdefault('route', 'collection_selection')
    return result


def packet_fits(cat, result, collection, allowed, evidence_fits, keys, unresolved):
    if evidence_fits is None:
        return True
    warning = cat.warning + (CROSS_REFERENCE_CAUTION if unresolved else '')
    warning += ''.join(OPTIONAL_OMISSION.values())
    return evidence_fits(dict(result, status='candidate_evidence', collection=collection,
                              warning=warning, evidence=[allowed[k].public() for k in keys]))


def _replacement(cat, result, collection, allowed, at, surrounding, fits, pool, trace,
                 required, issue_lists, protected_roots, qualification_timing):
    ranks = [{group: rank for rank, group in enumerate(row, 1)} for row in issue_lists]

    def utility(packet):
        included = {occurrence(allowed[item['citation_id']]) for item in packet['evidence']
                    if item['authority'] == 'normative' and searchable(allowed[item['citation_id']])}
        scores = [sum(1 / (rank + 1) for rank in sorted(row[key] for key in included if key in row)[:2])
                  for row in ranks]
        return min(scores), sum(scores)

    winner = select_bundles(cat, dict(result), collection, allowed, at, surrounding, fits,
                            pool, trace, required=required, protected_roots=protected_roots,
                            qualification_timing=qualification_timing)
    score = utility(winner)
    expensive = sorted((row for row in trace['bundle_decisions'] if row['decision'] == 'selected'),
                       key=lambda row: -row['marginal_required_records'])[:4]
    for row in expensive:
        displaced = row['seed']
        attempt = {}
        reordered = [key for key in pool if key != displaced] + [displaced]
        packet = select_bundles(cat, dict(result), collection, allowed, at, surrounding, fits,
                                reordered, attempt, required=required, protected_roots=protected_roots,
                                qualification_timing=qualification_timing)
        if utility(packet) > score:
            winner, score = packet, utility(packet)
            trace.update(attempt, replacement_seed=displaced)
    return winner


def select_bundles(cat, result, collection, allowed, at, surrounding, evidence_fits, pool, trace, *,
                   required=(), strategy='greedy', issue_lists=(), protected_roots=None,
                   qualification_timing='immediate'):
    if strategy == 'replacement' and issue_lists:
        return _replacement(cat, result, collection, allowed, at, surrounding, evidence_fits,
                            pool, trace, required, issue_lists, protected_roots, qualification_timing)

    trace['bundle_decisions'] = decisions = []
    omissions = set()
    closure, incomplete, _ = cat._evidence_closure(required, allowed, at)
    protected = list(closure or ())
    surrounding_added = {}
    selected = []

    def fits(keys, unresolved):
        return packet_fits(cat, result, collection, allowed, evidence_fits, keys, unresolved)

    @cache
    def bundle_for(key):
        return cat._evidence_closure(cat._with_group_parts([key], allowed, at), allowed, at)

    def candidates():
        pending = list(enumerate(pool))
        while pending:
            position = 0
            if strategy == 'lookahead' and pending[0][0] != 0:
                included = set(closure)

                def cost(entry):
                    rank, key = entry
                    bundle, _, _ = bundle_for(key)
                    if bundle is None:
                        return math.inf
                    added = [part for part in bundle if part not in included]
                    # Approximate serialized contribution for ordering only.
                    # The real full-packet fit predicate still controls admission.
                    return rank + .7 * len(added) + sum(
                        len(allowed[part].excerpt) / 4 + 75 for part in added) / 650

                position = min(range(min(4, len(pending))), key=lambda i: cost(pending[i]))
            yield pending.pop(position)[1]

    for key in candidates():
        if key in closure and not surrounding:
            decisions.append({'seed': key, 'decision': 'already_covered'})
            continue
        marginal = refused_marginal = None
        bundle, unresolved, reason = bundle_for(key)
        if bundle is not None and key in closure and all(part in closure for part in bundle):
            decisions.append({'seed': key, 'decision': 'already_covered'})
            continue
        if bundle is not None:
            combined, combined_unresolved, reason = cat._evidence_closure(closure + bundle, allowed, at)
            if combined is not None:
                if fits(combined, combined_unresolved):
                    marginal = len(combined) - len(closure)
                    closure, incomplete = combined, combined_unresolved
                    selected.append(key)
                    if surrounding and qualification_timing == 'immediate':
                        # Optional neighbours linked only by a shared or reverse
                        # reference wait until the ranked evidence is allocated.
                        extended = cat._with_surrounding_context([key], closure, allowed, at, fits,
                                                                 kind='qualification')
                        if extended != closure:
                            surrounding_added.update((item, 'qualification') for item in extended if item not in closure)
                            closure, incomplete, _ = cat._evidence_closure(extended, allowed, at)
                else:
                    reason = 'response_size'
            if reason:
                refused_marginal = len(set(bundle) - set(closure))
        decisions.append({'seed': key, 'bundle': bundle, 'unresolved_printed_references': unresolved,
                          'decision': reason or 'selected',
                          **({'refused_marginal_records': refused_marginal} if refused_marginal is not None else {}),
                          **({'marginal_required_records': marginal} if marginal is not None else {})})
        if reason:
            omissions.add(reason)

    if not closure:
        if omissions:
            reason = next(key for key in OPTIONAL_OMISSION if key in omissions)
            status = 'scope_too_broad' if reason == 'response_size' else 'clarification_required'
            result.update(status=status, reason='evidence_limit' if reason == 'response_size' else reason)
        return result

    if surrounding:
        if qualification_timing == 'deferred':
            extended = cat._with_surrounding_context(selected, closure, allowed, at, fits, kind='qualification')
            if extended != closure:
                surrounding_added.update((item, 'qualification') for item in extended if item not in closure)
                closure, incomplete, _ = cat._evidence_closure(extended, allowed, at)
        extended = cat._with_surrounding_context(selected, closure, allowed, at, fits,
                                                 kind=None if qualification_timing == 'immediate' else 'related')
        if extended != closure:
            surrounding_added.update((item, 'surrounding') for item in extended if item not in closure)
            closure, incomplete, _ = cat._evidence_closure(extended, allowed, at)
    ordinary = {key: bundle_for(key)[0] for key in selected}
    mandatory = set(protected)
    for bundle in ordinary.values():
        mandatory.update(bundle)
    # Arrival and ownership can differ. Only the surviving roots determine
    # mandatory membership, even if a qualification supplied a record first.
    trace['before_surrounding'] = [key for key in closure if key in mandatory]
    trace['surrounding_added'] = list(surrounding_added)
    trace['dependency_ownership'] = dict(
        protected_roots=list(required if protected_roots is None else protected_roots),
        protected_closure=protected,
        ordinary_roots=ordinary,
        optional_first_arrival=surrounding_added,
        optional_only=[key for key in closure if key not in mandatory])
    result['warning'] += CROSS_REFERENCE_CAUTION if incomplete else ''
    result['warning'] += ''.join(message for reason, message in OPTIONAL_OMISSION.items()
                                 if reason in omissions)
    result.update(status='candidate_evidence', collection=collection,
                  evidence=[allowed[key].public() for key in closure])
    return result
