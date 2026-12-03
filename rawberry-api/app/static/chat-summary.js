(() => {
  const swagger = document.getElementById('swagger-ui');
  if (!swagger) return;

  const renderedStreams = new WeakMap();
  const reasons = {
    no_quote_proposed: 'No source quote was proposed.',
    no_matching_complete_sentence: 'No matching complete sentence was found in the cited passage.',
    answer_differs_from_source_quote: 'The answer wording differs from the source sentence.',
  };

  const assessments = {
    supported: 'Supported by the quoted passage.',
    insufficient: 'The checked quote provides insufficient support for this claim.',
    contradicted: 'The quoted passage conflicts with this claim.',
  };

  function appendText(parent, tag, value) {
    const element = document.createElement(tag);
    element.textContent = value;
    parent.append(element);
    return element;
  }

  function renderClaims(summary, claims) {
    if (!claims?.length) return;

    const list = document.createElement('ul');
    list.className = 'rawberry-claims';
    for (const claim of claims) {
      const item = document.createElement('li');
      appendText(item, 'p', claim.text);
      const source = claim.source_quote ?? claim.citation;
      const explanation = (source && assessments[claim.support_status]) ?? reasons[claim.reason];
      if (explanation || !claim.verified) {
        appendText(item, 'p', explanation ?? 'Unverified.').className = 'rawberry-claim-reason';
      }
      if (claim.source_quote && claim.source_quote.quote !== claim.text) {
        appendText(item, 'blockquote', claim.source_quote.quote);
      }
      if (source) {
        const location = source.page_number
          ? source.filename + ' · PDF page ' + source.page_number
          : source.filename;
        appendText(item, 'cite', location);
      }
      list.append(item);
    }
    summary.append(list);
  }

  function completedResponse(stream) {
    // The completed status event is last; preceding delta events carry reply text only.
    const lastEvent = stream.trimEnd().split(/\r?\n\r?\n/).at(-1);
    const data = lastEvent.match(/^event: status\r?\ndata: (.+)$/);
    if (!data) return null;

    try {
      const event = JSON.parse(data[1]);
      return event.status === 'completed' ? event.response : null;
    } catch {
      return null;
    }
  }

  function updateSummary() {
    const cell = swagger.querySelector(
      '#operations-default-chat_chat_post .live-responses-table tbody td.response-col_description'
    );
    if (!cell) return;

    const stream = cell.querySelector('pre')?.textContent;
    const summary = cell.querySelector('.rawberry-chat-summary');
    if (summary && renderedStreams.get(summary) === stream) return;

    const response = stream ? completedResponse(stream) : null;
    if (!response) {
      summary?.remove();
      return;
    }

    const retrieval = response.retrieval_match_percent;
    const support = response.answer_support;
    const labels = [
      Number.isInteger(retrieval) ? `Retrieval match: ${retrieval}%` : 'Retrieval match: unavailable',
      Number.isInteger(support?.claim_support_percent)
        ? `Claim support: ${support.claim_support_percent}% · ${support.supported_claims} of ${support.total_claims} claims supported`
        : 'Claim support: Unavailable',
    ];

    const scores = document.createElement('div');
    scores.className = 'rawberry-chat-summary';
    for (const [index, label] of labels.entries()) {
      const line = document.createElement('p');
      const value = appendText(line, 'strong', label);
      if (index === 1) value.title = 'Model estimate based on quotes checked against retrieved passages.';
      scores.append(line);
    }
    renderClaims(scores, support?.claims);
    renderedStreams.set(scores, stream);
    summary ? summary.replaceWith(scores) : cell.prepend(scores);
  }

  // Swagger replaces its live response when a request completes or is cleared.
  new MutationObserver(updateSummary).observe(swagger, {
    childList: true, subtree: true, characterData: true,
  });
  updateSummary();
})();
