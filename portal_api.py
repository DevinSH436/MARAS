# portal_api.py
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel
from datetime import datetime, timedelta
from typing import Optional, List, Dict, Any
import math
import re
import traceback
import os

from pyjiit import Webportal
from pyjiit.default import CAPTCHA
from pyjiit.exceptions import LoginError, NotLoggedIn, APIError

router = APIRouter()

# In-memory sessions: userId -> {"portal": Webportal, "expires_at": datetime}
SESSIONS: Dict[str, Dict[str, Any]] = {}

# Configuration: TTLs (minutes)
SESSION_TTL_MINUTES = int(os.getenv("SESSION_TTL_MINUTES", "30"))

# ---------------------- Helpers (extracted / adapted) ----------------------
def _safe_num(v) -> float:
    if v is None:
        return float("nan")
    try:
        if isinstance(v, str):
            v = v.strip().replace("%", "").replace(",", "")
            if v == "":
                return float("nan")
        return float(v)
    except Exception:
        return float("nan")


def _extract_name_code(subject_code_field: str):
    if not subject_code_field:
        return ("", "")
    s = subject_code_field.strip()
    if " - " in s:
        left, right = s.split(" - ", 1)
        return (right.strip(), left.strip())
    m = re.search(r"(.+)\(([^)]+)\)$", s)
    if m:
        name = m.group(1).strip()
        code = m.group(2).strip()
        return (name, code)
    m2 = re.search(r"([A-Za-z]{1,5}\d{1,4})", s)
    if m2:
        code = m2.group(1)
        name = s.replace(code, "").replace("-", "").strip()
        return (name or code, code)
    return (s, "")

def _make_session_key(user_id: str) -> str:
    return user_id.strip().lower()

def create_portal_session(user_id: str, password: str) -> Webportal:
    """
    Creates a Webportal instance (performs student_login) and stores it in memory.
    Raises HTTPException on failure.
    """
    try:
        w = Webportal()
        w.student_login(user_id, password, CAPTCHA)
    except LoginError as e:
        raise HTTPException(status_code=401, detail=f"Login failed: {str(e)}")
    except Exception as e:
        # Generic error from pyjiit
        raise HTTPException(status_code=500, detail=f"pyjiit login error: {str(e)}")

    key = _make_session_key(user_id)
    SESSIONS[key] = {
        "portal": w,
        "expires_at": datetime.utcnow() + timedelta(minutes=SESSION_TTL_MINUTES)
    }
    return w

def get_portal_session(user_id: str) -> Optional[Webportal]:
    """
    Return the active Webportal instance for user_id, or None if missing/expired.
    """
    key = _make_session_key(user_id)
    rec = SESSIONS.get(key)
    if not rec:
        return None
    if rec["expires_at"] < datetime.utcnow():
        # expired: remove and return None
        del SESSIONS[key]
        return None
    return rec["portal"]

def touch_session(user_id: str):
    key = _make_session_key(user_id)
    if key in SESSIONS:
        SESSIONS[key]["expires_at"] = datetime.utcnow() + timedelta(minutes=SESSION_TTL_MINUTES)

# ---------------------- Request/Response models ----------------------
class LoginRequest(BaseModel):
    userId: str
    password: str

class AttendanceRow(BaseModel):
    Subject: str
    Code: str
    Component: str
    Total_Classes: Optional[int]
    Present: Optional[int]
    Attendance_pct: Optional[float]

class AttendanceResponse(BaseModel):
    attendance: List[AttendanceRow]
    cached: bool = False

class GPAResponse(BaseModel):
    raw: dict

# ---------------------- Endpoints ----------------------
@router.get("/semesters")
def list_semesters(
    userId: str = Query(...),
    password: Optional[str] = Query(None, description="Optional portal password if session expired")
):
    """
    Returns list of registered semesters for the portal user in the form:
      [ { "index": 0, "name": "Sem 1 (2024)" }, { "index": 1, "name": "Sem 2 (2024)" }, ... ]
    If session expired and password provided, it will re-login.
    """
    w = get_portal_session(userId)
    if not w:
        if password:
            w = create_portal_session(userId, password)
        else:
            raise HTTPException(status_code=401, detail="No active portal session. Call /portal/login or resend with password")

    try:
        reg_sems = w.get_registered_semesters()
    except NotLoggedIn:
        key = _make_session_key(userId)
        if key in SESSIONS:
            del SESSIONS[key]
        raise HTTPException(status_code=401, detail="Portal session expired. Please login again.")
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to fetch semesters: {e}")

    out = []
    for i, s in enumerate(reg_sems or []):
        # prefer readable 'name' field else fallback to registration_code or index
        display = getattr(s, "name", None) or getattr(s, "registration_code", None) or f"Semester {i}"
        out.append({"index": i, "name": str(display)})
    return out


@router.post("/login")
def portal_login(payload: LoginRequest):
    """
    Perform pyjiit login and create an in-memory portal session for userId.
    Returns session metadata.
    """
    w = create_portal_session(payload.userId, payload.password)
    # optionally try to fetch number of registered semesters as a small sanity check
    try:
        reg_sems = w.get_registered_semesters()
        sem_count = len(reg_sems) if reg_sems is not None else 0
    except Exception:
        sem_count = 0
    return {"status": "ok", "userId": payload.userId, "registered_semesters": sem_count, "session_ttl_minutes": SESSION_TTL_MINUTES}


@router.get("/attendance", response_model=AttendanceResponse)
def get_attendance(
    userId: str = Query(..., description="Portal username / roll no. (use same as used at /portal/login)"),
    sem_idx: Optional[int] = Query(None, description="Index of registered semester to use (0-based)."),
    force_refresh: bool = Query(False, description="If true, will re-login only if password provided"),
    password: Optional[str] = Query(None, description="Portal password (only required if session expired and you want to re-login)"),
):
    """
    Returns attendance rows for the given userId.
    Flow:
      - looks up in-memory session for userId
      - if missing/expired and password provided -> re-login and proceed
      - if missing and no password -> returns 401 (client must call /portal/login)
    """
    try:
        w = get_portal_session(userId)
        if not w:
            if password:
                w = create_portal_session(userId, password)
            else:
                raise HTTPException(status_code=401, detail="No active portal session. Call /portal/login or resend with password.")
        else:
            # renew TTL
            touch_session(userId)

        # fetch registered semesters
        try:
            reg_sems = w.get_registered_semesters()
        except NotLoggedIn:
            key = _make_session_key(userId)
            if key in SESSIONS:
                del SESSIONS[key]
            raise HTTPException(status_code=401, detail="Portal session expired. Please login again.")
        except Exception as e:
            traceback.print_exc()
            raise HTTPException(status_code=500, detail=f"Failed to get registered semesters: {str(e)}")

        if not reg_sems:
            raise HTTPException(status_code=404, detail="No registered semesters found for the user on portal.")

        # select semester index
        idx = 0 if sem_idx is None else sem_idx
        if idx < 0 or idx >= len(reg_sems):
            raise HTTPException(status_code=400, detail=f"sem_idx out of range (0..{len(reg_sems)-1})")
        selected_sem = reg_sems[idx]

        # get attendance header & data
        try:
            att_meta = w.get_attendance_meta()
            header = None
            try:
                if selected_sem is not None:
                    header = next((h for h in att_meta.headers if getattr(h, "stynumber", None) == getattr(selected_sem, "stynumber", None)), None)
                if header is None:
                    header = att_meta.latest_header()
            except Exception:
                header = att_meta.latest_header()

            data = w.get_attendance(header, selected_sem)
        except NotLoggedIn:
            key = _make_session_key(userId)
            if key in SESSIONS:
                del SESSIONS[key]
            raise HTTPException(status_code=401, detail="Portal session expired. Please login again.")
        except APIError as e:
            raise HTTPException(status_code=502, detail=f"Portal API error: {str(e)}")
        except Exception as e:
            traceback.print_exc()
            raise HTTPException(status_code=500, detail=f"Failed to fetch attendance: {str(e)}")

        # Build rows like your Streamlit table
        rows = []
        for it in data.get("studentattendancelist", []):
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

            row = {
                "Subject": name,
                "Code": code,
                "Component": comp,
                "Total_Classes": int(total) if not math.isnan(total) else None,
                "Present": int(present) if not math.isnan(present) else None,
                "Attendance_pct": round(pct, 1) if not math.isnan(pct) else None,
            }
            rows.append(row)

        return {"attendance": rows, "cached": False}
    except HTTPException:
        raise
    except Exception as e:
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"Unexpected error: {str(e)}")


@router.get("/gpa", response_model=GPAResponse)
def get_gpa(
    userId: str = Query(..., description="Portal username / roll no."),
    stynumber: Optional[int] = Query(None, description="If provided, is forwarded to get_sgpa_cgpa"),
    password: Optional[str] = Query(None, description="Portal password if session expired (optional)"),
):
    """
    Returns raw SGPA/CGPA data from portal (the same dict returned by w.get_sgpa_cgpa).
    """
    try:
        w = get_portal_session(userId)
        if not w:
            if password:
                w = create_portal_session(userId, password)
            else:
                raise HTTPException(status_code=401, detail="No active portal session. Call /portal/login or resend with password.")

        touch_session(userId)

        try:
            chosen_sty = 0 if stynumber is None else int(stynumber)
            gpa_dict = w.get_sgpa_cgpa(int(chosen_sty))
        except NotLoggedIn:
            key = _make_session_key(userId)
            if key in SESSIONS:
                del SESSIONS[key]
            raise HTTPException(status_code=401, detail="Portal session expired. Please login again.")
        except APIError as e:
            raise HTTPException(status_code=502, detail=f"Portal API error: {str(e)}")
        except Exception as e:
            traceback.print_exc()
            raise HTTPException(status_code=500, detail=f"Failed to fetch GPA: {str(e)}")

        return {"raw": gpa_dict}
    except HTTPException:
        raise
    except Exception as e:
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"Unexpected error: {str(e)}")


import httpx

OLLAMA_URL = os.getenv("OLLAMA_URL", "http://localhost:11434").rstrip("/")
DEFAULT_MODEL = os.getenv("MODEL", "llama3")

class PortalChatRequest(BaseModel):
    userId: str
    message: str
    model: str | None = None
    temperature: float | None = 0.15
    maxTokens: int | None = 600

class PortalChatResponse(BaseModel):
    reply: str

@router.post("/chat", response_model=PortalChatResponse)
async def portal_chat(body: PortalChatRequest):
    """
    Simple chat wrapper that sends message to Ollama.
    NO Mongo, NO DB History, NO Stream.
    """
    # Build messages (stateless for now)
    messages = [
        {"role": "user", "content": body.message}
    ]

    payload = {
        "model": body.model or DEFAULT_MODEL,
        "messages": messages,
        "stream": False,
        "think": False,
        "options": {
            "temperature": body.temperature or 0.15,
            "num_predict": body.maxTokens or 600,
            "num_ctx": 4096,
        }
    }

    try:
        async with httpx.AsyncClient(timeout=90) as client:
            r = await client.post(f"{OLLAMA_URL}/api/chat", json=payload)
    except Exception as e:
        raise HTTPException(
            status_code=500, detail=f"Ollama unavailable: {str(e)}"
        )

    if r.status_code != 200:
        raise HTTPException(
            status_code=502,
            detail=f"Ollama error {r.status_code}: {r.text}"
        )

    data = r.json()
    reply = (
        data.get("message", {}).get("content") or
        data.get("response", "") or
        ""
    )

    return PortalChatResponse(reply=reply)

