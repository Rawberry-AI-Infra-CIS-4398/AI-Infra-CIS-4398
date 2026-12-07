"""Serve RAWBerry locally with deterministic model substitutes."""

import argparse
import json
import os
from pathlib import Path

import uvicorn
from psycopg.conninfo import conninfo_to_dict

from app.api.routes import get_chat_service
from app.main import create_app
from app.postgres_repository import PostgresRepository
from app.retrieval.embeddings import EMBEDDING_DIMENSIONS, HashEmbeddingProvider
from app.services.answer_support import EVIDENCE_MARKER
from app.services.chat_service import ChatService
from app.services.gemini_service import MockChatClient
from app.store import InMemoryStore


class DemoChatClient(MockChatClient):
    def generate_reply(self, message, *, system_instruction=None):
        # A trailing period selects the exact quote for the Swagger citation scenario.
        context, separator, question = message.rpartition('\nQuestion: ')
        if separator:
            sources = json.loads(context.rsplit('Document sources (JSON):\n', 1)[1])
            for index, source in enumerate(sources, 1):
                quote = source['excerpt']
                if question == quote and quote.endswith('.'):
                    reply = quote
                elif quote.startswith('Registry marker ') and question == quote.removesuffix('.'):
                    reply = 'The code is ' + quote.rsplit(' is ', 1)[1]
                elif (question == 'How many patients are in the registry kept by the clerk’s office?'
                      and quote.startswith('The clerk’s office keeps the registry.')):
                    reply = 'The registry kept by the clerk’s office lists 25 patients.'
                    quote = quote.replace('.It', '. It').replace('’', "'")
                else:
                    continue
                citation = {'line': 1, 'source': index, 'quote': quote}
                if reply != quote:
                    citation['assessment'] = 'supported'
                return f'{reply.removesuffix(".")} [{index}].\n{EVIDENCE_MARKER}\n{json.dumps([citation])}'
        return super().generate_reply(message, system_instruction=system_instruction)


class PdfDemoChatClient(DemoChatClient):
    def __init__(self):
        path = Path(__file__).with_name('fixtures') / 'pdf-claim-support.json'
        self.claims_by_question = {case['question']: case['claims'] for case in json.loads(path.read_text(encoding='utf-8'))}

    def generate_reply(self, message, *, system_instruction=None):
        context, _, question = message.rpartition('\nQuestion: ')
        claims = self.claims_by_question.get(question)
        if claims is None:
            return super().generate_reply(message, system_instruction=system_instruction)

        sources = json.loads(context.rsplit('Document sources (JSON):\n', 1)[1])
        lines = []
        proposals = []
        for line, (claim, filename, quote, assessment) in enumerate(claims, 1):
            if quote:
                # Require the real retrieval path to supply the right PDF and quote.
                index = next((index for index, source in enumerate(sources, 1)
                              if source['filename'] == filename and quote in ' '.join(source['excerpt'].split())), None)
                if index is None:
                    raise ValueError(f'Expected quotation from {filename} was absent from the retrieved passages')
                proposals.append({'line': line, 'source': index, 'quote': quote, 'assessment': assessment})
                claim = f'{claim.removesuffix(".")} [{index}].'
            lines.append(claim)
        return '\n'.join(lines) + '\n' + EVIDENCE_MARKER + '\n' + json.dumps(proposals)


def local_postgres_store():
    database_url = os.environ['TEST_DATABASE_URL']
    connection = conninfo_to_dict(database_url)
    if connection.get('host') != '127.0.0.1' or connection.get('dbname') != 'rawberry_test':
        raise SystemExit('Use the disposable local rawberry_test database.')

    return PostgresRepository(database_url, embeddings=HashEmbeddingProvider(EMBEDDING_DIMENSIONS))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--personal-pdfs', action='store_true', help='Run the PDF fixtures with an isolated in-memory store.')
    args = parser.parse_args()
    store = InMemoryStore() if args.personal_pdfs else local_postgres_store()
    llm_client = PdfDemoChatClient() if args.personal_pdfs else DemoChatClient()
    app = create_app(store=store)
    app.dependency_overrides[get_chat_service] = lambda: ChatService(store, llm_client=llm_client)
    uvicorn.run(app, host='127.0.0.1', port=int(os.getenv('RAWBERRY_DEMO_PORT', '8000')))
