"""厂商对账独立于月结接口，由治理路由统一挂载系统管理员依赖。"""

from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import Field
from sqlalchemy.exc import IntegrityError

from app.gateway.auth.repositories.sqlite import SQLiteUserRepository
from app.gateway.deps import get_user_repository
from app.gateway.organization import vendor_billing as vendor
from app.gateway.organization.billing import MONTH
from app.gateway.organization.controls import operator
from app.gateway.organization.vendor_matching import Bill, Redacted
from app.gateway.sensitive_input import SensitiveInputRoute

router = APIRouter(prefix="/billing/vendor", route_class=SensitiveInputRoute)


class ConfirmedBill(Redacted):
    bill: Bill
    digest: str = Field(pattern="^[a-f0-9]{64}$")
    redacted: Literal[True]


@router.post("/preview")
async def vendor_preview(body: Bill, repo: SQLiteUserRepository = Depends(get_user_repository)):
    async with repo.session_factory() as db:
        return await vendor.preview(db, body)


@router.post("/import")
async def import_vendor_bill(body: ConfirmedBill, repo: SQLiteUserRepository = Depends(get_user_repository)):
    try:
        async with repo.session_factory.begin() as db:
            await repo._serialize_account_role_mutation(db)
            return await vendor.save(db, body.bill, body.digest, operator.get())
    except IntegrityError:
        raise HTTPException(409, "账单记录有冲突，请刷新后重新核对") from None


@router.get("")
async def vendor_history(month: str = Query(pattern=MONTH), page: int = Query(1, ge=1), repo: SQLiteUserRepository = Depends(get_user_repository)):
    async with repo.session_factory() as db:
        return await vendor.history(db, month, page)


@router.post("/{check_id}/resolve")
async def resolve_vendor_check(check_id: UUID, body: vendor.Decision, repo: SQLiteUserRepository = Depends(get_user_repository)):
    async with repo.session_factory.begin() as db:
        await repo._serialize_account_role_mutation(db)
        return await vendor.resolve(db, str(check_id), body, operator.get())
