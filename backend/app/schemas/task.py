from pydantic import BaseModel, Field, field_validator
from typing import Optional, List
from datetime import datetime, timezone


def _normalize_due_at(value):
    if value is None:
        return None
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if not isinstance(value, datetime):
        raise ValueError("截止时间格式不正确")
    if value.tzinfo is not None:
        value = value.astimezone(timezone.utc).replace(tzinfo=None)
    return value


def _validate_penalty(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("迟交扣分必须是数值")
    return value


class TaskStepBase(BaseModel):
    step_order: int
    title: str
    description: Optional[str] = None
    requirements: Optional[str] = None
    reference_code: Optional[str] = None
    expected_output: Optional[str] = None
    hints_available: int = 3


class TaskStepCreate(TaskStepBase):
    pass


class TaskStepUpdate(BaseModel):
    step_order: Optional[int] = None
    title: Optional[str] = None
    description: Optional[str] = None
    requirements: Optional[str] = None
    reference_code: Optional[str] = None
    expected_output: Optional[str] = None
    hints_available: Optional[int] = None


class TaskStepResponse(TaskStepBase):
    id: int
    task_id: int

    class Config:
        from_attributes = True


class TaskBase(BaseModel):
    title: str
    description: Optional[str] = None
    category: Optional[str] = None
    difficulty: int = 1
    total_steps: int
    estimated_hours: Optional[float] = None
    due_at: Optional[datetime] = None
    allow_late: bool = True
    late_penalty: float = Field(default=10, ge=0, le=100, allow_inf_nan=False)
    cover_image: Optional[str] = None
    is_active: bool = True

    @field_validator("due_at", mode="before")
    @classmethod
    def validate_due_at(cls, value):
        return _normalize_due_at(value)

    @field_validator("late_penalty", mode="before")
    @classmethod
    def validate_late_penalty(cls, value):
        return _validate_penalty(value)


class TaskCreate(TaskBase):
    pass


class TaskUpdate(BaseModel):
    title: Optional[str] = None
    description: Optional[str] = None
    category: Optional[str] = None
    difficulty: Optional[int] = None
    total_steps: Optional[int] = None
    estimated_hours: Optional[float] = None
    due_at: Optional[datetime] = None
    allow_late: Optional[bool] = None
    late_penalty: Optional[float] = Field(default=None, ge=0, le=100, allow_inf_nan=False)
    cover_image: Optional[str] = None
    is_active: Optional[bool] = None

    @field_validator("due_at", mode="before")
    @classmethod
    def validate_due_at(cls, value):
        return _normalize_due_at(value)

    @field_validator("late_penalty", mode="before")
    @classmethod
    def validate_late_penalty(cls, value):
        return _validate_penalty(value) if value is not None else None


class TaskResponse(TaskBase):
    id: int
    created_by: Optional[int] = None
    created_at: Optional[datetime] = None

    class Config:
        from_attributes = True


class TaskWithSteps(TaskResponse):
    steps: List[TaskStepResponse] = []


class TaskWithProgress(TaskResponse):
    """任务+学生进度（用于学生端）"""
    completed_steps: int = 0
    total_submissions: int = 0
    final_score: Optional[float] = None
    progress_status: str = "not_started"  # not_started/in_progress/completed
