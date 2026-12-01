"""DocLens AI evals: does search find the right page, and is the answer right?

1. Retrieval (always runs, no API key): indexes the synthetic documents in
   cases.json with the real embedding model, BM25 and reranker, then checks
   that the page holding each answer is in the top 3 search results.
2. Answer quality (runs only when the chosen LLM provider has credentials,
   for example GEMINI_API_KEY): asks each question end to end and checks the
   answer contains the expected facts and cites the right page.

Usage:  python tests/evals/run_evals.py [--answers] [--report report.json]
Exits non-zero when a score is below its threshold, so CI fails.
"""
import argparse
import json
import os
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / 'backend'))

OWNER = 'eval-user'
TOP_K = 3
MIN_RETRIEVAL_HIT_RATE = float(os.getenv('EVAL_MIN_HIT_RATE', '0.9'))
MIN_ANSWER_PASS_RATE = float(os.getenv('EVAL_MIN_ANSWER_RATE', '0.8'))


def load_backend(storage_dir):
    from qdrant_client import QdrantClient
    with patch('qdrant_client.QdrantClient'):
        import vector_store
    vector_store.client = QdrantClient(path=storage_dir, force_disable_check_same_thread=True)
    import embeddings
    from chunking import chunk_text
    return vector_store, embeddings, chunk_text


def index(cases, vector_store, embeddings, chunk_text):
    """Chunk and index each synthetic document the same way uploads do."""
    for name, pages in cases['documents'].items():
        chunks = [
            {'text': text, 'metadata': {'document_name': name, 'page_number': page,
                                        'chunk_id': f'p{page}-c{number}'}}
            for page, page_text in enumerate(pages, 1)
            for number, text in enumerate(chunk_text(page_text, 1000, 200), 1)
        ]
        vectors = embeddings.create_embeddings([c['text'] for c in chunks])
        vector_store.replace_document(name, chunks, vectors, owner=OWNER)


def search(question, vector_store, embeddings):
    vector = embeddings.create_embedding(question)
    return vector_store.hybrid_search(question, vector, limit=TOP_K, owner=OWNER)


def retrieval_eval(cases, vector_store, embeddings):
    results = []
    for case in cases['questions']:
        found = [(p.payload['document_name'], p.payload['page_number'])
                 for p in search(case['q'], vector_store, embeddings)]
        target = (case['doc'], case['page'])
        rank = found.index(target) + 1 if target in found else None
        results.append({'question': case['q'], 'expected': list(target), 'found': found, 'rank': rank})
    hits = sum(r['rank'] is not None for r in results)
    return {
        'hit_rate': hits / len(results),
        'mrr': sum(1 / r['rank'] for r in results if r['rank']) / len(results),
        'cases': results,
    }


def answer_eval(cases, vector_store, embeddings):
    from generation import generate_answer, AnswerUnavailable
    results = []
    for case in cases['questions']:
        chunks = search(case['q'], vector_store, embeddings)
        started = time.monotonic()
        try:
            reply = generate_answer(question=case['q'], retrieved_chunks=chunks)
        except AnswerUnavailable as error:
            reply = {'answer': f'UNAVAILABLE: {error}', 'source_ids': []}
        answer = reply.get('answer', '')
        cited = [(chunks[i - 1].payload['document_name'], chunks[i - 1].payload['page_number'])
                 for i in reply.get('source_ids', []) if isinstance(i, int) and 1 <= i <= len(chunks)]
        facts = all(fact.lower() in answer.lower() for fact in case['expect'])
        citation = (case['doc'], case['page']) in cited
        results.append({'question': case['q'], 'answer': answer, 'cited': cited,
                        'has_facts': facts, 'cites_page': citation, 'passed': facts and citation,
                        'seconds': round(time.monotonic() - started, 2)})
    return {'pass_rate': sum(r['passed'] for r in results) / len(results), 'cases': results}


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--answers', action='store_true', help='also run the answer-quality eval (calls the LLM)')
    parser.add_argument('--report', help='write the full results to this JSON file')
    args = parser.parse_args()
    cases = json.loads((HERE / 'cases.json').read_text())

    with tempfile.TemporaryDirectory() as storage_dir:
        vector_store, embeddings, chunk_text = load_backend(storage_dir)
        index(cases, vector_store, embeddings, chunk_text)
        report = {'retrieval': retrieval_eval(cases, vector_store, embeddings)}
        if args.answers:
            report['answers'] = answer_eval(cases, vector_store, embeddings)
        vector_store.client.close()

    failed = False
    retrieval = report['retrieval']
    print(f"Retrieval: hit rate @{TOP_K} = {retrieval['hit_rate']:.0%} "
          f"(needs {MIN_RETRIEVAL_HIT_RATE:.0%}), MRR = {retrieval['mrr']:.2f}")
    for case in retrieval['cases']:
        if case['rank'] is None:
            print(f"  MISS  {case['question']}  expected {case['expected']}  got {case['found']}")
    failed |= retrieval['hit_rate'] < MIN_RETRIEVAL_HIT_RATE

    if 'answers' in report:
        answers = report['answers']
        print(f"Answers: {answers['pass_rate']:.0%} correct with the right citation "
              f"(needs {MIN_ANSWER_PASS_RATE:.0%})")
        for case in answers['cases']:
            if not case['passed']:
                print(f"  FAIL  {case['question']}  facts={case['has_facts']} "
                      f"citation={case['cites_page']}  answer={case['answer'][:160]!r}")
        failed |= answers['pass_rate'] < MIN_ANSWER_PASS_RATE

    if args.report:
        Path(args.report).write_text(json.dumps(report, indent=2))
    sys.exit(1 if failed else 0)


if __name__ == '__main__':
    main()
