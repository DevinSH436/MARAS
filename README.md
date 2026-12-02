# MARAS 🎓🤖

**Multi Agent Research Assistant: a private, local-first AI study and research copilot for university students,** built with FastAPI, Streamlit and local LLMs on [Ollama](https://ollama.com).

MARAS brings a student's academic life into one dashboard. It pulls **attendance and SGPA/CGPA** from the college web portal and runs specialised LLM roles on top: a **Tutor**, a **Research Summarizer**, a **Paper Recommender** and an **Exam Planner**. Each one has its own system prompt, context strategy and output format. Everything runs **on your own machine**: no API keys, and your notes and chats never leave the laptop.

![AI Chat](docs/screenshots/02-ai-chat.jpg)

| Assistant | What it does | Under the hood |
|---|---|---|
| 🧑‍🏫 **Tutor** | Answers study questions with a short summary, step-by-step explanation, example, common pitfalls and further reading | Multi-turn chat memory per conversation, structured-answer system prompt, model picker |
| 📄 **Research Summarizer** | Turns a PDF, PPTX or pasted paper into a report: summary, problem, methods, results, strengths and limitations, next steps | Text extraction (pypdf, python-pptx) → overlapping chunks → **map-reduce summarization** → Markdown export |
| 🔎 **Paper Recommender** | Finds the latest papers on any topic and explains the field, why each paper matters and a reading order | **arXiv API** search with retry/backoff → LLM synthesis grounded in the fetched abstracts |
| 🗓️ **Exam Planner** | Reads syllabus PDFs and builds a day-by-day study plan up to each exam | Rule-based syllabus parser (course codes, modules, topics) → workload-weighted scheduling → CSV export |
| 📊 **Student Dashboard** | Attendance per subject with < 75% alerts, SGPA/CGPA trend chart | JIIT web portal via [`pyjiit`](https://pypi.org/project/pyjiit/), pandas, matplotlib |

---

## ✨ Highlights

- **100% local LLM inference** with Ollama (tested with `qwen3.5:4b`; works with Llama 3, Mistral, Gemma…). Reasoning models are called with `think: false` so they don't use up the token budget on hidden thinking.
- **Map-reduce summarization** of long documents: each ~1.8k-character chunk is summarized separately, then synthesized into one report. This works within small context windows.
- **Stateful and stateless LLM calls are kept separate.** Tutor chats keep per-conversation history, while summarizer and recommender calls are one-shot and never leak into your chat memory.
- **Encrypted chat history**: messages are stored in **MongoDB** with optional **AES-GCM encryption at rest** (up to 256-bit keys). Without MongoDB it falls back to in-memory storage, so it runs anywhere.
- **Graceful degradation**:
  - Ollama down → offline extractive summaries and helpful fallback replies.
  - Portal down → **guest mode** with all AI features still available.
  - Captcha rejected → a live captcha challenge.
- **REST API** (FastAPI + OpenAPI docs at `/docs`): chat, streaming chat, chat sessions, history, plus `/portal/*` endpoints for login, semesters, attendance and GPA.

## 📸 Screenshots

| Research Summarizer (map-reduce report) | Paper Recommender (arXiv + LLM) |
|---|---|
| ![Research summary](docs/screenshots/03-research-summary.jpg) | ![Paper recommender](docs/screenshots/04-paper-recommender.jpg) |
| **Exam Planner (syllabus PDF → study plan)** | **Login (portal or guest mode)** |
| ![Exam planner](docs/screenshots/05-exam-planner.jpg) | ![Login](docs/screenshots/01-login.jpg) |

## 🏗️ Architecture

```mermaid
flowchart LR
    UI["Streamlit UI<br/>app.py"] -->|REST| API["FastAPI backend<br/>server.py"]
    UI -->|pyjiit| PORTAL["College web portal<br/>attendance · GPA"]
    UI -->|HTTP| ARXIV["arXiv API"]
    API -->|/api/chat| OLLAMA["Ollama<br/>local LLM"]
    API --> MONGO[("MongoDB<br/>AES-GCM encrypted chats")]
    API -->|/portal/*| PORTAL
```

```
app.py           Streamlit UI: dashboard, tutor chat, summarizer, recommender, exam planner
server.py        FastAPI: /api/chat, /api/chat-stream, /api/chats, /api/history, /api/health
portal_api.py    FastAPI router at /portal (portal login, semesters, attendance, GPA)
ollama_client.py PDF/PPTX text extraction, Ollama model discovery, offline fallbacks
syllabus/        Syllabus PDFs for the exam planner (a demo syllabus is included)
docs/screenshots App screenshots
```

## 🚀 Quick start

Needs Python 3.10+ and [Ollama](https://ollama.com). MongoDB is optional.

```powershell
ollama pull qwen3.5:4b
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
copy .env.example .env      # optional: Mongo URL, encryption key, default model
```

Run the backend and the UI in two terminals:

```powershell
uvicorn server:app --port 8000
```

```powershell
streamlit run app.py
```

Open http://localhost:8501, then sign in with your portal credentials or click **Continue without portal** to use the AI features only. Pick your model in the sidebar.

### Configuration (`.env`)

| Variable | Default | Purpose |
|---|---|---|
| `OLLAMA_URL` | `http://localhost:11434` | Ollama server |
| `MODEL` | `llama3` | Backend default model (the UI's picker overrides it) |
| `MONGO_URL` | `mongodb://localhost:27017` | Persistent chat history (in-memory if unreachable) |
| `ENCRYPTION_KEY` | *(empty)* | urlsafe-base64 16/24/32-byte key enables AES-GCM at rest |
| `API_BASE` | `http://localhost:8000` | Where the UI finds the backend |

## 🧰 Tech stack

- **AI / LLM:** Ollama · local LLMs (Qwen, Llama 3) · prompt engineering · map-reduce summarization · role-specialised assistants
- **Backend:** Python · FastAPI · Pydantic v2 · httpx (async) · Uvicorn · REST + streaming responses
- **Data & storage:** MongoDB (PyMongo) · AES-GCM (cryptography) · pandas · matplotlib
- **Documents & research:** pypdf · python-pptx · arXiv API · feedparser
- **Frontend:** Streamlit

## ⚠️ Notes

- The college portal integration uses the community `pyjiit` library, which reverse-engineers the portal's API. If the portal changes, login can break; guest mode keeps every AI feature working.
- The included `syllabus/sample_syllabus.pdf` is demo data.
