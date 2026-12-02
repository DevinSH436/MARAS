import os
import math, re
from datetime import datetime, timedelta
import json

import pandas as pd
import streamlit as st
import requests
import feedparser

from pyjiit import Webportal
from pyjiit.default import CAPTCHA
from pyjiit.exceptions import LoginError, NotLoggedIn, APIError

# helpers from your local module
from ollama_client import (
    extract_text_from_pdf_bytes,
    extract_text_from_pptx_bytes,
    list_local_ollama_models,
    generate_fallback_summary,
    generate_fallback_chat,
)

# ---------- Streamlit setup ----------
st.set_page_config(page_title="MARAS", layout="wide")

def do_rerun():
    if hasattr(st, "rerun"):
        st.rerun()
    elif hasattr(st, "experimental_rerun"):
        st.experimental_rerun()  # older Streamlit
    else:
        # last-resort: set a flag that triggers a quick auto-refresh below
        st.session_state["_force_refresh"] = True

if st.session_state.get("_force_refresh"):
    st.session_state["_force_refresh"] = False
    st.markdown(
        "<meta http-equiv='refresh' content='0'>",
        unsafe_allow_html=True,
    )

st.markdown(
    """
    <style>
    /* basic card for attendance/grades sections, tweak to taste */
    .aa-card {
        background-color: #0f1720;
        border-radius: 12px;
        padding: 16px;
        margin-bottom: 18px;
        box-shadow: 0 6px 18px rgba(0,0,0,0.6);
        border: 1px solid rgba(255,255,255,0.03);
    }
    .aa-section-title { font-size: 18px; font-weight: 600; margin-bottom: 8px; }
    </style>
    """,
    unsafe_allow_html=True,
)

# ---------- Prompt templates ----------
PROMPT_TEMPLATES = {
    "Tutor": (
        "You are an expert university instructor. Be structured, clear, and concise. "
        "Prefer step-by-step reasoning, short examples, and practical tips."
    ),
    "Summarizer": (
        "You are an expert research summarizer. Produce clearly labeled sections and concise bullets."
    ),
    "Recommender": (
        "You are a concise research recommender. Given a user query and a list of papers "
        "(title, authors, abstract, url), produce: (1) a short overview of the area, "
        "(2) why these papers matter, (3) a suggested reading order with one-line reasons."
    ),
}

# ---------- Backend base ----------
API_BASE = os.environ.get("API_BASE", "http://localhost:8000").rstrip("/")


def api_headers():
    return {"Content-Type": "application/json"}


def call_backend_chat(
    user_id: str,
    prompt_text: str,
    max_tokens: int,
    temperature: float = 0.15,
    timeout: int = 240,
    system: str | None = None,
    mode: str | None = None,
    model: str | None = None,
    chat_id: str | None = None,
) -> str:
    payload = {
        "userId": user_id,
        "message": prompt_text,
        "maxTokens": max_tokens,
        "temperature": temperature,
    }
    if system:
        payload["system"] = system
    if mode:
        payload["mode"] = mode
    if model:
        payload["model"] = model
    if chat_id:
        payload["chatId"] = chat_id

    url = f"{API_BASE}/api/chat"
    try:
        r = requests.post(url, json=payload, headers=api_headers(), timeout=timeout)
        r.raise_for_status()
        return r.json().get("reply", "").strip()
    except requests.HTTPError:
        detail = ""
        try:
            detail = r.json()
        except Exception:
            detail = r.text if r is not None else "HTTPError"
        raise RuntimeError(f"Backend/Ollama call failed: {detail}")
    except Exception as e:
        raise RuntimeError(f"Backend/Ollama call failed: {e}")


def fetch_history(user_id: str, chat_id: str | None = None, limit: int = 200):
    """Fetch persisted chat turns from backend (/api/history). Returns list of dicts or None on error."""
    try:
        params = {"userId": user_id, "limit": limit}
        if chat_id:
            params["chatId"] = chat_id
        r = requests.get(f"{API_BASE}/api/history", params=params, timeout=20)
        r.raise_for_status()
        return r.json()
    except Exception as e:
        print("fetch_history error:", e)
        return None


def get_chats(user_id: str):
    """GET /api/chats?userId=... -> list of chats"""
    try:
        r = requests.get(f"{API_BASE}/api/chats", params={"userId": user_id}, timeout=10)
        r.raise_for_status()
        return r.json()  # list of {chatId, title, createdAt}
    except Exception as e:
        print("get_chats error:", e)
        return None


def create_chat(user_id: str, title: str):
    """POST /api/chats -> create chat"""
    try:
        payload = {"userId": user_id, "title": title}
        r = requests.post(f"{API_BASE}/api/chats", json=payload, timeout=10)
        r.raise_for_status()
        return r.json()  # created chat doc
    except Exception as e:
        print("create_chat error:", e)
        return None



if "auth" not in st.session_state:
    st.session_state.auth = {"logged_in": False, "user_id": None, "display_name": None}

if "portal" not in st.session_state:
    st.session_state.portal = None

def do_portal_login(user: str, pwd: str, captcha=None) -> Webportal:
    w = Webportal()
    w.student_login(user, pwd, captcha or CAPTCHA)
    return w


def _finish_login(user_id: str, portal):
    st.session_state.portal = portal
    st.session_state.auth = {"logged_in": True, "user_id": user_id, "display_name": user_id}
    st.session_state.pop("live_captcha", None)
    do_rerun()


def login_page():
    st.title("MARAS — Login")
    st.caption("Sign in with your JIIT webportal roll number and password.")
    live = st.session_state.get("live_captcha")
    with st.form("login_form", clear_on_submit=False):
        user = st.text_input("Roll No")
        pwd = st.text_input("Password", type="password")
        captcha_answer = None
        if live is not None:
            import base64
            st.image(base64.b64decode(live.image), caption="Enter the captcha shown above")
            captcha_answer = st.text_input("Captcha")
        submitted = st.form_submit_button("Login", type="primary")
    if submitted:
        user = user.strip()
        if not user or not pwd:
            st.error("Enter both roll number and password.")
            return
        try:
            captcha = None
            if live is not None:
                from pyjiit.tokens import Captcha
                captcha = Captcha(captcha=(captcha_answer or "").strip(), hidden=live.hidden, image=live.image)
            _finish_login(user, do_portal_login(user, pwd, captcha))
        except LoginError as e:
            if "captcha" in str(e).lower():
                # The built-in captcha was rejected: fetch a real one for the user to solve
                try:
                    st.session_state.live_captcha = Webportal().get_captcha()
                    st.warning("The portal wants a captcha. Solve it below and log in again.")
                    do_rerun()
                except Exception as ce:
                    st.error(f"❌ Portal rejected the captcha and a new one could not be fetched: {ce}")
            else:
                st.error("❌ Login rejected by the portal (check roll number / password).")
                with st.expander("Details"):
                    st.code(str(e))
        except Exception as e:
            st.error(
                "❌ Could not reach or understand the JIIT webportal. Its API may have changed "
                "since this project was written. You can still use the AI features without the portal."
            )
            with st.expander("Details"):
                st.code(f"{type(e).__name__}: {e}")

    st.divider()
    if st.button("Continue without portal (AI features only)"):
        st.session_state.portal = None
        st.session_state.auth = {"logged_in": True, "user_id": "guest", "display_name": "guest"}
        do_rerun()

if not st.session_state.auth["logged_in"]:
    login_page()
    st.stop()

USER_ID = st.session_state.auth["user_id"]
w: Webportal | None = st.session_state.portal
selected_sem = None
st.sidebar.write(f"Signed in as **{USER_ID}**" + ("" if w else " _(no portal)_"))

if st.sidebar.button("Logout"):
    st.session_state.auth = {"logged_in": False, "user_id": None, "display_name": None}
    st.session_state.portal = None
    do_rerun()   # <<<< safe rerun

# =========================
# Sidebar: Ollama info
# =========================
st.sidebar.title("Ollama Settings")
available_models = list_local_ollama_models()
default_env_model = os.environ.get("OLLAMA_MODEL", "llama3:latest")
if available_models:
    _default_idx = available_models.index(default_env_model) if default_env_model in available_models else 0
    chosen_model = st.sidebar.selectbox("Ollama model", available_models, index=_default_idx)
else:
    st.sidebar.warning("Ollama not reachable — AI features will use offline fallbacks.")
    chosen_model = st.sidebar.text_input("Ollama model", value=default_env_model)

verbosity = st.sidebar.selectbox(
    "Answer verbosity",
    ["Short (200 tokens)", "Medium (600 tokens)", "Detailed (1200 tokens)"],
    index=1,
)
TOKENS_MAP = {"Short (200 tokens)": 200, "Medium (600 tokens)": 600, "Detailed (1200 tokens)": 1200}
max_tokens_default = TOKENS_MAP[verbosity]

if st.sidebar.button("Check Ollama / test model"):
    import requests as _r
    ollama_url = os.environ.get("OLLAMA_URL", "http://localhost:11434").rstrip("/") + "/api/generate"
    payload = {"model": chosen_model, "prompt": "Health check: say hello and model name", "stream": False, "options": {"num_predict": 80}}
    try:
        r = _r.post(ollama_url, json=payload, timeout=120)
        st.sidebar.write("Status:", r.status_code)
        try:
            st.sidebar.json(r.json())
        except Exception:
            st.sidebar.text(r.text)
    except Exception as e:
        st.sidebar.error(f"Ollama request failed: {e}")

def _safe_num(v):
    try:
        if v is None or (isinstance(v, str) and v.strip() == ""):
            return math.nan
        return float(v)
    except Exception:
        return math.nan

def _extract_name_code(subjectcode_text: str):
    if not subjectcode_text:
        return ("—", "—")
    m = re.match(r"^(.*)\(([^()]+)\)\s*$", subjectcode_text)
    if m:
        return (m.group(1).strip(), m.group(2).strip())
    return (subjectcode_text.strip(), "—")

def build_attendance_df(att_payload: dict) -> pd.DataFrame:
    rows = []
    for it in att_payload.get("studentattendancelist", []):
        name, code = _extract_name_code(it.get("subjectcode", ""))
        lt = _safe_num(it.get("LTpercantage"))
        lp = _safe_num(it.get("Lpercentage"))
        pp = _safe_num(it.get("Ppercentage"))
        if not math.isnan(lt):
            pct, comp = lt, "LT"
            total, present = _safe_num(it.get("Ltotalclass")), _safe_num(it.get("Ltotalpres"))
        elif not math.isnan(lp):
            pct, comp = lp, "L"
            total, present = _safe_num(it.get("Ltotalclass")), _safe_num(it.get("Ltotalpres"))
        else:
            pct, comp = pp, "P"
            total, present = _safe_num(it.get("Ptotalclass")), _safe_num(it.get("Ptotalpres"))
        rows.append({
            "Subject": name,
            "Code": code,
            "Component": comp,
            "Total Classes": int(total) if not math.isnan(total) else "—",
            "Present": int(present) if not math.isnan(present) else "—",
            "Attendance %": round(pct, 1) if not math.isnan(pct) else "—",
        })
    df = pd.DataFrame(rows)
    if not df.empty:
        df["_sort"] = pd.to_numeric(df["Attendance %"], errors="coerce")
        df = df.sort_values(by="_sort", na_position="last").drop(columns="_sort").reset_index(drop=True)
    return df

def semester_label(sem) -> str:
    for field in ("registration_code", "name", "label", "display", "semester", "sem", "code", "number"):
        if hasattr(sem, field):
            return str(getattr(sem, field))
    return str(sem)

def highlight_attendance(col):
    styles = []
    for v in col:
        try:
            fv = float(v)
            if 0 < fv < 60:
                styles.append("background-color: #ffe6e6")
            else:
                styles.append("background-color: rgba(0,0,0,0)")
        except Exception:
            styles.append("background-color: rgba(0,0,0,0)")
    return styles


def _split_into_chunks(text: str, chunk_size=1800, overlap=200):
    parts, buf = [], []
    total = 0
    for para in re.split(r"\n\s*\n", text):
        p = para.strip()
        if not p:
            continue
        if total + len(p) + 2 <= chunk_size or not buf:
            buf.append(p)
            total += len(p) + 2
        else:
            parts.append("\n\n".join(buf))
            tail = "\n\n".join(buf)[-overlap:]
            buf = [tail, p] if tail else [p]
            total = sum(len(x) for x in buf) + 2*(len(buf)-1)
    if buf:
        parts.append("\n\n".join(buf))
    return parts

CHUNK_SUMMARY_PROMPT = (
    "Summarize the following chunk in 4–6 concise bullets focusing on key ideas, definitions, "
    "methods, and results. Avoid fluff.\n\nChunk:\n{chunk}"
)

FINAL_SYNTH_PROMPT = (
    "Combine the chunk summaries into a single report with these sections:\n"
    "- Short summary (2–3 sentences)\n"
    "- Problem / Motivation\n"
    "- Methods (explain approach in depth)\n"
    "- Results (quantitative if possible)\n"
    "- Strengths and limitations\n"
    "- Suggested next steps / open questions\n\n"
    "Chunk summaries:\n{chunks}\n\nNow produce the final report."
)

# =========================
# Layout
st.title("MARAS — Multi Agent Research Assistant")
tabs = st.tabs(["Dashboard", "AI Chat", "Research Assistant (Files)", "Research Paper Recommender","Exam Planner"])

# ======== DASHBOARD (unchanged, but wrapped in card style) ========
# ======== DASHBOARD (split into Attendance / GPA inner tabs) ========
with tabs[0]:
    st.header("Student Dashboard")

    if w is None:
        st.info("Not connected to the JIIT portal, so attendance and GPA are unavailable. "
                "Log out and sign in with your portal credentials to see them.")
    else:
        # Top controls (semester + SGPA/CGPA selector)
        top_left, top_right = st.columns([1, 1])
        with top_left:
            try:
                reg_sems = w.get_registered_semesters()
                sem_idx = st.selectbox(
                    "Semester (Attendance & Registered Subjects)",
                    options=list(range(len(reg_sems))),
                    format_func=lambda i: semester_label(reg_sems[i]),
                    index=0,
                    key="selected_sem_for_attendance_subjects",
                )
                selected_sem = reg_sems[sem_idx]
            except NotLoggedIn:
                selected_sem = None
                st.error("Session to portal expired. Please logout and log in again.")
            except Exception as e:
                selected_sem = None
                st.error(f"Could not load semesters: {e}")

        with top_right:
            try:
                meta = w.get_attendance_meta()
                sty_numbers = sorted({int(h.stynumber) for h in meta.headers})
                use_latest = st.checkbox("Use latest SGPA/CGPA (stynumber=0)", value=True, key="use_latest_sty")
                chosen_sty = 0 if use_latest else st.selectbox("Or pick stynumber", options=sty_numbers, key="chosen_sty")
            except NotLoggedIn:
                chosen_sty = 0
                st.error("Session to portal expired. Please logout and log in again.")
            except Exception:
                chosen_sty = 0
                st.info("Using latest SGPA/CGPA (stynumber=0).")

        st.divider()

        # inner tabs: Attendance | GPA
        inner = st.tabs(["Attendance", "GPA"])

    
        # ATTENDANCE TAB
        with inner[0]:
            st.subheader("📊 Attendance Overview")
            try:
                att_meta = w.get_attendance_meta()
                header = att_meta.latest_header()
                if selected_sem is None:
                    st.info("Select a semester above to view attendance.")
                else:
                    data = w.get_attendance(header, selected_sem)
                    df_att = build_attendance_df(data)

                    if df_att.empty:
                        st.info("No attendance data for this semester.")
                    else:
                        # Summary row
                        numeric = pd.to_numeric(df_att["Attendance %"], errors="coerce")
                        nonzero = numeric[numeric > 0]
                        avg_pct = nonzero.mean() if not nonzero.empty else float("nan")
                        below_75 = (nonzero < 75).sum()

                        s1, s2, s3 = st.columns([1,1,1])
                        s1.metric("Subjects", len(df_att))
                        s2.metric("Average (non-zero)", f"{avg_pct:.1f}%" if pd.notna(avg_pct) else "—")
                        s3.metric("< 75% Count", int(below_75))

                        st.markdown("### Subject-wise attendance")
                        # show cards in a responsive grid: 2 columns on wide screens, 1 on small
                        cols_per_row = 2
                        cols = st.columns(cols_per_row)
                        for i, row in df_att.iterrows():
                            col = cols[i % cols_per_row]
                            # card HTML to keep appearance
                            pct = row["Attendance %"]
                            subj = row["Subject"]
                            code = row["Code"]
                            comp = row["Component"]
                            present = row["Present"]
                            total = row["Total Classes"]

                            with col:
                                st.markdown('<div class="aa-card">', unsafe_allow_html=True)
                                st.markdown(f"**{subj}**  \n`{code}` — {comp}")
                                # progress bar (percentage)
                                try:
                                    pct_val = float(pct) if isinstance(pct, (float, int, str)) and str(pct).strip() not in ("", "—") else 0.0
                                except Exception:
                                    pct_val = 0.0
                                # visually emphasize low attendance
                                st.progress(min(max(pct_val / 100.0, 0.0), 1.0))
                                st.markdown(f"**{pct_val:.1f}%** — {int(present) if isinstance(present, (int, float)) and not pd.isna(present) else present} / {int(total) if isinstance(total, (int, float)) and not pd.isna(total) else total}")
                                st.markdown('</div>', unsafe_allow_html=True)

                        # download CSV for attendance
                        csv = df_att.to_csv(index=False).encode("utf-8")
                        st.download_button("Download Attendance CSV", csv, "attendance.csv", "text/csv")
            except NotLoggedIn:
                st.error("Session expired. Please log out and log back in.")
            except APIError as e:
                st.error(f"Attendance API error: {e}")
            except Exception as e:
                st.error(f"Attendance error: {e}")

        # GPA TAB
        with inner[1]:
            st.subheader("📈 SGPA / CGPA")
            try:
                gpa_dict = w.get_sgpa_cgpa(int(chosen_sty))
                sem_list = gpa_dict.get("semesterList", [])
                if not sem_list:
                    st.info("No GPA data returned.")
                else:
                    df_raw = pd.DataFrame(sem_list)
                    df_plot = pd.DataFrame({
                        "Semester": df_raw["stynumber"],
                        "SGPA": pd.to_numeric(df_raw.get("sgpa", []), errors="coerce"),
                        "CGPA": pd.to_numeric(df_raw.get("cgpa", []), errors="coerce"),
                    }).sort_values("Semester")

                    import matplotlib.pyplot as plt
                    fig, ax = plt.subplots()
                    ax.plot(df_plot["Semester"], df_plot["SGPA"], marker="o", label="SGPA")
                    ax.plot(df_plot["Semester"], df_plot["CGPA"], marker="o", label="CGPA")
                    ax.set_xlabel("Semester")
                    ax.set_ylabel("Points")
                    ax.set_title("SGPA & CGPA over semesters")
                    ax.grid(True)
                    ax.legend()
                    st.pyplot(fig)

                    df_gpa = pd.DataFrame({
                        "Semester": df_raw["stynumber"],
                        "SGPA": df_raw["sgpa"],
                        "CGPA": df_raw["cgpa"],
                        "Grade Point": df_raw.get("totalgradepoints"),
                        "Course Credits": df_raw.get("totalcoursecredit"),
                    })
                    for c in ["SGPA", "CGPA"]:
                        df_gpa[c] = pd.to_numeric(df_gpa[c], errors="coerce").map(lambda x: f"{x:.2f}" if pd.notna(x) else "")
                    st.markdown("#### GPA table")
                    st.dataframe(df_gpa, use_container_width=True, hide_index=True)

                    overall_sgpa = gpa_dict.get("sgpa")
                    overall_cgpa = gpa_dict.get("cgpa")
                    if overall_sgpa is not None or overall_cgpa is not None:
                        m1, m2 = st.columns(2)
                        m1.metric("Latest SGPA", f"{overall_sgpa:.2f}" if isinstance(overall_sgpa, (int, float)) else overall_sgpa)
                        m2.metric("Current CGPA", f"{overall_cgpa:.2f}" if isinstance(overall_cgpa, (int, float)) else overall_cgpa)

                    # allow download of GPA csv
                    gpa_csv = df_gpa.to_csv(index=False).encode("utf-8")
                    st.download_button("Download GPA CSV", gpa_csv, "gpa.csv", "text/csv")

            except NotLoggedIn:
                st.error("Session expired. Please log out and log back in.")
            except Exception as e:
                st.error(f"GPA error: {e}")


with tabs[1]:
    st.header("AI Chat")

    left_col, right_col = st.columns([1, 3], gap="large")
    with left_col:
        st.subheader("Your Chats")

        chats = get_chats(USER_ID)
        chat_options = [("(New Chat)", None)]
        if chats:
            for c in chats:
                chat_options.append((c.get("title", "Untitled"), c.get("chatId")))
        else:
            if "local_chats" not in st.session_state:
                st.session_state.local_chats = {}
            for cid, title in st.session_state.local_chats.items():
                chat_options.append((title, cid))

        display_labels = [t for t, _ in chat_options]
        selected_index = st.selectbox(
            "Open chat",
            options=list(range(len(chat_options))),
            format_func=lambda i: display_labels[i],
            index=0,
            key="open_chat_index",
        )
        selected_chat_title, selected_chat_id = chat_options[selected_index]

        new_title = st.text_input("New chat title", value="New chat", key="new_chat_title")
        if st.button("Create chat"):
            created = None
            if chats is not None:
                created = create_chat(USER_ID, new_title.strip() or "New chat")
                if not created:
                    st.error("Create failed (backend). See server logs.")
                else:
                    st.success("Chat created.")
                    do_rerun()  # <<<< safe rerun
            else:
                cid = f"local-{len(st.session_state.local_chats)+1}-{int(datetime.utcnow().timestamp())}"
                st.session_state.local_chats[cid] = new_title.strip() or "New chat"
                st.success("Chat created (session only).")
                do_rerun()  # <<<< safe rerun

    with right_col:
        active_chat_id = selected_chat_id
        st.subheader(selected_chat_title if active_chat_id else "General chat")

        if "chat_history_ui" not in st.session_state:
            st.session_state.chat_history_ui = {}  # chatId or "global" -> [(role, text)]
        key = active_chat_id or "global"

        def _to_ui(turns):
            return [("You" if t.get("role") == "user" else "Assistant", t.get("message", t.get("content", ""))) for t in turns]

        persisted_turns = fetch_history(USER_ID, chat_id=active_chat_id, limit=200)
        if persisted_turns is not None:
            st.session_state.chat_history_ui[key] = _to_ui(persisted_turns)
        else:
            st.session_state.chat_history_ui.setdefault(key, [])

        with st.form("chat_form", clear_on_submit=True):
            user_input = st.text_area("Enter your question", key=f"input_{key}", height=100)
            submitted = st.form_submit_button("Send", type="primary")

        if submitted and user_input.strip():
            history_ui = st.session_state.chat_history_ui[key]
            history_ui.append(("You", user_input))
            tutor_system = PROMPT_TEMPLATES["Tutor"] + (
                " For substantive questions, structure the answer with these labeled sections: "
                "Short summary (1 sentence), Step-by-step explanation, Example, "
                "Common pitfalls and how to avoid them, Suggested further reading. "
                "For greetings or quick follow-ups, just answer naturally."
            )
            with st.spinner("Getting answer..."):
                try:
                    answer = call_backend_chat(
                        user_id=USER_ID,
                        prompt_text=user_input,
                        max_tokens=max_tokens_default,
                        system=tutor_system,
                        mode="tutor",
                        model=chosen_model,
                        chat_id=active_chat_id,
                    )
                    if not answer.strip():
                        raise RuntimeError("Empty reply")
                except Exception as e:
                    st.error(f"{e}. Using fallback responder.")
                    answer = generate_fallback_chat(user_input)
            history_ui.append(("Assistant", answer))

        for role, text in st.session_state.chat_history_ui.get(key, []):
            with st.chat_message("user" if role == "You" else "assistant"):
                st.markdown(text)

with tabs[2]:
    st.header("Research Assistant — Upload PDF / PPTX / TXT")
    col_left, col_right = st.columns([2, 1])

    with col_left:
        uploaded_file = st.file_uploader("Upload file (.pdf, .pptx, .txt)", type=["pdf", "pptx", "txt"])
        text_input = st.text_area("Or paste text here (optional)", height=220)

        extracted_text = ""
        file_name = None
        if uploaded_file is not None:
            file_name = uploaded_file.name
            raw_bytes = uploaded_file.read()
            if file_name.lower().endswith(".pdf"):
                extracted_text = extract_text_from_pdf_bytes(raw_bytes) or ""
            elif file_name.lower().endswith(".pptx"):
                extracted_text = extract_text_from_pptx_bytes(raw_bytes) or ""
            elif file_name.lower().endswith(".txt"):
                try:
                    extracted_text = raw_bytes.decode("utf-8")
                except Exception:
                    extracted_text = raw_bytes.decode("latin-1", errors="ignore")
            else:
                st.error("Unsupported file type.")

        final_text = text_input.strip() if text_input.strip() else extracted_text

        if st.button("Summarize file/text"):
            if not final_text:
                st.warning("Please upload a file or paste text to summarize.")
            else:
                with st.spinner("Summarizing..."):
                    try:
                        chunks = _split_into_chunks(final_text, chunk_size=1800, overlap=200)
                        if not chunks:
                            raise ValueError("No extractable text found in the file.")

                        chunk_summaries = []
                        for i, ch in enumerate(chunks, 1):
                            st.write(f"Summarizing chunk {i}/{len(chunks)} …")
                            chunk_prompt = CHUNK_SUMMARY_PROMPT.format(chunk=ch[:8000])
                            chunk_sum = call_backend_chat(
                                user_id=USER_ID,
                                prompt_text=chunk_prompt,
                                max_tokens=250,
                                system=PROMPT_TEMPLATES["Summarizer"],
                                timeout=420,
                                mode="summarize_chunk",
                                model=chosen_model,
                            )
                            chunk_summaries.append(f"Chunk {i} summary:\n{chunk_sum}")

                        synth_prompt = FINAL_SYNTH_PROMPT.format(chunks="\n\n".join(chunk_summaries))
                        summary = call_backend_chat(
                            user_id=USER_ID,
                            prompt_text=synth_prompt,
                            max_tokens=min(900, max_tokens_default),
                            system=PROMPT_TEMPLATES["Summarizer"],
                            timeout=600,
                            mode="summarize_final",
                            model=chosen_model,
                        )

                    except Exception as e:
                        st.error(f"Ollama summarization failed: {e}. Using fallback summary.")
                        summary = generate_fallback_summary(final_text)

                st.session_state["last_summary"] = summary
                st.session_state["last_text"] = final_text
                st.markdown("**Summary:**")
                st.write(summary)

    with col_right:
        st.markdown("**Options & Export**")
        if "last_summary" in st.session_state:
            md = f"# Summary\n\nGenerated: {datetime.utcnow().isoformat()}Z\n\n"
            md += st.session_state["last_summary"] + "\n\n"
            st.download_button("Download summary.md", data=md, file_name="summary.md", mime="text/markdown")
            st.markdown("**Preview (truncated)**")
            preview = st.session_state.get("last_text", "")
            st.write(preview[:2000] + ("..." if len(preview) > 2000 else ""))
        else:
            st.markdown("_No summary generated yet._")

with tabs[3]:
    st.header("🧾 Research Paper Recommender (Ollama + arXiv)")
    if "paper_recommender_history" not in st.session_state:
        st.session_state.paper_recommender_history = []

    cols = st.columns([1, 1, 1])
    with cols[0]:
        if st.button("↻ Refresh sources (clear cache)"):
            st.cache_data.clear()
            st.success("Cache cleared. Try again.")

    with st.form("paper_recommender_form", clear_on_submit=True):
        user_query = st.text_input("Enter a research topic or question", "")
        n_results = st.slider("Number of papers to fetch", 3, 10, 5)
        submitted = st.form_submit_button("Search & Recommend")

    @st.cache_data(ttl=3600, show_spinner=False)
    def search_arxiv_papers(query, max_results=5):
        import time
        from requests.adapters import HTTPAdapter
        from urllib3.util.retry import Retry

        SLEEP_BETWEEN_CALLS = 3.2
        params = {
            "search_query": f"all:{query}",
            "start": 0,
            "max_results": int(max_results),
            "sortBy": "submittedDate",
            "sortOrder": "descending",
        }

        sess = requests.Session()
        sess.headers.update({"User-Agent": "MARAS/1.0"})
        retry = Retry(total=3, backoff_factor=1.0, status_forcelist=[429, 500, 502, 503, 504], respect_retry_after_header=True)
        sess.mount("http://", HTTPAdapter(max_retries=retry))
        sess.mount("https://", HTTPAdapter(max_retries=retry))

        for base in ("https://export.arxiv.org/api/query", "http://export.arxiv.org/api/query"):
            try:
                r = sess.get(base, params=params, timeout=40)
                r.raise_for_status()
                feed = feedparser.parse(r.text)
                time.sleep(SLEEP_BETWEEN_CALLS)
                papers = []
                for entry in getattr(feed, "entries", []):
                    authors = ", ".join([a.name for a in getattr(entry, "authors", [])]) or "Unknown"
                    papers.append({
                        "title": (getattr(entry, "title", "") or "").strip(),
                        "authors": authors,
                        "summary": ((getattr(entry, "summary", "") or "").strip()[:600] + "..."),
                        "url": getattr(entry, "link", ""),
                        "published": (getattr(entry, "published", "") or "")[:10],
                    })
                return papers
            except requests.HTTPError as e:
                if e.response is not None and e.response.status_code == 429:
                    time.sleep(5.0)
                    continue
                raise
            except Exception:
                continue
        return []

    if submitted and user_query.strip():
        st.session_state.paper_recommender_history.append(("You", user_query))
        with st.spinner("Fetching papers from arXiv and analyzing..."):
            try:
                papers = search_arxiv_papers(user_query, n_results)
                if not papers:
                    st.warning("No papers found.")
                else:
                    paper_descriptions = "\n\n".join(
                        [f"Title: {p['title']}\nAuthors: {p['authors']}\nURL: {p['url']}\nAbstract: {p['summary']}" for p in papers]
                    )
                    system_text = PROMPT_TEMPLATES["Recommender"]
                    prompt = f"""
The user asked: "{user_query}"

Here are {len(papers)} relevant papers from arXiv:

{paper_descriptions}

Summarize:
1. What this research area is about.
2. Why these papers are important or interesting.
3. Suggested reading order or focus for a student.
4. Conclude with encouragement for further exploration.
"""
                    try:
                        llm_summary = call_backend_chat(
                            user_id=USER_ID,
                            prompt_text=prompt,
                            max_tokens=max_tokens_default,
                            system=system_text,
                            mode="recommender",
                            model=chosen_model,
                        )
                        if not llm_summary.strip():
                            raise RuntimeError("Empty reply")
                    except Exception as e:
                        st.warning(f"Ollama failed: {e}, using fallback.")
                        llm_summary = generate_fallback_chat(prompt)

                    st.session_state.paper_recommender_history.append(("Assistant", llm_summary))
                    st.session_state.paper_recommender_history.append(("Papers", papers))
            except Exception as e:
                st.error(f"Error fetching / summarizing: {e}")

    for role, msg in st.session_state.paper_recommender_history[::-1]:
        if role == "You":
            st.markdown(f"**🧑 You:** {msg}")
        elif role == "Assistant":
            st.markdown(f"**🤖 Assistant:** {msg}")
        elif role == "Papers":
            papers = msg
            st.markdown("### 📚 Recommended Papers")
            for p in papers:
                with st.expander(f"**{p['title']}**"):
                    st.markdown(f"**Authors:** {p['authors']}")
                    st.markdown(f"**Published:** {p['published']}")
                    st.markdown(p["summary"])
                    st.markdown(f"[🔗 Read on arXiv]({p['url']})")
# -------------------------
# EXAM PLANNER (local-only)
# -------------------------
with tabs[4]:
    st.header("🗓️ Exam Planner — Local (uses local syllabus PDFs)")

    st.markdown(
        """
        This planner reads syllabus PDFs kept locally and creates a date-by-date study plan for one or more exams.
        - Every PDF in the `syllabus/` folder (next to `app.py`) is loaded automatically.
        - You can also upload one or more syllabus PDFs below.
        """
    )
    SYLLABUS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "syllabus")

    uploaded_local = st.file_uploader("Upload additional syllabus PDF (optional, local only)", type=["pdf"], accept_multiple_files=True)

    available_files = []  # [{"name": str, "data": bytes}]
    if os.path.isdir(SYLLABUS_DIR):
        for fname in sorted(os.listdir(SYLLABUS_DIR)):
            if fname.lower().endswith(".pdf"):
                with open(os.path.join(SYLLABUS_DIR, fname), "rb") as fh:
                    available_files.append({"name": fname, "data": fh.read()})
    for f in uploaded_local or []:
        available_files.append({"name": f.name, "data": f.getvalue()})

    if not available_files:
        st.warning("No syllabus PDFs found. Upload one above or put PDFs in the `syllabus/` folder.")
        st.stop()

    @st.cache_data(show_spinner="Reading syllabus PDF...")
    def read_pdf_text_from_bytes(data: bytes) -> str:
        """Best-effort text extraction; cached by file content."""
        try:
            return extract_text_from_pdf_bytes(data) or ""
        except Exception:
            return ""

    def _clean_line(line: str) -> str:
        line = line.strip()
        if re.fullmatch(r"page\s*\d+|\d{1,3}", line.lower()):
            return ""
        if re.search(r"month\s+from|session\s+\d{4}|2024-2025|2024-25|session\s+\d{4}", line, re.I):
            return ""
        return line

    def extract_course_blocks(text: str):
        """
        Split the full PDF text into candidate course blocks.
        We'll look for occurrences of 'Course Code' or uppercase code-like tokens (pattern: digits+letters).
        Returns list of block strings.
        """
        if not text:
            return []
        lines = [l for l in (line.strip() for line in text.splitlines()) if l]
        joined = "\n".join(lines)

        if re.search(r"Course\s*Code", joined, re.I):
            parts = re.split(r"(?=Course\s*Code)", joined, flags=re.I)
            # some parts may be header noise; keep those that contain a code-like token
            blocks = [p for p in parts if re.search(r"[A-Za-z0-9]{5,}\d{2,}", p) or re.search(r"Course\s*Name", p, re.I)]
            return blocks

        
        code_lines_idx = []
        for i, line in enumerate(lines):
            if re.search(r"\b\d{2,3}[A-Za-z]{1,4}\d{2,4}\b", line):  # e.g. 17B1NBT732
                code_lines_idx.append(i)

        if not code_lines_idx:
            chunk_size = 5000
            return [joined[i:i+chunk_size] for i in range(0, len(joined), chunk_size)]

        blocks = []
        for idx, start in enumerate(code_lines_idx):
            end = code_lines_idx[idx+1] if idx+1 < len(code_lines_idx) else len(lines)
            block = "\n".join(lines[start:end])
            blocks.append(block)
        return blocks

    def parse_single_course(block_text: str) -> dict:
        """
        Parse a single course block and return dict with keys:
        - code (string)
        - name (string)
        - modules: list of {index, title, topics, raw}
        """
        out = {"code": None, "name": None, "modules": []}
        if not block_text:
            return out

        # clean block lines
        raw_lines = [l for l in (line.strip() for line in block_text.splitlines()) if l]
        # join for some regex searches
        joined = "\n".join(raw_lines)

        # 1) find course code (try labelled 'Course Code' first)
        m = re.search(r"Course\s*Code[:\s]*([A-Za-z0-9\-\_() ]{4,30})", joined, re.I)
        if m:
            code = m.group(1).strip()
            # remove parentheses if present
            code = code.strip()
            out["code"] = code
        else:
            m2 = re.search(r"\b\d{2,3}[A-Za-z]{1,4}\d{2,4}\b", joined)
            if m2:
                out["code"] = m2.group(0).strip()

        m_name = re.search(r"Course\s*Name[:\s]*([^\n]{4,120})", joined, re.I)
        if m_name:
            out["name"] = m_name.group(1).strip()
        else:
            if out["code"]:
                for line in raw_lines[:10]:  
                    if out["code"] in line:
                        name = line.replace(out["code"], "").strip()
                        name = re.sub(r"[\(\)\-—:]+", " ", name).strip()
                        if name and not re.search(r"\d{4}", name):
                            out["name"] = name
                            break
            # fallback: take the first long line as name
            if not out["name"]:
                for line in raw_lines[:8]:
                    if len(line) > 8 and not re.search(r"semester|session|month", line, re.I):
                        out["name"] = line.strip()
                        break

        modules = []
        module_starts = []
        for i, line in enumerate(raw_lines):
            line_clean = _clean_line(line)
            if not line_clean:
                continue
            if re.match(r"^\d+\.\s+", line_clean):
                module_starts.append((i, line_clean))
            elif re.match(r"^Module\s*\d+\b", line_clean, re.I):
                module_starts.append((i, line_clean))
        if module_starts:
            for idx, (start_idx, start_line) in enumerate(module_starts):
                # determine end index
                end_idx = module_starts[idx+1][0] if idx+1 < len(module_starts) else len(raw_lines)
                # title extraction: text after the numbering on start_line
                m = re.match(r"^\d+\.\s*(.+)", start_line)
                if m:
                    title = m.group(1).strip()
                else:
                    # Module N - Title
                    m2 = re.match(r"^Module\s*\d+\s*[:-]?\s*(.+)", start_line, re.I)
                    title = m2.group(1).strip() if m2 else start_line

                # collect topic lines within the block
                block_lines = raw_lines[start_idx+1:end_idx]
                topics = []
                for ln in block_lines:
                    ln2 = _clean_line(ln)
                    if not ln2:
                        continue
                    # heuristics: lines with commas or longer than 30 chars more likely topic descriptions
                    if len(ln2) > 25 or ("," in ln2 and len(ln2) > 10):
                        topics.append(ln2)
                    # stop collecting when next module begins (handled by end_idx)
                    if len(topics) >= 8:
                        break
                modules.append({"index": idx+1, "title": title, "topics": topics, "raw": "\n".join(block_lines)})
        else:
            for m in re.finditer(r"(Title\s+of\s+the\s+Module|Module\s+Title|Module\s+No)", joined, re.I):
                # starting position
                start_pos = m.end()
                tail = joined[start_pos:start_pos+5000]
                # split by newline and take lines that look like module entries (lines that begin with a number or text of adequate length)
                for ln in tail.splitlines():
                    ln = ln.strip()
                    if not ln:
                        continue
                    if re.match(r"^\d+\b", ln) or len(ln) > 10:
                        # just push a few of these
                        modules.append({"index": len(modules)+1, "title": ln, "topics": [], "raw": ln})
                    if len(modules) >= 12:
                        break
                break

        out["modules"] = modules
        return out

    def build_syllabi_from_pdf_text(text: str):
        """
        Given the whole PDF text, return a dict: {course_code_or_key: parsed_data}
        parsed_data: {code, name, modules, source_file}
        """
        syllabi = {}
        blocks = extract_course_blocks(text)
        if not blocks:
            return syllabi
        for b in blocks:
            parsed = parse_single_course(b)
            # if no code, synthesize one from first words or hash
            key = parsed.get("code") or None
            if not key:
                # use first line as fallback key
                first_line = (b.splitlines()[0] if b.splitlines() else "unknown").strip()
                key = re.sub(r"\s+", "_", first_line)[:40]
            parsed.setdefault("source_file", "local")
            syllabi[key] = parsed
        return syllabi

    syllabi = {}
    for f in available_files:
        text = read_pdf_text_from_bytes(f["data"])
        parsed_map = build_syllabi_from_pdf_text(text)
        for k, v in parsed_map.items():
            v["source_file"] = f["name"]
            key = k
            suffix = 1
            while key in syllabi:
                key = f"{k}__{suffix}"
                suffix += 1
            syllabi[key] = v



    # show discovered courses
    st.markdown("**Discovered syllabi / courses (from local PDFs):**")
    for k, v in syllabi.items():
        st.write(f"- `{k}` — {v.get('name') or '(no title found)'} — `{v.get('source_file')}` — {len(v.get('modules', []))} modules")

    use_registered = st.checkbox(
        "Autofill using registered subjects from portal", value=False, disabled=(w is None or selected_sem is None)
    )
    reg_subjects = []
    if use_registered and w is not None and selected_sem is not None:
        try:
            reg = w.get_registered_subjects_and_faculties(selected_sem)
            seen = set()
            for subj in reg.subjects:
                code = getattr(subj, "subject_code", None) or getattr(subj, "subject_desc", "")
                if code in seen:
                    continue  # one row per component (L/T/P); keep one per subject
                seen.add(code)
                reg_subjects.append({"name": getattr(subj, "subject_desc", str(subj)), "code": code})
        except Exception:
            st.info("Could not import registered subjects (session to portal may have expired).")

    # User picks which courses they want to plan for
    if "selected_codes_override" in st.session_state:
        st.session_state["planner_codes"] = [c for c in st.session_state.pop("selected_codes_override") if c in syllabi]
    if "planner_codes" in st.session_state:  # drop courses whose PDF was removed
        st.session_state["planner_codes"] = [c for c in st.session_state["planner_codes"] if c in syllabi]
    col1, col2 = st.columns([2,1])
    with col1:
        selected_codes = st.multiselect(
            "Select course codes to create study plans for (choose at least one)",
            options=list(syllabi.keys()),
            format_func=lambda x: f"{x} — {syllabi[x].get('name') or ''}",
            default=None if "planner_codes" in st.session_state else ([list(syllabi.keys())[0]] if syllabi else []),
            help="Pick the course codes you want the planner to cover.",
            key="planner_codes",
        )
    with col2:
        # quick import registered as selected
        if reg_subjects and st.button("Use registered subjects"):
            # map reg_subjects codes to nearest keys in syllabi (simple substring match)
            mapped = []
            for rsub in reg_subjects:
                c = rsub.get("code") or rsub.get("name")
                # try exact key
                if c in syllabi:
                    mapped.append(c)
                else:
                    # find key that contains c
                    for k in syllabi.keys():
                        if str(c).lower() in str(k).lower() or str(k).lower() in str(c).lower():
                            mapped.append(k)
                            break
            if mapped:
                st.session_state["selected_codes_override"] = list(dict.fromkeys(mapped))
                do_rerun()
            else:
                st.info("None of your registered subjects matched a course in the syllabus PDF.")

    if not selected_codes:
        st.warning("Select at least one course code to plan.")
        st.stop()

    # Exam dates entry
    st.subheader("Enter exam dates (one per selected course)")
    exam_dates = {}
    for code in selected_codes:
        default_name = syllabi[code].get("name") or code
        d = st.date_input(f"Exam date for {default_name} ({code})", key=f"exam_{code}")
        exam_dates[code] = d

    # Planner settings
    st.markdown("**Planner options**")
    days_per_topic = st.slider("Default study hours per topic (approx)", 1, 6, 2)
    start_from = st.date_input("Start planning from (default = today)", value=datetime.utcnow().date())

    if st.button("Generate study plan"):
        plans = {}
        for code in selected_codes:
            parsed = syllabi.get(code, {})
            modules = parsed.get("modules", []) or []
            weights = []
            for m in modules:
                tcount = len(m.get("topics") or [])
                weights.append(max(tcount, 1))
            if not weights:
                # create one module representing whole course
                modules = [{"index": 1, "title": parsed.get("name") or "Syllabus", "topics": [parsed.get("name") or "Read Syllabus"], "raw": ""}]
                weights = [len(modules[0]["topics"]) or 1]

            total_weight = sum(weights)
            # compute number of days between start_from and exam date (inclusive of last day)
            exam_date = exam_dates[code]
            days_available = (datetime.combine(exam_date, datetime.min.time()).date() - start_from).days
            if days_available < 1:
                days_available = 1
            # allocate days proportionally to weights
            module_days = [max(int(round(days_available * (w / total_weight))), 1) for w in weights]
            # adjust rounding to match total days_available
            diff = days_available - sum(module_days)
            idx = 0
            while diff != 0 and len(module_days) > 0:
                module_days[idx % len(module_days)] += 1 if diff > 0 else -1
                diff = days_available - sum(module_days)
                idx += 1

            # build schedule: for each module, split its days into topics
            schedule = []
            current_date = start_from
            for m, m_days in zip(modules, module_days):
                topics = m.get("topics") or ["Read module content"]
                # if fewer topics than days, repeat or assign subtopics
                per_topic_days = max(1, int(round(m_days / max(len(topics), 1))))
                for t in topics:
                    assign_days = per_topic_days
                    for dd in range(assign_days):
                        if len(schedule) >= days_available:
                            break
                        schedule.append({"date": current_date.isoformat(), "module": m.get("title"), "topic": t})
                        current_date = current_date + timedelta(days=1)
                    if len(schedule) >= days_available:
                        break
                # if still days left for this module, add review slots
                while len(schedule) < days_available and (len(schedule) < sum(module_days[:modules.index(m)+1])):
                    schedule.append({"date": current_date.isoformat(), "module": m.get("title"), "topic": "Review / Practice"})
                    current_date = current_date + timedelta(days=1)
            plans[code] = {"parsed": parsed, "schedule": schedule, "exam_date": exam_date.isoformat()}

        # show plans
        for code, plan in plans.items():
            st.markdown(f"### Plan for `{code}` — {plan['parsed'].get('name')}")
            df_plan = pd.DataFrame(plan["schedule"])
            if df_plan.empty:
                st.info("No schedule generated (not enough days).")
                continue
            st.dataframe(df_plan, use_container_width=True, hide_index=True)
            # allow CSV download
            csv = df_plan.to_csv(index=False).encode("utf-8")
            st.download_button(f"Download plan CSV for {code}", csv, file_name=f"study_plan_{code}.csv", mime="text/csv")
