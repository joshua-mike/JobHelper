"""Offline tests for repeat-proposal parking (_park_repeats, _repeat_key).

Of 174 proposals reviewed in Oct-Nov 2026, 21 repeated the company and title of
one already proposed: the same req under a new Adzuna ad id, re-worded, or with
the company written differently ("DCS Corp" / "DCS Corporation"). Runs on
throwaway temp DBs only.

Run:  python tests/test_repeats.py
"""
from __future__ import annotations

import sqlite3
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from jobhelper import db  # noqa: E402
from jobhelper.pipeline import (REPEAT_WINDOW_DAYS, _park_repeats,  # noqa: E402
                                _repeat_key)


def check(cond, msg):
    print(f"  [{'PASS' if cond else 'FAIL'}] {msg}")
    if not cond:
        raise AssertionError(msg)


def run_id(days_ago: float) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days_ago)).strftime(
        "%Y%m%dT%H%M%S")


def insert(conn, key, status, company, title, proposed_days_ago=None):
    conn.execute(
        "INSERT INTO jobs (job_hash, source, company, title, status, "
        "proposed_in_run_id) VALUES (?,?,?,?,?,?)",
        (key, "adzuna", company, title, status,
         None if proposed_days_ago is None else run_id(proposed_days_ago)))


def status_of(conn, key):
    return tuple(conn.execute("SELECT status, status_reason FROM jobs WHERE "
                              "job_hash=?", (key,)).fetchone())


def id_of(conn, key):
    return conn.execute("SELECT id FROM jobs WHERE job_hash=?", (key,)).fetchone()[0]


def test_repeat_key():
    print("== _repeat_key ==")
    check(_repeat_key({"company": "DCS Corp", "title": "Senior Software Engineer"})
          == _repeat_key({"company": "DCS Corporation",
                          "title": "Senior  Software Engineer"}),
          "legal suffix and spacing ignored")
    check(_repeat_key({"company": "Softthink", "title": "Senior .NET Developer – Azure"})
          == _repeat_key({"company": "Softthink", "title": "senior .net developer - azure"}),
          "case and punctuation ignored, .NET kept")
    check(_repeat_key({"company": "Acme", "title": "C# Developer"})
          != _repeat_key({"company": "Acme", "title": "C Developer"}),
          "'#' is part of the title")
    check(_repeat_key({"company": "", "title": "Engineer"}) is None,
          "blank company -> no key")
    check(_repeat_key({"company": "Acme"}) is None, "missing title -> no key")


def test_park_repeats():
    print("== _park_repeats ==")
    with tempfile.TemporaryDirectory() as td:
        conn = sqlite3.connect(Path(td) / "t.db")
        conn.row_factory = sqlite3.Row
        try:
            db.init_db(conn)
            insert(conn, "shown_skipped", "skipped", "Maximus",
                   "Lead Software Engineer", proposed_days_ago=3)
            insert(conn, "shown_applied", "applied", "ICF", "Lead Software Engineer",
                   proposed_days_ago=10)
            insert(conn, "shown_old", "skipped", "CACI", "Software Developer",
                   proposed_days_ago=REPEAT_WINDOW_DAYS + 5)
            insert(conn, "tailor_failed", "error", "Esri", "Sr. Software Engineer",
                   proposed_days_ago=2)
            # The pool.
            insert(conn, "repeat_ranked", "ranked", "Maximus, Inc.",
                   "Lead Software Engineer")
            insert(conn, "repeat_scored", "scored", "ICF", "Lead Software Engineer")
            insert(conn, "same_co_new_title", "ranked", "Maximus",
                   "Senior Full Stack Engineer")
            insert(conn, "past_window", "ranked", "CACI", "Software Developer")
            insert(conn, "after_error", "ranked", "Esri", "Sr. Software Engineer")
            insert(conn, "no_company", "ranked", "", "Lead Software Engineer")
            insert(conn, "filtered", "filtered_out", "Maximus", "Lead Software Engineer")
            conn.commit()

            n = _park_repeats(conn)
            check(n == 2, f"parks 2 (got {n})")
            check(status_of(conn, "repeat_ranked") ==
                  ("duplicate", f"repeat of proposed job #{id_of(conn, 'shown_skipped')}"),
                  "repeat of a skipped proposal parked, name variant matched")
            check(status_of(conn, "repeat_scored")[0] == "duplicate",
                  "repeat of an applied proposal parked")
            check(status_of(conn, "same_co_new_title")[0] == "ranked",
                  "same company, different title kept")
            check(status_of(conn, "past_window")[0] == "ranked",
                  f"proposal older than {REPEAT_WINDOW_DAYS} days doesn't block")
            check(status_of(conn, "after_error")[0] == "ranked",
                  "a proposal that failed tailoring (never reviewed) doesn't block")
            check(status_of(conn, "no_company")[0] == "ranked", "blank company kept")
            check(status_of(conn, "filtered")[0] == "filtered_out",
                  "non-pool rows untouched")
            check(_park_repeats(conn) == 0, "idempotent second pass")
        finally:
            conn.close()


if __name__ == "__main__":
    test_repeat_key()
    test_park_repeats()
    print("\nAll repeat tests passed.")
