from app.db import get_db


def find_user(request):
    name = request.args.get("name", "")
    db = get_db()
    return db.execute("SELECT id, name FROM users WHERE name LIKE ?", ("%" + name + "%",)).fetchall()
