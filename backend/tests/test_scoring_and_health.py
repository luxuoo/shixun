import json
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.submissions import _auto_score_background
from app.core.database import get_db
from app.main import app
from app.services.ai_service import AiService, AiServiceError
from app.services import scoring
from conftest import auth_headers


def valid_score_payload():
    return {
        "total_score": 1,
        "correctness": 80,
        "code_style": 90,
        "completion": 70,
        "creativity": 100,
        "feedback": "整体完成较好",
        "suggestions": ["补充边界测试"],
    }


@pytest.mark.asyncio
async def test_ai_score_recalculates_total_and_accepts_valid_dimensions(monkeypatch):
    service = AiService()
    monkeypatch.setattr(service, "_chat", AsyncMock(return_value={"content": json.dumps(valid_score_payload()), "tokens_used": 12}))

    result = await service.score_submission("print(1)", "打印", "任务", "步骤")

    assert result["total_score"] == 81
    assert result["tokens_used"] == 12


@pytest.mark.asyncio
@pytest.mark.parametrize("content", ["not-json", json.dumps({**valid_score_payload(), "correctness": 101})])
async def test_ai_score_rejects_invalid_results(monkeypatch, content):
    service = AiService()
    monkeypatch.setattr(service, "_chat", AsyncMock(return_value={"content": content, "tokens_used": 12}))

    with pytest.raises(AiServiceError):
        await service.score_submission("print(1)", "打印", "任务", "步骤")


@pytest.mark.asyncio
async def test_background_score_only_updates_the_triggering_submission(
    db_session, users, submission_data, monkeypatch
):
    session_factory = async_sessionmaker(db_session.bind, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr("app.core.database.async_session", session_factory)
    score = AsyncMock(return_value={"total_score": 81, "feedback": "通过", "tokens_used": 10})
    monkeypatch.setattr("app.api.submissions.ai_service.score_submission", score)

    await _auto_score_background(
        submission_id=submission_data["first"].id,
        user_id=users["student_one"].id,
        task_id=submission_data["task"].id,
        step_id=submission_data["step"].id,
        code="print(1)",
        step_requirements="打印",
        task_title="任务",
        step_title="步骤",
    )

    db_session.expire_all()
    await db_session.refresh(submission_data["first"])
    await db_session.refresh(submission_data["second"])
    assert submission_data["first"].ai_score == 81
    assert submission_data["first"].status == "ai_scored"
    assert submission_data["second"].ai_score is None
    assert submission_data["second"].status == "pending"


@pytest.mark.asyncio
async def test_background_score_failure_marks_submission_for_rescore(
    db_session, users, submission_data, monkeypatch
):
    session_factory = async_sessionmaker(db_session.bind, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr("app.core.database.async_session", session_factory)
    monkeypatch.setattr(
        "app.api.submissions.ai_service.score_submission",
        AsyncMock(side_effect=AiServiceError("评分服务暂不可用", status_code=503)),
    )

    await _auto_score_background(
        submission_id=submission_data["first"].id,
        user_id=users["student_one"].id,
        task_id=submission_data["task"].id,
        step_id=submission_data["step"].id,
        code="print(1)",
        step_requirements="打印",
        task_title="任务",
        step_title="步骤",
    )

    db_session.expire_all()
    await db_session.refresh(submission_data["first"])
    await db_session.refresh(submission_data["second"])
    assert submission_data["first"].status == "score_failed"
    assert submission_data["first"].ai_score is None
    assert submission_data["second"].status == "pending"


@pytest.mark.asyncio
async def test_ai_score_endpoint_only_updates_requested_submission(
    client, db_session, users, submission_data, monkeypatch
):
    result = {**valid_score_payload(), "tokens_used": 10}
    monkeypatch.setattr("app.api.ai.ai_service.score_submission", AsyncMock(return_value=result))

    response = await client.post(
        "/api/ai/score",
        headers=auth_headers(users["student_one"]),
        json={
            "submission_id": submission_data["first"].id,
            "task_id": submission_data["task"].id,
            "step_id": submission_data["step"].id,
            "code": "print(1)",
        },
    )

    assert response.status_code == 200
    await db_session.refresh(submission_data["first"])
    await db_session.refresh(submission_data["second"])
    assert submission_data["first"].ai_score == 1
    assert submission_data["second"].ai_score is None


@pytest.mark.asyncio
async def test_ai_score_endpoint_rejects_another_students_submission(
    client, db_session, users, submission_data, monkeypatch
):
    from app.models.submission import Submission

    other_submission = Submission(
        user_id=users["student_two"].id,
        task_id=submission_data["task"].id,
        step_id=submission_data["step"].id,
        code="print(3)",
    )
    db_session.add(other_submission)
    await db_session.commit()
    score = AsyncMock()
    monkeypatch.setattr("app.api.ai.ai_service.score_submission", score)

    response = await client.post(
        "/api/ai/score",
        headers=auth_headers(users["student_one"]),
        json={
            "submission_id": other_submission.id,
            "task_id": submission_data["task"].id,
            "step_id": submission_data["step"].id,
            "code": "print(3)",
        },
    )

    assert response.status_code == 404
    score.assert_not_awaited()


@pytest.mark.asyncio
async def test_ai_score_rescore_preserves_review_and_updates_final_score(
    client, db_session, users, submission_data, monkeypatch
):
    submission = submission_data["first"]
    submission.status = "reviewed"
    submission.teacher_score = 100
    await db_session.commit()
    result = {**valid_score_payload(), "tokens_used": 10}
    monkeypatch.setattr("app.api.ai.ai_service.score_submission", AsyncMock(return_value=result))

    response = await client.post(
        "/api/ai/score",
        headers=auth_headers(users["student_one"]),
        json={
            "submission_id": submission.id,
            "task_id": submission_data["task"].id,
            "step_id": submission_data["step"].id,
            "code": submission.code,
        },
    )

    assert response.status_code == 200
    await db_session.refresh(submission)
    assert submission.status == "reviewed"
    assert submission.final_score == scoring.submission_final(
        submission.ai_score, submission.teacher_score, scoring.current_weights()
    )


@pytest.mark.asyncio
async def test_health_check_queries_database(client):
    response = await client.get("/health")

    assert response.status_code == 200
    assert response.json()["status"] == "healthy"


@pytest.mark.asyncio
async def test_health_check_returns_503_when_database_is_unavailable(client):
    class BrokenSession:
        async def execute(self, statement):
            raise RuntimeError("database offline")

    async def broken_db():
        yield BrokenSession()

    app.dependency_overrides[get_db] = broken_db
    response = await client.get("/health")

    assert response.status_code == 503
    assert response.json()["detail"] == "数据库不可用"
