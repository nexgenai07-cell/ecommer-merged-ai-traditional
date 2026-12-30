# PATH: apps/ai/multi_agent/knowledge.py
"""RAG: policy document -> chunks -> Gemini embedding -> Qdrant -> search."""
import logging
import os
import re

from django.conf import settings
from django.utils import timezone
from langchain_google_genai import GoogleGenerativeAIEmbeddings
from qdrant_client import QdrantClient, models

from apps.ai.gemini_utils import call_with_fallback, gemini_keys

logger = logging.getLogger("ai.multi_agent")

COLLECTION = "store_knowledge"
MAX_CHARS = 1200
MIN_SCORE = float(os.getenv("RAG_MIN_SCORE", "0.55"))


def _setting(name, default=""):
    return getattr(settings, name, None) or os.getenv(name, default)


def _qdrant():
    return QdrantClient(url=_setting("QDRANT_URL"), api_key=_setting("QDRANT_API_KEY"), timeout=20)


def _embedder():
    return GoogleGenerativeAIEmbeddings(
        model=_setting("GEMINI_EMBEDDING_MODEL", "models/gemini-embedding-001"),
        google_api_key=gemini_keys.current_key,
    )


def _read_text(document):
    name = document.file.name.lower()
    with document.file.open("rb") as handle:
        if name.endswith(".pdf"):
            from pypdf import PdfReader
            return "\n".join(page.extract_text() or "" for page in PdfReader(handle).pages)
        if name.endswith(".docx"):
            from docx import Document
            lines = []
            for p in Document(handle).paragraphs:
                heading = p.style.name.startswith("Heading")
                lines.append(("## " if heading else "") + p.text)
            return "\n".join(lines)
        if name.endswith((".txt", ".md")):
            return handle.read().decode("utf-8-sig")
    raise ValueError("Sirf PDF, DOCX, TXT ya MD file upload karein.")


def _chunks(text):
    """Heading ke hisaab se chunks; lamba section paragraphs par tootta hai."""
    result = []
    for section in re.split(r"(?m)^(?=#{1,3} )", text):
        section = section.strip()
        if not section:
            continue
        heading = section.splitlines()[0] if section.startswith("#") else ""
        current = ""
        for part in section.split("\n"):
            if current and len(current) + len(part) > MAX_CHARS:
                result.append(current.strip())
                current = heading + "\n"
            current += part + "\n"
        if current.strip() and current.strip() != heading:
            result.append(current.strip())
    return result


def _by_document(document_id):
    return models.Filter(must=[models.FieldCondition(
        key="document_id", match=models.MatchValue(value=document_id))])


def _ensure_collection(client, size):
    if not client.collection_exists(COLLECTION):
        client.create_collection(
            COLLECTION, vectors_config=models.VectorParams(size=size, distance=models.Distance.COSINE))
        client.create_payload_index(COLLECTION, "document_id", models.PayloadSchemaType.INTEGER)


def remove_document(document_id):
    client = _qdrant()
    if client.collection_exists(COLLECTION):
        client.delete(COLLECTION, points_selector=models.FilterSelector(filter=_by_document(document_id)))


def index_document(document):
    """Purane chunks hata kar document dobara index karta hai. Chunk count wapas."""
    chunks = _chunks(_read_text(document))
    if not chunks:
        raise ValueError("File mein text nahi mila (scanned PDF ho sakti hai).")
    vectors = call_with_fallback(lambda: _embedder().embed_documents(chunks))

    client = _qdrant()
    _ensure_collection(client, len(vectors[0]))
    remove_document(document.pk)
    client.upsert(COLLECTION, points=[
        models.PointStruct(
            id=document.pk * 10000 + i, vector=vector,
            payload={"document_id": document.pk, "title": document.title, "text": chunk})
        for i, (chunk, vector) in enumerate(zip(chunks, vectors))
    ])
    type(document).objects.filter(pk=document.pk).update(
        is_indexed=True, chunk_count=len(chunks), indexed_at=timezone.now())
    return len(chunks)


def search(question, limit=4):
    """Sawal se milte julte chunks (list of text). Masla ho to khali list."""
    try:
        vector = call_with_fallback(lambda: _embedder().embed_query(question))
        found = _qdrant().query_points(
            COLLECTION, query=vector, limit=limit, score_threshold=MIN_SCORE, with_payload=True)
        return [point.payload["text"] for point in found.points]
    except Exception:
        logger.exception("[rag] search fail")
        return []