"""过程性评价 API"""
import json
import math
from fastapi import APIRouter, Depends, HTTPException, status, Query
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func, and_, delete
from sqlalchemy.orm import selectinload
from typing import Optional, List
from datetime import datetime, timedelta
from types import SimpleNamespace

from app.core.database import get_db
from app.core.security import (
    get_current_user, get_current_teacher, get_current_admin,
    require_class_access, require_student_access,
)
from app.models.user import User, Class
from app.models.task import Task
from app.models.evaluation import (
    EvalTemplate, EvalPhase, EvalIndicator,
    EvalScorerConfig, EvalRecord, EvalSnapshot, EvalTemplateSnapshot
)
from app.models.submission import Submission
from app.models.ai_log import Score, RollcallRecord, LoginRecord
from app.schemas.evaluation import (
    TemplateCreate, TemplateUpdate, TemplateResponse, TemplateListResponse,
    PhaseCreate, PhaseUpdate, PhaseResponse,
    IndicatorCreate, IndicatorUpdate, IndicatorResponse,
    ScorerConfigCreate, ScorerConfigResponse,
    RecordCreate, RecordBatchCreate, RecordResponse,
    StudentDashboard, PhaseScoreItem, DimScoreItem,
    StudentTrend, TrendPoint,
    ClassDashboard, ClassDistribution, ClassRankingItem,
    WeightValidation
)

router = APIRouter(prefix="/api/evaluation", tags=["过程性评价"])


async def _require_template_access(
    template: EvalTemplate,
    current_user: User,
    db: AsyncSession,
):
    if current_user.role == "admin":
        return
    if current_user.role == "student":
        if template.class_id is not None and template.class_id != current_user.class_id:
            raise HTTPException(status_code=403, detail="无权访问该评价方案")
        return
    if current_user.role == "teacher":
        if template.class_id is not None:
            await require_class_access(template.class_id, current_user, db)
        return
    raise HTTPException(status_code=403, detail="权限不足")


async def _require_record_target(
    template: EvalTemplate,
    student_id: int,
    current_user: User,
    db: AsyncSession,
):
    student = await db.get(User, student_id)
    if not student or student.role != "student":
        raise HTTPException(status_code=404, detail="学生不存在")
    await require_student_access(student_id, current_user, db)
    if template.class_id is not None and student.class_id != template.class_id:
        raise HTTPException(status_code=403, detail="学生不属于该评价方案班级")


def _validate_indicator_score(score, indicator: EvalIndicator) -> float:
    max_score = indicator.max_score if indicator.max_score is not None else 100
    if (
        isinstance(score, bool)
        or not isinstance(score, (int, float))
        or not math.isfinite(score)
        or not 0 <= score <= max_score
    ):
        raise HTTPException(status_code=400, detail=f"评分必须是 0 到 {max_score:g} 之间的数值")
    return float(score)


async def _run_ai(coro):
    """统一执行 AI 调用并转换为可读的 HTTP 错误"""
    from app.services.ai_service import ai_error_detail

    try:
        return await coro
    except Exception as e:
        detail, code = ai_error_detail(e)
        raise HTTPException(status_code=code, detail=detail)


# ==================== 权重校验工具 ====================
async def validate_phase_weights(db: AsyncSession, template_id: int) -> WeightValidation:
    """校验模板下所有阶段权重合计是否为100%"""
    result = await db.execute(
        select(func.coalesce(func.sum(EvalPhase.weight), 0))
        .where(EvalPhase.template_id == template_id)
    )
    total = result.scalar() or 0
    return WeightValidation(
        valid=abs(total - 100) < 0.01,
        total_weight=round(total, 2),
        message="权重校验通过" if abs(total - 100) < 0.01 else f"阶段权重合计 {round(total, 2)}%，需为100%"
    )


async def validate_indicator_weights(db: AsyncSession, phase_id: int) -> WeightValidation:
    """校验阶段下所有指标权重合计是否为100%"""
    result = await db.execute(
        select(func.coalesce(func.sum(EvalIndicator.weight), 0))
        .where(EvalIndicator.phase_id == phase_id)
    )
    total = result.scalar() or 0
    return WeightValidation(
        valid=abs(total - 100) < 0.01,
        total_weight=round(total, 2),
        message="权重校验通过" if abs(total - 100) < 0.01 else f"指标权重合计 {round(total, 2)}%，需为100%"
    )


async def validate_scorer_weights(db: AsyncSession, indicator_id: int) -> WeightValidation:
    """校验指标下所有评分主体权重合计是否为100%"""
    result = await db.execute(
        select(func.coalesce(func.sum(EvalScorerConfig.weight), 0))
        .where(EvalScorerConfig.indicator_id == indicator_id)
    )
    total = result.scalar() or 0
    return WeightValidation(
        valid=abs(total - 100) < 0.01,
        total_weight=round(total, 2),
        message="权重校验通过" if abs(total - 100) < 0.01 else f"评分主体权重合计 {round(total, 2)}%，需为100%"
    )


async def _active_snapshot_id(template: EvalTemplate) -> Optional[int]:
    return template.active_snapshot_id if template.is_active else None


async def _snapshot_structure(db: AsyncSession, template_id: int) -> list:
    phases_result = await db.execute(
        select(EvalPhase.id, EvalPhase.name, EvalPhase.weight, EvalPhase.sort_order)
        .where(EvalPhase.template_id == template_id)
        .order_by(EvalPhase.sort_order, EvalPhase.id)
    )
    phases = []
    for phase_id, name, weight, sort_order in phases_result.all():
        indicators_result = await db.execute(
            select(EvalIndicator)
            .where(EvalIndicator.phase_id == phase_id)
            .order_by(EvalIndicator.sort_order, EvalIndicator.id)
            .execution_options(populate_existing=True)
        )
        indicators = []
        for indicator in indicators_result.scalars().all():
            configs_result = await db.execute(
                select(EvalScorerConfig.scorer_role, EvalScorerConfig.weight)
                .where(EvalScorerConfig.indicator_id == indicator.id)
                .order_by(EvalScorerConfig.id)
            )
            indicators.append({
                "id": indicator.id,
                "name": indicator.name,
                "weight": indicator.weight,
                "max_score": indicator.max_score,
                "score_type": indicator.score_type,
                "capability_dim": indicator.capability_dim,
                "data_source": indicator.data_source,
                "auto_collect": indicator.auto_collect,
                "sort_order": indicator.sort_order,
                "scorer_configs": [
                    {"scorer_role": role, "weight": config_weight}
                    for role, config_weight in configs_result.all()
                ],
            })
        phases.append({
            "id": phase_id,
            "name": name,
            "weight": weight,
            "sort_order": sort_order,
            "indicators": indicators,
        })
    return phases


async def _calculation_structure(db: AsyncSession, template: EvalTemplate, snapshot_id: Optional[int]) -> list:
    if snapshot_id:
        snapshot = await db.get(EvalTemplateSnapshot, snapshot_id)
        if not snapshot or snapshot.template_id != template.id:
            raise HTTPException(status_code=400, detail="评价版本不存在")
        return json.loads(snapshot.structure)
    return await _snapshot_structure(db, template.id)


# ==================== 评价方案模板 CRUD ====================
@router.post("/templates")
async def create_template(
    data: TemplateCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_teacher)
):
    """创建评价方案模板"""
    if data.class_id is not None:
        await require_class_access(data.class_id, current_user, db)
    template = EvalTemplate(
        name=data.name,
        description=data.description,
        class_id=data.class_id,
        created_by=current_user.id
    )
    db.add(template)
    await db.commit()
    await db.refresh(template)
    return {
        "id": template.id,
        "name": template.name,
        "description": template.description,
        "class_id": template.class_id,
        "is_active": template.is_active,
        "version": template.version,
        "created_by": template.created_by,
        "created_at": template.created_at,
        "updated_at": template.updated_at,
        "phases": []
    }


@router.get("/templates", response_model=List[TemplateListResponse])
async def list_templates(
    class_id: Optional[int] = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """获取评价方案模板列表"""
    query = select(EvalTemplate)
    if current_user.role == "student":
        query = query.where(
            (EvalTemplate.class_id == current_user.class_id) | (EvalTemplate.class_id.is_(None))
        )
    elif current_user.role == "teacher":
        managed_class_ids = select(Class.id).where(Class.teacher_id == current_user.id)
        query = query.where(
            (EvalTemplate.class_id.in_(managed_class_ids)) | (EvalTemplate.class_id.is_(None))
        )
    if class_id:
        if current_user.role == "student" and class_id != current_user.class_id:
            raise HTTPException(status_code=403, detail="无权访问该班级")
        if current_user.role in {"teacher", "admin"}:
            await require_class_access(class_id, current_user, db)
        # 返回该班级的模板 + 全局模板（class_id 为 None）
        query = query.where(
            (EvalTemplate.class_id == class_id) | (EvalTemplate.class_id.is_(None))
        )
    query = query.order_by(EvalTemplate.created_at.desc())
    result = await db.execute(query)
    templates = result.scalars().all()

    out = []
    for t in templates:
        # 统计阶段数和指标数
        phase_count_result = await db.execute(
            select(func.count(EvalPhase.id)).where(EvalPhase.template_id == t.id)
        )
        phase_count = phase_count_result.scalar() or 0

        indicator_count_result = await db.execute(
            select(func.count(EvalIndicator.id))
            .join(EvalPhase)
            .where(EvalPhase.template_id == t.id)
        )
        indicator_count = indicator_count_result.scalar() or 0

        out.append(TemplateListResponse(
            id=t.id, name=t.name, description=t.description,
            class_id=t.class_id, is_active=t.is_active, version=t.version,
            active_snapshot_id=t.active_snapshot_id,
            phase_count=phase_count, indicator_count=indicator_count,
            created_at=t.created_at
        ))
    return out


@router.get("/templates/{template_id}", response_model=TemplateResponse)
async def get_template(
    template_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """获取模板详情（含阶段+指标+评分主体）"""
    result = await db.execute(
        select(EvalTemplate)
        .where(EvalTemplate.id == template_id)
        .options(
            selectinload(EvalTemplate.phases)
            .selectinload(EvalPhase.indicators)
            .selectinload(EvalIndicator.scorer_configs)
        )
    )
    template = result.scalar_one_or_none()
    if not template:
        raise HTTPException(status_code=404, detail="模板不存在")
    await _require_template_access(template, current_user, db)
    return template


@router.put("/templates/{template_id}")
async def update_template(
    template_id: int,
    data: TemplateUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_teacher)
):
    """更新模板"""
    result = await db.execute(
        select(EvalTemplate)
        .where(EvalTemplate.id == template_id)
        .options(
            selectinload(EvalTemplate.phases)
            .selectinload(EvalPhase.indicators)
            .selectinload(EvalIndicator.scorer_configs)
        )
    )
    template = result.scalar_one_or_none()
    if not template:
        raise HTTPException(status_code=404, detail="模板不存在")
    await _require_template_access(template, current_user, db)
    if data.class_id is not None and data.class_id != template.class_id:
        await require_class_access(data.class_id, current_user, db)

    for field, value in data.model_dump(exclude_unset=True).items():
        setattr(template, field, value)

    await db.commit()
    # 重新查询加载关系
    result = await db.execute(
        select(EvalTemplate)
        .where(EvalTemplate.id == template_id)
        .options(
            selectinload(EvalTemplate.phases)
            .selectinload(EvalPhase.indicators)
            .selectinload(EvalIndicator.scorer_configs)
        )
    )
    return result.scalar_one()


@router.delete("/templates/{template_id}")
async def delete_template(
    template_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_teacher)
):
    """删除模板及其所有关联数据"""
    result = await db.execute(select(EvalTemplate).where(EvalTemplate.id == template_id))
    template = result.scalar_one_or_none()
    if not template:
        raise HTTPException(status_code=404, detail="模板不存在")
    await _require_template_access(template, current_user, db)
    has_history = await db.execute(
        select(EvalTemplateSnapshot.id).where(EvalTemplateSnapshot.template_id == template_id).limit(1)
    )
    if has_history.scalar():
        raise HTTPException(status_code=409, detail="该方案已有发布版本和历史成绩，不能删除")

    # 手动删除关联记录（兼容旧数据库无 ON DELETE CASCADE 的情况）
    # 1. 删除评价记录
    await db.execute(delete(EvalRecord).where(EvalRecord.template_id == template_id))
    # 2. 删除快照
    await db.execute(delete(EvalSnapshot).where(EvalSnapshot.template_id == template_id))
    # 3. 获取所有阶段 ID
    phases_result = await db.execute(select(EvalPhase.id).where(EvalPhase.template_id == template_id))
    phase_ids = [row[0] for row in phases_result]
    if phase_ids:
        # 4. 获取所有指标 ID
        indicators_result = await db.execute(select(EvalIndicator.id).where(EvalIndicator.phase_id.in_(phase_ids)))
        indicator_ids = [row[0] for row in indicators_result]
        if indicator_ids:
            # 5. 删除评分主体配置
            await db.execute(delete(EvalScorerConfig).where(EvalScorerConfig.indicator_id.in_(indicator_ids)))
            # 6. 删除指标关联的评价记录（冗余安全）
            await db.execute(delete(EvalRecord).where(EvalRecord.indicator_id.in_(indicator_ids)))
            # 7. 删除指标
            await db.execute(delete(EvalIndicator).where(EvalIndicator.id.in_(indicator_ids)))
        # 8. 删除阶段
        await db.execute(delete(EvalPhase).where(EvalPhase.id.in_(phase_ids)))

    # 9. 删除模板
    await db.delete(template)
    await db.commit()
    return {"message": "删除成功"}


@router.post("/templates/{template_id}/activate")
async def activate_template(
    template_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_teacher)
):
    """激活模板（同类班级只允许一个激活）"""
    result = await db.execute(select(EvalTemplate).where(EvalTemplate.id == template_id))
    template = result.scalar_one_or_none()
    if not template:
        raise HTTPException(status_code=404, detail="模板不存在")
    await _require_template_access(template, current_user, db)

    # 校验权重
    phase_validation = await validate_phase_weights(db, template_id)
    if not phase_validation.valid:
        raise HTTPException(status_code=400, detail=phase_validation.message)

    structure = await _snapshot_structure(db, template_id)
    if not structure:
        raise HTTPException(status_code=400, detail="请先添加评价阶段和指标")
    for phase in structure:
        indicator_validation = WeightValidation(
            valid=abs(sum(item["weight"] for item in phase["indicators"]) - 100) < 0.01,
            total_weight=sum(item["weight"] for item in phase["indicators"]),
            message="指标权重校验通过",
        )
        if not phase["indicators"] or not indicator_validation.valid:
            raise HTTPException(status_code=400, detail=f"阶段「{phase['name']}」的指标权重合计必须为100%")
        for indicator in phase["indicators"]:
            configs = indicator["scorer_configs"]
            if configs and abs(sum(item["weight"] for item in configs) - 100) >= 0.01:
                raise HTTPException(status_code=400, detail=f"指标「{indicator['name']}」的评分主体权重合计必须为100%")

    first_activation = template.active_snapshot_id is None
    version = 1 if first_activation else (template.version or 1) + 1
    snapshot = EvalTemplateSnapshot(
        template_id=template.id,
        version=version,
        structure=json.dumps(structure, ensure_ascii=False),
        created_by=current_user.id,
    )
    db.add(snapshot)
    await db.flush()
    if first_activation:
        await db.execute(
            EvalRecord.__table__.update()
            .where(EvalRecord.template_id == template_id, EvalRecord.snapshot_id.is_(None))
            .values(snapshot_id=snapshot.id)
        )

    # 取消同班级其他激活模板
    if template.class_id:
        others = await db.execute(
            select(EvalTemplate).where(
                EvalTemplate.class_id == template.class_id,
                EvalTemplate.id != template_id,
                EvalTemplate.is_active == True
            )
        )
        for t in others.scalars().all():
            t.is_active = False
    else:
        # 全局模板
        others = await db.execute(
            select(EvalTemplate).where(
                EvalTemplate.class_id.is_(None),
                EvalTemplate.id != template_id,
                EvalTemplate.is_active == True
            )
        )
        for t in others.scalars().all():
            t.is_active = False

    template.is_active = True
    template.version = version
    template.active_snapshot_id = snapshot.id
    await db.commit()
    return {"message": "激活成功", "version": version, "snapshot_id": snapshot.id}


@router.get("/templates/{template_id}/snapshots")
async def list_template_snapshots(
    template_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    template = await db.get(EvalTemplate, template_id)
    if not template:
        raise HTTPException(status_code=404, detail="模板不存在")
    await _require_template_access(template, current_user, db)
    result = await db.execute(
        select(EvalTemplateSnapshot)
        .where(EvalTemplateSnapshot.template_id == template_id)
        .order_by(EvalTemplateSnapshot.version.desc())
    )
    return [
        {
            "id": item.id,
            "version": item.version,
            "created_at": item.created_at,
            "is_current": item.id == template.active_snapshot_id,
        }
        for item in result.scalars().all()
    ]


@router.post("/templates/init-default", response_model=TemplateResponse)
async def init_default_template(
    class_id: Optional[int] = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_teacher)
):
    """初始化默认评价模板（课前20%+课中60%+课后20%）"""
    if class_id is not None:
        await require_class_access(class_id, current_user, db)
    template = EvalTemplate(
        name="默认过程性评价方案",
        description="基于教学实施报告的默认评价体系，包含课前/课中/课后三阶段",
        class_id=class_id,
        created_by=current_user.id
    )
    db.add(template)
    await db.flush()

    # 课前阶段（权重 20%）
    phase_pre = EvalPhase(template_id=template.id, name="课前", weight=20, sort_order=1)
    db.add(phase_pre)
    await db.flush()

    indicators_pre = [
        EvalIndicator(phase_id=phase_pre.id, name="线上预练", weight=50, capability_dim="knowledge", data_source="manual", sort_order=1),
        EvalIndicator(phase_id=phase_pre.id, name="教学平台学习", weight=30, capability_dim="knowledge", data_source="manual", sort_order=2),
        EvalIndicator(phase_id=phase_pre.id, name="出勤", weight=20, capability_dim="quality", data_source="attendance", auto_collect=True, sort_order=3),
    ]
    db.add_all(indicators_pre)

    # 课中阶段（权重 60%）
    phase_mid = EvalPhase(template_id=template.id, name="课中", weight=60, sort_order=2)
    db.add(phase_mid)
    await db.flush()

    indicators_mid = [
        EvalIndicator(phase_id=phase_mid.id, name="软件仿练", weight=15, capability_dim="skill", data_source="submission", auto_collect=True, sort_order=1),
        EvalIndicator(phase_id=phase_mid.id, name="数智模考", weight=30, capability_dim="knowledge", data_source="ai_score", auto_collect=True, sort_order=2),
        EvalIndicator(phase_id=phase_mid.id, name="真人实践", weight=55, capability_dim="skill", data_source="submission", auto_collect=True, sort_order=3),
    ]
    db.add_all(indicators_mid)

    # 课后阶段（权重 20%）
    phase_post = EvalPhase(template_id=template.id, name="课后", weight=20, sort_order=3)
    db.add(phase_post)
    await db.flush()

    indicators_post = [
        EvalIndicator(phase_id=phase_post.id, name="社区/项目真练", weight=50, capability_dim="innovation", data_source="manual", sort_order=1),
        EvalIndicator(phase_id=phase_post.id, name="答辩竞展", weight=50, capability_dim="quality", data_source="manual", sort_order=2),
    ]
    db.add_all(indicators_post)

    await db.commit()

    # 重新查询以加载关系
    result = await db.execute(
        select(EvalTemplate)
        .where(EvalTemplate.id == template.id)
        .options(
            selectinload(EvalTemplate.phases)
            .selectinload(EvalPhase.indicators)
            .selectinload(EvalIndicator.scorer_configs)
        )
    )
    return result.scalar_one()


# ==================== 评价阶段 CRUD ====================
@router.post("/templates/{template_id}/phases")
async def create_phase(
    template_id: int,
    data: PhaseCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_teacher)
):
    """添加评价阶段"""
    # 检查模板存在
    result = await db.execute(select(EvalTemplate).where(EvalTemplate.id == template_id))
    template = result.scalar_one_or_none()
    if not template:
        raise HTTPException(status_code=404, detail="模板不存在")
    await _require_template_access(template, current_user, db)

    phase = EvalPhase(
        template_id=template_id,
        name=data.name,
        weight=data.weight,
        sort_order=data.sort_order
    )
    db.add(phase)
    await db.commit()
    await db.refresh(phase)
    return {"id": phase.id, "template_id": phase.template_id, "name": phase.name, "weight": phase.weight, "sort_order": phase.sort_order, "indicators": []}


@router.put("/phases/{phase_id}")
async def update_phase(
    phase_id: int,
    data: PhaseUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_teacher)
):
    """更新阶段"""
    result = await db.execute(
        select(EvalPhase)
        .where(EvalPhase.id == phase_id)
        .options(selectinload(EvalPhase.indicators).selectinload(EvalIndicator.scorer_configs))
    )
    phase = result.scalar_one_or_none()
    if not phase:
        raise HTTPException(status_code=404, detail="阶段不存在")
    template = await db.get(EvalTemplate, phase.template_id)
    if not template:
        raise HTTPException(status_code=404, detail="模板不存在")
    await _require_template_access(template, current_user, db)

    for field, value in data.model_dump(exclude_unset=True).items():
        setattr(phase, field, value)

    await db.commit()
    result = await db.execute(
        select(EvalPhase)
        .where(EvalPhase.id == phase_id)
        .options(selectinload(EvalPhase.indicators).selectinload(EvalIndicator.scorer_configs))
    )
    return result.scalar_one()


@router.delete("/phases/{phase_id}")
async def delete_phase(
    phase_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_teacher)
):
    """删除阶段及其所有关联数据"""
    result = await db.execute(select(EvalPhase).where(EvalPhase.id == phase_id))
    phase = result.scalar_one_or_none()
    if not phase:
        raise HTTPException(status_code=404, detail="阶段不存在")
    template = await db.get(EvalTemplate, phase.template_id)
    if not template:
        raise HTTPException(status_code=404, detail="模板不存在")
    await _require_template_access(template, current_user, db)

    # 手动删除关联记录
    indicator_ids_result = await db.execute(select(EvalIndicator.id).where(EvalIndicator.phase_id == phase_id))
    indicator_ids = [row[0] for row in indicator_ids_result]
    if indicator_ids:
        has_records = await db.execute(
            select(EvalRecord.id).where(EvalRecord.indicator_id.in_(indicator_ids)).limit(1)
        )
        if has_records.scalar():
            raise HTTPException(status_code=409, detail="该阶段已有评价记录，不能删除；可调整权重或停用方案")
        await db.execute(delete(EvalScorerConfig).where(EvalScorerConfig.indicator_id.in_(indicator_ids)))
        await db.execute(delete(EvalRecord).where(EvalRecord.indicator_id.in_(indicator_ids)))
        await db.execute(delete(EvalIndicator).where(EvalIndicator.id.in_(indicator_ids)))

    await db.delete(phase)
    await db.commit()
    return {"message": "删除成功"}


@router.get("/templates/{template_id}/weight-validation", response_model=WeightValidation)
async def check_template_weights(
    template_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """校验模板权重"""
    template = await db.get(EvalTemplate, template_id)
    if not template:
        raise HTTPException(status_code=404, detail="模板不存在")
    await _require_template_access(template, current_user, db)
    return await validate_phase_weights(db, template_id)


# ==================== 评价指标 CRUD ====================
@router.post("/phases/{phase_id}/indicators")
async def create_indicator(
    phase_id: int,
    data: IndicatorCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_teacher)
):
    """添加评价指标"""
    result = await db.execute(select(EvalPhase).where(EvalPhase.id == phase_id))
    phase = result.scalar_one_or_none()
    if not phase:
        raise HTTPException(status_code=404, detail="阶段不存在")
    template = await db.get(EvalTemplate, phase.template_id)
    if not template:
        raise HTTPException(status_code=404, detail="模板不存在")
    await _require_template_access(template, current_user, db)

    indicator = EvalIndicator(
        phase_id=phase_id,
        name=data.name,
        weight=data.weight,
        max_score=data.max_score,
        score_type=data.score_type,
        capability_dim=data.capability_dim,
        data_source=data.data_source,
        auto_collect=data.auto_collect,
        sort_order=data.sort_order
    )
    db.add(indicator)
    await db.flush()

    # 添加评分主体配置
    if data.scorer_configs:
        for sc in data.scorer_configs:
            scorer = EvalScorerConfig(
                indicator_id=indicator.id,
                scorer_role=sc.scorer_role,
                weight=sc.weight
            )
            db.add(scorer)

    await db.commit()
    await db.refresh(indicator)

    # 重新查询加载关系
    result = await db.execute(
        select(EvalIndicator)
        .where(EvalIndicator.id == indicator.id)
        .options(selectinload(EvalIndicator.scorer_configs))
    )
    return result.scalar_one()


@router.put("/indicators/{indicator_id}")
async def update_indicator(
    indicator_id: int,
    data: IndicatorUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_teacher)
):
    """更新指标"""
    result = await db.execute(
        select(EvalIndicator)
        .where(EvalIndicator.id == indicator_id)
        .options(selectinload(EvalIndicator.scorer_configs))
    )
    indicator = result.scalar_one_or_none()
    if not indicator:
        raise HTTPException(status_code=404, detail="指标不存在")
    phase = await db.get(EvalPhase, indicator.phase_id)
    template = await db.get(EvalTemplate, phase.template_id) if phase else None
    if not template:
        raise HTTPException(status_code=404, detail="模板不存在")
    await _require_template_access(template, current_user, db)

    for field, value in data.model_dump(exclude_unset=True).items():
        setattr(indicator, field, value)

    await db.commit()
    await db.refresh(indicator)

    result = await db.execute(
        select(EvalIndicator)
        .where(EvalIndicator.id == indicator_id)
        .options(selectinload(EvalIndicator.scorer_configs))
    )
    return result.scalar_one()


@router.delete("/indicators/{indicator_id}")
async def delete_indicator(
    indicator_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_teacher)
):
    """删除指标及其关联数据"""
    result = await db.execute(select(EvalIndicator).where(EvalIndicator.id == indicator_id))
    indicator = result.scalar_one_or_none()
    if not indicator:
        raise HTTPException(status_code=404, detail="指标不存在")
    phase = await db.get(EvalPhase, indicator.phase_id)
    template = await db.get(EvalTemplate, phase.template_id) if phase else None
    if not template:
        raise HTTPException(status_code=404, detail="模板不存在")
    await _require_template_access(template, current_user, db)
    has_records = await db.execute(
        select(EvalRecord.id).where(EvalRecord.indicator_id == indicator_id).limit(1)
    )
    if has_records.scalar():
        raise HTTPException(status_code=409, detail="该指标已有评价记录，不能删除；可调整权重")

    # 手动删除关联记录
    await db.execute(delete(EvalScorerConfig).where(EvalScorerConfig.indicator_id == indicator_id))
    await db.execute(delete(EvalRecord).where(EvalRecord.indicator_id == indicator_id))

    await db.delete(indicator)
    await db.commit()
    return {"message": "删除成功"}


@router.post("/phases/{phase_id}/indicators/weight-validation", response_model=WeightValidation)
async def check_indicator_weights(
    phase_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """校验阶段内指标权重"""
    phase = await db.get(EvalPhase, phase_id)
    if not phase:
        raise HTTPException(status_code=404, detail="阶段不存在")
    template = await db.get(EvalTemplate, phase.template_id)
    if not template:
        raise HTTPException(status_code=404, detail="模板不存在")
    await _require_template_access(template, current_user, db)
    return await validate_indicator_weights(db, phase_id)


# ==================== 评分主体配置 ====================
@router.post("/indicators/{indicator_id}/scorers", response_model=ScorerConfigResponse)
async def add_scorer_config(
    indicator_id: int,
    data: ScorerConfigCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_teacher)
):
    """添加评分主体配置"""
    result = await db.execute(select(EvalIndicator).where(EvalIndicator.id == indicator_id))
    indicator = result.scalar_one_or_none()
    if not indicator:
        raise HTTPException(status_code=404, detail="指标不存在")
    phase = await db.get(EvalPhase, indicator.phase_id)
    template = await db.get(EvalTemplate, phase.template_id) if phase else None
    if not template:
        raise HTTPException(status_code=404, detail="模板不存在")
    await _require_template_access(template, current_user, db)

    scorer = EvalScorerConfig(
        indicator_id=indicator_id,
        scorer_role=data.scorer_role,
        weight=data.weight
    )
    db.add(scorer)
    await db.commit()
    await db.refresh(scorer)
    return scorer


@router.delete("/scorers/{scorer_id}")
async def delete_scorer_config(
    scorer_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_teacher)
):
    """删除评分主体配置"""
    result = await db.execute(select(EvalScorerConfig).where(EvalScorerConfig.id == scorer_id))
    scorer = result.scalar_one_or_none()
    if not scorer:
        raise HTTPException(status_code=404, detail="评分主体配置不存在")
    indicator = await db.get(EvalIndicator, scorer.indicator_id)
    phase = await db.get(EvalPhase, indicator.phase_id) if indicator else None
    template = await db.get(EvalTemplate, phase.template_id) if phase else None
    if not template:
        raise HTTPException(status_code=404, detail="模板不存在")
    await _require_template_access(template, current_user, db)

    await db.delete(scorer)
    await db.commit()
    return {"message": "删除成功"}


# ==================== 评价记录 ====================
@router.post("/records", response_model=RecordResponse)
async def create_record(
    data: RecordCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_teacher)
):
    """单条录入评价记录"""
    template = await db.get(EvalTemplate, data.template_id)
    if not template:
        raise HTTPException(status_code=404, detail="模板不存在")
    await _require_template_access(template, current_user, db)
    await _require_record_target(template, data.student_id, current_user, db)
    indicator = await db.get(EvalIndicator, data.indicator_id)
    phase = await db.get(EvalPhase, indicator.phase_id) if indicator else None
    if not phase or phase.template_id != template.id:
        raise HTTPException(status_code=400, detail="指标不属于该评价方案")
    data.score = _validate_indicator_score(data.score, indicator)

    record = EvalRecord(
        student_id=data.student_id,
        indicator_id=data.indicator_id,
        template_id=data.template_id,
        snapshot_id=await _active_snapshot_id(template),
        score=data.score,
        scorer_id=current_user.id,
        scorer_role=data.scorer_role,
        evidence_type=data.evidence_type,
        evidence_id=data.evidence_id,
        remark=data.remark
    )
    db.add(record)
    await db.commit()
    await db.refresh(record)

    # 填充关联信息
    response = RecordResponse.model_validate(record)
    student = await db.get(User, record.student_id)
    if student:
        response.student_name = student.name or student.username
    indicator = await db.get(EvalIndicator, record.indicator_id)
    if indicator:
        response.indicator_name = indicator.name
        phase = await db.get(EvalPhase, indicator.phase_id)
        if phase:
            response.phase_name = phase.name

    return response


@router.post("/records/batch")
async def batch_create_records(
    data: RecordBatchCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_teacher)
):
    """批量录入评价记录"""
    template = await db.get(EvalTemplate, data.template_id)
    if not template:
        raise HTTPException(status_code=404, detail="模板不存在")
    await _require_template_access(template, current_user, db)
    indicator = await db.get(EvalIndicator, data.indicator_id)
    phase = await db.get(EvalPhase, indicator.phase_id) if indicator else None
    if not phase or phase.template_id != template.id:
        raise HTTPException(status_code=400, detail="指标不属于该评价方案")

    records = []
    for r in data.records:
        await _require_record_target(template, r.get("student_id"), current_user, db)
        score = _validate_indicator_score(r.get("score"), indicator)
        record = EvalRecord(
            student_id=r.get("student_id"),
            indicator_id=data.indicator_id,
            template_id=data.template_id,
            snapshot_id=await _active_snapshot_id(template),
            score=score,
            scorer_id=current_user.id,
            scorer_role="teacher",
            evidence_type="manual",
            remark=r.get("remark")
        )
        db.add(record)
        records.append(record)

    await db.commit()
    return {"message": f"成功录入 {len(records)} 条记录", "count": len(records)}


@router.get("/records", response_model=List[RecordResponse])
async def list_records(
    template_id: Optional[int] = None,
    student_id: Optional[int] = None,
    indicator_id: Optional[int] = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """查询评价记录"""
    if template_id:
        template = await db.get(EvalTemplate, template_id)
        if not template:
            raise HTTPException(status_code=404, detail="模板不存在")
        await _require_template_access(template, current_user, db)
        query = select(EvalRecord).where(EvalRecord.template_id == template_id)
    else:
        query = select(EvalRecord)

    if current_user.role == "student":
        if student_id is not None and student_id != current_user.id:
            raise HTTPException(status_code=403, detail="只能查询自己的评价记录")
        query = query.where(EvalRecord.student_id == current_user.id)
    elif current_user.role == "teacher":
        if student_id is not None:
            await require_student_access(student_id, current_user, db)
            query = query.where(EvalRecord.student_id == student_id)
        else:
            managed_class_ids = select(Class.id).where(Class.teacher_id == current_user.id)
            query = query.join(User, EvalRecord.student_id == User.id).where(
                User.class_id.in_(managed_class_ids)
            )
    if indicator_id:
        query = query.where(EvalRecord.indicator_id == indicator_id)
    query = query.order_by(EvalRecord.created_at.desc())

    result = await db.execute(query)
    records = result.scalars().all()

    out = []
    for record in records:
        resp = RecordResponse.model_validate(record)
        student = await db.get(User, record.student_id)
        if student:
            resp.student_name = student.name or student.username
        indicator = await db.get(EvalIndicator, record.indicator_id)
        if indicator:
            resp.indicator_name = indicator.name
            phase = await db.get(EvalPhase, indicator.phase_id)
            if phase:
                resp.phase_name = phase.name
        out.append(resp)

    return out


# ==================== 学生自评/互评 ====================
@router.post("/records/self-eval")
async def student_self_eval(
    data: dict,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """学生自评 — 学生给自己打分"""
    if current_user.role != "student":
        raise HTTPException(status_code=403, detail="仅学生可使用自评功能")

    indicator_id = data.get("indicator_id")
    template_id = data.get("template_id")
    score = data.get("score")
    remark = data.get("remark", "")

    if not indicator_id or not template_id or score is None:
        raise HTTPException(status_code=400, detail="请提供 indicator_id、template_id 和 score")

    template = await db.get(EvalTemplate, template_id)
    if not template:
        raise HTTPException(status_code=404, detail="模板不存在")
    await _require_template_access(template, current_user, db)

    # 验证指标存在且配置了 self 评分主体
    result = await db.execute(
        select(EvalIndicator)
        .where(EvalIndicator.id == indicator_id)
        .options(selectinload(EvalIndicator.scorer_configs))
    )
    indicator = result.scalar_one_or_none()
    if not indicator:
        raise HTTPException(status_code=404, detail="指标不存在")
    phase = await db.get(EvalPhase, indicator.phase_id)
    if not phase or phase.template_id != template_id:
        raise HTTPException(status_code=400, detail="指标不属于该评价方案")
    score = _validate_indicator_score(score, indicator)

    has_self = any(
        sc.scorer_role == "self"
        for sc in (indicator.scorer_configs or [])
    )
    if not has_self:
        raise HTTPException(status_code=400, detail="该指标未配置学生自评")

    # 防止重复自评：检查是否已经给该指标自评过
    snapshot_id = await _active_snapshot_id(template)
    existing_result = await db.execute(
        select(EvalRecord).where(
            EvalRecord.student_id == current_user.id,
            EvalRecord.indicator_id == indicator_id,
            EvalRecord.template_id == template_id,
            EvalRecord.snapshot_id == snapshot_id,
            EvalRecord.scorer_role == "self"
        ).limit(1)
    )
    existing_self = existing_result.scalar_one_or_none()
    if existing_self:
        # 更新已有记录
        existing_self.score = score
        existing_self.remark = remark
        await db.commit()
        return {"message": "自评已更新", "record_id": existing_self.id}

    record = EvalRecord(
        student_id=current_user.id,
        indicator_id=indicator_id,
        template_id=template_id,
        snapshot_id=await _active_snapshot_id(template),
        score=score,
        scorer_id=current_user.id,
        scorer_role="self",
        evidence_type="self_eval",
        remark=remark
    )
    db.add(record)
    await db.commit()
    await db.refresh(record)
    return {"message": "自评提交成功", "record_id": record.id}


@router.post("/records/peer-eval")
async def student_peer_eval(
    data: dict,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """学生互评 — 学生给同班同学打分"""
    if current_user.role != "student":
        raise HTTPException(status_code=403, detail="仅学生可使用互评功能")

    indicator_id = data.get("indicator_id")
    template_id = data.get("template_id")
    target_student_id = data.get("student_id")
    score = data.get("score")
    remark = data.get("remark", "")

    if not indicator_id or not template_id or not target_student_id or score is None:
        raise HTTPException(status_code=400, detail="请提供完整参数")

    template = await db.get(EvalTemplate, template_id)
    if not template:
        raise HTTPException(status_code=404, detail="模板不存在")
    await _require_template_access(template, current_user, db)

    # 不能给自己互评
    if target_student_id == current_user.id:
        raise HTTPException(status_code=400, detail="互评不能给自己打分，请使用自评功能")

    # 验证指标配置了 peer 评分主体
    result = await db.execute(
        select(EvalIndicator)
        .where(EvalIndicator.id == indicator_id)
        .options(selectinload(EvalIndicator.scorer_configs))
    )
    indicator = result.scalar_one_or_none()
    if not indicator:
        raise HTTPException(status_code=404, detail="指标不存在")
    phase = await db.get(EvalPhase, indicator.phase_id)
    if not phase or phase.template_id != template_id:
        raise HTTPException(status_code=400, detail="指标不属于该评价方案")
    score = _validate_indicator_score(score, indicator)

    has_peer = any(
        sc.scorer_role == "peer"
        for sc in (indicator.scorer_configs or [])
    )
    if not has_peer:
        raise HTTPException(status_code=400, detail="该指标未配置学生互评")

    # 验证被评学生与当前用户同班
    target = await db.get(User, target_student_id)
    if not target or target.role != "student":
        raise HTTPException(status_code=404, detail="目标学生不存在")
    if target.class_id != current_user.class_id:
        raise HTTPException(status_code=403, detail="只能评价同班同学")

    # 防止重复互评：检查是否已经给该同学该指标打过分
    snapshot_id = await _active_snapshot_id(template)
    existing_result = await db.execute(
        select(EvalRecord).where(
            EvalRecord.student_id == target_student_id,
            EvalRecord.indicator_id == indicator_id,
            EvalRecord.template_id == template_id,
            EvalRecord.snapshot_id == snapshot_id,
            EvalRecord.scorer_id == current_user.id,
            EvalRecord.scorer_role == "peer"
        ).limit(1)
    )
    existing_peer = existing_result.scalar_one_or_none()
    if existing_peer:
        # 更新已有记录而非重复创建
        existing_peer.score = score
        existing_peer.remark = remark
        await db.commit()
        return {"message": "互评已更新", "record_id": existing_peer.id}

    record = EvalRecord(
        student_id=target_student_id,
        indicator_id=indicator_id,
        template_id=template_id,
        snapshot_id=await _active_snapshot_id(template),
        score=score,
        scorer_id=current_user.id,
        scorer_role="peer",
        evidence_type="peer_eval",
        remark=remark
    )
    db.add(record)
    await db.commit()
    await db.refresh(record)
    return {"message": "互评提交成功", "record_id": record.id}


@router.get("/indicators/{indicator_id}/students")
async def get_indicator_students(
    indicator_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """获取指标对应班级的所有学生及其评分记录"""
    # 使用 selectinload 加载关联关系（async 下 lazy loading 会报错）
    result = await db.execute(
        select(EvalIndicator)
        .where(EvalIndicator.id == indicator_id)
        .options(selectinload(EvalIndicator.scorer_configs))
    )
    indicator = result.scalar_one_or_none()
    if not indicator:
        raise HTTPException(status_code=404, detail="指标不存在")

    # 获取阶段和模板
    phase = await db.get(EvalPhase, indicator.phase_id)
    if not phase:
        raise HTTPException(status_code=404, detail="阶段不存在")
    template = await db.get(EvalTemplate, phase.template_id)
    if not template:
        raise HTTPException(status_code=404, detail="模板不存在")
    await _require_template_access(template, current_user, db)

    # 获取目标学生
    student_query = select(User).where(User.role == "student")
    if current_user.role == "student":
        student_query = student_query.where(User.id == current_user.id)
    elif template.class_id:
        student_query = student_query.where(User.class_id == template.class_id)
    elif current_user.role == "teacher":
        managed_class_ids = select(Class.id).where(Class.teacher_id == current_user.id)
        student_query = student_query.where(User.class_id.in_(managed_class_ids))
    students_result = await db.execute(student_query.order_by(User.id))
    students = students_result.scalars().all()

    # 获取每个学生的最新评分记录
    result = []
    for student in students:
        record_result = await db.execute(
            select(EvalRecord)
            .where(
                EvalRecord.student_id == student.id,
                EvalRecord.indicator_id == indicator_id,
                EvalRecord.template_id == template.id
            )
            .order_by(EvalRecord.created_at.desc())
            .limit(1)
        )
        latest_record = record_result.scalar_one_or_none()
        result.append({
            "student_id": student.id,
            "student_name": student.name or student.username,
            "username": student.username,
            "class_id": student.class_id,
            "latest_score": latest_record.score if latest_record else None,
            "latest_scorer_role": latest_record.scorer_role if latest_record else None,
            "latest_remark": latest_record.remark if latest_record else None,
            "latest_record_id": latest_record.id if latest_record else None,
        })

    return {
        "indicator_id": indicator_id,
        "indicator_name": indicator.name,
        "template_id": template.id,
        "template_name": template.name,
        "scorer_configs": [
            {"scorer_role": sc.scorer_role, "weight": sc.weight}
            for sc in (indicator.scorer_configs or [])
        ],
        "students": result
    }


# ==================== 自动采集 ====================
@router.post("/records/auto-collect/{template_id}")
async def auto_collect(
    template_id: int,
    class_id: Optional[int] = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_teacher)
):
    """触发自动采集（从提交/AI评分/出勤拉取数据）"""
    # 获取模板及所有自动采集指标（含评分主体配置）
    result = await db.execute(
        select(EvalTemplate)
        .where(EvalTemplate.id == template_id)
        .options(
            selectinload(EvalTemplate.phases)
            .selectinload(EvalPhase.indicators)
            .selectinload(EvalIndicator.scorer_configs)
        )
    )
    template = result.scalar_one_or_none()
    if not template:
        raise HTTPException(status_code=404, detail="模板不存在")
    await _require_template_access(template, current_user, db)
    if class_id is not None:
        await require_class_access(class_id, current_user, db)

    # 获取目标学生
    student_query = select(User).where(User.role == "student")
    if class_id:
        student_query = student_query.where(User.class_id == class_id)
    elif template.class_id:
        student_query = student_query.where(User.class_id == template.class_id)
    elif current_user.role == "teacher":
        managed_class_ids = select(Class.id).where(Class.teacher_id == current_user.id)
        student_query = student_query.where(User.class_id.in_(managed_class_ids))
    students_result = await db.execute(student_query)
    students = students_result.scalars().all()

    collected_count = 0

    snapshot_id = await _active_snapshot_id(template)
    for student in students:
        for phase in template.phases:
            for indicator in phase.indicators:
                if not indicator.auto_collect:
                    continue

                # 如果已有该指标的记录则更新（覆盖旧数据）
                existing = await db.execute(
                    select(EvalRecord).where(
                        EvalRecord.student_id == student.id,
                        EvalRecord.indicator_id == indicator.id,
                        EvalRecord.template_id == template_id,
                        EvalRecord.snapshot_id == snapshot_id
                    ).order_by(EvalRecord.created_at.desc()).limit(1)
                )
                existing_record = existing.scalar_one_or_none()

                score = None
                evidence_type = None
                evidence_id = None

                if indicator.data_source == "submission":
                    # 从提交记录采集：计算该学生在所有任务的平均完成分
                    sub_result = await db.execute(
                        select(func.avg(Submission.final_score))
                        .where(Submission.user_id == student.id, Submission.final_score.isnot(None))
                    )
                    avg_score = sub_result.scalar()
                    if avg_score is not None:
                        score = round(avg_score, 1)
                        evidence_type = "submission"

                elif indicator.data_source == "ai_score":
                    # 从 AI 评分采集
                    score_result = await db.execute(
                        select(func.avg(Score.ai_total_score))
                        .where(Score.user_id == student.id, Score.ai_total_score.isnot(None))
                    )
                    avg_score = score_result.scalar()
                    if avg_score is not None:
                        score = round(avg_score, 1)
                        evidence_type = "ai_score"

                elif indicator.data_source == "attendance":
                    # 从登录考勤采集（统计学生登录系统的天数）
                    login_result = await db.execute(
                        select(func.count(func.distinct(LoginRecord.login_date)))
                        .where(LoginRecord.user_id == student.id)
                    )
                    login_days = login_result.scalar() or 0
                    # 出勤分 = min(100, 登录天数 × 5)
                    score = min(100.0, login_days * 5.0)
                    evidence_type = "attendance"

                elif indicator.data_source == "task_score":
                    # 从教学任务综合分采集 (Score.final_score = AI*权重 + 教师*权重)
                    task_score_result = await db.execute(
                        select(func.avg(Score.final_score))
                        .where(Score.user_id == student.id, Score.final_score.isnot(None))
                    )
                    avg_score = task_score_result.scalar()
                    if avg_score is not None:
                        score = round(avg_score, 1)
                        evidence_type = "task_score"

                if score is not None:
                    # 根据数据源和评分主体配置确定 scorer_role
                    scorer_role = "system"
                    data_source_role_map = {
                        "ai_score": "ai",
                        "submission": "teacher",
                        "attendance": "teacher",
                        "task_score": "teacher",
                    }
                    candidate_role = data_source_role_map.get(indicator.data_source)
                    if candidate_role and any(
                        sc.scorer_role == candidate_role
                        for sc in (indicator.scorer_configs or [])
                    ):
                        scorer_role = candidate_role

                    if existing_record:
                        # 更新已有记录
                        existing_record.score = score
                        existing_record.evidence_type = evidence_type
                        existing_record.scorer_role = scorer_role
                    else:
                        # 创建新记录
                        record = EvalRecord(
                            student_id=student.id,
                            indicator_id=indicator.id,
                            template_id=template_id,
                            snapshot_id=await _active_snapshot_id(template),
                            score=score,
                            scorer_role=scorer_role,
                            evidence_type=evidence_type,
                            evidence_id=evidence_id
                        )
                        db.add(record)
                    collected_count += 1

    await db.commit()
    return {"message": f"自动采集完成，共采集 {collected_count} 条记录", "count": collected_count}


# ==================== 计算引擎 ====================
async def calculate_student_score(
    db: AsyncSession,
    student_id: int,
    template_id: int,
    snapshot_id: Optional[int] = None,
) -> dict:
    """按学生最近使用的评价版本计算总分及各维度得分"""
    result = await db.execute(select(EvalTemplate).where(EvalTemplate.id == template_id))
    template = result.scalar_one_or_none()
    if not template:
        return None

    if snapshot_id is None:
        latest = await db.execute(
            select(EvalRecord.snapshot_id)
            .where(EvalRecord.student_id == student_id, EvalRecord.template_id == template_id)
            .order_by(EvalRecord.created_at.desc(), EvalRecord.id.desc())
            .limit(1)
        )
        snapshot_id = latest.scalar()
        if snapshot_id is None:
            snapshot_id = template.active_snapshot_id

    structure = await _calculation_structure(db, template, snapshot_id)
    phases = [
        SimpleNamespace(
            id=phase["id"],
            name=phase["name"],
            weight=phase["weight"],
            indicators=[
                SimpleNamespace(
                    **{key: value for key, value in indicator.items() if key != "scorer_configs"},
                    scorer_configs=[
                        SimpleNamespace(**config) for config in indicator["scorer_configs"]
                    ],
                )
                for indicator in phase["indicators"]
            ],
        )
        for phase in structure
    ]

    phase_scores = []
    dim_scores_map = {
        "knowledge": [], "skill": [], "quality": [], "innovation": []
    }
    total_score = 0

    for phase in phases:
        phase_total = 0
        phase_weight_sum = 0
        indicator_details = []

        for indicator in phase.indicators:
            # 获取该指标的所有评价记录
            records_result = await db.execute(
                select(EvalRecord).where(
                    EvalRecord.student_id == student_id,
                    EvalRecord.indicator_id == indicator.id,
                    EvalRecord.template_id == template_id,
                    EvalRecord.snapshot_id == snapshot_id
                )
            )
            records = records_result.scalars().all()

            if records:
                # 按 scorer_role 分组取平均
                role_avgs = {}
                for r in records:
                    role = r.scorer_role or "teacher"
                    if role not in role_avgs:
                        role_avgs[role] = []
                    role_avgs[role].append(r.score or 0)
                for role in role_avgs:
                    role_avgs[role] = sum(role_avgs[role]) / len(role_avgs[role])

                if indicator.scorer_configs:
                    # 有评分主体配置：按配置权重加权
                    weighted_sum = 0
                    weight_total = 0
                    for sc in indicator.scorer_configs:
                        if sc.scorer_role in role_avgs:
                            weighted_sum += role_avgs[sc.scorer_role] * sc.weight
                            weight_total += sc.weight
                    indicator_score = weighted_sum / weight_total if weight_total > 0 else 0
                else:
                    # 无主体配置：按角色等权平均
                    indicator_score = sum(role_avgs.values()) / len(role_avgs)
            else:
                indicator_score = 0

            # 标准化到满分
            normalized = (indicator_score / indicator.max_score * 100) if indicator.max_score > 0 else 0
            phase_total += normalized * (indicator.weight / 100)
            phase_weight_sum += indicator.weight

            indicator_details.append({
                "id": indicator.id,
                "name": indicator.name,
                "score": round(indicator_score, 1),
                "max_score": indicator.max_score,
                "weight": indicator.weight,
                "normalized_score": round(normalized, 1)
            })

            # 按能力维度汇总
            dim_scores_map[indicator.capability_dim].append(normalized)

        # 指标权重合计不等于 100 时按实际合计归一，
        # 否则一个只配了 80% 权重的阶段，学生拿满也只有 80 分
        phase_score = (phase_total / phase_weight_sum * 100) if phase_weight_sum > 0 else 0
        weighted_phase = phase_score * (phase.weight / 100)
        total_score += weighted_phase

        phase_scores.append(PhaseScoreItem(
            phase_id=phase.id,
            phase_name=phase.name,
            phase_weight=phase.weight,
            score=round(phase_score, 1),
            weighted_score=round(weighted_phase, 1),
            indicators=indicator_details
        ))

    # 计算四维能力分
    dim_labels = {
        "knowledge": "知识基础", "skill": "工法能力",
        "quality": "职业素养", "innovation": "创新贡献"
    }
    dim_score_items = []
    for dim, scores in dim_scores_map.items():
        avg = sum(scores) / len(scores) if scores else 0
        dim_score_items.append(DimScoreItem(
            dimension=dim,
            dim_label=dim_labels[dim],
            score=round(avg, 1),
            count=len(scores)
        ))

    version = None
    if snapshot_id:
        snapshot = await db.get(EvalTemplateSnapshot, snapshot_id)
        version = snapshot.version if snapshot else None
    return {
        "total_score": round(total_score, 1),
        "snapshot_id": snapshot_id,
        "version": version,
        "phase_scores": phase_scores,
        "dim_scores": dim_score_items
    }


# ==================== 看板 API ====================
@router.get("/dashboard/student/{student_id}")
async def get_student_dashboard(
    student_id: int,
    template_id: Optional[int] = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """学生个人看板数据"""
    await require_student_access(student_id, current_user, db)

    # 成绩可见性检查
    from app.api.auth import _system_settings
    if current_user.role == "student" and not _system_settings.get("student_view_grades", True):
        raise HTTPException(status_code=403, detail="成绩暂未开放查看")

    # 获取活跃模板
    if not template_id:
        student = await db.get(User, student_id)
        if not student:
            raise HTTPException(status_code=404, detail="学生不存在")

        result = await db.execute(
            select(EvalTemplate).where(
                EvalTemplate.is_active == True,
                (EvalTemplate.class_id == student.class_id) | (EvalTemplate.class_id.is_(None))
            ).order_by(EvalTemplate.class_id.desc()).limit(1)
        )
        template = result.scalar_one_or_none()
        if not template:
            raise HTTPException(status_code=404, detail="没有激活的评价方案")
        template_id = template.id
    else:
        template = await db.get(EvalTemplate, template_id)
        if not template:
            raise HTTPException(status_code=404, detail="模板不存在")

    await _require_template_access(template, current_user, db)
    calc_result = await calculate_student_score(db, student_id, template_id)
    if not calc_result:
        raise HTTPException(status_code=404, detail="计算失败")

    student = await db.get(User, student_id)

    # 保存快照（同一天同一学生同一模板只保留一条，更新而非重复创建）
    today_start = datetime.utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    existing_snapshot = await db.execute(
        select(EvalSnapshot).where(
            EvalSnapshot.student_id == student_id,
            EvalSnapshot.template_id == template_id,
            EvalSnapshot.snapshot_id == calc_result["snapshot_id"],
            EvalSnapshot.snapshot_date >= today_start
        ).limit(1)
    )
    snapshot = existing_snapshot.scalar_one_or_none()
    if snapshot:
        snapshot.total_score = calc_result["total_score"]
        snapshot.phase_scores = json.dumps({p.phase_name: p.score for p in calc_result["phase_scores"]})
        snapshot.dim_scores = json.dumps({d.dimension: d.score for d in calc_result["dim_scores"]})
    else:
        snapshot = EvalSnapshot(
            student_id=student_id,
            template_id=template_id,
            snapshot_id=calc_result["snapshot_id"],
            total_score=calc_result["total_score"],
            phase_scores=json.dumps({p.phase_name: p.score for p in calc_result["phase_scores"]}),
            dim_scores=json.dumps({d.dimension: d.score for d in calc_result["dim_scores"]})
        )
        db.add(snapshot)
    await db.commit()

    return StudentDashboard(
        student_id=student_id,
        student_name=student.name or student.username,
        template_id=template_id,
        template_name=template.name,
        total_score=calc_result["total_score"],
        snapshot_id=calc_result["snapshot_id"],
        version=calc_result["version"],
        phase_scores=calc_result["phase_scores"],
        dim_scores=calc_result["dim_scores"],
        snapshot_date=snapshot.snapshot_date
    )


@router.get("/dashboard/student/{student_id}/radar")
async def get_student_radar(
    student_id: int,
    template_id: Optional[int] = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """四维雷达图数据"""
    await require_student_access(student_id, current_user, db)

    from app.api.auth import _system_settings
    if current_user.role == "student" and not _system_settings.get("student_view_grades", True):
        raise HTTPException(status_code=403, detail="成绩暂未开放查看")

    if not template_id:
        student = await db.get(User, student_id)
        result = await db.execute(
            select(EvalTemplate).where(
                EvalTemplate.is_active == True,
                (EvalTemplate.class_id == student.class_id) | (EvalTemplate.class_id.is_(None))
            ).order_by(EvalTemplate.class_id.desc()).limit(1)
        )
        template = result.scalar_one_or_none()
        if not template:
            raise HTTPException(status_code=404, detail="没有激活的评价方案")
        template_id = template.id

    template = await db.get(EvalTemplate, template_id)
    if not template:
        raise HTTPException(status_code=404, detail="模板不存在")
    await _require_template_access(template, current_user, db)
    calc_result = await calculate_student_score(db, student_id, template_id)
    if not calc_result:
        raise HTTPException(status_code=404, detail="计算失败")

    return calc_result["dim_scores"]


@router.get("/dashboard/student/{student_id}/trend")
async def get_student_trend(
    student_id: int,
    template_id: Optional[int] = None,
    limit: int = Query(default=20, le=100),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """成长趋势数据"""
    await require_student_access(student_id, current_user, db)

    from app.api.auth import _system_settings
    if current_user.role == "student" and not _system_settings.get("student_view_grades", True):
        raise HTTPException(status_code=403, detail="成绩暂未开放查看")

    if not template_id:
        student = await db.get(User, student_id)
        result = await db.execute(
            select(EvalTemplate).where(
                EvalTemplate.is_active == True,
                (EvalTemplate.class_id == student.class_id) | (EvalTemplate.class_id.is_(None))
            ).order_by(EvalTemplate.class_id.desc()).limit(1)
        )
        template = result.scalar_one_or_none()
        if not template:
            raise HTTPException(status_code=404, detail="没有激活的评价方案")
        template_id = template.id

    template = await db.get(EvalTemplate, template_id)
    if not template:
        raise HTTPException(status_code=404, detail="模板不存在")
    await _require_template_access(template, current_user, db)
    result = await db.execute(
        select(EvalSnapshot)
        .where(EvalSnapshot.student_id == student_id, EvalSnapshot.template_id == template_id)
        .order_by(EvalSnapshot.snapshot_date.asc())
        .limit(limit)
    )
    snapshots = result.scalars().all()

    points = []
    for s in snapshots:
        points.append(TrendPoint(
            date=s.snapshot_date.strftime("%Y-%m-%d") if s.snapshot_date else "",
            total_score=s.total_score or 0,
            phase_scores=json.loads(s.phase_scores) if s.phase_scores else {},
            dim_scores=json.loads(s.dim_scores) if s.dim_scores else {}
        ))

    return StudentTrend(student_id=student_id, points=points)


@router.get("/dashboard/class/{class_id}")
async def get_class_dashboard(
    class_id: int,
    template_id: Optional[int] = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_teacher)
):
    """班级看板数据"""
    # 获取班级信息
    class_obj = await db.get(Class, class_id)
    if not class_obj:
        raise HTTPException(status_code=404, detail="班级不存在")
    await require_class_access(class_id, current_user, db)

    # 获取活跃模板
    if not template_id:
        result = await db.execute(
            select(EvalTemplate).where(
                EvalTemplate.is_active == True,
                (EvalTemplate.class_id == class_id) | (EvalTemplate.class_id.is_(None))
            ).order_by(EvalTemplate.class_id.desc()).limit(1)
        )
        template = result.scalar_one_or_none()
        if not template:
            raise HTTPException(status_code=404, detail="没有激活的评价方案")
        template_id = template.id
    else:
        template = await db.get(EvalTemplate, template_id)
        if not template:
            raise HTTPException(status_code=404, detail="模板不存在")

    await _require_template_access(template, current_user, db)
    if template.class_id is not None and template.class_id != class_id:
        raise HTTPException(status_code=403, detail="评价方案不属于该班级")

    # 获取班级学生
    students_result = await db.execute(
        select(User).where(User.class_id == class_id, User.role == "student")
    )
    students = students_result.scalars().all()

    # 计算每个学生的总分
    student_scores = []
    for student in students:
        calc = await calculate_student_score(db, student.id, template_id)
        if calc:
            student_scores.append({
                "student_id": student.id,
                "student_name": student.name or student.username,
                "total_score": calc["total_score"],
                "dim_scores": calc["dim_scores"]
            })

    # 分布统计
    score_ranges = [
        {"range": "90-100", "count": 0},
        {"range": "80-89", "count": 0},
        {"range": "70-79", "count": 0},
        {"range": "60-69", "count": 0},
        {"range": "0-59", "count": 0},
    ]
    for s in student_scores:
        score = s["total_score"]
        if score >= 90:
            score_ranges[0]["count"] += 1
        elif score >= 80:
            score_ranges[1]["count"] += 1
        elif score >= 70:
            score_ranges[2]["count"] += 1
        elif score >= 60:
            score_ranges[3]["count"] += 1
        else:
            score_ranges[4]["count"] += 1

    total = len(student_scores)
    avg_score = sum(s["total_score"] for s in student_scores) / total if total > 0 else 0
    pass_count = sum(1 for s in student_scores if s["total_score"] >= 60)
    excellent_count = sum(1 for s in student_scores if s["total_score"] >= 90)

    distribution = ClassDistribution(
        score_ranges=score_ranges,
        total_students=total,
        average_score=round(avg_score, 1),
        pass_rate=round(pass_count / total * 100, 1) if total > 0 else 0,
        excellent_rate=round(excellent_count / total * 100, 1) if total > 0 else 0
    )

    # 排行榜
    sorted_students = sorted(student_scores, key=lambda x: x["total_score"], reverse=True)
    ranking = []
    for i, s in enumerate(sorted_students):
        ranking.append(ClassRankingItem(
            rank=i + 1,
            student_id=s["student_id"],
            student_name=s["student_name"],
            total_score=s["total_score"]
        ))

    # 共性短板
    dim_totals = {"knowledge": [], "skill": [], "quality": [], "innovation": []}
    dim_labels = {
        "knowledge": "知识基础", "skill": "工法能力",
        "quality": "职业素养", "innovation": "创新贡献"
    }
    for s in student_scores:
        for d in s["dim_scores"]:
            dim_totals[d.dimension].append(d.score)

    weak_dims = []
    for dim, scores in dim_totals.items():
        avg = sum(scores) / len(scores) if scores else 0
        weak_dims.append({"dimension": dim, "label": dim_labels[dim], "avg_score": round(avg, 1)})
    weak_dims.sort(key=lambda x: x["avg_score"])

    return ClassDashboard(
        class_id=class_id,
        class_name=class_obj.name,
        template_id=template_id,
        distribution=distribution,
        ranking=ranking[:20],
        weak_dims=weak_dims
    )


@router.get("/dashboard/class/{class_id}/ranking")
async def get_class_ranking(
    class_id: int,
    template_id: Optional[int] = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_teacher)
):
    """班级排行榜"""
    # 复用 class dashboard 的逻辑
    dashboard = await get_class_dashboard(class_id, template_id, db, current_user)
    return dashboard.ranking


# ==================== AI 辅助配置 ====================
@router.post("/ai/generate-template")
async def ai_generate_template(
    data: dict,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_teacher)
):
    """AI 生成评价方案模板"""
    from app.services.ai_service import ai_service

    course_name = data.get("course_name", "")
    course_description = data.get("course_description", "")
    category = data.get("category", "")
    student_count = data.get("student_count", 0)
    task_count = data.get("task_count", 0)

    if not course_name:
        raise HTTPException(status_code=400, detail="请提供课程名称")
    if data.get("class_id") is not None:
        await require_class_access(data["class_id"], current_user, db)

    result = await _run_ai(ai_service.generate_eval_template(
        course_name=course_name,
        course_description=course_description,
        category=category,
        student_count=student_count,
        task_count=task_count
    ))

    if not result["success"]:
        error_msg = result.get("error", "AI 生成失败")
        raw = result.get("raw_content", "")
        raise HTTPException(status_code=500, detail=f"{error_msg}{'：' + raw[:200] if raw else ''}")

    # 将 AI 生成的方案直接创建为模板
    template_data = result["data"]

    # 允许的 data_source 和 scorer_role 值（防止 AI 返回不合法值）
    VALID_DATA_SOURCES = {"manual", "submission", "attendance", "ai_score", "task_score", "api"}
    VALID_SCORER_ROLES = {"student", "teacher", "mentor", "peer", "ai", "self", "enterprise"}
    template = EvalTemplate(
        name=template_data.get("name", f"{course_name}过程性评价方案"),
        description=template_data.get("description", ""),
        class_id=data.get("class_id"),
        created_by=current_user.id
    )
    db.add(template)
    await db.flush()

    for phase_data in template_data.get("phases", []):
        phase = EvalPhase(
            template_id=template.id,
            name=phase_data["name"],
            weight=phase_data.get("weight", 0),
            sort_order=phase_data.get("sort_order", 0)
        )
        db.add(phase)
        await db.flush()

        for ind_data in phase_data.get("indicators", []):
            # 清理 AI 返回的不合法值
            ds = ind_data.get("data_source", "manual")
            if ds not in VALID_DATA_SOURCES:
                ds = "manual"
            dim = ind_data.get("capability_dim", "knowledge")
            if dim not in {"knowledge", "skill", "quality", "innovation"}:
                dim = "knowledge"

            indicator = EvalIndicator(
                phase_id=phase.id,
                name=ind_data["name"],
                weight=ind_data.get("weight", 0),
                max_score=ind_data.get("max_score", 100),
                score_type=ind_data.get("score_type", "value"),
                capability_dim=dim,
                data_source=ds,
                auto_collect=ind_data.get("auto_collect", False),
                sort_order=ind_data.get("sort_order", 0)
            )
            db.add(indicator)
            await db.flush()

            for sc_data in ind_data.get("scorer_configs", []):
                role = sc_data.get("scorer_role", "teacher")
                if role not in VALID_SCORER_ROLES:
                    role = "teacher"
                scorer = EvalScorerConfig(
                    indicator_id=indicator.id,
                    scorer_role=role,
                    weight=sc_data.get("weight", 100)
                )
                db.add(scorer)

    try:
        await db.commit()
    except Exception as e:
        await db.rollback()
        raise HTTPException(status_code=500, detail=f"保存模板失败: {str(e)[:300]}")

    # 返回完整模板
    result = await db.execute(
        select(EvalTemplate)
        .where(EvalTemplate.id == template.id)
        .options(
            selectinload(EvalTemplate.phases)
            .selectinload(EvalPhase.indicators)
            .selectinload(EvalIndicator.scorer_configs)
        )
    )
    return result.scalar_one()


@router.post("/ai/suggest-indicators")
async def ai_suggest_indicators(
    data: dict,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_teacher)
):
    """AI 推荐评价指标"""
    from app.services.ai_service import ai_service

    phase_id = data.get("phase_id")
    if not phase_id:
        raise HTTPException(status_code=400, detail="请提供阶段 ID")

    # 获取阶段信息
    result = await db.execute(
        select(EvalPhase)
        .where(EvalPhase.id == phase_id)
        .options(selectinload(EvalPhase.indicators))
    )
    phase = result.scalar_one_or_none()
    if not phase:
        raise HTTPException(status_code=404, detail="阶段不存在")

    # 获取模板信息
    template_result = await db.execute(
        select(EvalTemplate)
        .where(EvalTemplate.id == phase.template_id)
        .options(selectinload(EvalTemplate.phases).selectinload(EvalPhase.indicators))
    )
    template = template_result.scalar_one()
    await _require_template_access(template, current_user, db)

    existing = [f"{i.name}(权重{i.weight}%)" for i in phase.indicators]
    other_phases = [f"{p.name}(权重{p.weight}%)" for p in template.phases if p.id != phase_id]

    # 获取课程分类
    class_id = template.class_id
    category = ""
    if class_id:
        tasks_result = await db.execute(
            select(Task.category).distinct().limit(1)
        )
        cat = tasks_result.scalar_one_or_none()
        if cat:
            category = cat

    result = await _run_ai(ai_service.suggest_indicators(
        phase_name=phase.name,
        phase_weight=phase.weight,
        existing_indicators=", ".join(existing) if existing else "",
        category=category,
        other_phases=", ".join(other_phases) if other_phases else ""
    ))

    if not result["success"]:
        raise HTTPException(status_code=500, detail=result["error"])

    return {"indicators": result["data"], "tokens_used": result["tokens_used"]}


@router.post("/ai/diagnose/{student_id}")
async def ai_diagnose_student(
    student_id: int,
    template_id: Optional[int] = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """AI 学生个体诊断"""
    from app.services.ai_service import ai_service

    await require_student_access(student_id, current_user, db)
    student = await db.get(User, student_id)
    if not student:
        raise HTTPException(status_code=404, detail="学生不存在")

    # 获取班级名
    class_name = ""
    if student.class_id:
        class_obj = await db.get(Class, student.class_id)
        class_name = class_obj.name if class_obj else ""

    # 获取活跃模板
    if not template_id:
        result = await db.execute(
            select(EvalTemplate).where(
                EvalTemplate.is_active == True,
                (EvalTemplate.class_id == student.class_id) | (EvalTemplate.class_id.is_(None))
            ).order_by(EvalTemplate.class_id.desc()).limit(1)
        )
        template = result.scalar_one_or_none()
        if not template:
            raise HTTPException(status_code=404, detail="没有激活的评价方案")
        template_id = template.id
    else:
        template = await db.get(EvalTemplate, template_id)
        if not template:
            raise HTTPException(status_code=404, detail="模板不存在")

    await _require_template_access(template, current_user, db)
    # 计算学生分数
    calc = await calculate_student_score(db, student_id, template_id)
    if not calc:
        raise HTTPException(status_code=404, detail="计算失败")

    # 格式化阶段详情
    phase_lines = []
    for p in calc["phase_scores"]:
        indicators_str = ", ".join([f"{i['name']}:{i['score']}" for i in p.indicators])
        phase_lines.append(f"- {p.phase_name}(权重{p.phase_weight}%): {p.score}分 [{indicators_str}]")
    phase_details = "\n".join(phase_lines)

    # 格式化维度详情
    dim_lines = [f"- {d.dim_label}: {d.score}分" for d in calc["dim_scores"]]
    dim_details = "\n".join(dim_lines)

    # 获取趋势数据
    trend_result = await db.execute(
        select(EvalSnapshot)
        .where(EvalSnapshot.student_id == student_id, EvalSnapshot.template_id == template_id)
        .order_by(EvalSnapshot.snapshot_date.desc())
        .limit(5)
    )
    snapshots = trend_result.scalars().all()
    trend_lines = []
    for s in reversed(snapshots):
        date_str = s.snapshot_date.strftime("%Y-%m-%d") if s.snapshot_date else "未知"
        trend_lines.append(f"- {date_str}: 总分{s.total_score}")
    trend_data = "\n".join(trend_lines) if trend_lines else ""

    result = await _run_ai(ai_service.diagnose_student(
        student_name=student.name or student.username,
        class_name=class_name,
        template_name=template.name,
        total_score=calc["total_score"],
        phase_details=phase_details,
        dim_details=dim_details,
        trend_data=trend_data
    ))

    return {"report": result["report"], "tokens_used": result["tokens_used"]}


@router.post("/ai/class-insight/{class_id}")
async def ai_class_insight(
    class_id: int,
    template_id: Optional[int] = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_teacher)
):
    """AI 班级学情洞察"""
    from app.services.ai_service import ai_service

    class_obj = await db.get(Class, class_id)
    if not class_obj:
        raise HTTPException(status_code=404, detail="班级不存在")

    # 获取班级看板数据
    dashboard = await get_class_dashboard(class_id, template_id, db, current_user)

    # 格式化数据
    dist = dashboard.distribution
    score_dist_lines = [f"- {r['range']}: {r['count']}人" for r in dist.score_ranges]
    score_distribution = "\n".join(score_dist_lines)

    dim_lines = [f"- {d['label']}: {d['avg_score']}分" for d in dashboard.weak_dims]
    dim_averages = "\n".join(dim_lines)

    top_lines = [f"{r.rank}. {r.student_name}: {r.total_score}分" for r in dashboard.ranking[:5]]
    top_students = "\n".join(top_lines)

    result = await _run_ai(ai_service.class_insight(
        class_name=class_obj.name,
        template_name=f"模板ID:{dashboard.template_id}",
        student_count=dist.total_students,
        avg_score=dist.average_score,
        pass_rate=dist.pass_rate,
        excellent_rate=dist.excellent_rate,
        score_distribution=score_distribution,
        dim_averages=dim_averages,
        top_students=top_students
    ))

    return {"report": result["report"], "tokens_used": result["tokens_used"]}
