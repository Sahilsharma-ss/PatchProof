
from database.connection import SessionLocal


def get_db():
    """
    Provides a database session.
    Closes the session after the request or operation finishes.
    """
    db = SessionLocal()

    try:
        yield db
    finally:
        db.close()



# Whenever our API or persistence service needs database access, it can obtain a session through get_db().