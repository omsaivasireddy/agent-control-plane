from typing import Annotated

from fastapi import APIRouter, Depends

from app.core.security import Principal, get_principal
from app.schemas import PrincipalOut

router = APIRouter(prefix="/v1", tags=["auth"])


@router.get("/me", response_model=PrincipalOut)
async def me(principal: Annotated[Principal, Depends(get_principal)]) -> PrincipalOut:
    return PrincipalOut(
        tenant_id=principal.tenant_id,
        api_key_id=principal.api_key_id,
        role=principal.role,
        auth_method=principal.auth_method,
    )
