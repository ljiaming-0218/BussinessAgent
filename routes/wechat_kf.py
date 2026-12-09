from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import PlainTextResponse

from server.wechat_kf import InvalidWeChatCallback, WeChatConfig, parse_xml


router = APIRouter(prefix="/api/v1/channels/wechat-kf")
Signature = Annotated[str, Query(min_length=40, max_length=40)]
Timestamp = Annotated[str, Query(min_length=1, max_length=12)]
Nonce = Annotated[str, Query(min_length=1, max_length=128)]


def _config(request: Request) -> WeChatConfig:
    config = getattr(request.app.state, "wechat_kf_config", None)
    if config is None:
        raise HTTPException(status_code=404, detail="Channel is unavailable")
    return config


@router.get("/callback", response_class=PlainTextResponse)
def verify_callback(
    request: Request, msg_signature: Signature, timestamp: Timestamp, nonce: Nonce,
    echostr: Annotated[str, Query(min_length=1, max_length=4096)],
) -> PlainTextResponse:
    config = _config(request)
    try:
        challenge = config.decrypt_callback(msg_signature, timestamp, nonce, echostr)
    except InvalidWeChatCallback as error:
        raise HTTPException(status_code=403, detail="Invalid WeChat callback") from error
    return PlainTextResponse(challenge, headers={"Cache-Control": "no-store"})


@router.post("/callback", response_class=PlainTextResponse)
async def receive_callback(request: Request, msg_signature: Signature, timestamp: Timestamp, nonce: Nonce) -> str:
    config = _config(request)
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > 65536:
            raise HTTPException(status_code=413, detail="WeChat callback is too large")
        body.extend(chunk)
    try:
        encrypted = parse_xml(bytes(body)).findtext("Encrypt", default="")
        event = parse_xml(config.decrypt_callback(msg_signature, timestamp, nonce, encrypted))
        if event.findtext("ToUserName") != config.account.corp_id:
            raise InvalidWeChatCallback
    except InvalidWeChatCallback as error:
        raise HTTPException(status_code=403, detail="Invalid WeChat callback") from error
    if (
        event.findtext("MsgType") == "event" and event.findtext("Event") == "kf_msg_or_event"
        and event.findtext("OpenKfId") == config.account.open_kfid
    ):
        token = event.findtext("Token", default="")
        if not 1 <= len(token) <= 256 or not token.isascii() or not token.isprintable():
            raise HTTPException(status_code=422, detail="Invalid WeChat notification")
        repository = request.app.state.conversation_repository
        await run_in_threadpool(repository.notify_wechat, config.account, token)
    return "success"
