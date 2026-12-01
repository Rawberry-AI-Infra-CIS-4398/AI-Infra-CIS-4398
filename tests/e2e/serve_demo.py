"""Serve RAWBerry with local PostgreSQL and deterministic model substitutes."""

import json
import os

import uvicorn
from psycopg.conninfo import conninfo_to_dict

from app.api.routes import get_chat_service
from app.main import create_app
from app.postgres_repository import PostgresRepository
from app.retrieval.embeddings import EMBEDDING_DIMENSIONS, HashEmbeddingProvider
from app.services.answer_support import EVIDENCE_MARKER
from app.services.chat_service import ChatService
from app.services.gemini_service import MockChatClient


class DemoChatClient(MockChatClient):
    def generate_reply(self, message, *, system_instruction=None):
        # The Swagger citation scenario submits its uploaded sentence as the question.
        context, separator, question = message.rpartition('\nQuestion: ')
        if separator:
            sources = json.loads(context.rsplit('Document sources (JSON):\n', 1)[1])
            for index, source in enumerate(sources, 1):
                if question == source['excerpt'] and question.endswith('.'):
                    citation = {'line': 1, 'source': index, 'quote': question}
                    return f'{question}\n{EVIDENCE_MARKER}\n{json.dumps([citation])}'
        return super().generate_reply(message, system_instruction=system_instruction)


if __name__ == '__main__':
    database_url = os.environ['TEST_DATABASE_URL']
    connection = conninfo_to_dict(database_url)
    if connection.get('host') != '127.0.0.1' or connection.get('dbname') != 'rawberry_test':
        raise SystemExit('Use the disposable local rawberry_test database.')

    store = PostgresRepository(database_url, embeddings=HashEmbeddingProvider(EMBEDDING_DIMENSIONS))
    app = create_app(store=store)
    app.dependency_overrides[get_chat_service] = lambda: ChatService(store, llm_client=DemoChatClient())
    uvicorn.run(app, host='127.0.0.1', port=int(os.getenv('RAWBERRY_DEMO_PORT', '8000')))
