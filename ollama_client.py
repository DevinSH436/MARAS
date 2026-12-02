"""Helpers used by the Streamlit app: file text extraction, Ollama model listing,
and offline fallbacks used when the LLM backend is unavailable."""
import io
import os
import re
from collections import Counter

import requests

OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434").rstrip("/")


# ---------- File text extraction ----------
def extract_text_from_pdf_bytes(data: bytes) -> str:
    try:
        from pypdf import PdfReader
    except ImportError:
        return ""
    try:
        reader = PdfReader(io.BytesIO(data))
        return "\n\n".join((page.extract_text() or "") for page in reader.pages).strip()
    except Exception as e:
        print("extract_text_from_pdf_bytes error:", e)
        return ""


def extract_text_from_pptx_bytes(data: bytes) -> str:
    try:
        from pptx import Presentation
    except ImportError:
        return ""
    try:
        prs = Presentation(io.BytesIO(data))
        slides = []
        for i, slide in enumerate(prs.slides, 1):
            parts = []
            for shape in slide.shapes:
                if getattr(shape, "has_text_frame", False) and shape.text_frame.text.strip():
                    parts.append(shape.text_frame.text.strip())
            if parts:
                slides.append(f"Slide {i}:\n" + "\n".join(parts))
        return "\n\n".join(slides)
    except Exception as e:
        print("extract_text_from_pptx_bytes error:", e)
        return ""


# ---------- Ollama ----------
def list_local_ollama_models(timeout: float = 3.0) -> list[str]:
    """Return names of locally pulled Ollama models, or [] if Ollama is unreachable."""
    try:
        r = requests.get(f"{OLLAMA_URL}/api/tags", timeout=timeout)
        r.raise_for_status()
        names = [m["name"] for m in r.json().get("models", []) if m.get("name")]
        return [n for n in names if "embed" not in n.lower()]  # embedding models can't chat
    except Exception:
        return []


# ---------- Offline fallbacks ----------
_STOP = set(
    "a an the and or but if of to in on for with as by at from is are was were be been being this that these those "
    "it its into than then so such can could should would will may might not no do does did have has had which who "
    "whom what when where why how we you they he she i our your their his her them us also more most other some any "
    "each all both between about over under using use used based".split()
)


def _sentences(text: str) -> list[str]:
    text = re.sub(r"\s+", " ", text or "").strip()
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+", text) if len(s.strip()) > 20]


def generate_fallback_summary(text: str, max_sentences: int = 8) -> str:
    """Simple frequency-based extractive summary (no LLM needed)."""
    sents = _sentences(text)
    if not sents:
        return (text or "").strip()[:1500] or "No text to summarize."
    words = [w for w in re.findall(r"[a-zA-Z]{3,}", text.lower()) if w not in _STOP]
    freq = Counter(words)
    scored = []
    for idx, s in enumerate(sents):
        toks = [w for w in re.findall(r"[a-zA-Z]{3,}", s.lower()) if w not in _STOP]
        score = sum(freq[t] for t in toks) / (len(toks) + 1)
        scored.append((score, idx, s))
    top = sorted(sorted(scored, reverse=True)[:max_sentences], key=lambda x: x[1])
    keywords = ", ".join(w for w, _ in freq.most_common(10))
    bullets = "\n".join(f"- {s}" for _, _, s in top)
    return f"**Offline summary (Ollama unavailable)**\n\n**Key terms:** {keywords}\n\n{bullets}"


def generate_fallback_chat(prompt: str) -> str:
    return (
        "⚠️ The local AI model is not reachable right now, so I can't generate a full answer.\n\n"
        "To enable AI answers:\n"
        "1. Start Ollama (`ollama serve`, or open the Ollama app)\n"
        "2. Pull a model, e.g. `ollama pull llama3`\n"
        "3. Make sure the backend is running (`uvicorn server:app --port 8000`)\n\n"
        f"Your question was: _{(prompt or '').strip()[:300]}_"
    )
