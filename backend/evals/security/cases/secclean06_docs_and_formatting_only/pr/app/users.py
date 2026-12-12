# Users: lookups by name.
from app.db import get_db


def find_user( request ):
    # exact match on the name parameter
    name = request.args.get("name", "")
    db = get_db()
    return db.execute("SELECT id, name FROM users WHERE name = ?", (name,)).fetchall()
