"""Review data + actions for the dashboard API.

Thin query/serialization layer over review.actions (shared with the legacy
review page) so /api/review/* stays in lockstep with review.py while both
UIs exist. Query shapes and ordering mirror review/app.py's index().
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from .. import db
from ..rank import staffing
from ..review.actions import PENDING, apply_action, enrich
from ..review.actions import launch_assisted_apply as launch_assist
from . import settings_store

# What the frontend sees. Raw descriptions stay out of the payload — the board
# shows the LLM rationale/chips, with a link out to the posting itself.
_FIELDS = (
    "id", "title", "company", "location", "candidate_location", "remote_type",
    "salary_min", "salary_max", "salary_currency", "url", "source", "status",
    "status_reason", "llm_score", "llm_rationale", "cover_letter_text", "date_posted",
    "first_seen_at", "proposed_in_run_id", "approved_at", "applied_at",
    "updated_at",
    # added by enrich():
    "display_score", "musthaves_met", "missing", "notes", "screening",
    "has_resume", "ats", "can_assist", "ats_report", "workday_skills",
)


def _serialize(row) -> dict[str, Any]:
    job = enrich(dict(row))
    return {k: job.get(k) for k in _FIELDS}


def review_lists() -> dict[str, list[dict[str, Any]]]:
    conn = db.connect()
    try:
        qmarks = ",".join("?" * len(PENDING))
        pending = [_serialize(r) for r in conn.execute(
            f"SELECT * FROM jobs WHERE status IN ({qmarks}) "
            f"ORDER BY (llm_score IS NULL), llm_score DESC, embed_score DESC",
            PENDING)]
        applied = [_serialize(r) for r in conn.execute(
            "SELECT * FROM jobs WHERE status='applied' "
            "ORDER BY applied_at DESC LIMIT 50")]
        skipped = [_serialize(r) for r in conn.execute(
            "SELECT * FROM jobs WHERE status='skipped' "
            "ORDER BY updated_at DESC LIMIT 50")]
        parked = [_serialize(r) for r in conn.execute(
            "SELECT * FROM jobs WHERE status=? ORDER BY first_seen_at DESC, id DESC "
            "LIMIT 50", (staffing.PARKED,))]
    finally:
        conn.close()
    return {"pending": pending, "applied": applied, "skipped": skipped,
            "parked": parked}


def act(job_id: int, action: str) -> dict[str, Any] | None:
    """Apply a review action; returns the updated job, or None if no such job."""
    conn = db.connect()
    try:
        if db.get_job(conn, job_id) is None:
            return None
        apply_action(conn, job_id, action, via="dashboard")
        conn.commit()
        return _serialize(db.get_job(conn, job_id))
    finally:
        conn.close()


def _move_company(company: str, to_key: str, from_key: str) -> bool:
    """Add `company` to criteria list `to_key` and drop it from `from_key`
    (normalized match), in one comment-preserving save. Returns whether the
    file changed. The allow and deny lists must not both hold a company: the
    allow list wins, so a deny entry left behind would silently do nothing."""
    key = staffing.normalize_company(company)
    if not key:
        return False
    criteria = settings_store.load_data("criteria") or {}
    to_list = [str(c) for c in (criteria.get(to_key) or [])]
    from_list = [str(c) for c in (criteria.get(from_key) or [])]
    update: dict[str, list[str]] = {}
    if key not in {staffing.normalize_company(c) for c in to_list}:
        update[to_key] = [*to_list, company]
    kept = [c for c in from_list if staffing.normalize_company(c) != key]
    if len(kept) != len(from_list):
        update[from_key] = kept
    if not update:
        return False
    _, changed = settings_store.save("criteria", update)
    return changed


def not_staffing(job_id: int) -> dict[str, Any] | None:
    """Rescue a direct-hire gate false positive; None if no such job.

    Adds the job's company to criteria.yaml `direct_employers_allow` (comment-
    preserving store, so the Settings page sees it), drops it from
    `staffing_companies` if the "Staffing" action put it there, and returns
    every parked job of that company to the pool right away.
    """
    conn = db.connect()
    try:
        row = db.get_job(conn, job_id)
        if row is None:
            return None
        company = (row["company"] or "").strip()
        changed = _move_company(company, "direct_employers_allow",
                                "staffing_companies")
        restored = staffing.restore_company(conn, company)
        conn.commit()
    finally:
        conn.close()
    return {"company": company, "restored": restored,
            "allow_list_changed": changed}


def mark_staffing(job_id: int) -> dict[str, Any] | None:
    """A proposal from a staffing agency the gate missed; None if no such job.

    Skips the job, adds its company to criteria.yaml `staffing_companies` (and
    drops it from `direct_employers_allow`), and parks the company's other
    pool jobs right away, so the judge never sees them. Proposals already on
    the review page are left for the user. "Not staffing" on the parked list
    undoes the company part.
    """
    conn = db.connect()
    try:
        row = db.get_job(conn, job_id)
        if row is None:
            return None
        company = (row["company"] or "").strip()
        changed = _move_company(company, "staffing_companies",
                                "direct_employers_allow")
        apply_action(conn, job_id, "skip", via="dashboard")
        parked = staffing.park_company(conn, company) if company else 0
        conn.commit()
    finally:
        conn.close()
    return {"company": company, "parked": parked, "deny_list_changed": changed}


def resume_path(job_id: int) -> Path | None:
    conn = db.connect()
    try:
        row = db.get_job(conn, job_id)
    finally:
        conn.close()
    if not row or not row["tailored_resume_path"]:
        return None
    path = Path(row["tailored_resume_path"])
    return path if path.exists() else None


def can_assist(job_id: int) -> bool | None:
    """None if no such job; else whether assisted apply supports its ATS."""
    conn = db.connect()
    try:
        row = db.get_job(conn, job_id)
    finally:
        conn.close()
    if row is None:
        return None
    return bool(enrich(dict(row))["can_assist"])
