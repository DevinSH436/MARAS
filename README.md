# MARAS — Multi Agent Research Assistant

MARAS is a Streamlit + FastAPI student assistant for JIIT that combines the college web portal with a local LLM (Ollama).

## Features

| Tab | What it does | Needs |
|---|---|---|
| **Login** | Sign in with your JIIT webportal roll number/password (via [`pyjiit`](https://pypi.org/project/pyjiit/)). Falls back to a live captcha if the built-in one is rejected. **"Continue without portal"** lets you use the AI tabs even if portal login is broken. | JIIT portal |
| **Dashboard → Attendance** | Per-semester attendance cards with progress bars, average, count of subjects under 75%, CSV export. | JIIT portal |
| **Dashboard → GPA** | SGPA/CGPA trend chart, per-semester table, CSV export. | JIIT portal |
| **AI Chat** | Tutor-style chat with multiple named chats and persisted history (MongoDB, optional AES-GCM encryption at rest; in-memory if Mongo is absent). | Ollama |
| **Research Assistant** | Upload PDF / PPTX / TXT (or paste text) → chunked map-reduce summary → download as Markdown. Offline extractive summary if Ollama is down. | Ollama (optional) |
| **Paper Recommender** | Searches arXiv for a topic and has the LLM explain the area and suggest a reading order. | Internet, Ollama |
| **Exam Planner** | Parses syllabus PDFs into courses/modules and builds a day-by-day study plan up to each exam date; can auto-select your registered subjects. CSV export. | Syllabus PDF |

The backend (`server.py`) also exposes a REST API, including `/portal/*` endpoints (login, semesters, attendance, GPA) for use by other clients.

## Project layout

```
app.py           Streamlit UI (all tabs)
server.py        FastAPI backend: /api/chat, /api/chat-stream, /api/chats, /api/history, /api/health
portal_api.py    FastAPI router mounted at /portal (JIIT portal via pyjiit)
ollama_client.py File text extraction, Ollama model listing, offline fallbacks
syllabus/        Put syllabus PDFs here (e.g. 2025_Sem7-BT-CSE.pdf) – optional
```

## Setup

Requires Python 3.10+ and [Ollama](https://ollama.com/). MongoDB is optional.

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
copy .env.example .env   # then edit if needed
ollama pull llama3        # or any model; pick it in the sidebar
```

## Run

Two terminals:

```powershell
uvicorn server:app --port 8000
```

```powershell
streamlit run app.py
```

Open http://localhost:8501.

## Notes

- **Portal login:** the JIIT portal's API is reverse-engineered by `pyjiit`; if JIIT changes it, login can break. Use "Continue without portal" to keep using the AI features, and try `pip install -U pyjiit`.
- The model selected in the sidebar is used for all AI calls.
- Without MongoDB, chats are kept in the backend's memory and disappear when it restarts.
