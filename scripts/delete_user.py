"""Delete one account and everything belonging to it, by email. The same sweep as Settings -> Delete account
(app/programme.py delete_account), for when the learner asks by email instead. No confirmation email is sent.

    python scripts/delete_user.py someone@example.com          # shows what would go
    python scripts/delete_user.py someone@example.com --yes    # deletes

For the live site, set DATABASE_URL in the shell first (backend/.env is not read for it). The reply names the database.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import db, programme  # noqa: E402


def main(email: str, yes: bool = False) -> str:
    db.migrate()
    con = db.connect()
    try:
        row = con.execute("SELECT id, email, name, role FROM users WHERE email = ?", (email.strip().lower(),)).fetchone()
        if not row:
            return f"NO ACCOUNT for {email} in {db.where()}."
        n = con.execute("SELECT count(*) FROM results WHERE user_id = ?", (row["id"],)).fetchone()[0]
        what = f"{row['email']} ({row['name']}, role {row['role']}, {n} result rows) from {db.where()}"
        if not yes:
            return f"Would delete {what}. Run again with --yes."
        programme.delete_account(con, row["id"], row["email"])
        con.commit()
        return f"Deleted {what}."
    finally:
        con.close()


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit("usage: python scripts/delete_user.py <email> [--yes]")
    print(main(sys.argv[1], "--yes" in sys.argv[2:]))
