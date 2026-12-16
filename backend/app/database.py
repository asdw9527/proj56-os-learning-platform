from datetime import datetime, timezone
from sqlalchemy import Boolean, Column, DateTime, Integer, String, Text, create_engine
from sqlalchemy.orm import declarative_base, sessionmaker

from .config import settings

connect_args = {"check_same_thread": False} if settings.database_url.startswith("sqlite") else {}
engine = create_engine(settings.database_url, connect_args=connect_args, future=True)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine, future=True)
Base = declarative_base()


class Submission(Base):
    __tablename__ = "submissions"

    id = Column(Integer, primary_key=True, index=True)
    student_id = Column(String(64), default="anonymous", index=True)
    problem_id = Column(String(64), nullable=False, index=True)
    source_code = Column(Text, nullable=False)

    status = Column(String(32), nullable=False)  # PASSED / FAILED / COMPILE_ERROR / TIMEOUT / RUNTIME_ERROR
    passed = Column(Boolean, default=False)
    compile_output = Column(Text, default="")
    stdout = Column(Text, default="")
    stderr = Column(Text, default="")
    exit_code = Column(Integer, default=-1)
    timed_out = Column(Boolean, default=False)

    diagnostic_tags_json = Column(Text, default="[]")
    trace_summary_json = Column(Text, default="{}")
    ai_feedback_json = Column(Text, default="{}")
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))


def init_db() -> None:
    Base.metadata.create_all(bind=engine)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
