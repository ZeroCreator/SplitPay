import base64
import hashlib
import hmac
import sqlite3
import time
from collections.abc import Generator
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Annotated
from unicodedata import normalize

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.config import Settings
from app.db import connect, initialize
from app.logic import (
    dashboard,
    effective_accruals,
    metadata,
    payout_operation_list,
    rebuild_receipt_allocations,
    work_list,
)
from app.schemas import (
    LoginInput,
    MoneyInput,
    ParticipantAccrualsInput,
    ParticipantInput,
    PayoutOperationInput,
    ProjectInput,
    ProjectStatusInput,
    VoidInput,
    WorkInput,
    parse_money,
    parse_percent,
)

COOKIE_NAME = "splitpay_session"
COOKIE_MAX_AGE = 60 * 60 * 24 * 14
STATIC_DIRECTORY = Path(__file__).parent / "static"


def _session_value(secret_key: str) -> str:
    issued_at = str(int(time.time()))
    signature = hmac.new(
        secret_key.encode(), issued_at.encode(), hashlib.sha256
    ).hexdigest()
    value = f"{issued_at}:{signature}".encode()
    return base64.urlsafe_b64encode(value).decode().rstrip("=")


def _is_authenticated(cookie_value: str | None, secret_key: str) -> bool:
    if not cookie_value:
        return False
    try:
        padded = cookie_value + "=" * (-len(cookie_value) % 4)
        decoded = base64.urlsafe_b64decode(padded.encode()).decode()
        issued_at, signature = decoded.split(":", maxsplit=1)
        timestamp = int(issued_at)
    except (ValueError, UnicodeDecodeError):
        return False

    age = int(time.time()) - timestamp
    if age < 0 or age > COOKIE_MAX_AGE:
        return False
    expected = hmac.new(
        secret_key.encode(), issued_at.encode(), hashlib.sha256
    ).hexdigest()
    return hmac.compare_digest(expected, signature)


def _settings(request: Request) -> Settings:
    settings = request.app.state.settings
    if settings is None:
        raise RuntimeError("Настройки приложения ещё не загружены.")
    return settings


def _database(request: Request) -> Generator[sqlite3.Connection, None, None]:
    connection = connect(_settings(request).database_path)
    try:
        yield connection
    finally:
        connection.close()


def _require_authentication(request: Request) -> None:
    settings = _settings(request)
    if not _is_authenticated(request.cookies.get(COOKIE_NAME), settings.secret_key):
        raise HTTPException(status_code=401, detail="Войдите, чтобы продолжить.")


def _parse_money(value: str) -> int:
    try:
        return parse_money(value)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


def _validate_period(from_date: date | None, to_date: date | None) -> None:
    if from_date is not None and to_date is not None and from_date > to_date:
        raise HTTPException(
            status_code=422, detail="Начало периода не может быть позже его окончания."
        )


def _not_found() -> HTTPException:
    return HTTPException(status_code=404, detail="Запись не найдена.")


def _payout_participant_ids(
    connection: sqlite3.Connection, allocations: list[tuple[int, int]]
) -> set[int]:
    participant_ids = set()
    for accrual_id, _ in allocations:
        accrual = connection.execute(
            "SELECT participant_id FROM accruals WHERE id = ?", (accrual_id,)
        ).fetchone()
        if accrual is None:
            raise HTTPException(
                status_code=422, detail="Одно из начислений не найдено."
            )
        participant_ids.add(accrual["participant_id"])
    return participant_ids


def _payout_plan(
    connection: sqlite3.Connection,
    allocations: list[tuple[int, int]],
    *,
    excluded_operation_id: int | None = None,
    transfer_overpayments: bool = True,
) -> list[tuple[int, int, int]]:
    accruals = {
        row["id"]: row
        for row in effective_accruals(
            connection, excluded_operation_id=excluded_operation_id
        )
    }
    planned_payouts = dict(allocations)
    transfer_capacity_used: dict[int, int] = {}
    reallocations: list[tuple[int, int, int]] = []
    for target_accrual_id, amount_cents in allocations:
        target = accruals.get(target_accrual_id)
        if target is None:
            raise HTTPException(
                status_code=422, detail="Одно из начислений не найдено."
            )
        if target["work_voided_at"] is not None:
            raise HTTPException(
                status_code=422,
                detail="Нельзя выплатить отменённый расчёт.",
            )
        if target["received_cents"] <= 0:
            raise HTTPException(
                status_code=422,
                detail="Выплату можно записать только после поступления денег по работе.",
            )
        due_cents = target["amount_cents"] - target["paid_cents"]
        excess_cents = max(0, amount_cents - due_cents)
        funded_transfer_cents = (
            excess_cents
            * min(target["received_cents"], target["work_amount_cents"])
            // target["work_amount_cents"]
            if excess_cents and target["work_amount_cents"] > 0
            else 0
        )
        if amount_cents > target["payout_available_cents"] + funded_transfer_cents:
            raise HTTPException(
                status_code=422,
                detail="Сумма выплаты превышает остаток, доступный по поступившим деньгам.",
            )
        if not excess_cents or not transfer_overpayments:
            continue

        lead_id = target["calculation_lead_id"]
        source = next(
            (
                row
                for row in accruals.values()
                if row["work_id"] == target["work_id"]
                and row["participant_id"] == lead_id
            ),
            None,
        )
        if lead_id is None or source is None or source["id"] == target_accrual_id:
            raise HTTPException(
                status_code=422,
                detail="Переплату можно покрыть только из доли ведущего расчёта по этой работе.",
            )
        source_capacity = (
            source["amount_cents"]
            - source["payout_paid_cents"]
            - planned_payouts.get(source["id"], 0)
            - transfer_capacity_used.get(source["id"], 0)
        )
        if excess_cents > source_capacity:
            raise HTTPException(
                status_code=422,
                detail="Переплата превышает долю ведущего расчёта по этой работе.",
            )
        transfer_capacity_used[source["id"]] = (
            transfer_capacity_used.get(source["id"], 0) + excess_cents
        )
        reallocations.append((source["id"], target_accrual_id, excess_cents))
    return reallocations


def _allocate_adjustment(
    total_cents: int, accruals: list[dict[str, object]], weight_key: str
) -> dict[int, int]:
    weights = [max(0, int(row[weight_key])) for row in accruals]
    if not any(weights):
        weights = [1] * len(accruals)
    total_weight = sum(weights)
    shares: dict[int, int] = {}
    remainders: list[tuple[int, int]] = []
    for row, weight in zip(accruals, weights, strict=True):
        share, remainder = divmod(total_cents * weight, total_weight)
        accrual_id = int(row["id"])
        shares[accrual_id] = share
        remainders.append((remainder, accrual_id))
    leftover = total_cents - sum(shares.values())
    for _, accrual_id in sorted(remainders, key=lambda item: (-item[0], item[1]))[
        :leftover
    ]:
        shares[accrual_id] += 1
    return shares


def _work_distribution(
    connection: sqlite3.Connection,
    payload: WorkInput,
    *,
    calculation_lead_id: int | None = None,
) -> tuple[int, int, int, int, int, list[tuple[int, int]]]:
    work_amount = _parse_money(payload.amount)
    if work_amount % 100:
        raise HTTPException(
            status_code=422,
            detail="Сумма расчёта должна быть указана в целых рублях.",
        )
    try:
        deduction_basis_points = parse_percent(payload.deduction_percent)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error

    participants = connection.execute(
        "SELECT id, is_calculation_lead FROM participants ORDER BY id"
    ).fetchall()
    if len(participants) != 3:
        raise HTTPException(
            status_code=422,
            detail="Для расчёта заведите ровно трёх участников команды.",
        )
    lead_participants = [
        participant
        for participant in participants
        if participant["is_calculation_lead"]
    ]
    if calculation_lead_id is None:
        if len(lead_participants) != 1:
            raise HTTPException(
                status_code=422,
                detail="Назначьте одного ведущего расчёта в разделе «Команда и проекты».",
            )
        calculation_lead_id = lead_participants[0]["id"]
    elif calculation_lead_id not in {participant["id"] for participant in participants}:
        raise HTTPException(
            status_code=422,
            detail="Укажите ведущего расчёта из состава команды.",
        )

    gross_rubles = work_amount // 100
    deduction_rubles = (gross_rubles * deduction_basis_points + 5000) // 10000
    distributable_rubles = gross_rubles - deduction_rubles
    if distributable_rubles < 3:
        raise HTTPException(
            status_code=422,
            detail="После удержания должно остаться не менее одного рубля каждому участнику.",
        )
    deduction_cents = deduction_rubles * 100
    distributable_cents = distributable_rubles * 100
    share_rubles, remainder_rubles = divmod(distributable_rubles, 3)
    allocation_amounts = [
        (
            participant["id"],
            (
                share_rubles
                + (remainder_rubles if participant["id"] == calculation_lead_id else 0)
            )
            * 100,
        )
        for participant in participants
    ]
    return (
        work_amount,
        deduction_basis_points,
        deduction_cents,
        distributable_cents,
        calculation_lead_id,
        allocation_amounts,
    )


def create_app(settings: Settings | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(application: FastAPI):
        if application.state.settings is None:
            application.state.settings = Settings.from_environment()
        initialize(application.state.settings.database_path)
        yield

    application = FastAPI(
        title="SplitPay", docs_url=None, redoc_url=None, lifespan=lifespan
    )
    application.state.settings = settings
    application.mount("/static", StaticFiles(directory=STATIC_DIRECTORY), name="static")

    @application.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["X-Frame-Options"] = "DENY"
        if request.url.path in {"/", "/login"} or request.url.path.startswith(
            "/static/"
        ):
            response.headers["Cache-Control"] = "no-cache"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; style-src 'self'; script-src 'self'; "
            "img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; "
            "base-uri 'self'; form-action 'self'"
        )
        return response

    @application.get("/")
    def index() -> FileResponse:
        return FileResponse(STATIC_DIRECTORY / "index.html")

    @application.get("/login")
    def login_page() -> FileResponse:
        return FileResponse(STATIC_DIRECTORY / "login.html")

    @application.get("/api/session")
    def session_status(request: Request) -> dict[str, bool]:
        current_settings = _settings(request)
        return {
            "authenticated": _is_authenticated(
                request.cookies.get(COOKIE_NAME), current_settings.secret_key
            )
        }

    @application.post("/api/session")
    def login(
        payload: LoginInput, request: Request, response: Response
    ) -> dict[str, bool]:
        current_settings = _settings(request)
        if not hmac.compare_digest(payload.password, current_settings.access_password):
            raise HTTPException(status_code=401, detail="Неверный пароль.")
        response.set_cookie(
            COOKIE_NAME,
            _session_value(current_settings.secret_key),
            max_age=COOKIE_MAX_AGE,
            httponly=True,
            secure=current_settings.cookie_secure,
            samesite="lax",
            path="/",
        )
        return {"authenticated": True}

    @application.delete("/api/session")
    def logout(response: Response) -> dict[str, bool]:
        response.delete_cookie(COOKIE_NAME, path="/", httponly=True, samesite="lax")
        return {"authenticated": False}

    @application.get("/api/dashboard", dependencies=[Depends(_require_authentication)])
    def get_dashboard(
        connection: Annotated[sqlite3.Connection, Depends(_database)],
        from_date: date | None = None,
        to_date: date | None = None,
        project_id: int | None = Query(default=None, gt=0),
    ) -> dict[str, object]:
        _validate_period(from_date, to_date)
        return dashboard(
            connection,
            from_date=from_date,
            to_date=to_date,
            project_id=project_id,
        )

    @application.get("/api/metadata", dependencies=[Depends(_require_authentication)])
    def get_metadata(
        connection: Annotated[sqlite3.Connection, Depends(_database)],
    ) -> dict[str, object]:
        return metadata(connection)

    @application.get("/api/works", dependencies=[Depends(_require_authentication)])
    def get_works(
        connection: Annotated[sqlite3.Connection, Depends(_database)],
    ) -> list[dict[str, object]]:
        return work_list(connection)

    @application.post(
        "/api/projects",
        status_code=201,
        dependencies=[Depends(_require_authentication)],
    )
    def create_project(
        payload: ProjectInput,
        connection: Annotated[sqlite3.Connection, Depends(_database)],
    ) -> dict[str, object]:
        connection.execute("BEGIN IMMEDIATE")
        name_key = normalize("NFKC", payload.name).casefold()
        existing = connection.execute(
            "SELECT id FROM projects WHERE name_key = ?", (name_key,)
        ).fetchone()
        if existing is not None:
            raise HTTPException(
                status_code=409, detail="Проект с таким названием уже есть."
            )
        try:
            cursor = connection.execute(
                "INSERT INTO projects (name, name_key, status) VALUES (?, ?, 'active')",
                (payload.name, name_key),
            )
        except sqlite3.IntegrityError as error:
            raise HTTPException(
                status_code=409, detail="Проект с таким названием уже есть."
            ) from error
        connection.commit()
        return {"id": cursor.lastrowid, "name": payload.name, "status": "active"}

    @application.put(
        "/api/projects/{project_id}", dependencies=[Depends(_require_authentication)]
    )
    def update_project(
        project_id: int,
        payload: ProjectInput,
        connection: Annotated[sqlite3.Connection, Depends(_database)],
    ) -> dict[str, object]:
        connection.execute("BEGIN IMMEDIATE")
        project = connection.execute(
            "SELECT id FROM projects WHERE id = ?", (project_id,)
        ).fetchone()
        if project is None:
            raise _not_found()
        name_key = normalize("NFKC", payload.name).casefold()
        existing = connection.execute(
            "SELECT id FROM projects WHERE name_key = ? AND id <> ?",
            (name_key, project_id),
        ).fetchone()
        if existing is not None:
            raise HTTPException(
                status_code=409, detail="Проект с таким названием уже есть."
            )
        try:
            connection.execute(
                "UPDATE projects SET name = ?, name_key = ? WHERE id = ?",
                (payload.name, name_key, project_id),
            )
        except sqlite3.IntegrityError as error:
            raise HTTPException(
                status_code=409, detail="Проект с таким названием уже есть."
            ) from error
        connection.commit()
        status = connection.execute(
            "SELECT status FROM projects WHERE id = ?", (project_id,)
        ).fetchone()["status"]
        return {"id": project_id, "name": payload.name, "status": status}

    @application.patch(
        "/api/projects/{project_id}/status",
        dependencies=[Depends(_require_authentication)],
    )
    def update_project_status(
        project_id: int,
        payload: ProjectStatusInput,
        connection: Annotated[sqlite3.Connection, Depends(_database)],
    ) -> dict[str, object]:
        connection.execute("BEGIN IMMEDIATE")
        project = connection.execute(
            "SELECT id FROM projects WHERE id = ?", (project_id,)
        ).fetchone()
        if project is None:
            raise _not_found()
        connection.execute(
            "UPDATE projects SET status = ? WHERE id = ?",
            (payload.status, project_id),
        )
        connection.commit()
        return {"id": project_id, "status": payload.status}

    @application.delete(
        "/api/projects/{project_id}", dependencies=[Depends(_require_authentication)]
    )
    def delete_project(
        project_id: int,
        connection: Annotated[sqlite3.Connection, Depends(_database)],
    ) -> dict[str, bool]:
        connection.execute("BEGIN IMMEDIATE")
        project = connection.execute(
            "SELECT id FROM projects WHERE id = ?", (project_id,)
        ).fetchone()
        if project is None:
            raise _not_found()
        related = connection.execute(
            "SELECT 1 FROM works WHERE project_id = ? LIMIT 1", (project_id,)
        ).fetchone()
        if related is not None:
            raise HTTPException(
                status_code=409,
                detail="Нельзя удалить проект, пока в нём есть работы.",
            )
        connection.execute("DELETE FROM projects WHERE id = ?", (project_id,))
        connection.commit()
        return {"deleted": True}

    @application.post(
        "/api/participants",
        status_code=201,
        dependencies=[Depends(_require_authentication)],
    )
    def create_participant(
        payload: ParticipantInput,
        connection: Annotated[sqlite3.Connection, Depends(_database)],
    ) -> dict[str, object]:
        connection.execute("BEGIN IMMEDIATE")
        participant_count = connection.execute(
            "SELECT COUNT(*) AS total FROM participants"
        ).fetchone()["total"]
        if participant_count >= 3:
            raise HTTPException(
                status_code=409,
                detail="В расчёте участвуют три участника. Сначала удалите неиспользуемого.",
            )
        name_key = normalize("NFKC", payload.name).casefold()
        existing = connection.execute(
            "SELECT id FROM participants WHERE name_key = ?", (name_key,)
        ).fetchone()
        if existing is not None:
            raise HTTPException(
                status_code=409, detail="Участник с таким именем уже есть."
            )
        try:
            cursor = connection.execute(
                "INSERT INTO participants (name, name_key) VALUES (?, ?)",
                (payload.name, name_key),
            )
        except sqlite3.IntegrityError as error:
            raise HTTPException(
                status_code=409, detail="Участник с таким именем уже есть."
            ) from error
        connection.commit()
        return {"id": cursor.lastrowid, "name": payload.name}

    @application.put(
        "/api/participants/{participant_id}",
        dependencies=[Depends(_require_authentication)],
    )
    def update_participant(
        participant_id: int,
        payload: ParticipantInput,
        connection: Annotated[sqlite3.Connection, Depends(_database)],
    ) -> dict[str, object]:
        connection.execute("BEGIN IMMEDIATE")
        participant = connection.execute(
            "SELECT id FROM participants WHERE id = ?", (participant_id,)
        ).fetchone()
        if participant is None:
            raise _not_found()
        name_key = normalize("NFKC", payload.name).casefold()
        existing = connection.execute(
            "SELECT id FROM participants WHERE name_key = ? AND id <> ?",
            (name_key, participant_id),
        ).fetchone()
        if existing is not None:
            raise HTTPException(
                status_code=409, detail="Участник с таким именем уже есть."
            )
        try:
            connection.execute(
                "UPDATE participants SET name = ?, name_key = ? WHERE id = ?",
                (payload.name, name_key, participant_id),
            )
        except sqlite3.IntegrityError as error:
            raise HTTPException(
                status_code=409, detail="Участник с таким именем уже есть."
            ) from error
        connection.commit()
        return {"id": participant_id, "name": payload.name}

    @application.delete(
        "/api/participants/{participant_id}",
        dependencies=[Depends(_require_authentication)],
    )
    def delete_participant(
        participant_id: int,
        connection: Annotated[sqlite3.Connection, Depends(_database)],
    ) -> dict[str, bool]:
        connection.execute("BEGIN IMMEDIATE")
        participant = connection.execute(
            "SELECT id FROM participants WHERE id = ?", (participant_id,)
        ).fetchone()
        if participant is None:
            raise _not_found()
        related = connection.execute(
            "SELECT 1 FROM accruals WHERE participant_id = ? LIMIT 1",
            (participant_id,),
        ).fetchone()
        if related is not None:
            raise HTTPException(
                status_code=409,
                detail="Нельзя удалить участника, пока по нему есть начисления.",
            )
        connection.execute("DELETE FROM participants WHERE id = ?", (participant_id,))
        connection.commit()
        return {"deleted": True}

    @application.post(
        "/api/participants/{participant_id}/calculation-lead",
        dependencies=[Depends(_require_authentication)],
    )
    def set_calculation_lead(
        participant_id: int,
        connection: Annotated[sqlite3.Connection, Depends(_database)],
    ) -> dict[str, object]:
        connection.execute("BEGIN IMMEDIATE")
        participant = connection.execute(
            "SELECT id FROM participants WHERE id = ?", (participant_id,)
        ).fetchone()
        if participant is None:
            raise _not_found()
        connection.execute("UPDATE participants SET is_calculation_lead = 0")
        connection.execute(
            "UPDATE participants SET is_calculation_lead = 1 WHERE id = ?",
            (participant_id,),
        )
        connection.commit()
        return {"participant_id": participant_id, "is_calculation_lead": True}

    @application.post(
        "/api/works", status_code=201, dependencies=[Depends(_require_authentication)]
    )
    def create_work(
        payload: WorkInput,
        connection: Annotated[sqlite3.Connection, Depends(_database)],
    ) -> dict[str, object]:
        connection.execute("BEGIN IMMEDIATE")
        project = connection.execute(
            "SELECT id FROM projects WHERE id = ?", (payload.project_id,)
        ).fetchone()
        if project is None:
            raise HTTPException(status_code=422, detail="Выберите существующий проект.")
        (
            work_amount,
            deduction_basis_points,
            deduction_cents,
            distributable_cents,
            calculation_lead_id,
            allocation_amounts,
        ) = _work_distribution(connection, payload)
        cursor = connection.execute(
            """INSERT INTO works
               (project_id, calculation_lead_id, title, reference, work_date, amount_cents,
                deduction_basis_points, deduction_cents, distribution_mode)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'equal')""",
            (
                payload.project_id,
                calculation_lead_id,
                payload.title,
                payload.reference,
                payload.work_date.isoformat(),
                work_amount,
                deduction_basis_points,
                deduction_cents,
            ),
        )
        work_id = cursor.lastrowid
        connection.executemany(
            """INSERT INTO accruals
               (work_id, participant_id, amount_cents, calculated_amount_cents)
               VALUES (?, ?, ?, ?)""",
            [
                (work_id, participant_id, amount, amount)
                for participant_id, amount in allocation_amounts
            ],
        )
        connection.commit()
        return {
            "id": work_id,
            "deduction_cents": deduction_cents,
            "net_amount_cents": distributable_cents,
            "allocations": [
                {"participant_id": participant_id, "amount_cents": amount}
                for participant_id, amount in allocation_amounts
            ],
        }

    @application.put(
        "/api/works/{work_id}", dependencies=[Depends(_require_authentication)]
    )
    def update_work(
        work_id: int,
        payload: WorkInput,
        connection: Annotated[sqlite3.Connection, Depends(_database)],
    ) -> dict[str, bool]:
        connection.execute("BEGIN IMMEDIATE")
        work = connection.execute(
            "SELECT calculation_lead_id FROM works WHERE id = ?", (work_id,)
        ).fetchone()
        if work is None:
            raise _not_found()
        project = connection.execute(
            "SELECT id FROM projects WHERE id = ?", (payload.project_id,)
        ).fetchone()
        if project is None:
            raise HTTPException(status_code=422, detail="Выберите существующий проект.")
        (
            work_amount,
            deduction_basis_points,
            deduction_cents,
            _,
            calculation_lead_id,
            allocation_amounts,
        ) = _work_distribution(
            connection,
            payload,
            calculation_lead_id=work["calculation_lead_id"],
        )
        received = connection.execute(
            """SELECT COALESCE(SUM(amount_cents), 0) AS total_cents FROM receipts
               WHERE work_id = ? AND voided_at IS NULL""",
            (work_id,),
        ).fetchone()["total_cents"]
        if received > work_amount:
            raise HTTPException(
                status_code=422,
                detail="Сумма поступлений не может превышать сумму работы или счёта.",
            )
        connection.execute(
            """UPDATE works SET project_id = ?, calculation_lead_id = ?, title = ?,
                   reference = ?, work_date = ?, amount_cents = ?,
                   deduction_basis_points = ?, deduction_cents = ?,
                   distribution_mode = 'equal' WHERE id = ?""",
            (
                payload.project_id,
                calculation_lead_id,
                payload.title,
                payload.reference,
                payload.work_date.isoformat(),
                work_amount,
                deduction_basis_points,
                deduction_cents,
                work_id,
            ),
        )
        for participant_id, amount_cents in allocation_amounts:
            updated = connection.execute(
                """UPDATE accruals SET amount_cents = ?, calculated_amount_cents = ?
                   WHERE work_id = ? AND participant_id = ?""",
                (amount_cents, amount_cents, work_id, participant_id),
            )
            if updated.rowcount == 0:
                connection.execute(
                    """INSERT INTO accruals
                       (work_id, participant_id, amount_cents, calculated_amount_cents)
                       VALUES (?, ?, ?, ?)""",
                    (work_id, participant_id, amount_cents, amount_cents),
                )
        rebuild_receipt_allocations(connection, work_id)
        for accrual in effective_accruals(connection):
            if (
                accrual["work_id"] == work_id
                and accrual["amount_cents"] < accrual["paid_cents"]
            ):
                raise HTTPException(
                    status_code=422,
                    detail="Новая сумма начисления меньше уже учтённых поступлений и выплат.",
                )
        connection.commit()
        return {"updated": True}

    @application.delete(
        "/api/works/{work_id}", dependencies=[Depends(_require_authentication)]
    )
    def delete_work(
        work_id: int,
        connection: Annotated[sqlite3.Connection, Depends(_database)],
    ) -> dict[str, bool]:
        connection.execute("BEGIN IMMEDIATE")
        work = connection.execute(
            "SELECT id FROM works WHERE id = ?", (work_id,)
        ).fetchone()
        if work is None:
            raise _not_found()
        activity = connection.execute(
            """SELECT 1 FROM receipts WHERE work_id = ?
               UNION ALL
               SELECT 1 FROM accruals a JOIN payout_allocations pa ON pa.accrual_id = a.id
               WHERE a.work_id = ? LIMIT 1""",
            (work_id, work_id),
        ).fetchone()
        if activity is not None:
            raise HTTPException(
                status_code=409,
                detail="Работу с финансовой историей нельзя удалить.",
            )
        connection.execute("DELETE FROM accruals WHERE work_id = ?", (work_id,))
        connection.execute("DELETE FROM works WHERE id = ?", (work_id,))
        connection.commit()
        return {"deleted": True}

    @application.post(
        "/api/works/{work_id}/void",
        dependencies=[Depends(_require_authentication)],
    )
    def void_work(
        work_id: int,
        payload: VoidInput,
        connection: Annotated[sqlite3.Connection, Depends(_database)],
    ) -> dict[str, bool]:
        connection.execute("BEGIN IMMEDIATE")
        work = connection.execute(
            "SELECT voided_at FROM works WHERE id = ?", (work_id,)
        ).fetchone()
        if work is None:
            raise _not_found()
        if work["voided_at"] is not None:
            raise HTTPException(status_code=409, detail="Расчёт уже отменён.")
        active_activity = connection.execute(
            """SELECT 1 FROM receipts
               WHERE work_id = ? AND voided_at IS NULL
               UNION ALL
               SELECT 1 FROM payout_allocations pa
               JOIN payout_operations po ON po.id = pa.operation_id
               JOIN accruals a ON a.id = pa.accrual_id
               WHERE a.work_id = ? AND po.voided_at IS NULL
               LIMIT 1""",
            (work_id, work_id),
        ).fetchone()
        if active_activity is not None:
            raise HTTPException(
                status_code=409,
                detail="Сначала отмените активные поступления и выплаты по работе.",
            )
        connection.execute(
            "UPDATE works SET voided_at = ?, void_reason = ? WHERE id = ?",
            (datetime.now(UTC).isoformat(), payload.reason, work_id),
        )
        rebuild_receipt_allocations(connection, work_id)
        connection.commit()
        return {"voided": True}

    @application.post(
        "/api/works/{work_id}/receipts",
        status_code=201,
        dependencies=[Depends(_require_authentication)],
    )
    def create_receipt(
        work_id: int,
        payload: MoneyInput,
        connection: Annotated[sqlite3.Connection, Depends(_database)],
    ) -> dict[str, object]:
        amount = _parse_money(payload.amount)
        if payload.work_id is not None and payload.work_id != work_id:
            raise HTTPException(
                status_code=422,
                detail="Работа или счёт в операции не совпадает с выбранной записью.",
            )
        connection.execute("BEGIN IMMEDIATE")
        work = connection.execute(
            "SELECT amount_cents, voided_at FROM works WHERE id = ?", (work_id,)
        ).fetchone()
        if work is None:
            raise _not_found()
        if work["voided_at"] is not None:
            raise HTTPException(status_code=409, detail="Расчёт уже отменён.")
        received = connection.execute(
            """SELECT COALESCE(SUM(amount_cents), 0) AS total_cents FROM receipts
               WHERE work_id = ? AND voided_at IS NULL""",
            (work_id,),
        ).fetchone()["total_cents"]
        if received + amount > work["amount_cents"]:
            raise HTTPException(
                status_code=422,
                detail="Сумма поступлений не может превышать сумму работы или счёта.",
            )
        cursor = connection.execute(
            """INSERT INTO receipts (work_id, receipt_date, amount_cents, reference)
               VALUES (?, ?, ?, ?)""",
            (work_id, payload.record_date.isoformat(), amount, payload.reference),
        )
        rebuild_receipt_allocations(connection, work_id)
        connection.commit()
        return {"id": cursor.lastrowid}

    @application.put(
        "/api/receipts/{receipt_id}",
        dependencies=[Depends(_require_authentication)],
    )
    def update_receipt(
        receipt_id: int,
        payload: MoneyInput,
        connection: Annotated[sqlite3.Connection, Depends(_database)],
    ) -> dict[str, bool]:
        amount = _parse_money(payload.amount)
        connection.execute("BEGIN IMMEDIATE")
        receipt = connection.execute(
            "SELECT work_id, voided_at FROM receipts WHERE id = ?", (receipt_id,)
        ).fetchone()
        if receipt is None:
            raise _not_found()
        if receipt["voided_at"] is not None:
            raise HTTPException(status_code=409, detail="Поступление уже отменено.")
        target_work_id = payload.work_id or receipt["work_id"]
        work = connection.execute(
            "SELECT amount_cents, voided_at FROM works WHERE id = ?",
            (target_work_id,),
        ).fetchone()
        if work is None:
            raise HTTPException(
                status_code=422, detail="Выберите существующую работу или счёт."
            )
        if work["voided_at"] is not None:
            raise HTTPException(status_code=409, detail="Расчёт уже отменён.")
        received = connection.execute(
            """SELECT COALESCE(SUM(amount_cents), 0) AS total_cents FROM receipts
               WHERE work_id = ? AND voided_at IS NULL AND id <> ?""",
            (target_work_id, receipt_id),
        ).fetchone()["total_cents"]
        if received + amount > work["amount_cents"]:
            raise HTTPException(
                status_code=422,
                detail="Сумма поступлений не может превышать сумму работы или счёта.",
            )
        connection.execute(
            """UPDATE receipts SET work_id = ?, receipt_date = ?, amount_cents = ?, reference = ?
               WHERE id = ?""",
            (
                target_work_id,
                payload.record_date.isoformat(),
                amount,
                payload.reference,
                receipt_id,
            ),
        )
        rebuild_receipt_allocations(connection, receipt["work_id"])
        if target_work_id != receipt["work_id"]:
            rebuild_receipt_allocations(connection, target_work_id)
        connection.commit()
        return {"updated": True}

    @application.put(
        "/api/participants/{participant_id}/accruals",
        dependencies=[Depends(_require_authentication)],
    )
    def update_participant_accruals(
        participant_id: int,
        payload: ParticipantAccrualsInput,
        connection: Annotated[sqlite3.Connection, Depends(_database)],
    ) -> dict[str, bool]:
        connection.execute("BEGIN IMMEDIATE")
        participant = connection.execute(
            "SELECT id, is_calculation_lead FROM participants WHERE id = ?",
            (participant_id,),
        ).fetchone()
        if participant is None:
            raise _not_found()

        effective = {row["id"]: row for row in effective_accruals(connection)}
        changes: dict[int, int] = {}
        affected_work_ids: set[int] = set()
        for adjustment in payload.adjustments:
            target = effective.get(adjustment.accrual_id)
            if target is None or target["participant_id"] != participant_id:
                raise HTTPException(
                    status_code=422, detail="Одно из начислений не найдено."
                )
            if target["work_voided_at"] is not None:
                raise HTTPException(
                    status_code=422,
                    detail="Нельзя изменить начисление по отменённому расчёту.",
                )

            new_amount = adjustment.amount_cents
            delta = new_amount - target["amount_cents"]
            if not delta:
                continue

            work_accruals = [
                row for row in effective.values() if row["work_id"] == target["work_id"]
            ]
            if participant["is_calculation_lead"]:
                sources = [
                    row
                    for row in work_accruals
                    if row["participant_id"] != participant_id
                ]
                if delta > 0:
                    capacities = [
                        max(0, row["amount_cents"] - row["paid_cents"])
                        for row in sources
                    ]
                    if sum(capacities) < delta:
                        raise HTTPException(
                            status_code=422,
                            detail="Изменение превышает доступные доли участников.",
                        )
                    shares = _allocate_adjustment(
                        delta,
                        [
                            {**row, "adjustment_capacity": capacity}
                            for row, capacity in zip(sources, capacities, strict=True)
                        ],
                        "adjustment_capacity",
                    )
                    for source_id, share in shares.items():
                        changes[source_id] = changes.get(source_id, 0) - share
                else:
                    shares = _allocate_adjustment(-delta, sources, "amount_cents")
                    for source_id, share in shares.items():
                        changes[source_id] = changes.get(source_id, 0) + share
                changes[target["id"]] = changes.get(target["id"], 0) + delta
            else:
                lead = next(
                    (
                        row
                        for row in work_accruals
                        if row["participant_id"] == target["calculation_lead_id"]
                    ),
                    None,
                )
                if lead is None:
                    raise HTTPException(
                        status_code=422,
                        detail="Для расчёта не назначен ведущий.",
                    )
                source = lead if delta > 0 else target
                capacity = source["amount_cents"] - (
                    source["payout_paid_cents"] if delta > 0 else source["paid_cents"]
                )
                if abs(delta) > capacity:
                    raise HTTPException(
                        status_code=422,
                        detail="Изменение превышает доступную долю ведущего расчёта.",
                    )
                changes[target["id"]] = changes.get(target["id"], 0) + delta
                changes[lead["id"]] = changes.get(lead["id"], 0) - delta

            affected_work_ids.add(target["work_id"])

        for accrual_id, delta in changes.items():
            accrual = connection.execute(
                "SELECT amount_cents FROM accruals WHERE id = ?", (accrual_id,)
            ).fetchone()
            new_amount = accrual["amount_cents"] + delta
            if new_amount <= 0:
                raise HTTPException(
                    status_code=422,
                    detail="Сумма начисления должна быть положительной.",
                )
            connection.execute(
                "UPDATE accruals SET amount_cents = ? WHERE id = ?",
                (new_amount, accrual_id),
            )

        for work_id in affected_work_ids:
            rebuild_receipt_allocations(connection, work_id)
        connection.commit()
        return {"updated": True}

    @application.post(
        "/api/receipts/{receipt_id}/void",
        dependencies=[Depends(_require_authentication)],
    )
    def void_receipt(
        receipt_id: int,
        payload: VoidInput,
        connection: Annotated[sqlite3.Connection, Depends(_database)],
    ) -> dict[str, bool]:
        connection.execute("BEGIN IMMEDIATE")
        receipt = connection.execute(
            "SELECT work_id, voided_at FROM receipts WHERE id = ?", (receipt_id,)
        ).fetchone()
        if receipt is None:
            raise _not_found()
        if receipt["voided_at"] is not None:
            raise HTTPException(status_code=409, detail="Поступление уже отменено.")
        connection.execute(
            "UPDATE receipts SET voided_at = ?, void_reason = ? WHERE id = ?",
            (datetime.now(UTC).isoformat(), payload.reason, receipt_id),
        )
        rebuild_receipt_allocations(connection, receipt["work_id"])
        connection.commit()
        return {"voided": True}

    @application.post(
        "/api/payout-operations",
        status_code=201,
        dependencies=[Depends(_require_authentication)],
    )
    def create_payout_operation(
        payload: PayoutOperationInput,
        connection: Annotated[sqlite3.Connection, Depends(_database)],
    ) -> dict[str, object]:
        if payload.participant_id is None:
            raise HTTPException(status_code=422, detail="Выберите участника выплаты.")
        allocations = [
            (item.accrual_id, _parse_money(item.amount)) for item in payload.allocations
        ]
        connection.execute("BEGIN IMMEDIATE")
        participant_ids = _payout_participant_ids(connection, allocations)
        if participant_ids != {payload.participant_id}:
            raise HTTPException(
                status_code=422,
                detail="В одной выплате укажите начисления только одного участника.",
            )
        reallocations = _payout_plan(connection, allocations)
        cursor = connection.execute(
            "INSERT INTO payout_operations (operation_date, reference) VALUES (?, ?)",
            (payload.operation_date.isoformat(), payload.reference),
        )
        operation_id = cursor.lastrowid
        connection.executemany(
            """INSERT INTO payout_allocations (operation_id, accrual_id, amount_cents)
               VALUES (?, ?, ?)""",
            [(operation_id, accrual_id, amount) for accrual_id, amount in allocations],
        )
        affected_work_ids: set[int] = set()
        for source_id, target_id, amount in reallocations:
            connection.execute(
                """INSERT INTO accrual_reallocations
                   (operation_id, source_accrual_id, target_accrual_id, amount_cents)
                   VALUES (?, ?, ?, ?)""",
                (operation_id, source_id, target_id, amount),
            )
            source_work_id = connection.execute(
                "SELECT work_id FROM accruals WHERE id = ?", (source_id,)
            ).fetchone()["work_id"]
            affected_work_ids.add(source_work_id)
        for affected_work_id in affected_work_ids:
            rebuild_receipt_allocations(connection, affected_work_id)
        connection.commit()
        return {"id": operation_id, "participant_id": payload.participant_id}

    @application.get(
        "/api/payout-operations",
        dependencies=[Depends(_require_authentication)],
    )
    def get_payout_operations(
        connection: Annotated[sqlite3.Connection, Depends(_database)],
    ) -> list[dict[str, object]]:
        return payout_operation_list(connection)

    @application.get(
        "/api/payout-operations/{operation_id}",
        dependencies=[Depends(_require_authentication)],
    )
    def get_payout_operation(
        operation_id: int,
        connection: Annotated[sqlite3.Connection, Depends(_database)],
    ) -> dict[str, object]:
        operation = connection.execute(
            """SELECT id, operation_date, reference, voided_at, void_reason
               FROM payout_operations WHERE id = ?""",
            (operation_id,),
        ).fetchone()
        if operation is None:
            raise _not_found()
        allocations = connection.execute(
            """SELECT pa.accrual_id, pa.amount_cents, a.participant_id,
                      w.project_id, p.name AS participant_name,
                      w.title AS work_title, w.reference, pr.name AS project_name
               FROM payout_allocations pa
               JOIN accruals a ON a.id = pa.accrual_id
               JOIN participants p ON p.id = a.participant_id
               JOIN works w ON w.id = a.work_id
               JOIN projects pr ON pr.id = w.project_id
               WHERE pa.operation_id = ?
               ORDER BY w.work_date DESC, p.name COLLATE NOCASE""",
            (operation_id,),
        ).fetchall()
        participant_ids = {row["participant_id"] for row in allocations}
        return {
            "id": operation["id"],
            "date": operation["operation_date"],
            "reference": operation["reference"],
            "voided_at": operation["voided_at"],
            "void_reason": operation["void_reason"],
            "participant_id": next(iter(participant_ids))
            if len(participant_ids) == 1
            else None,
            "allocations": [dict(row) for row in allocations],
        }

    @application.put(
        "/api/payout-operations/{operation_id}",
        dependencies=[Depends(_require_authentication)],
    )
    def update_payout_operation(
        operation_id: int,
        payload: PayoutOperationInput,
        connection: Annotated[sqlite3.Connection, Depends(_database)],
    ) -> dict[str, bool]:
        allocations = [
            (item.accrual_id, _parse_money(item.amount)) for item in payload.allocations
        ]
        connection.execute("BEGIN IMMEDIATE")
        operation = connection.execute(
            "SELECT voided_at FROM payout_operations WHERE id = ?", (operation_id,)
        ).fetchone()
        if operation is None:
            raise _not_found()
        if operation["voided_at"] is not None:
            raise HTTPException(status_code=409, detail="Операция уже отменена.")
        existing_participant_ids = {
            row["participant_id"]
            for row in connection.execute(
                """SELECT DISTINCT a.participant_id FROM payout_allocations pa
                   JOIN accruals a ON a.id = pa.accrual_id
                   WHERE pa.operation_id = ?""",
                (operation_id,),
            ).fetchall()
        }
        participant_ids = _payout_participant_ids(connection, allocations)
        if payload.participant_id is not None:
            if participant_ids != {payload.participant_id}:
                raise HTTPException(
                    status_code=422,
                    detail="В одной выплате укажите начисления только одного участника.",
                )
        elif not participant_ids.issubset(existing_participant_ids):
            raise HTTPException(
                status_code=422,
                detail="Выберите участника для новой выплаты.",
            )
        affected_work_ids = {
            row["work_id"]
            for row in connection.execute(
                """SELECT DISTINCT a.work_id FROM payout_allocations pa
                   JOIN accruals a ON a.id = pa.accrual_id
                   WHERE pa.operation_id = ?
                   UNION
                   SELECT DISTINCT a.work_id FROM accrual_reallocations ar
                   JOIN accruals a ON a.id = ar.source_accrual_id
                   WHERE ar.operation_id = ?""",
                (operation_id, operation_id),
            ).fetchall()
        }
        connection.execute(
            "DELETE FROM accrual_reallocations WHERE operation_id = ?",
            (operation_id,),
        )
        connection.execute(
            "DELETE FROM payout_allocations WHERE operation_id = ?", (operation_id,)
        )
        for affected_work_id in affected_work_ids:
            rebuild_receipt_allocations(connection, affected_work_id)
        reallocations = _payout_plan(
            connection,
            allocations,
            excluded_operation_id=operation_id,
            transfer_overpayments=False,
        )
        connection.execute(
            "UPDATE payout_operations SET operation_date = ?, reference = ? WHERE id = ?",
            (payload.operation_date.isoformat(), payload.reference, operation_id),
        )
        connection.executemany(
            """INSERT INTO payout_allocations (operation_id, accrual_id, amount_cents)
               VALUES (?, ?, ?)""",
            [(operation_id, accrual_id, amount) for accrual_id, amount in allocations],
        )
        for accrual_id, _ in allocations:
            work_id = connection.execute(
                "SELECT work_id FROM accruals WHERE id = ?", (accrual_id,)
            ).fetchone()["work_id"]
            affected_work_ids.add(work_id)
        for source_id, target_id, amount in reallocations:
            connection.execute(
                """INSERT INTO accrual_reallocations
                   (operation_id, source_accrual_id, target_accrual_id, amount_cents)
                   VALUES (?, ?, ?, ?)""",
                (operation_id, source_id, target_id, amount),
            )
            source_work_id = connection.execute(
                "SELECT work_id FROM accruals WHERE id = ?", (source_id,)
            ).fetchone()["work_id"]
            affected_work_ids.add(source_work_id)
        for affected_work_id in affected_work_ids:
            rebuild_receipt_allocations(connection, affected_work_id)
        connection.commit()
        return {"updated": True}

    @application.post(
        "/api/payout-operations/{operation_id}/void",
        dependencies=[Depends(_require_authentication)],
    )
    def void_payout_operation(
        operation_id: int,
        payload: VoidInput,
        connection: Annotated[sqlite3.Connection, Depends(_database)],
    ) -> dict[str, bool]:
        connection.execute("BEGIN IMMEDIATE")
        operation = connection.execute(
            "SELECT voided_at FROM payout_operations WHERE id = ?", (operation_id,)
        ).fetchone()
        if operation is None:
            raise _not_found()
        if operation["voided_at"] is not None:
            raise HTTPException(status_code=409, detail="Операция уже отменена.")
        affected_work_ids = {
            row["work_id"]
            for row in connection.execute(
                """SELECT DISTINCT a.work_id FROM payout_allocations pa
                   JOIN accruals a ON a.id = pa.accrual_id
                   WHERE pa.operation_id = ?
                   UNION
                   SELECT DISTINCT a.work_id FROM accrual_reallocations ar
                   JOIN accruals a ON a.id = ar.source_accrual_id
                   WHERE ar.operation_id = ?""",
                (operation_id, operation_id),
            ).fetchall()
        }
        connection.execute(
            "UPDATE payout_operations SET voided_at = ?, void_reason = ? WHERE id = ?",
            (datetime.now(UTC).isoformat(), payload.reason, operation_id),
        )
        for affected_work_id in affected_work_ids:
            rebuild_receipt_allocations(connection, affected_work_id)
        connection.commit()
        return {"voided": True}

    @application.delete(
        "/api/payout-operations/{operation_id}",
        dependencies=[Depends(_require_authentication)],
    )
    def prevent_payout_deletion(operation_id: int) -> None:
        raise HTTPException(
            status_code=405,
            detail="Операцию выплаты можно отменить с указанием причины.",
            headers={"Allow": "POST"},
        )

    return application


app = create_app()
