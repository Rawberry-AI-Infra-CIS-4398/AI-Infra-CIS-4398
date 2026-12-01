(() => {
  const swagger = document.getElementById('swagger-ui');
  if (!swagger) return;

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

    const body = cell.querySelector('pre');
    const response = body ? completedResponse(body.textContent) : null;
    const summary = cell.querySelector('.rawberry-chat-summary');
    if (!response) {
      summary?.remove();
      return;
    }

    const retrieval = response.retrieval_match_percent;
    const support = response.answer_support;
    const labels = [
      Number.isInteger(retrieval) ? `Retrieval match: ${retrieval}%` : 'Retrieval match: unavailable',
      support
        ? `Answer support: ${support.percent}% · ${support.verified_claims} of ${support.total_claims} claims verified`
        : 'Answer support: Unavailable',
    ];
    if (summary?.textContent === labels.join('')) return;

    const scores = document.createElement('div');
    scores.className = 'rawberry-chat-summary';
    for (const label of labels) {
      const line = document.createElement('p');
      const value = document.createElement('strong');
      value.textContent = label;
      line.append(value);
      scores.append(line);
    }
    summary ? summary.replaceWith(scores) : cell.prepend(scores);
  }

  // Swagger replaces its live response when a request completes or is cleared.
  new MutationObserver(updateSummary).observe(swagger, {
    childList: true, subtree: true, characterData: true,
  });
  updateSummary();
})();
