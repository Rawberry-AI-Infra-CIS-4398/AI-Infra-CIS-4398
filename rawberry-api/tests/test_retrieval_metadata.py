"""Retrieval metadata describes supplied context, and survives history reads."""
import json
from pathlib import Path
from unittest.mock import MagicMock

import psycopg
import pytest
from fastapi.testclient import TestClient

from app.api.routes import get_chat_service
from app.main import create_app
from app.postgres_repository import PostgresRepository
from app.services.answer_support import EVIDENCE_MARKER
from app.services.chat_service import ChatService
from app.store import InMemoryStore
from test_api import ask, chat_result, conversation
from test_postgres_integration import database_url  # noqa: F401
from pdf_samples import make_pdf


@pytest.fixture(params=['memory', 'postgres'])
def store(request):
    if request.param == 'postgres':
        return PostgresRepository(request.getfixturevalue('database_url'))
    return InMemoryStore()


def payload(response, stream):
    assert response.status_code == 200
    return chat_result(response)


@pytest.mark.parametrize('stream', [False, True])
def test_citations_and_match_survive_history_sharing_and_restart(store, stream):
    app = create_app(store=store)
    with TestClient(app, headers={'X-User-ID': 'alice'}) as client:
        uploaded = client.post('/uploadedu', headers={'X-Developer-Key': 'test-upload-key'}, files=[
            ('files', ('lesson.pdf', make_pdf('unrelated introduction', 'zebra migration patterns'), 'application/pdf')),
            ('files', ('lesson.txt', b'zebra migration', 'text/plain')),
        ])
        assert uploaded.status_code == 201
        docs = {doc['filename']: doc['document_id'] for doc in uploaded.json()}
        # A matching document from the other corpus must never be cited.
        client.post('/uploadmedical', headers={'X-Developer-Key': 'test-upload-key'}, files=[
            ('files', ('private.txt', b'zebra migration patterns', 'text/plain'))])
        identifier = conversation(client)
        answer = payload(ask(client, identifier, 'zebra migration patterns'), stream)
        assert answer['retrieval_match_percent'] == 100
        assert answer['retrieved_sources'][0] == {
            'document_id': docs['lesson.pdf'], 'filename': 'lesson.pdf', 'page_number': 2,
            'chunk_index': 1, 'excerpt': 'zebra migration patterns', 'citation_id': 1, 'authors': [],
            'source_start_line': 1, 'source_end_line': 1,
        }
        assert {s['filename'] for s in answer['retrieved_sources']} == {'lesson.pdf', 'lesson.txt'}
        assert next(s for s in answer['retrieved_sources'] if s['filename'] == 'lesson.txt')['page_number'] is None
        client.put(f'/conversations/{identifier}/shares', json={'user_ids': ['bob']})
        for message in client.get(f'/conversations/{identifier}/messages').json():
            if message['role'] == 'assistant':
                assert message['retrieved_sources'] == answer['retrieved_sources']
                assert message['retrieval_match_percent'] == 100
            else:
                assert message['retrieved_sources'] == [] and message['retrieval_match_percent'] is None
        # No new matches: history must not be presented as freshly retrieved evidence.
        followup = payload(ask(client, identifier, 'qxvplkj'), stream)
        assert followup['retrieval_match_percent'] is None and followup['retrieved_sources'] == []

    restarted = PostgresRepository(store._database_url) if isinstance(store, PostgresRepository) else store
    with TestClient(create_app(store=restarted), headers={'X-User-ID': 'alice'}) as client:
        history = client.get(f'/conversations/{identifier}/messages').json()
        assert history[1]['retrieved_sources'] == answer['retrieved_sources']
        assert history[1]['retrieval_match_percent'] == 100
        shared = client.get(f'/shared/{identifier}', headers={'X-User-ID': 'bob'})
        assert shared.json()['messages'] == history
        assert client.get(f'/shared/{identifier}', headers={'X-User-ID': 'eve'}).status_code == 404


def test_percentage_uses_best_passage_and_retains_all_supplied_sources():
    store = InMemoryStore()
    store.search_chat_chunks = MagicMock(return_value=[
        dict(document_id='doc', filename='same.txt', chunk_index=0, page_number=None, text='first', similarity=0.734),
        dict(document_id='doc', filename='same.txt', chunk_index=1, page_number=None, text='second', similarity=0.2),
    ])
    llm = MagicMock()
    llm.generate_reply.return_value = 'Answer'
    llm.stream_reply.side_effect = lambda message, **kwargs: iter([llm.generate_reply(message, **kwargs)])
    app = create_app(store=store)
    app.dependency_overrides[get_chat_service] = lambda: ChatService(store, llm_client=llm)
    with TestClient(app, headers={'X-User-ID': 'alice'}) as client:
        response = payload(ask(client, conversation(client)), stream=False)
    assert response['retrieval_match_percent'] == 73
    assert [s['excerpt'] for s in response['retrieved_sources']] == ['first', 'second']
    assert all(source['excerpt'] in llm.generate_reply.call_args.args[0] for source in response['retrieved_sources'])


def test_forward_migration_preserves_old_turns_and_is_repeatable(database_url):
    repository = PostgresRepository(database_url)
    identifier = repository.create_conversation('alice', 'Legacy')['id']
    turn = repository.start_turn('alice', identifier, 'Question')
    repository.finish_turn('alice', identifier, turn['id'], 'Existing answer')
    migration = Path(__file__).resolve().parents[2] / 'rawberry-db/migrations/retrieval_metadata_002.sql'
    with psycopg.connect(database_url, autocommit=True) as connection:
        connection.execute('ALTER TABLE chat_turn DROP COLUMN retrieval_match_percent, DROP COLUMN sources')
        connection.execute("DELETE FROM schema_migration WHERE version = 'retrieval_metadata_002'")
        connection.execute(migration.read_text())
        connection.execute(migration.read_text())
    repository.check_ready()
    saved = repository.list_messages('alice', identifier)[1]
    assert saved['content'] == 'Existing answer'
    assert saved['retrieval_match_percent'] is None and saved['retrieved_sources'] == []


def test_answer_support_migration_preserves_prior_turns_and_is_repeatable(database_url):
    repository = PostgresRepository(database_url)
    identifier = repository.create_conversation('alice', 'Legacy')['id']
    turn = repository.start_turn('alice', identifier, 'Question')
    repository.finish_turn('alice', identifier, turn['id'], 'Existing answer', retrieval_match_percent=80)
    migration = Path(__file__).resolve().parents[2] / 'rawberry-db/migrations/answer_support_003.sql'
    with psycopg.connect(database_url, autocommit=True) as connection:
        connection.execute('ALTER TABLE chat_turn DROP COLUMN answer_support')
        connection.execute("DELETE FROM schema_migration WHERE version = 'answer_support_003'")
        connection.execute(migration.read_text())
        connection.execute(migration.read_text())
    repository.check_ready()
    saved = repository.list_messages('alice', identifier)[1]
    assert saved['content'] == 'Existing answer'
    assert saved['retrieval_match_percent'] == 80
    assert saved['answer_support'] is None


def test_answer_support_is_hidden_from_deltas_and_saved_with_citations(store):
    claims = ['The registry code is PINE-724.', 'Dr. Tan keeps the registry.', 'The registry uses PINE-724.']
    answer_text = '\n\n'.join(claims) + '\n'
    proposals = json.dumps([
        {'line': 1, 'source': 1, 'quote': claims[0], 'assessment': 'supported'},
        {'line': 3, 'source': 1, 'quote': claims[1], 'assessment': 'supported'},
        {'line': 5, 'source': 1, 'quote': 'registry code is PINE-724.', 'assessment': 'supported'},
    ])
    llm = MagicMock()
    llm.stream_reply.return_value = iter([
        answer_text, EVIDENCE_MARKER[:6], EVIDENCE_MARKER[6:] + '\n', proposals,
    ])
    app = create_app(store=store)
    app.dependency_overrides[get_chat_service] = lambda: ChatService(store, llm_client=llm)
    with TestClient(app, headers={'X-User-ID': 'alice'}) as client:
        uploaded = client.post('/uploadedu', headers={'X-Developer-Key': 'test-upload-key'}, files=[
            ('files', ('registry.txt', b'The registry code\n is PINE-724. Dr. Tan keeps the registry.', 'text/plain')),
        ])
        assert uploaded.status_code == 201
        identifier = conversation(client)
        response = ask(client, identifier, 'registry code PINE-724')
        answer = chat_result(response)
        events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith('data: ')]
        assert ''.join(event['delta'] for event in events if 'delta' in event) == answer['reply'] == answer_text
        assert EVIDENCE_MARKER not in response.text
        score = answer['answer_support']
        assert (score['percent'], score['verified_claims'], score['total_claims']) == (67, 2, 3)
        assert (score['claim_support_percent'], score['supported_claims']) == (100, 3)
        assert [(claim['line'], claim['text'], claim['verified']) for claim in score['claims']] == [
            (1, claims[0], True), (3, claims[1], True), (5, claims[2], False),
        ]
        assert score['claims'][0]['citation'] == {**answer['retrieved_sources'][0], 'quote': claims[0]}
        assert score['claims'][2]['citation'] is None
        assert score['claims'][2]['source_quote'] == {**answer['retrieved_sources'][0], 'quote': claims[0]}
        assert score['claims'][2]['reason'] == 'no_matching_complete_sentence'
        assert score['claims'][2]['support_status'] == 'supported'
        assert client.put(f'/conversations/{identifier}/shares', json={'user_ids': ['bob']}).status_code == 200

    llm.stream_reply.assert_called_once()
    llm.generate_reply.assert_not_called()
    assert EVIDENCE_MARKER in llm.stream_reply.call_args.kwargs['system_instruction']
    restarted = PostgresRepository(store._database_url) if isinstance(store, PostgresRepository) else store
    with TestClient(create_app(store=restarted), headers={'X-User-ID': 'alice'}) as client:
        history = client.get(f'/conversations/{identifier}/messages').json()
        assert history[0]['answer_support'] is None
        assert history[1]['answer_support'] == score
        assert client.get(f'/shared/{identifier}', headers={'X-User-ID': 'bob'}).json()['messages'] == history


def test_chat_scores_individually_cited_sentences_on_the_same_line():
    first = (
        'The American Revolution began on April 19, when Massachusetts militias and British '
        'troops fired on each other as British troops marched to Lexington and Concord'
    )
    second = (
        'British regiments had set out to seize local militias’ arms and powder stores in '
        'Lexington and Concord on April 19, 1775'
    )
    third = (
        'A shot rang out at Lexington, fired by an unknown person, and the war began almost as an accident'
    )
    reply = f'{first} [1]. {second} [3]. {third} [2].\n'
    excerpts = [
        'The American Revolution had begun.',
        'The colonials, who had hoped to avoid war, found themselves pushed into it. ' + third + '.',
        'War had already broken out in Massachusetts. On April 19, 1775, British regiments set out to '
        'seize local militias’ arms and pow-der stores in Lexington and Concord.',
    ]
    # Replay the visible Swagger reply with independently proposed evidence. Only the exact
    # third quote is present in the retrieved passages.
    evidence = [
        {'line': 1, 'source': source, 'quote': statement + '.', 'assessment': 'supported'}
        for source, statement in [(1, first), (3, second), (2, third)]
    ]
    store = InMemoryStore()
    store.search_chat_chunks = MagicMock(return_value=[
        dict(document_id=f'doc-{i}', filename=f'{i}.json', chunk_index=0, text=excerpt, similarity=0.71)
        for i, excerpt in enumerate(excerpts, 1)
    ])
    llm = MagicMock()
    llm.stream_reply.return_value = iter([reply, EVIDENCE_MARKER, json.dumps(evidence)])
    app = create_app(store=store)
    app.dependency_overrides[get_chat_service] = lambda: ChatService(store, llm_client=llm)
    with TestClient(app, headers={'X-User-ID': 'alice'}) as client:
        identifier = conversation(client)
        answer = chat_result(ask(client, identifier, 'how did the revolutionary war start'))
        assert answer['reply'] == reply
        assert answer['retrieval_match_percent'] == 71
        score = answer['answer_support']
        assert (score['claim_support_percent'], score['supported_claims'], score['total_claims']) == (33, 1, 3)
        assert [(claim['line'], claim['text'], claim['support_status']) for claim in score['claims']] == [
            (1, first + '.', None), (1, second + '.', None), (1, third + '.', 'supported'),
        ]
        assert score['claims'][2]['citation']['citation_id'] == 2
        history = client.get(f'/conversations/{identifier}/messages').json()
        assert history[1]['answer_support'] == score


@pytest.mark.parametrize('name, raw, expected_page, first_line, last_line, excerpt', [
    ('lines.pdf', make_pdf('intro', 'Heading\n\n\nzebra migration patterns\nFinal note'),
     2, 1, 5, 'Heading\n\nzebra migration patterns\nFinal note'),
    ('lines.txt', b'\r\nHeading\r\n\r\n\r\nzebra migration patterns\r\nFinal note',
     None, 2, 6, 'Heading\n\nzebra migration patterns\nFinal note'),
])
def test_citation_lines_refer_to_extracted_source_before_cleaning(
        store, name, raw, expected_page, first_line, last_line, excerpt):
    with TestClient(create_app(store=store), headers={'X-User-ID': 'alice'}) as client:
        uploaded = client.post('/uploadedu', headers={'X-Developer-Key': 'test-upload-key'},
                               files=[('files', (name, raw, 'application/octet-stream'))])
        assert uploaded.status_code == 201
        identifier = conversation(client)
        source = payload(ask(client, identifier, 'zebra migration patterns'), stream=False)['retrieved_sources'][0]
        assert source['document_id'] == uploaded.json()[0]['document_id']
        assert source['page_number'] == expected_page
        assert source['source_start_line'] == first_line
        assert source['source_end_line'] == last_line
        assert source['excerpt'] == excerpt
        saved = client.get(f'/conversations/{identifier}/messages').json()[1]
        assert saved['retrieved_sources'][0] == source


def test_legacy_document_returns_null_line_ranges(store):
    from uuid import uuid4
    from app.user_models import DocumentRecord

    identifier = str(uuid4())
    document = DocumentRecord(id=identifier, user_id='corpus:education', filename='legacy.txt',
                              file_type='.txt', size_bytes=5, metadata={})
    store.save_documents('corpus:education', [(document.model_dump(), b'zebra', [
        dict(document_id=identifier, chunk_index=0, page_number=None, text='zebra', status='pending'),
    ])])
    with TestClient(create_app(store=store), headers={'X-User-ID': 'alice'}) as client:
        source = payload(ask(client, conversation(client), 'zebra'), stream=False)['retrieved_sources'][0]
    assert source['excerpt'] == 'zebra'
    assert source['source_start_line'] is None and source['source_end_line'] is None


@pytest.mark.parametrize('stream', [False, True])
def test_uploaded_filename_and_pdf_position_reach_model_despite_embedded_labels(store, stream):
    llm = MagicMock()
    llm.generate_reply.return_value = 'Cornwallis sent a deputy.'
    llm.stream_reply.side_effect = lambda message, **kwargs: iter([llm.generate_reply(message, **kwargs)])
    app = create_app(store=store)
    app.dependency_overrides[get_chat_service] = lambda: ChatService(store, llm_client=llm)
    with TestClient(app, headers={'X-User-ID': 'alice'}) as client:
        uploaded = client.post('/uploadedu', headers={'X-Developer-Key': 'test-upload-key'}, files=[
            ('files', ('Ch. 5 Brinkley 14.pdf', make_pdf(
                'Cornwallis sent a deputy. bri38559_ch05_130-161.indd Page 130'), 'application/pdf')),
        ])
        assert uploaded.status_code == 201
        answer = payload(ask(client, conversation(client), 'Cornwallis deputy'), stream)
    source = answer['retrieved_sources'][0]
    assert source['filename'] == 'Ch. 5 Brinkley 14.pdf'
    assert source['page_number'] == 1
    prompt = llm.generate_reply.call_args.args[0]
    metadata = json.loads(prompt.split('Document sources (JSON):\n', 1)[1].split('\nQuestion:', 1)[0])
    assert metadata[0]['filename'] == source['filename']
    assert metadata[0]['page_number'] == source['page_number']
    assert 'bri38559_ch05_130-161.indd Page 130' in metadata[0]['excerpt']
    assert 'copy the filename exactly from the source metadata' in prompt
    assert 'Do not substitute filenames or printed page labels found inside excerpts' in prompt



def test_history_keeps_citations_saved_by_main(store):
    cited = {
        'citation_id': 1, 'document_id': 'legacy-doc', 'filename': 'legacy.txt',
        'authors': ['Test Author'], 'page_number': None, 'passage': 'A saved citation.',
    }
    with TestClient(create_app(store=store), headers={'X-User-ID': 'alice'}) as client:
        identifier = conversation(client)
        turn = store.start_turn('alice', identifier, 'A question')
        store.finish_turn('alice', identifier, turn['id'], 'An answer. [1]', [cited])
        assert client.put(f'/conversations/{identifier}/shares', json={'user_ids': ['bob']}).status_code == 200
        history = client.get(f'/conversations/{identifier}/messages').json()
        assert history[-1]['sources'] == [cited]
        assert history[-1]['retrieved_sources'] == []
        assert client.get(f'/shared/{identifier}', headers={'X-User-ID': 'bob'}).json()['messages'] == history


def test_retrieved_chunk_cannot_verify_a_sentence_clipped_at_its_start(store):
    from uuid import uuid4

    from app.ingestion import split_pages
    from app.services.answer_support import score_answer
    from app.user_models import DocumentRecord, SourceCitation

    identifier = str(uuid4())
    # The overlap puts the second chunk's start inside the original negated sentence.
    text = ('a ' * 385 + 'There is no evidence that Captain Adams fired first. A separate sentence follows.'
            + ' appendix' * 110)
    chunks = split_pages([(None, text)], identifier)
    assert chunks[1].text.startswith('Adams fired first. A separate sentence follows.')
    document = DocumentRecord(id=identifier, user_id='corpus:education', filename='record.txt',
                              file_type='.txt', size_bytes=len(text))
    store.save_documents('corpus:education', [(document.model_dump(), text.encode(),
                                              [chunk.model_dump() for chunk in chunks])])
    match = next(chunk for chunk in store.search_chat_chunks('alice', 'Adams fired first', 'education')
                 if chunk['chunk_index'] == 1)
    assert match['starts_page'] is False
    source = SourceCitation(**match, excerpt=match['text'])
    for quote, coverage, support in [('Adams fired first.', 0, None), ('A separate sentence follows.', 100, 100)]:
        evidence = json.dumps([{'line': 1, 'source': 1, 'quote': quote, 'assessment': 'supported'}])
        score = score_answer(quote, [evidence], [source])
        assert (score.percent, score.claim_support_percent) == (coverage, support)
