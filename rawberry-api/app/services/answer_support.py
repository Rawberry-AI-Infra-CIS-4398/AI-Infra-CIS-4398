"""Verify evidence proposed in the same response as the streamed answer."""
import json
import re
from collections.abc import Iterator

from app.user_models import AnswerSupport, ClaimSupport, SourceCitation, VerifiedCitation

EVIDENCE_MARKER = '<RAWBERRY_EVIDENCE>'
NOT_ENOUGH_EVIDENCE_REPLY = (
    'There is not enough context in the seeded database and available documents to answer this question.'
)

EVIDENCE_INSTRUCTION = (
    'When giving a factual answer, use plain text with exactly one factual statement per line. '
    'Use no headings, bullets, surrounding quotation marks, or inline citations. '
    'When a complete sentence from a passage directly answers the question, use it verbatim. '
    f'After the visible answer, write {EVIDENCE_MARKER} on its own line followed by a JSON array. '
    'Each entry must have "line" (the 1-based visible line number, counting blank lines), '
    '"source" (the 1-based position in Document sources), and "quote" (the complete verbatim sentence). '
    'Propose entries only when the quoted sentence is the same text as the visible statement. '
    'Use [] when there are no proposed citations. Output nothing after the JSON.'
)

_SENTENCE_END = re.compile(r'''[.!?]+["'”’)\]]*(?= |$)''')
_ABBREVIATION = re.compile(r'\b(?:Mr|Mrs|Ms|Dr|Prof|St|vs|e\.g|i\.e|[A-Za-z])\.$', re.IGNORECASE)


def visible_deltas(stream: Iterator[str], evidence: list[str]) -> Iterator[str]:
    """Forward answer text, retaining only a possible marker prefix between chunks."""
    pending = ''
    for delta in stream:
        if evidence:
            evidence.append(delta)
            continue
        visible, marker, tail = (pending + delta).partition(EVIDENCE_MARKER)
        pending = ''
        if marker:
            evidence.append(tail)
        else:
            for size in range(min(len(visible), len(EVIDENCE_MARKER) - 1), 0, -1):
                if visible.endswith(EVIDENCE_MARKER[:size]):
                    pending = visible[-size:]
                    visible = visible[:-size]
                    break
        if visible:
            yield visible
    # Preserve a bare less-than sign, even when an evidence trailer is absent.
    if pending == '<':
        yield pending


def _complete_sentences(excerpt: str) -> set[str]:
    # shortcut: punctuation and common abbreviations approximate sentence boundaries,
    # upgrade if extracted passages require language-aware sentence segmentation.
    text = ' '.join(excerpt.split())
    sentences = set()
    start = 0
    for end in _SENTENCE_END.finditer(text):
        sentence = text[start:end.end()].strip()
        if end.end() < len(text) and _ABBREVIATION.search(sentence):
            continue
        if any(char.isalnum() for char in sentence):
            sentences.add(sentence)
        start = end.end()
    return sentences


def score_answer(reply: str, evidence: list[str], sources: list[SourceCitation]) -> AnswerSupport | None:
    if not sources or not evidence:
        return None
    claims = {}
    for line, text in enumerate(reply.split('\n'), 1):
        claim = ' '.join(text.split())
        if claim and claim != NOT_ENOUGH_EVIDENCE_REPLY and not claim.endswith('?'):
            claims[line] = claim
    if not claims:
        return None
    try:
        proposals = json.loads(''.join(evidence))
    except (ValueError, RecursionError):
        return None
    if not isinstance(proposals, list):
        return None

    sentences = [_complete_sentences(source.excerpt) for source in sources]
    verified = {}
    for proposal in proposals:
        if (not isinstance(proposal, dict)
                or type(proposal.get('line')) is not int
                or type(proposal.get('source')) is not int
                or not isinstance(proposal.get('quote'), str)):
            return None
        line = proposal['line']
        source = proposal['source']
        quote = ' '.join(proposal['quote'].split())
        if (line not in verified and claims.get(line) == quote
                and 1 <= source <= len(sources) and quote in sentences[source - 1]):
            verified[line] = VerifiedCitation(**sources[source - 1].model_dump(), quote=quote)

    return AnswerSupport(
        percent=round(100 * len(verified) / len(claims)),
        verified_claims=len(verified),
        total_claims=len(claims),
        claims=[
            ClaimSupport(line=line, text=text, verified=line in verified, citation=verified.get(line))
            for line, text in claims.items()
        ],
    )
