import asyncio
from datetime import datetime, timezone
from fastapi import APIRouter, Depends, HTTPException, status, BackgroundTasks
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func
from app.core.database import get_db
from app.core.security import get_current_user, require_student_access
from app.models.user import User
from app.models.task import Task, TaskStep
from app.models.submission import Submission
from app.models.ai_log import AiLog, Score
from app.schemas.submission import (
    SubmissionCreate,
    SubmissionResponse,
    ScoreResponse
)
from app.services.ai_service import ai_service
from app.services import scoring
from app.api.auth import _system_settings

router = APIRouter(prefix="/api/submissions", tags=["提交"])


async def _auto_score_background(
    submission_id: int,
    user_id: int,
    task_id: int,
    step_id: int,
    code: str,
    step_requirements: str,
    task_title: str,
    step_title: str
):
    """后台自动 AI 评分任务"""
    from app.core.database import async_session
    async with async_session() as db:
        try:
            # 抓取类错误（网络抖动、限流）重试一次；服务层内部已有指数退避，
            # 这里再兜一层，避免一次抖动就让学生永远停在"待评分"
            ai_result = None
            last_err = None
            for attempt in range(2):
                try:
                    ai_result = await ai_service.score_submission(
                        code=code,
                        step_requirements=step_requirements,
                        task_title=task_title,
                        step_title=step_title
                    )
                    break
                except Exception as e:
                    last_err = e
                    if attempt == 0:
                        await asyncio.sleep(3)
            if ai_result is None:
                raise last_err or RuntimeError("AI 评分失败")

            # 只回写触发本次评分的提交，避免旧任务覆盖后续提交
            sub_result = await db.execute(
                select(Submission).where(
                    Submission.id == submission_id,
                    Submission.user_id == user_id,
                    Submission.task_id == task_id,
                    Submission.step_id == step_id,
                )
            )
            submission = sub_result.scalar_one_or_none()
            if not submission:
                raise RuntimeError("触发评分的提交记录不存在")
            submission.ai_score = ai_result["total_score"]
            submission.ai_feedback = ai_result["feedback"]
            submission.final_score = scoring.submission_final(
                submission.ai_score, submission.teacher_score, scoring.current_weights(),
                late_penalty=submission.late_penalty,
            )
            if submission.status != "reviewed":
                submission.status = "ai_scored"

            # 记录 AI 日志
            ai_log = AiLog(
                user_id=user_id, task_id=task_id, step_id=step_id,
                request_type="score",
                request_content=code[:500],
                response_content=str(ai_result)[:1000],
                tokens_used=ai_result.get("tokens_used", 0)
            )
            db.add(ai_log)

            # 更新评分记录
            score_result = await db.execute(
                select(Score).where(Score.user_id == user_id, Score.task_id == task_id)
            )
            score = score_result.scalar_one_or_none()
            if score:
                all_scores_result = await db.execute(
                    select(func.avg(Submission.ai_score))
                    .where(Submission.user_id == user_id, Submission.task_id == task_id, Submission.ai_score.isnot(None))
                )
                avg_score = all_scores_result.scalar()
                score.ai_total_score = avg_score if avg_score is not None else ai_result["total_score"]

                total_steps_result = await db.execute(select(func.count(TaskStep.id)).where(TaskStep.task_id == task_id))
                total_steps = total_steps_result.scalar() or 1

                completed_steps_result = await db.execute(
                    select(func.count(func.distinct(Submission.step_id)))
                    .where(Submission.user_id == user_id, Submission.task_id == task_id, Submission.ai_score.isnot(None), Submission.ai_score >= 60)
                )
                completed_steps = completed_steps_result.scalar() or 0
                score.completion_rate = (completed_steps / total_steps) * 100

                score.final_score = scoring.task_final(
                    score.ai_total_score, score.teacher_score,
                    score.attendance_score, score.bonus_score,
                    scoring.current_weights(), score.teacher_score is not None,
                    late_penalty=score.late_penalty,
                )
                score.status = "completed"

            await db.commit()
        except Exception as e:
            # 记录错误到AI日志，便于管理员排查
            try:
                error_log = AiLog(
                    user_id=user_id, task_id=task_id, step_id=step_id,
                    request_type="score_error",
                    request_content=code[:500],
                    response_content=f"AI 评分失败: {str(e)[:500]}",
                    tokens_used=0
                )
                db.add(error_log)
                # 将提交状态改为失败，避免永久 pending
                sub_result = await db.execute(
                    select(Submission).where(
                        Submission.id == submission_id,
                        Submission.user_id == user_id,
                        Submission.task_id == task_id,
                        Submission.step_id == step_id,
                    )
                )
                submission = sub_result.scalar_one_or_none()
                if submission and submission.status != "reviewed":
                    submission.status = "score_failed"
                    submission.ai_feedback = f"AI 评分失败：{str(e)[:200]}。请重新评分或联系教师。"
                await db.commit()
            except Exception:
                print(f"后台 AI 评分失败且记录错误日志也失败: {e}")


@router.post("/{submission_id}/rescore")
async def rescore_submission(
    submission_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """重新触发 AI 评分

    自动评分失败（网络/额度问题）后，学生或教师可以手动重试，
    不用等到教师逐条人工打分。
    """
    from app.services.ai_service import ai_error_detail

    sub = await db.get(Submission, submission_id)
    if not sub:
        raise HTTPException(status_code=404, detail="提交记录不存在")
    await require_student_access(sub.user_id, current_user, db)

    task = await db.get(Task, sub.task_id)
    step = await db.get(TaskStep, sub.step_id)
    if not task or not step:
        raise HTTPException(status_code=404, detail="任务或步骤已删除")

    if sub.status != "reviewed":
        sub.status = "pending"
    await db.commit()
    try:
        ai_result = await ai_service.score_submission(
            code=sub.code or "",
            step_requirements=step.requirements or "",
            task_title=task.title,
            step_title=step.title
        )
    except Exception as e:
        if sub.status != "reviewed":
            sub.status = "score_failed"
            sub.ai_feedback = f"AI 评分失败：{str(e)[:200]}。请稍后重试或联系教师。"
            await db.commit()
        detail, code = ai_error_detail(e)
        raise HTTPException(status_code=code, detail=detail)

    sub.ai_score = ai_result["total_score"]
    sub.ai_feedback = ai_result["feedback"]
    sub.final_score = scoring.submission_final(
        sub.ai_score, sub.teacher_score, scoring.current_weights(),
        late_penalty=sub.late_penalty,
    )
    if sub.status != "reviewed":
        sub.status = "ai_scored"

    # 同步更新任务级分数
    score_result = await db.execute(
        select(Score).where(Score.user_id == sub.user_id, Score.task_id == sub.task_id)
    )
    score = score_result.scalar_one_or_none()
    if score:
        avg_result = await db.execute(
            select(func.avg(Submission.ai_score)).where(
                Submission.user_id == sub.user_id,
                Submission.task_id == sub.task_id,
                Submission.ai_score.isnot(None)
            )
        )
        avg_score = avg_result.scalar()
        score.ai_total_score = avg_score if avg_score is not None else ai_result["total_score"]
        score.final_score = scoring.task_final(
            score.ai_total_score, score.teacher_score,
            score.attendance_score, score.bonus_score,
            scoring.current_weights(), score.teacher_score is not None,
            late_penalty=score.late_penalty,
        )

    await db.commit()

    return {
        "message": "已重新评分",
        "total_score": ai_result["total_score"],
        "feedback": ai_result["feedback"],
        "suggestions": ai_result.get("suggestions", [])
    }


@router.post("", response_model=SubmissionResponse)
async def create_submission(
    submission_data: SubmissionCreate,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    # 验证任务和步骤存在
    task_result = await db.execute(select(Task).where(Task.id == submission_data.task_id))
    task = task_result.scalar_one_or_none()
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")

    step_result = await db.execute(
        select(TaskStep).where(
            TaskStep.task_id == submission_data.task_id,
            TaskStep.id == submission_data.step_id
        )
    )
    step = step_result.scalar_one_or_none()
    if not step:
        raise HTTPException(status_code=404, detail="步骤不存在")

    # 检查提交次数限制
    submission_limit = _system_settings.get("submission_limit", 0)
    if submission_limit > 0:
        count_result = await db.execute(
            select(func.count(Submission.id)).where(
                Submission.user_id == current_user.id,
                Submission.task_id == submission_data.task_id,
                Submission.step_id == submission_data.step_id
            )
        )
        current_count = count_result.scalar() or 0
        if current_count >= submission_limit:
            raise HTTPException(
                status_code=400,
                detail=f"本步骤最多只能提交 {submission_limit} 次"
            )

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    is_late = task.due_at is not None and now > task.due_at
    late_penalty = float(task.late_penalty or 0) if is_late else 0.0
    if is_late and not task.allow_late:
        raise HTTPException(status_code=403, detail="已超过任务截止时间，不允许提交")

    # 创建提交记录
    submission = Submission(
        user_id=current_user.id,
        task_id=submission_data.task_id,
        step_id=submission_data.step_id,
        code=submission_data.code,
        language=submission_data.language,
        is_late=is_late,
        late_penalty=late_penalty,
        file_attachments=str(submission_data.file_attachments) if submission_data.file_attachments else None
    )
    db.add(submission)
    await db.commit()
    await db.refresh(submission)

    # 更新或创建评分记录
    score_result = await db.execute(
        select(Score).where(Score.user_id == current_user.id, Score.task_id == submission_data.task_id)
    )
    score = score_result.scalar_one_or_none()
    if not score:
        # 出勤分是挂在 Score 行上的，而 Score 行要等首次提交才创建，
        # 于是"先点名、后交作业"的学生之前那次点名加分无处写。
        # 这里按点名记录回算一次，把漏掉的出勤补回来（封顶 100）。
        attendance = 0
        rollcall_count = 0
        if _system_settings.get("rollcall_auto_score", False):
            from app.models.ai_log import RollcallRecord
            cnt_result = await db.execute(
                select(func.count(RollcallRecord.id)).where(RollcallRecord.student_id == current_user.id)
            )
            rollcall_count = cnt_result.scalar() or 0
            attendance = min(100, rollcall_count * _system_settings.get("rollcall_score", 5))
        score = Score(
            user_id=current_user.id,
            task_id=submission_data.task_id,
            total_submissions=1,
            attendance_score=attendance,
            rollcall_count=rollcall_count,
            late_penalty=late_penalty,
        )
        db.add(score)
    else:
        score.total_submissions = (score.total_submissions or 0) + 1
        score.late_penalty = max(score.late_penalty or 0, late_penalty)
    await db.commit()

    # 后台自动 AI 评分（不阻塞响应，受设置控制）
    if _system_settings.get("ai_auto_score", True):
        background_tasks.add_task(
            _auto_score_background,
            submission_id=submission.id,
            user_id=current_user.id,
            task_id=submission_data.task_id,
            step_id=submission_data.step_id,
            code=submission_data.code,
            step_requirements=step.requirements or "",
            task_title=task.title,
            step_title=step.title
        )

    return submission


@router.get("", response_model=list[SubmissionResponse])
async def get_submissions(
    task_id: int = None,
    step_id: int = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    query = select(Submission).where(Submission.user_id == current_user.id)
    if task_id:
        query = query.where(Submission.task_id == task_id)
    if step_id:
        query = query.where(Submission.step_id == step_id)
    query = query.order_by(Submission.submitted_at.desc())
    result = await db.execute(query)
    return result.scalars().all()


@router.get("/{submission_id}", response_model=SubmissionResponse)
async def get_submission(
    submission_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    result = await db.execute(
        select(Submission).where(Submission.id == submission_id)
    )
    submission = result.scalar_one_or_none()
    if not submission:
        raise HTTPException(status_code=404, detail="提交记录不存在")

    await require_student_access(submission.user_id, current_user, db)
    return submission


@router.get("/scores/my", response_model=list[ScoreResponse])
async def get_my_scores(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """获取当前学生的成绩单"""
    scores_result = await db.execute(
        select(Score).where(Score.user_id == current_user.id)
    )
    scores = scores_result.scalars().all()

    result = []
    for score in scores:
        task_result = await db.execute(select(Task.title).where(Task.id == score.task_id))
        task_title = task_result.scalar()
        result.append(ScoreResponse(
            id=score.id,
            user_id=score.user_id,
            task_id=score.task_id,
            ai_total_score=score.ai_total_score,
            completion_rate=score.completion_rate,
            teacher_score=score.teacher_score,
            attendance_score=score.attendance_score,
            bonus_score=score.bonus_score,
            final_score=score.final_score,
            ai_hint_count=score.ai_hint_count,
            total_submissions=score.total_submissions,
            status=score.status,
            completed_at=score.completed_at,
            reviewed_at=score.reviewed_at,
            breakdown=scoring.task_breakdown(
                score.ai_total_score, score.teacher_score,
                score.attendance_score, score.bonus_score,
                scoring.current_weights(), score.teacher_score is not None,
                late_penalty=score.late_penalty,
            ),
            user_name=current_user.name,
            username=current_user.username,
            task_title=task_title
        ))
    return result
