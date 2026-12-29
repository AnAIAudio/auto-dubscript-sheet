from fastapi import APIRouter, Request

from ct.services import claude_usage

router = APIRouter(prefix="/api/usage")


@router.get("")
def usage(request: Request, show: str | None = None, ep: int | None = None):
    """로그인한 사용자의 Claude 호출 수, 토큰, 금액을 작품·회차·단계별로 돌려준다."""
    return claude_usage.summary(request.state.user["id"], show, ep)
