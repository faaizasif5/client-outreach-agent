"""main.py update-resumes: changed resume PDFs replace their Drive copies (same file id, same link)."""
import os
from datetime import datetime, timezone

import main
from db import repo


class FakeDrive:
    def __init__(self):
        self.updated = []

    def update_pdf(self, file_id, path):
        self.updated.append((file_id, path.name))
        return "https://drive.test/" + file_id


def test_only_changed_pdfs_are_replaced(tmp_path):
    conn = repo.connect(tmp_path / "jobs.db")
    new, old = tmp_path / "new.pdf", tmp_path / "old.pdf"
    new.write_bytes(b"%PDF new")
    old.write_bytes(b"%PDF old")
    os.utime(old, (datetime(2026, 10, 1, tzinfo=timezone.utc).timestamp(),) * 2)
    for key, fid in (("fullstack", "f1"), ("python_django", "f2"), ("gone", "f3")):
        conn.execute("INSERT INTO drive_files (resume_key, file_id, link, uploaded_at) VALUES (?,?,?,?)",
                     (key, fid, "", "2026-10-24T15:03:05Z"))
    profile = {"resumes": {"fullstack": {"file": str(new)}, "python_django": {"file": str(old)},
                           "gone": {"file": str(tmp_path / "missing.pdf")}}}
    drive = FakeDrive()
    now = datetime.fromtimestamp(new.stat().st_mtime + 60, timezone.utc)   # uploaded after the edit
    out = main.update_resumes(conn, profile, drive, now)
    assert drive.updated == [("f1", "new.pdf")]
    assert "Updated on Drive: fullstack." in out and "Unchanged since the last upload: python_django." in out
    assert "No local PDF for: gone" in out
    assert conn.execute("SELECT uploaded_at FROM drive_files WHERE resume_key='fullstack'").fetchone()[0] \
        == repo.iso(now)
    assert main.update_resumes(conn, profile, drive, now).startswith("Updated on Drive: none.")   # nothing new
