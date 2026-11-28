from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func
from app.core.database import get_db
from app.core.security import get_current_user
from app.models.user import User
from app.models.task import Task, TaskStep
from app.models.submission import Submission
from app.models.ai_log import AiLog, Score
from app.schemas.submission import (
    AiHintRequest,
    AiHintResponse,
    AiAnalyzeRequest,
    AiAnalyzeResponse,
    AiScoreRequest,
    AiScoreResponse
)
from app.services.ai_service import ai_service, ai_error_detail
from app.services import scoring
from app.api.auth import _system_settings

router = APIRouter(prefix="/api/ai", tags=["AI"])


async def _run_ai(coro):
    """统一执行 AI 调用：把 SDK 异常翻译成可读的 HTTP 错误

    三处调用（提示 / 分析 / 评分）原本各写一份 try/except，
    收敛到这里后只需维护一份错误映射。
    """
    try:
        return await coro
    except Exception as e:
        detail, code = ai_error_detail(e)
        raise HTTPException(status_code=code, detail=detail)


@router.post("/hint", response_model=AiHintResponse)
async def get_hint(
    request: AiHintRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    # 检查 AI 对话是否启用
    if not _system_settings.get("ai_chat_enabled", True):
        raise HTTPException(status_code=403, detail="AI 对话功能已被管理员禁用")

    # 获取任务和步骤信息
    task_result = await db.execute(select(Task).where(Task.id == request.task_id))
    task = task_result.scalar_one_or_none()
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")

    step_result = await db.execute(
        select(TaskStep).where(
            TaskStep.task_id == request.task_id,
            TaskStep.id == request.step_id
        )
    )
    step = step_result.scalar_one_or_none()
    if not step:
        raise HTTPException(status_code=404, detail="步骤不存在")

    # 获取学生当前步骤的提示次数
    hint_count_result = await db.execute(
        select(func.count(AiLog.id)).where(
            AiLog.user_id == current_user.id,
            AiLog.task_id == request.task_id,
            AiLog.step_id == request.step_id,
            AiLog.request_type == "hint"
        )
    )
    hint_count = hint_count_result.scalar() or 0

    # 确定提示次数上限：全局设置 > 步骤自带设置
    global_limit = _system_settings.get("ai_hints_limit", 0)
    hints_available = global_limit if global_limit > 0 else step.hints_available

    # 检查提示次数限制
    if hint_count >= hints_available:
        raise HTTPException(
            status_code=400,
            detail=f"本步骤最多只能请求 {hints_available} 次提示"
        )

    # 调用 AI 服务获取提示
    result = await _run_ai(ai_service.get_hint(
        task_title=task.title,
        step_title=step.title,
        step_requirements=step.requirements or "",
        hint_count=hint_count + 1,
        student_code=request.student_code,
        question=request.question
    ))

    # 记录 AI 调用日志
    ai_log = AiLog(
        user_id=current_user.id,
        task_id=request.task_id,
        step_id=request.step_id,
        request_type="hint",
        hint_level=result["hint_level"],
        request_content=request.question or "请求提示",
        response_content=result["content"],
        tokens_used=result["tokens_used"]
    )
    db.add(ai_log)

    # 更新评分记录的提示次数
    score_result = await db.execute(
        select(Score).where(
            Score.user_id == current_user.id,
            Score.task_id == request.task_id
        )
    )
    score = score_result.scalar_one_or_none()
    if score:
        score.ai_hint_count = (score.ai_hint_count or 0) + 1

    await db.commit()

    return AiHintResponse(
        hint_level=result["hint_level"],
        content=result["content"],
        remaining_hints=hints_available - hint_count - 1
    )


@router.post("/analyze", response_model=AiAnalyzeResponse)
async def analyze_code(
    request: AiAnalyzeRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    # 检查 AI 对话是否启用
    if not _system_settings.get("ai_chat_enabled", True):
        raise HTTPException(status_code=403, detail="AI 对话功能已被管理员禁用")

    # 获取任务和步骤信息
    task_result = await db.execute(select(Task).where(Task.id == request.task_id))
    task = task_result.scalar_one_or_none()
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")

    step_result = await db.execute(
        select(TaskStep).where(
            TaskStep.task_id == request.task_id,
            TaskStep.id == request.step_id
        )
    )
    step = step_result.scalar_one_or_none()
    if not step:
        raise HTTPException(status_code=404, detail="步骤不存在")

    # 调用 AI 服务分析代码
    result = await _run_ai(ai_service.analyze_code(
        code=request.code,
        step_requirements=step.requirements or "",
        task_title=task.title,
        step_title=step.title
    ))

    # 记录 AI 调用日志
    ai_log = AiLog(
        user_id=current_user.id,
        task_id=request.task_id,
        step_id=request.step_id,
        request_type="analyze",
        request_content=request.code[:500],  # 只记录前500字符
        response_content=result["analysis"],
        tokens_used=result["tokens_used"]
    )
    db.add(ai_log)
    await db.commit()

    return AiAnalyzeResponse(
        analysis=result["analysis"],
        # 服务层已从分析文本里提取过建议，这里直接用，别再丢成空数组
        suggestions=result.get("suggestions", [])
    )


@router.post("/score", response_model=AiScoreResponse)
async def score_submission(
    request: AiScoreRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    # 检查 AI 对话是否启用
    if not _system_settings.get("ai_chat_enabled", True):
        raise HTTPException(status_code=403, detail="AI 功能已被管理员禁用")

    # 获取任务和步骤信息
    task_result = await db.execute(select(Task).where(Task.id == request.task_id))
    task = task_result.scalar_one_or_none()
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")

    step_result = await db.execute(
        select(TaskStep).where(
            TaskStep.task_id == request.task_id,
            TaskStep.id == request.step_id
        )
    )
    step = step_result.scalar_one_or_none()
    if not step:
        raise HTTPException(status_code=404, detail="步骤不存在")

    submission_result = await db.execute(
        select(Submission).where(
            Submission.id == request.submission_id,
            Submission.user_id == current_user.id,
            Submission.task_id == request.task_id,
            Submission.step_id == request.step_id,
        )
    )
    submission = submission_result.scalar_one_or_none()
    if not submission:
        raise HTTPException(status_code=404, detail="提交记录不存在")
    if request.code != (submission.code or ""):
        raise HTTPException(status_code=400, detail="评分代码与提交记录不一致")

    # 调用 AI 服务评分
    result = await _run_ai(ai_service.score_submission(
        code=submission.code or "",
        step_requirements=step.requirements or "",
        task_title=task.title,
        step_title=step.title
    ))

    # 记录 AI 调用日志
    ai_log = AiLog(
        user_id=current_user.id,
        task_id=request.task_id,
        step_id=request.step_id,
        request_type="score",
        request_content=request.code[:500],
        response_content=str(result),
        tokens_used=result["tokens_used"]
    )
    db.add(ai_log)

    submission.ai_score = result["total_score"]
    submission.ai_feedback = result["feedback"]
    submission.final_score = scoring.submission_final(
        submission.ai_score, submission.teacher_score, scoring.current_weights(),
        late_penalty=submission.late_penalty,
    )
    if submission.status != "reviewed":
        submission.status = "ai_scored"

    # 更新评分记录
    score_result = await db.execute(
        select(Score).where(
            Score.user_id == current_user.id,
            Score.task_id == request.task_id
        )
    )
    score = score_result.scalar_one_or_none()
    if score:
        # 计算 AI 总评分（所有步骤的平均分）
        all_scores_result = await db.execute(
            select(func.avg(Submission.ai_score))
            .where(
                Submission.user_id == current_user.id,
                Submission.task_id == request.task_id,
                Submission.ai_score.isnot(None)
            )
        )
        avg_score = all_scores_result.scalar()
        score.ai_total_score = avg_score if avg_score is not None else result["total_score"]

        # 计算完成率
        total_steps_result = await db.execute(
            select(func.count(TaskStep.id)).where(TaskStep.task_id == request.task_id)
        )
        total_steps = total_steps_result.scalar() or 1

        completed_steps_result = await db.execute(
            select(func.count(func.distinct(Submission.step_id)))
            .where(
                Submission.user_id == current_user.id,
                Submission.task_id == request.task_id,
                Submission.ai_score.isnot(None),
                Submission.ai_score >= 60
            )
        )
        completed_steps = completed_steps_result.scalar() or 0
        score.completion_rate = (completed_steps / total_steps) * 100

        # 计算最终分数（统一走 scoring 服务，不再跨路由引用 admin）
        score.final_score = scoring.task_final(
            score.ai_total_score, score.teacher_score,
            score.attendance_score, score.bonus_score,
            scoring.current_weights(), score.teacher_score is not None,
            late_penalty=score.late_penalty,
        )
        score.status = "completed"

    await db.commit()

    return AiScoreResponse(
        total_score=result["total_score"],
        correctness=result["correctness"],
        code_style=result["code_style"],
        completion=result["completion"],
        creativity=result["creativity"],
        feedback=result["feedback"],
        suggestions=result["suggestions"]
    )


@router.get("/history")
async def get_ai_history(
    task_id: int = None,
    request_type: str = None,
    limit: int = 200,
    offset: int = 0,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """AI 对话历史

    默认只返回最近 200 条：历史多了以后全量返回会拖慢首屏，
    需要更多时用 limit/offset 翻页。
    """
    query = select(AiLog).where(AiLog.user_id == current_user.id)
    if task_id:
        query = query.where(AiLog.task_id == task_id)
    if request_type:
        query = query.where(AiLog.request_type == request_type)
    query = query.order_by(AiLog.created_at.desc()).limit(min(max(limit, 1), 500)).offset(max(offset, 0))
    result = await db.execute(query)
    return result.scalars().all()


@router.get("/provider")
async def get_ai_provider(
    current_user: User = Depends(get_current_user)
):
    """当前 AI 服务商信息（不含密钥），供前端展示/管理员排查"""
    return ai_service.describe()
