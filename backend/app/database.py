from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
    create_engine,
    event,
)
from sqlalchemy.orm import DeclarativeBase
from sqlalchemy.orm import mapped_column as col

from .policy import ROOT


def now():
    return datetime.now(UTC)


class Base(DeclarativeBase):
    id = col(String, primary_key=True, default=lambda: str(uuid4()))
    created_at = col(DateTime, default=now, nullable=False)
    updated_at = col(DateTime, default=now, onupdate=now, nullable=False)


class Project(Base):
    __tablename__ = "projects"
    name = col(String, nullable=False)
    path = col(String, unique=True, nullable=False)
    is_default = col(Boolean, default=False, nullable=False)


class Conversation(Base):
    __tablename__ = "conversations"
    project_id = col(ForeignKey("projects.id"), nullable=False)
    title = col(String, nullable=False)
    archived = col(Boolean, default=False, nullable=False)
    revision = col(Integer, default=1, nullable=False)
    __mapper_args__ = {"version_id_col": revision}


class Message(Base):
    __tablename__ = "messages"
    conversation_id = col(ForeignKey("conversations.id"), nullable=False)
    revision = col(Integer, nullable=False)
    request = col(JSON, nullable=False)
    route = col(String, nullable=False)
    proposal = col(JSON)
    __table_args__ = (UniqueConstraint("conversation_id", "revision"),)


class Agent(Base):
    __tablename__ = "agents"
    role = col(String, unique=True, nullable=False)


class Config(Base):
    __tablename__ = "agent_configurations"
    agent_id = col(ForeignKey("agents.id"), nullable=False)
    settings = col(JSON, nullable=False)


class Task(Base):
    __tablename__ = "tasks"
    project_id = col(ForeignKey("projects.id"))
    status = col(String, nullable=False)
    title = col(String, nullable=False)


class Execution(Base):
    __tablename__ = "agent_executions"
    task_id = col(ForeignKey("tasks.id"), nullable=False)
    config_id = col(ForeignKey("agent_configurations.id"), nullable=False)
    status = col(String, nullable=False)
    session = col(String)


class Record(Base):
    __tablename__ = "execution_events"
    execution_id = col(ForeignKey("agent_executions.id"), nullable=False)
    sequence = col(Integer, nullable=False)
    payload = col(JSON, nullable=False)
    __table_args__ = (UniqueConstraint("execution_id", "sequence"),)


class Validation(Base):
    __tablename__ = "validation_results"
    execution_id = col(ForeignKey("agent_executions.id"), nullable=False)
    check = col(String, nullable=False)
    status = col(String, nullable=False)


class Review(Base):
    __tablename__ = "review_findings"
    execution_id = col(ForeignKey("agent_executions.id"), nullable=False)
    severity = col(String, nullable=False)
    summary = col(String, nullable=False)


class Approval(Base):
    __tablename__ = "approval_requests"
    task_id = col(ForeignKey("tasks.id"), nullable=False)
    status = col(String, nullable=False)
    scope = col(String, nullable=False)


def database(path=ROOT / "var/foundry.db"):
    path.parent.mkdir(exist_ok=True, parents=True)
    engine = create_engine("sqlite:///" + path.as_posix())

    @event.listens_for(engine, "connect")
    def fk(connection, _):
        connection.execute("PRAGMA foreign_keys=ON")

    return engine
