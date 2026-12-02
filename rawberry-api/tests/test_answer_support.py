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
    ('There are 25 patients in the registry.', 9, 'The registry lists 25 patients.', 'supported', 'insufficient'),
    ('There are 25 patients in the registry.', 1, 'lists 25 patients.', 'supported', 'insufficient'),
])
def test_claim_support_requires_a_checked_quote_and_a_positive_assessment(claim, source, quote, assessment, expected):
    evidence = json.dumps([{'line': 1, 'source': source, 'quote': quote, 'assessment': assessment}])
    passage = SOURCE if 'registry' in claim else SOURCE.model_copy(update={'excerpt': quote})
    score = score_answer(claim, [evidence], [passage])
    assert score.percent == 0
    assert score.claims[0].support_status == expected
    assert score.supported_claims == (1 if expected == 'supported' else 0)
    assert score.claim_support_percent == (100 if expected == 'supported' else 0)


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


def test_old_evidence_has_no_claim_support_estimate():
    claim = 'The registry lists 25 patients.'
    evidence = json.dumps([{'line': 1, 'source': 1, 'quote': claim}])
    score = score_answer(claim, [evidence], [SOURCE])
    assert score.percent == 100
    assert score.claim_support_percent is None
    assert score.claims[0].support_status is None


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
