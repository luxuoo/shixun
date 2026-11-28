import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.database import Base, get_db
from app.core.security import create_access_token, get_password_hash
from app.main import app
from app.models import Class, EvalIndicator, EvalPhase, EvalRecord, EvalScorerConfig, EvalTemplate, Score, Submission, Task, TaskStep, User


@pytest_asyncio.fixture
async def db_session():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with session_factory() as session:
        yield session
    await engine.dispose()


@pytest_asyncio.fixture
async def client(db_session):
    async def override_get_db():
        yield db_session

    app.dependency_overrides[get_db] = override_get_db
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http_client:
        yield http_client
    app.dependency_overrides.clear()


@pytest_asyncio.fixture
async def users(db_session):
    password_hash = get_password_hash("test-password")
    class_one = Class(name="一班", teacher_id=1)
    class_two = Class(name="二班", teacher_id=2)
    db_session.add_all([class_one, class_two])
    await db_session.flush()

    teacher_one = User(username="teacher_one", password_hash=password_hash, role="teacher", name="教师一", class_id=None)
    teacher_two = User(username="teacher_two", password_hash=password_hash, role="teacher", name="教师二", class_id=None)
    admin = User(username="admin", password_hash=password_hash, role="admin", name="管理员")
    student_one = User(username="student_one", password_hash=password_hash, role="student", name="学生一", class_id=class_one.id)
    student_two = User(username="student_two", password_hash=password_hash, role="student", name="学生二", class_id=class_one.id)
    student_three = User(username="student_three", password_hash=password_hash, role="student", name="学生三", class_id=class_two.id)
    db_session.add_all([teacher_one, teacher_two, admin, student_one, student_two, student_three])
    await db_session.commit()
    return {
        "teacher_one": teacher_one,
        "teacher_two": teacher_two,
        "admin": admin,
        "student_one": student_one,
        "student_two": student_two,
        "student_three": student_three,
        "class_one": class_one,
        "class_two": class_two,
    }


@pytest_asyncio.fixture
async def evaluation_data(db_session, users):
    template = EvalTemplate(name="一班评价方案", class_id=users["class_one"].id, is_active=True, created_by=users["teacher_one"].id)
    db_session.add(template)
    await db_session.flush()
    phase = EvalPhase(template_id=template.id, name="课中", weight=100)
    db_session.add(phase)
    await db_session.flush()
    indicator = EvalIndicator(phase_id=phase.id, name="代码质量", weight=100, max_score=100)
    db_session.add(indicator)
    await db_session.flush()
    db_session.add_all([
        EvalScorerConfig(indicator_id=indicator.id, scorer_role="teacher", weight=80),
        EvalScorerConfig(indicator_id=indicator.id, scorer_role="self", weight=20),
    ])
    db_session.add_all([
        EvalRecord(student_id=users["student_one"].id, indicator_id=indicator.id, template_id=template.id, score=80, scorer_id=users["teacher_one"].id, scorer_role="teacher"),
        EvalRecord(student_id=users["student_two"].id, indicator_id=indicator.id, template_id=template.id, score=90, scorer_id=users["teacher_one"].id, scorer_role="teacher"),
        EvalRecord(student_id=users["student_three"].id, indicator_id=indicator.id, template_id=template.id, score=70, scorer_id=users["teacher_two"].id, scorer_role="teacher"),
    ])
    await db_session.commit()
    return {"template": template, "phase": phase, "indicator": indicator}


@pytest_asyncio.fixture
async def submission_data(db_session, users):
    task = Task(title="练习任务", category="Python", total_steps=1, created_by=users["teacher_one"].id)
    db_session.add(task)
    await db_session.flush()
    step = TaskStep(task_id=task.id, step_order=1, title="第一步", requirements="打印结果")
    db_session.add(step)
    await db_session.flush()
    first = Submission(user_id=users["student_one"].id, task_id=task.id, step_id=step.id, code="print(1)")
    second = Submission(user_id=users["student_one"].id, task_id=task.id, step_id=step.id, code="print(2)")
    score = Score(user_id=users["student_one"].id, task_id=task.id, total_submissions=2)
    db_session.add_all([first, second, score])
    await db_session.commit()
    return {"task": task, "step": step, "first": first, "second": second, "score": score}


def auth_headers(user):
    return {"Authorization": f"Bearer {create_access_token({'sub': user.username})}"}
