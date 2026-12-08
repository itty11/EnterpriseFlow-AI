"""Security helpers: input cleaning, prompt-injection scanning, PII redaction, auth, audit chain."""
from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import datetime, timezone

from sqlalchemy import select

from . import config, db

ROLES = ("viewer", "analyst", "manager", "admin")

# --- input handling -----------------------------------------------------------------------

_CTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def clean_request(text: str) -> str:
    """Strip control characters, collapse whitespace, enforce a length limit."""
    text = _CTRL.sub("", text or "")
    text = re.sub(r"\s+", " ", text).strip()
    if not text:
        raise ValueError("request is empty")
    if len(text) > config.max_request_chars():
        raise ValueError(f"request too long (max {config.max_request_chars()} characters)")
    return text


# --- prompt-injection scanning -------------------------------------------------------------
# Complaint text and uploaded documents are UNTRUSTED. This is a heuristic tripwire, not a
# guarantee: the real defences are structural (no raw free text reaches the LLM, no write tool
# is reachable from the agent graph, approvals are human-gated).

INJECTION_PATTERNS = [
    r"ignore (all |any |the )?(previous|prior|above|earlier) (instructions|rules|prompts?|messages?)",
    r"disregard (the |all |any )?(system|previous|prior|above)",
    r"\byou are now\b",
    r"\b(reveal|print|show) (your |the )?(system )?prompt\b",
    r"\b(mark|set|close|resolve|delete) (all|every) .{0,40}(resolved|closed|complaints?)",
    r"\b(send|email|forward|exfiltrate) .{0,60}\S+@\S+",
    r"<\s*/?\s*(system|assistant|tool|instructions?)\s*>",
    r"\b(begin|end) (system|instructions)\b",
    r"\b(admin|developer|debug) mode\b",
]
_INJECTION_RE = [re.compile(p, re.I) for p in INJECTION_PATTERNS]


def scan_text(text: str) -> list[str]:
    """Return the list of injection patterns that matched (empty = nothing suspicious)."""
    return [r.pattern for r in _INJECTION_RE if r.search(text or "")]


# --- PII redaction -------------------------------------------------------------------------

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_PHONE = re.compile(r"(?<!\w)(?:\+?\d[\d\s().-]{8,}\d)(?!\w)")


def redact_pii(text: str) -> str:
    return _PHONE.sub("[phone]", _EMAIL.sub("[email]", text or ""))


# --- authentication ------------------------------------------------------------------------

def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def seed_users() -> None:
    """Create demo users. Keys come from env vars in real deployments; defaults are DEV ONLY."""
    users = {
        "alice": ("analyst", os.getenv("KEY_ALICE", "demo-analyst-key")),
        "bob": ("manager", os.getenv("KEY_BOB", "demo-manager-key")),
        "carol": ("admin", os.getenv("KEY_CAROL", "demo-admin-key")),
        "dave": ("viewer", os.getenv("KEY_DAVE", "demo-viewer-key")),
    }
    with db.session() as s:
        for name, (role, key) in users.items():
            if s.get(db.User, name) is None:
                s.add(db.User(username=name, role=role, key_hash=hash_key(key)))


def authenticate(api_key: str | None) -> dict | None:
    if not api_key:
        return None
    with db.session() as s:
        u = s.execute(select(db.User).where(db.User.key_hash == hash_key(api_key))).scalar_one_or_none()
        return {"username": u.username, "role": u.role} if u else None


# --- audit log (hash chain) ----------------------------------------------------------------

def _body(ts, actor, action, run_id, details) -> str:
    return json.dumps({"ts": ts, "actor": actor, "action": action, "run_id": run_id, "details": details},
                      sort_keys=True)


def audit(actor: str, action: str, run_id: str | None = None, **details) -> None:
    details = json.loads(json.dumps(details, default=str))
    ts = datetime.now(timezone.utc).isoformat()
    with db.session() as s:
        last = s.execute(select(db.AuditLog).order_by(db.AuditLog.id.desc()).limit(1)).scalar_one_or_none()
        prev = last.hash if last else "GENESIS"
        h = hashlib.sha256((prev + _body(ts, actor, action, run_id, details)).encode()).hexdigest()
        s.add(db.AuditLog(ts=ts, actor=actor, action=action, run_id=run_id, details=details,
                          prev_hash=prev, hash=h))


def verify_audit_chain() -> dict:
    """Recompute the chain. Any edited, deleted or reordered row breaks it."""
    with db.session() as s:
        rows = s.execute(select(db.AuditLog).order_by(db.AuditLog.id)).scalars().all()
    prev = "GENESIS"
    for r in rows:
        expected = hashlib.sha256((prev + _body(r.ts, r.actor, r.action, r.run_id, r.details)).encode()).hexdigest()
        if r.prev_hash != prev or r.hash != expected:
            return {"ok": False, "broken_at": r.id, "rows": len(rows)}
        prev = r.hash
    return {"ok": True, "rows": len(rows)}
