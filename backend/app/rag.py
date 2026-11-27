import os, hashlib
from pathlib import Path

STORAGE = Path(os.getenv("STORAGE_DIR", "../storage")).resolve()
CHROMA_DIR = STORAGE / "chroma_db"
CHROMA_DIR.mkdir(parents=True, exist_ok=True)

def _collection(user_id):
    import chromadb
    client = chromadb.PersistentClient(path=str(CHROMA_DIR))
    return client.get_or_create_collection(name=f"student_{user_id}", metadata={"hnsw:space": "cosine"})

def add_chunks(user_id, chunks):
    if not chunks:
        return
    try:
        col = _collection(user_id)
        ids, docs, metas = [], [], []
        for c in chunks:
            digest = hashlib.sha1(
                (str(c["metadata"].get("document_id", "")) + c["metadata"]["filename"] +
                 str(c["metadata"]["page"]) + c["text"]).encode()
            ).hexdigest()
            ids.append(digest)
            docs.append(c["text"])
            metas.append(c["metadata"])
        # Upsert makes repeated uploads safe.
        col.upsert(ids=ids, documents=docs, metadatas=metas)
    except Exception as exc:
        print("Chroma store error:", exc)
        raise RuntimeError("Could not store document embeddings. Check Chroma/Sentence Transformers installation.") from exc

def retrieve(user_id, question, doc_type="Study Material", k=5):
    try:
        col = _collection(user_id)
        result = col.query(query_texts=[question], n_results=k, where={"doc_type": doc_type})
        docs = result.get("documents", [[]])[0]
        metas = result.get("metadatas", [[]])[0]
        return [{"text": d, "metadata": m} for d, m in zip(docs, metas)]
    except Exception as exc:
        print("Chroma retrieval error:", exc)
        return []

def get_chunks(user_id, doc_type):
    try:
        col = _collection(user_id)
        result = col.get(where={"doc_type": doc_type}, include=["documents", "metadatas"])
        documents = result.get("documents") or []
        metadatas = result.get("metadatas") or []
        chunks = [{"text": text, "metadata": metadata} for text, metadata in zip(documents, metadatas)]
        return [
            chunk for _, chunk in sorted(
                enumerate(chunks),
                key=lambda indexed: (
                    indexed[1]["metadata"].get("document_id", 0),
                    indexed[1]["metadata"].get("page", 0),
                    indexed[1]["metadata"].get("chunk_index", indexed[0])
                )
            )
        ]
    except Exception as exc:
        print("Chroma document read error:", exc)
        raise RuntimeError("Could not read uploaded document text from Chroma.") from exc

def delete_document_chunks(user_id, document_id, filename, doc_type, include_legacy=False):
    try:
        col = _collection(user_id)
        document_result = col.get(
            where={"document_id": document_id},
            include=["documents", "metadatas"]
        )
        ids = list(document_result.get("ids") or [])
        documents = list(document_result.get("documents") or [])
        metadatas = list(document_result.get("metadatas") or [])
        if include_legacy:
            legacy = col.get(
                where={"$and": [{"filename": filename}, {"doc_type": doc_type}]},
                include=["documents", "metadatas"]
            )
            for index, metadata in enumerate(legacy.get("metadatas") or []):
                if metadata.get("document_id") is None:
                    ids.append(legacy["ids"][index])
                    documents.append(legacy["documents"][index])
                    metadatas.append(metadata)
        if ids:
            try:
                col.delete(ids=ids)
            except Exception as exc:
                try:
                    col.upsert(ids=ids, documents=documents, metadatas=metadatas)
                except Exception as restore_exc:
                    raise RuntimeError(
                        "Could not remove this document's vector records or restore them after a failed deletion."
                    ) from restore_exc
                raise RuntimeError("Could not remove this document's vector records.") from exc
        return {"ids": ids, "documents": documents, "metadatas": metadatas}
    except RuntimeError:
        raise
    except Exception as exc:
        print("Chroma document delete error:", exc)
        raise RuntimeError("Could not remove this document's vector records.") from exc

def restore_document_chunks(user_id, chunks):
    if not chunks or not chunks.get("ids"):
        return
    try:
        _collection(user_id).upsert(
            ids=chunks["ids"],
            documents=chunks["documents"],
            metadatas=chunks["metadatas"]
        )
    except Exception as exc:
        print("Chroma document restore error:", exc)
        raise RuntimeError("Could not restore vector records after a failed document deletion.") from exc

def source_label(item):
    m = item["metadata"]
    return f'{m.get("filename", "Unknown file")} (page {m.get("page", "?")})'
