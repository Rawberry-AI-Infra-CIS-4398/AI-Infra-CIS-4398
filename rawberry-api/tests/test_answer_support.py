import json

import pytest

from app.services.answer_support import EVIDENCE_MARKER, NOT_ENOUGH_EVIDENCE_REPLY, score_answer, visible_deltas
from app.user_models import ClaimSupport, SourceCitation

EXCERPT = 'The registry lists 25 patients. Dr. Tan keeps the registry. The second register is'
SOURCE = SourceCitation(document_id='registry', filename='registry.txt', chunk_index=0, excerpt=EXCERPT)


@pytest.mark.parametrize('claim,source,quote', [
    ('The registry lists 25 patients.', 99, 'The registry lists 25 patients.'),
    ('The registry lists 24 patients.', 1, 'The registry lists 25 patients.'),
    ('The registry lists 24 patients.', 1, 'The registry lists 24 patients.'),
    ('There are 25 patients in the registry.', 1, 'The registry lists 25 patients.'),
    ('The registry lists 25 patients.', 1, 'Dr. Tan keeps the registry.'),
    ('Tan keeps the registry.', 1, 'Tan keeps the registry.'),
    ('The second register is', 1, 'The second register is'),
    ('lists 25 patients.', 1, 'lists 25 patients.'),
])
def test_mismatches_do_not_verify(claim, source, quote):
    evidence = json.dumps([{'line': 1, 'source': source, 'quote': quote}])
    support = score_answer(claim, [evidence], [SOURCE])
    assert support.percent == 0
    assert support.total_claims == 1
    assert not support.claims[0].verified
    result = support.claims[0]
    assert result.citation is None
    if source == 1 and quote in {'The registry lists 25 patients.', 'Dr. Tan keeps the registry.'}:
        assert result.source_quote.model_dump() == {**SOURCE.model_dump(), 'quote': quote}
        assert result.reason == 'answer_differs_from_source_quote'
    else:
        assert result.source_quote is None
        assert result.reason == 'no_matching_complete_sentence'


def test_an_exact_later_proposal_takes_precedence_over_a_differently_worded_quote():
    claim = 'The registry lists 25 patients.'
    evidence = json.dumps([
        {'line': 1, 'source': 1, 'quote': 'Dr. Tan keeps the registry.'},
        {'line': 1, 'source': 1, 'quote': claim},
    ])
    score = score_answer(claim, [evidence], [SOURCE])
    assert score.percent == 100
    assert score.claims[0].citation.quote == claim
    assert score.claims[0].source_quote is None and score.claims[0].reason is None


def test_missing_proposal_and_legacy_claim_use_distinct_metadata():
    claim = 'The registry lists 25 patients.'
    result = score_answer(claim, ['[]'], [SOURCE]).claims[0]
    assert result.reason == 'no_quote_proposed'
    legacy = ClaimSupport.model_validate({'line': 1, 'text': claim, 'verified': False, 'citation': None})
    assert legacy.source_quote is None and legacy.reason is None


@pytest.mark.parametrize('claim,source,quote,assessment,expected', [
    ('There are 25 patients in the registry.', 1, 'The registry lists 25 patients.', 'supported', 'supported'),
    ('There are 24 patients in the registry.', 1, 'The registry lists 25 patients.', 'supported', 'insufficient'),
    ('There are 24 patients in the registry.', 1, 'The registry lists 25 patients.', 'contradicted', 'contradicted'),
    ('The container holds 50mL.', 1, 'The container holds 5mL.', 'supported', 'insufficient'),
    ('The temperature was 5 °C.', 1, 'The temperature was -5 °C.', 'supported', 'insufficient'),
    ('The reading was −.5°C.', 1, 'The reading was 0.5 °C.', 'supported', 'insufficient'),
    ('The container held 5mL.', 1, 'The container holds 5 mL.', 'supported', 'supported'),
    ('The registry is online.', 1, 'The registry lists 25 patients.', 'insufficient', 'insufficient'),
    ('There are 25 patients in the registry.', 9, 'The registry lists 25 patients.', 'supported', None),
    ('There are 25 patients in the registry.', 1, 'lists 25 patients.', 'supported', 'supported'),
])
def test_claim_support_requires_a_checked_quote_and_a_positive_assessment(claim, source, quote, assessment, expected):
    evidence = json.dumps([{'line': 1, 'source': source, 'quote': quote, 'assessment': assessment}])
    passage = SOURCE if 'registry' in claim else SOURCE.model_copy(update={'excerpt': quote})
    score = score_answer(claim, [evidence], [passage])
    assert score.percent == 0
    assert score.claims[0].support_status == expected
    expected_scores = {'supported': (100, 1), 'insufficient': (0, 0), 'contradicted': (0, 0), None: (None, None)}
    assert (score.claim_support_percent, score.supported_claims) == expected_scores[expected]


@pytest.mark.parametrize('ending', [';', '.'])
def test_declaration_clause_is_supported_by_its_enclosing_sentence(ending):
    clause = 'Governments long established should not be changed for light and transient causes'
    sentence = f'Prudence, indeed, will dictate that {clause}; and experience confirms it.'
    source = SOURCE.model_copy(update={'excerpt': f'Earlier text ends here. {sentence}', 'chunk_index': 7})
    evidence = json.dumps([{'line': 1, 'source': 1, 'quote': clause + ending, 'assessment': 'supported'}])

    score = score_answer(clause + '. [1]', [evidence], [source])

    assert (score.claim_support_percent, score.supported_claims, score.total_claims) == (100, 1, 1)
    assert score.percent == 0
    assert score.claims[0].source_quote.quote == sentence


@pytest.mark.parametrize('quote', [
    "The clerk's office keeps the registry. It lists 25 patients.",
    'The clerk’s office keeps the registry.It lists 25 patients.',
])
def test_claim_support_accepts_adjacent_sentences_and_preserves_source_formatting(quote):
    claim = 'The registry kept by the clerk’s office lists 25 patients.'
    context = 'The clerk’s office keeps the registry.It lists 25 patients.'
    source = SOURCE.model_copy(update={
        'excerpt': f'The previous year was different.{context}The registry is reviewed annually.',
        'chunk_index': 2,
    })
    evidence = json.dumps([{'line': 1, 'source': 1, 'quote': quote, 'assessment': 'supported'}])

    score = score_answer(claim, [evidence], [source])

    assert (score.claim_support_percent, score.supported_claims, score.percent) == (100, 1, 0)
    assert score.claims[0].source_quote.quote == context


def test_clause_support_handles_a_sentence_ending_without_a_space():
    sentence = 'Gen. Morgan knew the land and used that knowledge well.'
    source = SOURCE.model_copy(update={'excerpt': f'{sentence}The British knew less about the region.'})
    evidence = json.dumps([{
        'line': 1, 'source': 1, 'quote': 'used that knowledge well.', 'assessment': 'supported',
    }])

    score = score_answer('Morgan made good use of his local knowledge.', [evidence], [source])

    assert score.claim_support_percent == 100
    assert score.claims[0].source_quote.quote == sentence


@pytest.mark.parametrize('excerpt,quote,starts_page', [
    ('The clerk keeps the register. It lists 25 patients.', 'The clerkkeeps the register.', True),
    ('The clerk keeps the register. It lists 25 patients.', 'The clerk keeps the register. It lists 24 patients.', True),
    ('keeps the register.It lists 25 patients.', 'keeps the register. It lists 25 patients.', False),
    ('The clerk keeps the register.It lists 25 patients', 'The clerk keeps the register. It lists 25 patients', True),
])
def test_flexible_quotes_still_require_contiguous_text_with_complete_context(excerpt, quote, starts_page):
    source = SOURCE.model_copy(update={'excerpt': excerpt, 'starts_page': starts_page})
    evidence = json.dumps([{'line': 1, 'source': 1, 'quote': quote, 'assessment': 'supported'}])

    score = score_answer('The registry lists 25 patients.', [evidence], [source])

    assert score.claim_support_percent is None
    assert score.claims[0].source_quote is None


def test_excerpt_cannot_turn_a_decimal_into_a_different_number():
    source = SOURCE.model_copy(update={'excerpt': 'The container holds 5.5 mL.'})
    evidence = json.dumps([{'line': 1, 'source': 1, 'quote': 'The container holds 5', 'assessment': 'supported'}])

    score = score_answer('The container holds 5 mL.', [evidence], [source])

    assert score.claim_support_percent == 0
    assert score.claims[0].support_status == 'insufficient'


@pytest.mark.parametrize('total, supported, percent', [(2, 1, 50), (5, 3, 60), (200, 1, 1), (200, 199, 99)])
def test_unassessed_claims_count_toward_the_total(total, supported, percent):
    statement = 'The registry lists 25 patients.'
    reply = '\n'.join([statement] * supported + ['The registry is online.'] * (total - supported))
    evidence = json.dumps([
        {'line': line, 'source': 1, 'quote': statement, 'assessment': 'supported'}
        for line in range(1, supported + 1)
    ])

    score = score_answer(reply, [evidence], [SOURCE])

    assert (score.claim_support_percent, score.supported_claims, score.total_claims) == (percent, supported, total)
    assert score.claims[-1].support_status is None


def test_a_conflicting_quote_takes_precedence_over_a_supporting_quote():
    claim = 'The registry lists 25 patients.'
    conflict = 'The registry lists 24 patients.'
    conflicting_source = SOURCE.model_copy(update={'excerpt': conflict})
    evidence = json.dumps([
        {'line': 1, 'source': 1, 'quote': claim, 'assessment': 'supported'},
        {'line': 1, 'source': 2, 'quote': conflict, 'assessment': 'contradicted'},
    ])
    score = score_answer(claim, [evidence], [SOURCE, conflicting_source])
    assert score.percent == 100
    assert score.claim_support_percent == 0
    assert score.claims[0].support_status == 'contradicted'
    assert score.claims[0].source_quote.quote == conflict


@pytest.mark.parametrize('claim,expected_percent,expected_status', [
    ('The registry lists 25 patients.', 100, 'supported'),
    ('There are 25 patients in the registry.', None, None),
])
def test_only_a_verified_claim_earns_support_without_an_assessment(claim, expected_percent, expected_status):
    evidence = json.dumps([{'line': 1, 'source': 1, 'quote': 'The registry lists 25 patients.'}])
    score = score_answer(claim, [evidence], [SOURCE])
    assert score.claims[0].verified == (expected_status == 'supported')
    assert score.claim_support_percent == expected_percent
    assert score.claims[0].support_status == expected_status


@pytest.mark.parametrize('trailer,expected', [
    ('', None),
    ('<RAWBERRY_EVI', None),
    (EVIDENCE_MARKER, None),
    (EVIDENCE_MARKER + ' [{', None),
    (EVIDENCE_MARKER + ' {}', None),
    (EVIDENCE_MARKER + ' [{"line": true, "source": 1, "quote": "The registry lists 25 patients."}]', None),
    (EVIDENCE_MARKER + ' []', 0),
])
def test_missing_or_malformed_evidence_keeps_answer(trailer, expected):
    answer = 'The registry lists 25 patients.\n'
    evidence = []
    assert ''.join(visible_deltas(iter([answer + trailer]), evidence)) == answer
    support = score_answer(answer, evidence, [SOURCE])
    assert (support.percent if support else None) == expected
    assert (support.claim_support_percent if support else None) is None


def test_unavailable_without_claims_or_passages():
    assert score_answer(NOT_ENOUGH_EVIDENCE_REPLY, ['[]'], [SOURCE]) is None
    assert score_answer('Which registry do you mean?', ['[]'], [SOURCE]) is None
    assert score_answer(' \n', ['[]'], [SOURCE]) is None
    assert score_answer('A factual claim.', ['[]'], []) is None


def test_evidence_stays_hidden_at_every_marker_chunk_boundary():
    for offset in range(len(EVIDENCE_MARKER) + 1):
        evidence = []
        stream = iter(['The answer.\n' + EVIDENCE_MARKER[:offset], EVIDENCE_MARKER[offset:], '[]'])
        visible = visible_deltas(stream, evidence)
        assert next(visible) == 'The answer.\n'
        assert list(visible) == []
        assert ''.join(evidence) == '[]'



@pytest.mark.parametrize('reply', [
    'The registry lists 25 patients. [1]',
    'The registry lists 25 patients [1].',
])
def test_inline_citation_does_not_enter_claim_text(reply):
    sentence = 'The registry lists 25 patients.'
    evidence = json.dumps([{'line': 1, 'source': 1, 'quote': sentence, 'assessment': 'supported'}])
    score = score_answer(reply, [evidence], [SOURCE])
    assert score.claim_support_percent == score.percent == 100
    assert score.claims[0].text == sentence


def test_shared_citation_on_one_line_requires_unambiguous_evidence():
    reply = 'There are 25 patients in the registry. [1] Dr. Tan keeps the registry [1].'
    evidence = json.dumps([
        {'line': 1, 'source': 1, 'quote': 'The registry lists 25 patients.', 'assessment': 'supported'},
        {'line': 1, 'source': 1, 'quote': 'Dr. Tan keeps the registry.', 'assessment': 'supported'},
    ])

    score = score_answer(reply, [evidence], [SOURCE])

    assert (score.claim_support_percent, score.supported_claims, score.total_claims) == (50, 1, 2)
    assert [claim.support_status for claim in score.claims] == [None, 'supported']
    assert score.claims[1].citation.quote == 'Dr. Tan keeps the registry.'
