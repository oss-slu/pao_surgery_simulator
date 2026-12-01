from sqlalchemy import create_engine
from config import config
from sqlalchemy.orm import sessionmaker, declarative_base
from contextlib import contextmanager
from sqlalchemy import text
from base import Base
import models

params = config()
engine = create_engine(f"postgresql://{params['user']}:{params['password']}@{params['host']}:{params['port']}/{params['database']}",
                       pool_size=5,
                       max_overflow=10,
                       pool_timeout=30,
                       pool_recycle=1800)

# Routes may materialize database-backed DICOM rows after leaving the
# connection context. Keep loaded scalar values available after commit; the
# rows are still detached/closed when the context exits and are not refreshed.
Session = sessionmaker(autoflush=False, bind=engine, expire_on_commit=False)

@contextmanager
def connect():
    db = Session()
    try:
        yield db
        db.commit()
    except:
        db.rollback()
        raise
    finally:
        db.close()

def initialize_db():
    """Initialize database connection and create tables."""
    try:
        with engine.connect() as conn:
            result = conn.execute(text("SELECT version();"))
            for row in result:
                print("Connected to:", row)
        Base.metadata.create_all(bind=engine)
        # create_all never adds columns to existing tables; pre-existing rows are treated as verified.
        with engine.begin() as conn:
            conn.execute(text(
                "ALTER TABLE users ADD COLUMN IF NOT EXISTS user_verified BOOLEAN NOT NULL DEFAULT true"
            ))
            conn.execute(text(
                "ALTER TABLE users ALTER COLUMN user_verified SET DEFAULT false"
            ))
            conn.execute(text(
                "ALTER TABLE dicom_uploads ADD COLUMN IF NOT EXISTS patient_name VARCHAR(255)"
            ))
            # Google auth: permanent subject id; password optional for Google-only accounts.
            conn.execute(text(
                "ALTER TABLE users ADD COLUMN IF NOT EXISTS google_sub VARCHAR(255)"
            ))
            conn.execute(text(
                "CREATE UNIQUE INDEX IF NOT EXISTS ix_users_google_sub ON users (google_sub)"
            ))
            conn.execute(text(
                "ALTER TABLE users ALTER COLUMN user_password DROP NOT NULL"
            ))
        print("Tables created successfully.")
        return True
    except Exception as e:
        print(e)
        return False

if __name__ == '__main__':
    initialize_db()
