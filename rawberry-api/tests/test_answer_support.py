import json

import pytest

from app.services.answer_support import EVIDENCE_MARKER, NOT_ENOUGH_EVIDENCE_REPLY, score_answer, visible_deltas
from app.user_models import SourceCitation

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
    assert support.claims[0].citation is None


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
