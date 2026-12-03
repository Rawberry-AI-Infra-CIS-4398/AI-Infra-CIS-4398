"""Verify evidence proposed in the same response as the streamed answer."""
import json
import re
from collections.abc import Iterator
from decimal import Decimal

from app.user_models import AnswerSupport, ClaimSupport, SourceCitation, VerifiedCitation

INLINE_CITATION = re.compile(r'\[\s*([0-9]+(?:\s*,\s*[0-9]+)*)\s*\]')
_TRAILING_CITATIONS = re.compile(
    r'(?:[ \t]+' + INLINE_CITATION.pattern + r')+\s*(?P<punctuation>[.!?]?)\s*$'
)
EVIDENCE_MARKER = '<RAWBERRY_EVIDENCE>'
NOT_ENOUGH_EVIDENCE_REPLY = (
    'There is not enough context in the seeded database and available documents to answer this question.'
)

EVIDENCE_INSTRUCTION = (
    'When giving a factual answer, use plain text with exactly one factual statement per line. '
    'Use no headings, bullets, or surrounding quotation marks. End cited lines with supplied labels such as [1]. '
    'Answer concisely. Use a full source sentence verbatim when it answers the question clearly. '
    f'After the visible answer, write {EVIDENCE_MARKER} on its own line followed by a JSON array. '
    'Each entry must have "line" (the 1-based visible line number, counting blank lines), '
    '"source" (the 1-based position in Document sources), and "quote" (verbatim text from that passage). '
    'For each factual line, quote a relevant complete source sentence or a clause from within one, '
    'preserving the source wording and punctuation even if the visible answer uses different wording. '
    'Assess the quote in the context of its full sentence, including any negation or conditions. '
    'Include "assessment": "supported" only when the evidence backs the whole factual line, including '
    'its names, dates, numbers, and qualifications. Use "insufficient" for partial or ambiguous evidence, '
    'or "contradicted" and cite the conflicting sentence when a passage explicitly disagrees with the claim. '
    'Use [] when there are no proposed citations. Output nothing after the JSON.'
)

_SENTENCE_END = re.compile(r'''[.!?]+["'”’)\]]*(?= |$)''')
_ABBREVIATION = re.compile(r'\b(?:Mr|Mrs|Ms|Dr|Prof|St|vs|e\.g|i\.e|(?<!°)[A-Za-z])\.$', re.IGNORECASE)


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


def _complete_sentences(excerpt: str, *, starts_page: bool = True) -> set[str]:
    # shortcut: punctuation and common abbreviations approximate sentence boundaries,
    # upgrade if extracted passages require language-aware sentence segmentation.
    text = ' '.join(excerpt.split())
    sentences = set()
    start = 0
    for end in _SENTENCE_END.finditer(text):
        sentence = text[start:end.end()].strip()
        if _ABBREVIATION.search(sentence):
            continue
        # Overlapping chunks can begin mid-sentence. A page start or an
        # earlier terminator inside this excerpt establishes a left boundary.
        if (starts_page or start > 0) and any(char.isalnum() for char in sentence):
            sentences.add(sentence)
        start = end.end()
    return sentences


def _enclosing_sentence(quote: str, sentences: set[str]) -> str | None:
    if not any(char.isalnum() for char in quote):
        return None
    excerpt = re.escape(quote)
    if quote.endswith('.'):
        # A clause may carry the answer's final period instead of the source separator.
        excerpt = re.escape(quote[:-1]) + r'(?:\.|(?=[,;:]))'
    pattern = re.compile(r'(?<!\w)' + excerpt + r'(?!\w)')
    matches = [sentence for sentence in sentences if pattern.search(sentence)]
    # A unique bounded sentence lets readers check surrounding qualifications.
    return matches[0] if len(matches) == 1 else None


_NUMERAL = re.compile(r'(?<![\d.])(?:(?<!\w)[+\-−])?(?:\d+(?:,\d{3})*(?:\.\d+)?|\.\d+)')
# Keep conflicts visible when the model supplies both supporting and conflicting quotes.
_ASSESSMENT_PRIORITY = {'insufficient': 0, 'supported': 1, 'contradicted': 2}


def _numerals(text: str) -> set[Decimal]:
    return {Decimal(number.replace(',', '').replace('−', '-')) for number in _NUMERAL.findall(text)}


def score_answer(reply: str, evidence: list[str], sources: list[SourceCitation]) -> AnswerSupport | None:
    if not sources or not evidence:
        return None
    claims = {}
    for line, text in enumerate(reply.split('\n'), 1):
        # The citation label links to evidence and is not part of the claim.
        claim = ' '.join(_TRAILING_CITATIONS.sub(r'\g<punctuation>', text).split())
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

    sentences = [
        _complete_sentences(source.excerpt, starts_page=(
            source.starts_page if source.starts_page is not None else source.chunk_index == 0
        ))
        for source in sources
    ]
    verified = {}
    source_quotes = {}
    proposed_lines = set()
    assessed_quotes = {}
    for proposal in proposals:
        if (not isinstance(proposal, dict)
                or type(proposal.get('line')) is not int
                or type(proposal.get('source')) is not int
                or not isinstance(proposal.get('quote'), str)):
            return None
        line = proposal['line']
        source = proposal['source']
        if line not in claims:
            continue
        proposed_lines.add(line)
        assessment = proposal.get('assessment')
        if not isinstance(assessment, str) or assessment not in _ASSESSMENT_PRIORITY:
            assessment = None

        quote = ' '.join(proposal['quote'].split())
        if not 1 <= source <= len(sources):
            continue
        candidates = sentences[source - 1]
        complete_quote = quote in candidates
        sentence = quote if complete_quote else None
        if sentence is None and assessment is not None:
            sentence = _enclosing_sentence(quote, candidates)
        if sentence is None:
            continue

        citation = VerifiedCitation(**sources[source - 1].model_dump(), quote=sentence)
        if complete_quote:
            if quote == claims[line]:
                verified.setdefault(line, citation)
            else:
                source_quotes.setdefault(line, citation)

        if assessment is not None:
            if assessment == 'supported':
                # Check the excerpt and its enclosing sentence so a decimal clipped
                # by the proposed quote cannot pass as a different number.
                if not _numerals(claims[line]) <= _numerals(quote) & _numerals(sentence):
                    assessment = 'insufficient'
            previous = assessed_quotes.get(line)
            if previous is None or _ASSESSMENT_PRIORITY[assessment] > _ASSESSMENT_PRIORITY[previous[0]]:
                assessed_quotes[line] = (assessment, citation)

    results = []
    for line, text in claims.items():
        citation = verified.get(line)
        source_quote = None
        reason = None
        if citation is None:
            source_quote = source_quotes.get(line)
            if source_quote is not None:
                reason = 'answer_differs_from_source_quote'
            elif line in proposed_lines:
                reason = 'no_matching_complete_sentence'
            else:
                reason = 'no_quote_proposed'
        status = None
        if line in assessed_quotes:
            status, assessed_quote = assessed_quotes[line]
            source_quote = assessed_quote if assessed_quote != citation else None
        results.append(ClaimSupport(line=line, text=text, verified=citation is not None,
                                    citation=citation, source_quote=source_quote, reason=reason,
                                    support_status=status))

    supported = sum(result.support_status == 'supported' for result in results)
    support_percent = None
    if assessed_quotes:
        support_percent = round(100 * supported / len(claims))
        # A rounded percentage still reserves the endpoints for none or all supported.
        if 0 < supported < len(claims):
            support_percent = min(99, max(1, support_percent))
    return AnswerSupport(
        percent=round(100 * len(verified) / len(claims)),
        verified_claims=len(verified),
        claim_support_percent=support_percent,
        supported_claims=supported if assessed_quotes else None,
        total_claims=len(claims),
        claims=results,
    )
