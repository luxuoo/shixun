from unittest.mock import AsyncMock

import pytest

from app.models.ai_log import AiLog
from app.services.ai_service import ai_service
from conftest import auth_headers


@pytest.mark.asyncio
async def test_disabled_user_token_is_rejected(client, db_session, users):
    headers = auth_headers(users["student_one"])
    users["student_one"].is_active = False
    await db_session.commit()

    response = await client.get("/api/evaluation/records", headers=headers)

    assert response.status_code == 401


@pytest.mark.asyncio
async def test_students_only_see_their_records(client, users, evaluation_data):
    response = await client.get("/api/evaluation/records", headers=auth_headers(users["student_one"]))

    assert response.status_code == 200
    assert [item["student_id"] for item in response.json()] == [users["student_one"].id]

    forbidden = await client.get(
        f"/api/evaluation/records?student_id={users['student_two'].id}",
        headers=auth_headers(users["student_one"]),
    )
    assert forbidden.status_code == 403


@pytest.mark.asyncio
async def test_teachers_only_see_managed_class_records(client, users, evaluation_data):
    teacher_one_response = await client.get("/api/evaluation/records", headers=auth_headers(users["teacher_one"]))
    teacher_two_response = await client.get("/api/evaluation/records", headers=auth_headers(users["teacher_two"]))

    assert teacher_one_response.status_code == 200
    assert {item["student_id"] for item in teacher_one_response.json()} == {
        users["student_one"].id,
        users["student_two"].id,
    }
    assert teacher_two_response.status_code == 200
    assert [item["student_id"] for item in teacher_two_response.json()] == [users["student_three"].id]


@pytest.mark.asyncio
async def test_teacher_cannot_modify_another_class_template(client, users, evaluation_data):
    response = await client.post(
        "/api/evaluation/templates",
        headers=auth_headers(users["teacher_one"]),
        json={"name": "越权模板", "class_id": users["class_two"].id},
    )

    assert response.status_code == 403


@pytest.mark.asyncio
async def test_teacher_cannot_read_another_class_dashboard(client, users, evaluation_data):
    response = await client.get(
        f"/api/evaluation/dashboard/class/{users['class_two'].id}",
        headers=auth_headers(users["teacher_one"]),
    )

    assert response.status_code == 403


@pytest.mark.asyncio
async def test_teacher_dashboard_counts_only_managed_students(client, users, submission_data):
    response = await client.get("/api/admin/dashboard", headers=auth_headers(users["teacher_one"]))

    assert response.status_code == 200
    assert response.json()["total_students"] == 2
    assert response.json()["total_submissions"] == 2


@pytest.mark.asyncio
async def test_teacher_ai_logs_are_scoped_to_managed_classes(client, db_session, users):
    db_session.add(AiLog(user_id=users["student_three"].id, request_type="hint", request_content="别班代码"))
    await db_session.commit()

    response = await client.get("/api/admin/ai-logs", headers=auth_headers(users["teacher_one"]))
    forbidden = await client.get(
        f"/api/admin/ai-logs?user_id={users['student_three'].id}",
        headers=auth_headers(users["teacher_one"]),
    )

    assert response.status_code == 200
    assert response.json()["items"] == []
    assert forbidden.status_code == 403


@pytest.mark.asyncio
async def test_teacher_cannot_record_rollcall_for_another_class(client, users):
    response = await client.post(
        "/api/admin/rollcall",
        headers=auth_headers(users["teacher_one"]),
        json={"student_id": users["student_three"].id, "class_id": users["class_one"].id},
    )

    assert response.status_code == 403


@pytest.mark.asyncio
async def test_teacher_grade_export_is_scoped_to_managed_classes(client, users, submission_data):
    response = await client.get("/api/admin/export/grades", headers=auth_headers(users["teacher_one"]))

    assert response.status_code == 200
    assert users["student_one"].name in response.text
    assert users["student_three"].name not in response.text


@pytest.mark.asyncio
@pytest.mark.parametrize("score", [-1, 101, "80"])
async def test_self_eval_rejects_invalid_scores(client, users, evaluation_data, score):
    response = await client.post(
        "/api/evaluation/records/self-eval",
        headers=auth_headers(users["student_one"]),
        json={
            "indicator_id": evaluation_data["indicator"].id,
            "template_id": evaluation_data["template"].id,
            "score": score,
        },
    )

    assert response.status_code == 400


@pytest.mark.asyncio
@pytest.mark.parametrize("score", [-1, 101, "80"])
async def test_teacher_review_rejects_invalid_scores(client, users, submission_data, score):
    response = await client.put(
        f"/api/admin/submissions/{submission_data['first'].id}/score",
        headers=auth_headers(users["teacher_one"]),
        json={"teacher_score": score},
    )

    assert response.status_code == 422


@pytest.mark.asyncio
@pytest.mark.parametrize("score", ["80", True, 101])
async def test_batch_review_rejects_invalid_scores(client, users, submission_data, score):
    response = await client.post(
        "/api/admin/submissions/batch-score",
        headers=auth_headers(users["teacher_one"]),
        json={"submission_ids": [submission_data["first"].id], "teacher_score": score},
    )

    assert response.status_code == 400


@pytest.mark.asyncio
async def test_teacher_cannot_move_student_from_another_teachers_class(
    client, db_session, users
):
    response = await client.post(
        f"/api/admin/classes/{users['class_one'].id}/students",
        headers=auth_headers(users["teacher_one"]),
        json={"student_ids": [users["student_three"].id]},
    )

    assert response.status_code == 403
    await db_session.refresh(users["student_three"])
    assert users["student_three"].class_id == users["class_two"].id


@pytest.mark.asyncio
async def test_admin_can_move_student_between_classes(client, db_session, users):
    response = await client.post(
        f"/api/admin/classes/{users['class_one'].id}/students",
        headers=auth_headers(users["admin"]),
        json={"student_ids": [users["student_three"].id]},
    )

    assert response.status_code == 200
    await db_session.refresh(users["student_three"])
    assert users["student_three"].class_id == users["class_one"].id


@pytest.mark.asyncio
async def test_student_can_generate_own_diagnosis(client, users, evaluation_data, monkeypatch):
    diagnose = AsyncMock(return_value={"report": "你的代码完成度需要提升", "tokens_used": 10})
    monkeypatch.setattr(ai_service, "diagnose_student", diagnose)

    response = await client.post(
        f"/api/evaluation/ai/diagnose/{users['student_one'].id}",
        headers=auth_headers(users["student_one"]),
    )

    assert response.status_code == 200
    assert response.json()["report"] == "你的代码完成度需要提升"
    diagnose.assert_awaited_once()


@pytest.mark.asyncio
async def test_student_cannot_generate_another_students_diagnosis(client, users, evaluation_data, monkeypatch):
    diagnose = AsyncMock()
    monkeypatch.setattr(ai_service, "diagnose_student", diagnose)

    response = await client.post(
        f"/api/evaluation/ai/diagnose/{users['student_two'].id}",
        headers=auth_headers(users["student_one"]),
    )

    assert response.status_code == 403
    diagnose.assert_not_awaited()
