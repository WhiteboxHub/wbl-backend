# wbl-backend/fapi/db/database.py
import os
from dotenv import load_dotenv
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker, Session, with_loader_criteria
from urllib.parse import quote


load_dotenv()

# Read from environment variables
raw_password = os.getenv('DB_PASSWORD')
if raw_password is None:
    raise ValueError("DB_PASSWORD environment variable is not set")
encoded_password = quote(raw_password)

db_config = {
    'host': os.getenv('DB_HOST'),
    'user': os.getenv('DB_USER'),
    'password': raw_password,
    'database': os.getenv('DB_NAME'),
    'port': int(os.getenv('DB_PORT') or 3306),
}

# SQLAlchemy URL (sync engine with pymysql)
db_host = db_config['host']

if db_host and db_host.startswith('/cloudsql/'):
    # Cloud Run Unix Socket Connection
    DATABASE_URL = (
        f"mysql+pymysql://{db_config['user']}:{encoded_password}"
        f"@/{db_config['database']}?unix_socket={db_host}"
    )
else:
    # Standard TCP Connection (Localhost or direct IP)
    DATABASE_URL = (
        f"mysql+pymysql://{db_config['user']}:{encoded_password}"
        f"@{db_host}:{db_config['port']}/{db_config['database']}"
    )

# Engine and Session
engine = create_engine(DATABASE_URL, connect_args={"connect_timeout": 2})
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@event.listens_for(Session, "do_orm_execute")
def _exclude_guest_candidates(execute_state):
    """Automatically exclude CandidateORM.is_guest == True from all ORM SELECTs
    unless .execution_options(include_guests=True) is explicitly passed."""
    if (
        execute_state.is_select
        and not execute_state.is_column_load
        and not execute_state.is_relationship_load
        and not execute_state.execution_options.get("include_guests", False)
    ):
        from fapi.db.models import CandidateORM
        execute_state.statement = execute_state.statement.options(
            with_loader_criteria(
                CandidateORM,
                lambda cls: cls.is_guest == False,
                include_aliases=True,
            )
        )
