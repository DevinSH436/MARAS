from dotenv import load_dotenv
load_dotenv()
import os
import json
import logging
import uuid
import base64
from typing import List, Literal, Optional
from datetime import datetime
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
import httpx
from pymongo import MongoClient

# cryptography for AES-GCM
from cryptography.hazmat.primitives.ciphers.aead import AESGCM


from portal_api import router as portal_router

# --- Config ---
OLLAMA_URL = os.getenv("OLLAMA_URL", "http://localhost:11434").rstrip("/")
MODEL = os.getenv("MODEL", "llama3")
CHAT_MODES = {None, "", "chat", "tutor"}  # modes whose turns are kept as chat history
ALLOWED_ORIGINS = os.getenv("ALLOWED_ORIGINS", "*").split(",")
MONGO_URL = os.getenv("MONGO_URL", "mongodb://localhost:27017")
MONGO_DBNAME = os.getenv("MONGO_DBNAME", "academic_assistant")

# Logging
logging.basicConfig(level=logging.INFO)
log = logging.getLogger("server")

def _normalize_env_key(raw: Optional[str]) -> Optional[bytes]:
    """
    Try to safely parse an environment-provided key (base64 / urlsafe base64).
    Return raw bytes for AESGCM if valid length (16,24,32). Otherwise return None.
    This function is defensive: it strips surrounding quotes, adds padding, uses urlsafe decode.
    """
    if not raw:
        return None
    s = raw.strip()
    # strip surrounding quotes if present (common cause of errors)
    if (s.startswith('"') and s.endswith('"')) or (s.startswith("'") and s.endswith("'")):
        s = s[1:-1].strip()
    # remove accidental whitespace characters
    s = s.strip()
    if not s:
        return None

    pad_len = (-len(s)) % 4
    s_padded = s + ("=" * pad_len)

    try:
        decoded = base64.urlsafe_b64decode(s_padded)
    except Exception as e:
        log.warning("ENCRYPTION_KEY present but not valid base64/url-safe base64: %s", e)
        return None

    if len(decoded) not in (16, 24, 32):
        log.warning("ENCRYPTION_KEY decoded but invalid length (%d bytes). expected 16/24/32.", len(decoded))
        return None

    return decoded

_ENC_KEY = _normalize_env_key(os.getenv("ENCRYPTION_KEY", None))
if _ENC_KEY:
    log.info("Encryption key loaded and looks valid for AES-GCM (len=%d bytes).", len(_ENC_KEY))
else:
    if os.getenv("ENCRYPTION_KEY", None):
        log.warning("ENCRYPTION_KEY present but invalid; encryption disabled. (Check quoting/padding/length)")
    else:
        log.info("No ENCRYPTION_KEY provided; encryption disabled.")
# _ENC_KEY is either bytes (16/24/32) or None

# In-memory fallbacks used when MongoDB is not available.
# CHAT_MEM: "<userId>::<chatId or ''>" -> list of {"role","message","timestamp"}
# CHATS_MEM: userId -> list of {"chatId","title","createdAt"}
CHAT_MEM: dict = {}
CHATS_MEM: dict = {}

# --- FastAPI app ---
app = FastAPI(title="MARAS API")
app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(portal_router, prefix="/portal")

# --- Schemas ---
class ChatReq(BaseModel):
    userId: str
    message: str
    temperature: float | None = 0.15
    maxTokens: int | None = 600
    system: Optional[str] = None
    model: Optional[str] = None  # optional per-call override
    chatId: Optional[str] = None  # optional chat grouping
    mode: Optional[str] = None  # "tutor"/"chat" keep history; anything else (e.g. summarize) is stateless

class ChatMsg(BaseModel):
    role: Literal["system", "user", "assistant"]
    content: str


def _now_iso() -> str:
    return datetime.utcnow().isoformat() + "Z"


def _iso(v):
    return v.isoformat() + "Z" if isinstance(v, datetime) else v


def encrypt_for_db(plaintext: str) -> dict:
    """Return {"encrypted": True, "nonce", "ciphertext"} when a key is configured, else {"encrypted": False, "payload"}."""
    if not _ENC_KEY:
        return {"encrypted": False, "payload": plaintext}
    try:
        aesgcm = AESGCM(_ENC_KEY)
        nonce = os.urandom(12)
        ct = aesgcm.encrypt(nonce, plaintext.encode("utf-8"), None)
        return {
            "encrypted": True,
            "nonce": base64.b64encode(nonce).decode(),
            "ciphertext": base64.b64encode(ct).decode(),
        }
    except Exception:
        log.exception("encrypt_for_db failed; returning plaintext fallback")
        return {"encrypted": False, "payload": plaintext}


def decrypt_from_db(doc: dict) -> str:
    if doc is None:
        return ""
    if doc.get("encrypted") is True:
        if not _ENC_KEY:
            raise RuntimeError("Encrypted doc present but ENCRYPTION_KEY not configured on server")
        nonce = base64.b64decode(doc["nonce"])
        ct = base64.b64decode(doc["ciphertext"])
        return AESGCM(_ENC_KEY).decrypt(nonce, ct, None).decode("utf-8")
    if "payload" in doc:
        return doc["payload"]
    return doc.get("message", "")


# --- Mongo on startup/shutdown ---
@app.on_event("startup")
def startup_event():
    try:
        client = MongoClient(MONGO_URL, serverSelectionTimeoutMS=3000)
        client.admin.command("ping")
        db = client[MONGO_DBNAME]
        app.state.mongo_client = client
        app.state.db = db
        app.state.messages_coll = db.messages
        app.state.chats_coll = db.chats
        log.info(f"MongoDB connected: {MONGO_URL} (db: {MONGO_DBNAME})")
    except Exception as e:
        log.warning(f"Could not connect to MongoDB at {MONGO_URL}: {e}. Using in-memory storage.")
        app.state.mongo_client = None
        app.state.db = None
        app.state.messages_coll = None
        app.state.chats_coll = None


@app.on_event("shutdown")
def shutdown_event():
    client = getattr(app.state, "mongo_client", None)
    if client:
        client.close()


def _mongo_messages():
    return getattr(app.state, "messages_coll", None)


def _mongo_chats():
    return getattr(app.state, "chats_coll", None)


def _mem_key(user_id: str, chat_id: Optional[str]) -> str:
    return f"{user_id}::{chat_id or ''}"


# --- History + persistence ---
def save_message(user_id: str, role: str, message: str, chat_id: Optional[str] = None) -> None:
    """Persist one chat turn to Mongo if available, otherwise to memory."""
    coll = _mongo_messages()
    if coll is not None:
        doc = {"userId": user_id, "role": role, "createdAt": datetime.utcnow(), "chatId": chat_id}
        doc.update(encrypt_for_db(message))
        try:
            coll.insert_one(doc)
            return
        except Exception:
            log.exception("Mongo insert failed; storing in memory instead")
    CHAT_MEM.setdefault(_mem_key(user_id, chat_id), []).append(
        {"role": role, "message": message, "timestamp": _now_iso()}
    )


def load_history(user_id: str, chat_id: Optional[str] = None, limit: int = 40) -> list[dict]:
    """Return the most recent `limit` turns (oldest first) for one chat as plain dicts."""
    coll = _mongo_messages()
    if coll is not None:
        try:
            cursor = coll.find({"userId": user_id, "chatId": chat_id}).sort("createdAt", -1).limit(limit)
            docs = []
            for d in cursor:
                try:
                    msg = decrypt_from_db(d)
                except Exception:
                    log.exception("Failed to decrypt a message")
                    msg = "[ENCRYPTED - UNABLE TO DECRYPT]"
                docs.append({
                    "_id": str(d.get("_id")),
                    "userId": d.get("userId"),
                    "role": d.get("role"),
                    "message": msg,
                    "createdAt": _iso(d.get("createdAt")),
                    "chatId": d.get("chatId"),
                })
            return docs[::-1]
        except Exception:
            log.exception("load_history (mongo) failed; falling back to memory")
    turns = CHAT_MEM.get(_mem_key(user_id, chat_id), [])[-limit:]
    return [
        {"role": t["role"], "message": t["message"], "createdAt": t["timestamp"], "chatId": chat_id}
        for t in turns
    ]


def _build_messages(req: ChatReq) -> tuple[list[ChatMsg], bool]:
    stateful = req.mode in CHAT_MODES
    messages: List[ChatMsg] = []
    if req.system:
        messages.append(ChatMsg(role="system", content=req.system))
    if stateful:
        for h in load_history(req.userId, req.chatId, limit=40):
            if h.get("role") in ("user", "assistant") and h.get("message"):
                messages.append(ChatMsg(role=h["role"], content=h["message"]))
    messages.append(ChatMsg(role="user", content=req.message))
    return messages, stateful


def _ollama_payload(req: ChatReq, messages: list[ChatMsg], stream: bool) -> dict:
    return {
        "model": req.model or MODEL,
        "messages": [m.model_dump() for m in messages],
        "stream": stream,
        "think": False,  # reasoning models (qwen3, deepseek-r1) otherwise spend the token budget on hidden thinking
        "options": {
            "temperature": req.temperature if req.temperature is not None else 0.15,
            "num_predict": req.maxTokens or 600,
            "num_ctx": 8192,
        },
    }


# --- Routes ---
@app.get("/api/health")
def health():
    return {
        "status": "ok",
        "ollama": OLLAMA_URL,
        "model": MODEL,
        "db": {"mongo": app.state.db is not None},
        "encryption": {"enabled": _ENC_KEY is not None},
    }


@app.get("/api/chats")
def get_chats(userId: str):
    coll = _mongo_chats()
    if coll is not None:
        try:
            return [
                {"chatId": d.get("chatId"), "title": d.get("title"), "createdAt": _iso(d.get("createdAt"))}
                for d in coll.find({"userId": userId}).sort("createdAt", -1)
            ]
        except Exception:
            log.exception("list chats (mongo) failed; using memory")
    return list(reversed(CHATS_MEM.get(userId, [])))


@app.post("/api/chats")
def post_chat(body: dict):
    user_id = body.get("userId")
    title = (body.get("title") or "New chat").strip() or "New chat"
    if not user_id:
        raise HTTPException(status_code=400, detail="userId required")
    chat = {"chatId": str(uuid.uuid4()), "title": title, "createdAt": datetime.utcnow()}
    coll = _mongo_chats()
    if coll is not None:
        try:
            coll.insert_one({**chat, "userId": user_id})
            return {"chatId": chat["chatId"], "title": title, "userId": user_id, "createdAt": _iso(chat["createdAt"])}
        except Exception:
            log.exception("create chat (mongo) failed; using memory")
    chat["createdAt"] = _iso(chat["createdAt"])
    CHATS_MEM.setdefault(user_id, []).append(chat)
    return {**chat, "userId": user_id}


@app.get("/api/history")
def history(userId: str, limit: int = 50, chatId: Optional[str] = None):
    return load_history(userId, chat_id=chatId, limit=limit)


@app.post("/api/chat")
async def chat(req: ChatReq):
    messages, stateful = _build_messages(req)
    payload = _ollama_payload(req, messages, stream=False)
    log.info(f"/api/chat user={req.userId} chatId={req.chatId} mode={req.mode} model={payload['model']} msgs={len(messages)}")

    try:
        async with httpx.AsyncClient(timeout=600) as http:
            r = await http.post(f"{OLLAMA_URL}/api/chat", json=payload)
    except Exception as e:
        log.warning("Ollama request failed: %r", e)
        raise HTTPException(status_code=502, detail=f"Ollama request failed ({OLLAMA_URL}): {e!r}")

    if r.status_code != 200:
        raise HTTPException(status_code=502, detail=f"Ollama error {r.status_code}: {r.text[:500]}")

    data = r.json()
    reply = (data.get("message") or {}).get("content", "") or data.get("response", "") or ""

    if stateful and reply:
        save_message(req.userId, "user", req.message, req.chatId)
        save_message(req.userId, "assistant", reply, req.chatId)
    return {"reply": reply}


@app.post("/api/chat-stream")
async def chat_stream(req: ChatReq):
    messages, stateful = _build_messages(req)
    payload = _ollama_payload(req, messages, stream=True)
    log.info(f"/api/chat-stream user={req.userId} chatId={req.chatId} mode={req.mode} model={payload['model']}")

    async def gen():
        full = []
        try:
            async with httpx.AsyncClient(timeout=None) as http:
                async with http.stream("POST", f"{OLLAMA_URL}/api/chat", json=payload) as resp:
                    if resp.status_code != 200:
                        body = (await resp.aread()).decode(errors="ignore")
                        yield f"[ERROR] Ollama error {resp.status_code}: {body[:300]}"
                        return
                    async for line in resp.aiter_lines():
                        if not line:
                            continue
                        try:
                            chunk = json.loads(line)
                        except json.JSONDecodeError:
                            continue
                        token = (chunk.get("message") or {}).get("content", "") or chunk.get("response", "")
                        if token:
                            full.append(token)
                            yield token
                        if chunk.get("done"):
                            break
        except Exception as e:
            log.warning("Streaming call to Ollama failed: %r", e)
            yield f"[ERROR] streaming failed: {e!r}"
            return
        text = "".join(full)
        if stateful and text:
            save_message(req.userId, "user", req.message, req.chatId)
            save_message(req.userId, "assistant", text, req.chatId)

    return StreamingResponse(gen(), media_type="text/plain")
