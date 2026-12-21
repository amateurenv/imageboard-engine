"""подача жалоб на публикации"""

from typing import Annotated

from fastapi import APIRouter, Header, HTTPException, Request, Response

from app.api.dependencies import (
    OptionalCurrentUserDependency,
    PostgresPoolDependency,
    SpamServiceDependency,
    get_client_ip,
    require_csrf,
)
from app.core.security import SESSION_COOKIE, hash_token
from app.schemas.reports import ReportCreate
from app.services.reports import submit_report

router = APIRouter(tags=["reports"])


@router.post("/reports", status_code=204)
async def report_publication(
    body: ReportCreate,
    request: Request,
    pool: PostgresPoolDependency,
    spam: SpamServiceDependency,
    user: OptionalCurrentUserDependency,
    guest_token: Annotated[str | None, Header(alias="X-Report-Guest-Token")] = None,
) -> Response:
    if user is not None:
        await require_csrf(request)
    elif request.cookies.get(SESSION_COOKIE):
        raise HTTPException(401, detail="invalid session")
    elif (
        guest_token is None
        or len(guest_token) != 43
        or not all(c.isascii() and (c.isalnum() or c in "-_") for c in guest_token)
    ):
        raise HTTPException(422, detail="invalid guest token")
    guest_hash = hash_token(guest_token) if user is None and guest_token else None
    await submit_report(
        pool, spam, body, get_client_ip(request), user.id if user else None, guest_hash
    )
    return Response(status_code=204, headers={"Cache-Control": "no-store"})
