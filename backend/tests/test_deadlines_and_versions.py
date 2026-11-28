from datetime import datetime, timedelta, timezone

import pytest
from alembic import command
from sqlalchemy import create_engine, inspect, select, text
from app.api.auth import _system_settings
from app.api.evaluation import calculate_student_score
from app.core.config import settings
from app.core.database import _alembic_config, _run_migrations
from app.models.evaluation import EvalIndicator, EvalRecord, EvalTemplateSnapshot
from app.schemas.task import TaskCreate, TaskUpdate
from app.services import scoring
from conftest import auth_headers


def submission_payload(task, step, code="print(1)"):
    return {"task_id": task.id, "step_id": step.id, "code": code, "language": "python"}


@pytest.mark.asyncio
async def test_submission_is_rejected_after_deadline(client, db_session, users, submission_data, monkeypatch):
    monkeypatch.setitem(_system_settings, "ai_auto_score", False)
    submission_data["task"].due_at = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=1)
    submission_data["task"].allow_late = False
    await db_session.commit()
    response = await client.post(
        "/api/submissions",
        headers=auth_headers(users["student_one"]),
        json=submission_payload(submission_data["task"], submission_data["step"]),
    )
    assert response.status_code == 403


@pytest.mark.asyncio
async def test_late_penalty_is_frozen_per_submission_and_not_stacked(
    client, db_session, users, submission_data, monkeypatch
):
    monkeypatch.setitem(_system_settings, "ai_auto_score", False)
    task = submission_data["task"]
    task.due_at = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=1)
    task.allow_late = True
    task.late_penalty = 20
    await db_session.commit()

    first = await client.post(
        "/api/submissions",
        headers=auth_headers(users["student_one"]),
        json=submission_payload(task, submission_data["step"], "print(3)"),
    )
    assert first.status_code == 200
    assert first.json()["is_late"] is True
    assert first.json()["late_penalty"] == 20

    task.late_penalty = 50
    await db_session.commit()
    second = await client.post(
        "/api/submissions",
        headers=auth_headers(users["student_one"]),
        json=submission_payload(task, submission_data["step"], "print(4)"),
    )
    assert second.status_code == 200
    assert second.json()["late_penalty"] == 50
    await db_session.refresh(submission_data["score"])
    assert submission_data["score"].late_penalty == 50
    assert first.json()["late_penalty"] == 20


@pytest.mark.asyncio
async def test_deadline_change_does_not_retroactively_penalize_old_submission(
    client, db_session, users, submission_data, monkeypatch
):
    monkeypatch.setitem(_system_settings, "ai_auto_score", False)
    task = submission_data["task"]
    task.due_at = datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(days=1)
    await db_session.commit()
    response = await client.post(
        "/api/submissions",
        headers=auth_headers(users["student_one"]),
        json=submission_payload(task, submission_data["step"], "print(3)"),
    )
    assert response.status_code == 200
    submission_id = response.json()["id"]
    task.due_at = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=1)
    await db_session.commit()
    from app.models.submission import Submission
    submission = await db_session.get(Submission, submission_id)
    assert submission.is_late is False
    assert submission.late_penalty == 0


def test_late_penalty_is_applied_after_score_weighting():
    weights = {**scoring.current_weights(), "ai": 60, "teacher": 40, "attendance": 0}
    assert scoring.submission_final(80, 100, weights, late_penalty=10) == 79.2
    assert scoring.task_final(80, 100, 100, 5, weights, True, late_penalty=10) == 83.7


def test_task_deadline_is_normalized_to_utc_and_penalty_is_validated():
    task = TaskCreate.model_validate({
        "title": "截止任务", "total_steps": 1,
        "due_at": "2026-11-28T08:00:00+08:00",
    })
    assert task.due_at == datetime(2026, 11, 28, 0, 0)
    assert TaskUpdate.model_validate({"due_at": None}).due_at is None
    for value in (True, "10", -1, 101, float("nan"), float("inf")):
        with pytest.raises(ValueError):
            TaskCreate.model_validate({
                "title": "非法扣分", "total_steps": 1, "late_penalty": value,
            })


def test_legacy_database_is_upgraded_from_baseline(tmp_path, monkeypatch):
    sync_url = f"sqlite:///{(tmp_path / 'legacy.db').as_posix()}"
    monkeypatch.setattr(settings, "DATABASE_URL", sync_url.replace("sqlite:///", "sqlite+aiosqlite:///"))
    cfg = _alembic_config()
    command.upgrade(cfg, "7bff16fe11d3")
    engine = create_engine(sync_url)
    try:
        with engine.begin() as connection:
            connection.execute(text("DROP TABLE alembic_version"))
        assert "due_at" not in inspect(engine).get_columns("tasks")
    finally:
        engine.dispose()

    _run_migrations()

    engine = create_engine(sync_url)
    try:
        inspector = inspect(engine)
        assert {"due_at", "allow_late", "late_penalty"} <= {
            column["name"] for column in inspector.get_columns("tasks")
        }
        assert inspector.has_table("eval_template_snapshots")
        assert "active_snapshot_id" in {
            column["name"] for column in inspector.get_columns("eval_templates")
        }
        with engine.connect() as connection:
            assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar() == "c41d8f2a7b60"
    finally:
        engine.dispose()


@pytest.mark.asyncio
async def test_invalid_indicator_weights_do_not_create_a_published_version(
    client, db_session, users, evaluation_data
):
    evaluation_data["indicator"].weight = 80
    await db_session.commit()
    response = await client.post(
        f"/api/evaluation/templates/{evaluation_data['template'].id}/activate",
        headers=auth_headers(users["teacher_one"]),
    )
    assert response.status_code == 400
    snapshots = await db_session.execute(
        select(EvalTemplateSnapshot).where(
            EvalTemplateSnapshot.template_id == evaluation_data["template"].id
        )
    )
    assert snapshots.scalars().all() == []


@pytest.mark.asyncio
async def test_activation_snapshots_structure_and_preserves_historical_calculation(
    client, db_session, users, evaluation_data
):
    headers = auth_headers(users["teacher_one"])
    first = await client.post(
        f"/api/evaluation/templates/{evaluation_data['template'].id}/activate",
        headers=headers,
    )
    assert first.status_code == 200
    first_snapshot_id = first.json()["snapshot_id"]
    templates = await client.get(
        "/api/evaluation/templates", headers=headers
    )
    active_template = next(
        item for item in templates.json() if item["id"] == evaluation_data["template"].id
    )
    assert active_template["active_snapshot_id"] == first_snapshot_id
    assert active_template["version"] == 1

    evaluation_data["indicator"].weight = 50
    second_indicator = EvalIndicator(
        phase_id=evaluation_data["phase"].id,
        name="协作表现",
        weight=50,
        max_score=100,
    )
    db_session.add(second_indicator)
    await db_session.commit()
    second = await client.post(
        f"/api/evaluation/templates/{evaluation_data['template'].id}/activate",
        headers=headers,
    )
    assert second.status_code == 200, second.json()
    second_snapshot_id = second.json()["snapshot_id"]
    assert second.json()["version"] == 2

    db_session.add_all([
        EvalRecord(
            student_id=users["student_one"].id,
            indicator_id=evaluation_data["indicator"].id,
            template_id=evaluation_data["template"].id,
            snapshot_id=second_snapshot_id,
            score=100,
            scorer_role="teacher",
        ),
        EvalRecord(
            student_id=users["student_one"].id,
            indicator_id=second_indicator.id,
            template_id=evaluation_data["template"].id,
            snapshot_id=second_snapshot_id,
            score=40,
            scorer_role="teacher",
        ),
    ])
    await db_session.commit()

    old = await calculate_student_score(db_session, users["student_one"].id, evaluation_data["template"].id, first_snapshot_id)
    latest = await calculate_student_score(db_session, users["student_one"].id, evaluation_data["template"].id)
    assert old["total_score"] == 80
    assert latest["total_score"] == 70
    assert latest["snapshot_id"] == second_snapshot_id

    history = await client.get(
        f"/api/evaluation/templates/{evaluation_data['template'].id}/snapshots",
        headers=headers,
    )
    assert [item["version"] for item in history.json()] == [2, 1]


@pytest.mark.asyncio
async def test_published_template_and_used_indicator_cannot_be_deleted(
    client, db_session, users, evaluation_data
):
    headers = auth_headers(users["teacher_one"])
    await client.post(f"/api/evaluation/templates/{evaluation_data['template'].id}/activate", headers=headers)
    template_response = await client.delete(
        f"/api/evaluation/templates/{evaluation_data['template'].id}", headers=headers
    )
    indicator_response = await client.delete(
        f"/api/evaluation/indicators/{evaluation_data['indicator'].id}", headers=headers
    )
    assert template_response.status_code == 409
    assert indicator_response.status_code == 409
