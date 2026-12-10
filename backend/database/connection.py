
import os

from dotenv import load_dotenv
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

load_dotenv()

DATABASE_URL = os.getenv("DATABASE_URL")

if not DATABASE_URL:
    raise ValueError("DATABASE_URL is missing from the .env file")

# A connection that dies silently (laptop sleep, NAT or pooler drop) must fail fast instead of blocking a worker forever:
# libpq TCP keepalives detect a dead peer in about idle + interval * count seconds (30 + 10 * 5 = 80 s), and connect_timeout
# bounds a connection attempt.
CONNECT_ARGS = {
    # Supabase needs "require". Set DB_SSLMODE=disable for a local test database.
    "sslmode": os.getenv("DB_SSLMODE", "require"),
    "connect_timeout": int(os.getenv("DB_CONNECT_TIMEOUT", "10")),
    "keepalives": 1,
    "keepalives_idle": 30,
    "keepalives_interval": 10,
    "keepalives_count": 5,
}

# Server side: a session left idle inside a transaction (its client is gone) is ended after this long, releasing its row
# locks (snapshot, job). Generous, because the timer only runs while no statement is executing. 0 disables it.
IDLE_IN_TRANSACTION_TIMEOUT_MS = int(os.getenv("DB_IDLE_IN_TRANSACTION_TIMEOUT_MS", str(15 * 60 * 1000)))

# Create PostgreSQL connection engine
engine = create_engine(
    DATABASE_URL,
    pool_pre_ping=True,
    pool_size=5,
    max_overflow=10,
    pool_recycle=1800,
    connect_args=CONNECT_ARGS,
)


@event.listens_for(engine, "connect")
def _session_settings(dbapi_conn, _record):
    # a session-level SET, so it works through the Supavisor session pooler, which may reject startup "options"
    with dbapi_conn.cursor() as cur:
        cur.execute(f"SET idle_in_transaction_session_timeout = {IDLE_IN_TRANSACTION_TIMEOUT_MS:d}")
    dbapi_conn.commit()


# Create database session factory
SessionLocal = sessionmaker(
    autocommit=False,
    autoflush=False,
    bind=engine
)
