"""Give (or take away) the admin role, by email. The first admin is made this way; after that, the admin screens can.

    python scripts/make_admin.py you@example.com            # sign up in the web app first, then run this
    python scripts/make_admin.py you@example.com --revoke   # back to an ordinary learner

For the live site, set DATABASE_URL in the shell first (backend/.env is not read for it). The reply names the database.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import db  # noqa: E402


def main(email: str, revoke: bool = False) -> str:
    db.migrate()
    con = db.connect()
    try:
        row = con.execute("SELECT id, role FROM users WHERE email = ?", (email.strip().lower(),)).fetchone()
        if not row:
            return f"NO ACCOUNT for {email} in {db.where()}. Sign up in the web app first, or set DATABASE_URL if the account is on a server."
        role = "user" if revoke else "admin"
        con.execute("UPDATE users SET role = ? WHERE id = ?", (role, row["id"]))  # read on every request: applies at once
        con.commit()
        return f"{email}: role {row['role']!r} -> {role!r}, in {db.where()}"
    finally:
        con.close()


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit("usage: python scripts/make_admin.py <email> [--revoke]")
    print(main(sys.argv[1], "--revoke" in sys.argv[2:]))
