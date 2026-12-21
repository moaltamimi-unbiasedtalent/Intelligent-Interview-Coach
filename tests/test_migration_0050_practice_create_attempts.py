from alembic import command
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect, text
import pytest

from tests.test_billing_f1_qualification import _alembic

PREV = "0049_workspace_mail_attempts"
REV = "0050_practice_create_attempts"


def test_round_trip_empty_and_refuse_evidence_loss(tmp_path, monkeypatch):
    cfg, url = _alembic(tmp_path, monkeypatch)
    assert ScriptDirectory.from_config(cfg).get_heads() == [REV]
    command.upgrade(cfg, PREV)
    engine = create_engine(url)
    before = set(inspect(engine).get_table_names())
    command.upgrade(cfg, REV)
    assert set(inspect(engine).get_table_names()) == before | {"practice_create_attempts"}
    command.downgrade(cfg, PREV)
    assert set(inspect(engine).get_table_names()) == before
    command.upgrade(cfg, REV)
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO practice_create_attempts "
                          "(attempt_id,user_id,nonce_hash,origin,state,version,created_at) "
                          "VALUES ('synthetic',1,'digest','legacy','RETIRED',2,CURRENT_TIMESTAMP)"))
    with pytest.raises(RuntimeError, match="evidence"):
        command.downgrade(cfg, PREV)
    with engine.connect() as conn:
        assert conn.scalar(text("select version_num from alembic_version")) == REV
        assert conn.scalar(text("select count(*) from practice_create_attempts")) == 1


def test_revision_failure_rolls_back_sqlite_ddl(tmp_path, monkeypatch):
    from sqlalchemy.exc import IntegrityError

    cfg, url = _alembic(tmp_path, monkeypatch)
    command.upgrade(cfg, PREV)
    engine = create_engine(url)
    with engine.begin() as conn:
        conn.execute(text("CREATE TRIGGER refuse_revision BEFORE UPDATE ON alembic_version "
                          "BEGIN SELECT RAISE(ABORT, 'revision failure'); END"))
    with pytest.raises(IntegrityError, match="revision failure"):
        command.upgrade(cfg, REV)
    with engine.connect() as conn:
        assert conn.scalar(text("select version_num from alembic_version")) == PREV
        assert "practice_create_attempts" not in inspect(conn).get_table_names()
