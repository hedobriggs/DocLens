"""Publish complete vector revisions per user; publication never deletes previous points.

Every point and every publication pointer carries the owner's user ID. Reads
only see points whose owner matches *and* whose revision is that owner's
current publication, so one user can never see another user's documents.
Points written before ownership existed have no owner and are never visible.
"""
import json
from uuid import NAMESPACE_URL, uuid4, uuid5
from qdrant_client.models import (Distance, VectorParams, PointStruct, Filter, FieldCondition,
                                  MatchValue, MatchAny, PayloadSchemaType, FilterSelector)

from ownership import OWNER_KEY, valid_user_id

CATALOG = 'doclens_document_publications'
# Qdrant rejects an empty MatchAny; this revision is never generated (uuid4 only).
_NO_REVISION = 'none'
_indexed = set()


def _owner(owner):
    checked = valid_user_id(owner)
    if checked is None:
        raise ValueError('A valid owner is required')
    return checked


def pointer_id(owner, name):
    key = json.dumps([_owner(owner), name], ensure_ascii=False)
    return str(uuid5(NAMESPACE_URL, 'doclens.document.publication/' + key))


def ensure_collection(client, name, size, distance):
    if not client.collection_exists(name):
        try:
            client.create_collection(name, vectors_config=VectorParams(size=size, distance=distance))
        except Exception:
            if not client.collection_exists(name):
                raise
    if name not in _indexed:
        # Speeds up the per-user filter on a real server; harmless in local mode.
        client.create_payload_index(name, OWNER_KEY, field_schema=PayloadSchemaType.KEYWORD)
        _indexed.add(name)


def owner_condition(owner):
    return FieldCondition(key=OWNER_KEY, match=MatchValue(value=_owner(owner)))


def publications(client, owner, name=None):
    owner = _owner(owner)
    if not client.collection_exists(CATALOG):
        return {}
    if name is not None:
        points = client.retrieve(CATALOG, ids=[pointer_id(owner, name)], with_payload=True, with_vectors=False)
    else:
        points = []
        offset = None
        while True:
            batch, offset = client.scroll(CATALOG, scroll_filter=Filter(must=[owner_condition(owner)]),
                                          limit=256, offset=offset, with_payload=True, with_vectors=False)
            points.extend(batch)
            if offset is None:
                break
    return {p.payload['document_name']: p.payload['revision'] for p in points
            if (p.payload or {}).get(OWNER_KEY) == owner}


def visible_filter(client, owner, name=None):
    current = publications(client, owner, name)
    conditions = [
        owner_condition(owner),
        FieldCondition(key='_doclens_revision', match=MatchAny(any=list(current.values()) or [_NO_REVISION])),
    ]
    if name is not None:
        conditions.append(FieldCondition(key='document_name', match=MatchValue(value=name)))
    return Filter(must=conditions)


def replace(client, collection, name, chunks, vectors, check=lambda: None, stage=lambda name: None, *, owner):
    owner = _owner(owner)
    if not chunks or len(chunks) != len(vectors):
        raise ValueError('Every document chunk requires one embedding')
    if any(c['metadata']['document_name'] != name for c in chunks):
        raise ValueError('Replacement chunks must belong to one document')
    check()
    stage('indexing')
    revision = str(uuid4())
    ensure_collection(client, collection, 384, Distance.COSINE)
    ensure_collection(client, CATALOG, 1, Distance.DOT)
    for start in range(0, len(chunks), 100):
        check()
        batch = [PointStruct(id=str(uuid4()), vector=v, payload={
            'text': c['text'], **c['metadata'], OWNER_KEY: owner, '_doclens_revision': revision,
        }) for c, v in zip(chunks[start:start+100], vectors[start:start+100])]
        client.upsert(collection, points=batch, wait=True)
    stage('publication')
    check()
    # One durable pointer becomes visible only after every batch has succeeded.
    # A lost acknowledgement can make the outcome uncertain; never roll back a
    # newer publication or delete any previous/staged points to compensate.
    client.upsert(CATALOG, points=[PointStruct(id=pointer_id(owner, name), vector=[0.0],
        payload={OWNER_KEY: owner, 'document_name': name, 'revision': revision})], wait=True)


def remove(client, collection, owner, name=None):
    """Delete a user's document (every revision and its pointer), or all their documents.

    This is the only place points are deleted: it is used when a user deletes a
    document or their account, and by the 30-day clean-up.
    """
    conditions = [owner_condition(owner)]
    if name is not None:
        conditions.append(FieldCondition(key='document_name', match=MatchValue(value=name)))
    selector = FilterSelector(filter=Filter(must=conditions))
    if client.collection_exists(collection):
        client.delete(collection, points_selector=selector, wait=True)
    if client.collection_exists(CATALOG):
        client.delete(CATALOG, points_selector=selector, wait=True)
