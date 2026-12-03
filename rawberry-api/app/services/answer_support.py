"""Verify evidence proposed in the same response as the streamed answer."""
import json
import re
from collections.abc import Iterator
from decimal import Decimal

from app.user_models import AnswerSupport, ClaimSupport, SourceCitation, VerifiedCitation

INLINE_CITATION = re.compile(r'\[\s*([0-9]+(?:\s*,\s*[0-9]+)*)\s*\]')
_CITATION_LABELS = r'(?:[ \t]+' + INLINE_CITATION.pattern + r')+'
_TRAILING_CITATIONS = re.compile(
    _CITATION_LABELS + r'\s*(?P<punctuation>[.!?]?)\s*$'
)
_CITED_SENTENCE_END = re.compile(
    rf'(?:{_CITATION_LABELS}[.!?]|[.!?]{_CITATION_LABELS})(?=[ \t]|$)'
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


def _cited_sentences(line: str) -> Iterator[str]:
    # A citation next to terminal punctuation marks a claim boundary even when
    # the model runs several statements together on one line.
    start = 0
    for end in _CITED_SENTENCE_END.finditer(line):
        yield line[start:end.end()].strip()
        start = end.end()
    if remainder := line[start:].strip():
        yield remainder


def score_answer(reply: str, evidence: list[str], sources: list[SourceCitation]) -> AnswerSupport | None:
    if not sources or not evidence:
        return None
    claims = []
    claims_by_line = {}
    for line, raw in enumerate(reply.split('\n'), 1):
        for sentence in _cited_sentences(' '.join(raw.split())):
            claim = _TRAILING_CITATIONS.sub(r'\g<punctuation>', sentence)
            if not claim or claim == NOT_ENOUGH_EVIDENCE_REPLY or claim.endswith('?'):
                continue
            labels = {
                label.strip().lstrip('0')
                for citation in INLINE_CITATION.finditer(sentence)
                for label in citation.group(1).split(',')
            }
            claims_by_line.setdefault(line, []).append(len(claims))
            claims.append((line, claim, labels))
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
    proposed_claims = set()
    assessed_quotes = {}
    for proposal in proposals:
        if (not isinstance(proposal, dict)
                or type(proposal.get('line')) is not int
                or type(proposal.get('source')) is not int
                or not isinstance(proposal.get('quote'), str)):
            return None
        line = proposal['line']
        source = proposal['source']
        quote = ' '.join(proposal['quote'].split())
        source_in_range = 1 <= source <= len(sources)
        claim_indices = claims_by_line.get(line, [])
        if len(claim_indices) > 1:
            # Proposals identify the original reply line. Within a line, use
            # the visible source label and resolve a shared label by exact text.
            source_label = str(sources[source - 1].citation_id or source) if source_in_range else str(source)
            claim_indices = [index for index in claim_indices if source_label in claims[index][2]]
            if len(claim_indices) > 1:
                claim_indices = [index for index in claim_indices if claims[index][1] == quote]
        if len(claim_indices) != 1:
            continue
        claim_index = claim_indices[0]
        _, claim, _ = claims[claim_index]
        proposed_claims.add(claim_index)
        assessment = proposal.get('assessment')
        if not isinstance(assessment, str) or assessment not in _ASSESSMENT_PRIORITY:
            assessment = None

        if not source_in_range:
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
            if quote == claim:
                verified.setdefault(claim_index, citation)
            else:
                source_quotes.setdefault(claim_index, citation)

        if assessment is not None:
            if assessment == 'supported':
                # Check the excerpt and its enclosing sentence so a decimal clipped
                # by the proposed quote cannot pass as a different number.
                if not _numerals(claim) <= _numerals(quote) & _numerals(sentence):
                    assessment = 'insufficient'
            previous = assessed_quotes.get(claim_index)
            if previous is None or _ASSESSMENT_PRIORITY[assessment] > _ASSESSMENT_PRIORITY[previous[0]]:
                assessed_quotes[claim_index] = (assessment, citation)

    results = []
    for index, (line, text, _) in enumerate(claims):
        citation = verified.get(index)
        source_quote = None
        reason = None
        if citation is None:
            source_quote = source_quotes.get(index)
            if source_quote is not None:
                reason = 'answer_differs_from_source_quote'
            elif index in proposed_claims:
                reason = 'no_matching_complete_sentence'
            else:
                reason = 'no_quote_proposed'
        # An exact, verified source sentence supports the claim when the
        # model leaves out its assessment. A checked assessment takes priority.
        status = 'supported' if citation is not None else None
        if index in assessed_quotes:
            status, assessed_quote = assessed_quotes[index]
            source_quote = assessed_quote if assessed_quote != citation else None
        results.append(ClaimSupport(line=line, text=text, verified=citation is not None,
                                    citation=citation, source_quote=source_quote, reason=reason,
                                    support_status=status))

    supported = sum(result.support_status == 'supported' for result in results)
    has_support_result = bool(verified or assessed_quotes)
    support_percent = None
    if has_support_result:
        support_percent = round(100 * supported / len(claims))
        # A rounded percentage still reserves the endpoints for none or all supported.
        if 0 < supported < len(claims):
            support_percent = min(99, max(1, support_percent))
    return AnswerSupport(
        percent=round(100 * len(verified) / len(claims)),
        verified_claims=len(verified),
        claim_support_percent=support_percent,
        supported_claims=supported if has_support_result else None,
        total_claims=len(claims),
        claims=results,
    )
