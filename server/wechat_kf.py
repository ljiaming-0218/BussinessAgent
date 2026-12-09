import base64
import binascii
import json
import logging
import re
from dataclasses import dataclass
from hashlib import sha1
from hmac import compare_digest
from os import getenv
from threading import Lock
from time import monotonic, time
from typing import TYPE_CHECKING, Self
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from xml.etree import ElementTree

from database.wechat_kf import WeChatAccount, WeChatTarget

from .channels import DeliveryReceipt

if TYPE_CHECKING:
    from database.repository import ConversationRepository
    from .service import ConversationService


logger = logging.getLogger(__name__)
_IDENTIFIER = re.compile(r"[A-Za-z0-9_-]{1,128}")
_XML_LIMIT = 65536


class InvalidWeChatCallback(ValueError):
    pass


class WeChatApiError(RuntimeError):
    def __init__(self, code: int):
        super().__init__(f"WeChat API error {code}")
        self.code = code


@dataclass(frozen=True)
class WeChatConfig:
    account: WeChatAccount
    secret: str
    callback_token: str
    aes_key: bytes

    @classmethod
    def from_env(cls) -> Self | None:
        if getenv("BUSSINESS_AGENT_WECHAT_KF_ENABLED", "").strip().lower() not in ("true", "1"):
            return None
        prefix = "BUSSINESS_AGENT_WECHAT_KF_"
        names = ("CORP_ID", "OPEN_KFID", "SHOP_ID", "SECRET", "CALLBACK_TOKEN", "ENCODING_AES_KEY")
        values = [getenv(prefix + key, "").strip() for key in names]
        if any(not value or value.startswith("<") for value in values):
            raise RuntimeError("Configure all BUSSINESS_AGENT_WECHAT_KF_* credentials and account fields.")
        corp, kfid, shop, secret, token, encoded_key = values
        if not all(_IDENTIFIER.fullmatch(value) for value in (corp, kfid, shop, token)):
            raise RuntimeError("WeChat account identifiers and the callback token must use letters, digits, '-' or '_'.")
        try:
            key = base64.b64decode(encoded_key + "=", validate=True)
        except (ValueError, binascii.Error):
            raise RuntimeError("Invalid WeChat EncodingAESKey.") from None
        if len(encoded_key) != 43 or len(key) != 32:
            raise RuntimeError("Invalid WeChat EncodingAESKey.")
        try:
            import cryptography  # noqa: F401
        except ImportError:
            raise RuntimeError("Install the wechat-kf project extra to enable the WeChat callback.") from None
        return cls(WeChatAccount(corp, kfid, shop), secret, token, key)

    def decrypt_callback(self, signature: str, timestamp: str, nonce: str, encrypted: str) -> bytes:
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

        try:
            if (
                len(timestamp) > 12 or not timestamp.isascii() or not timestamp.isdecimal()
                or abs(time() - int(timestamp)) > 600 or not _IDENTIFIER.fullmatch(nonce)
                or not re.fullmatch(r"[0-9a-f]{40}", signature) or not 1 <= len(encrypted) <= _XML_LIMIT
            ):
                raise ValueError
            expected = sha1("".join(sorted((self.callback_token, timestamp, nonce, encrypted))).encode()).hexdigest()
            if not compare_digest(expected, signature):
                raise ValueError
            data = base64.b64decode(encrypted, validate=True)
            decryptor = Cipher(algorithms.AES(self.aes_key), modes.CBC(self.aes_key[:16])).decryptor()
            framed = decryptor.update(data) + decryptor.finalize()
            padding = framed[-1]
            if not 1 <= padding <= 32 or framed[-padding:] != bytes([padding]) * padding:
                raise ValueError
            plain = framed[:-padding]
            if len(plain) < 20:
                raise ValueError
            end = 20 + int.from_bytes(plain[16:20], "big")
            if end > len(plain) or not compare_digest(plain[end:], self.account.corp_id.encode()):
                raise ValueError
            return plain[20:end]
        except (ValueError, IndexError, binascii.Error):
            raise InvalidWeChatCallback from None


def parse_xml(data: bytes) -> ElementTree.Element:
    try:
        text = data.decode("utf-8")
        if len(data) > _XML_LIMIT or "<!DOCTYPE" in text or "<!ENTITY" in text:
            raise ValueError
        root = ElementTree.fromstring(text)
        if root.tag != "xml":
            raise ValueError
        return root
    except (UnicodeError, ValueError, ElementTree.ParseError):
        raise InvalidWeChatCallback from None


class WeChatKfClient:
    def __init__(self, config: WeChatConfig):
        self.config = config
        self._token: str | None = None
        self._token_expires = 0.0
        self._token_lock = Lock()

    @staticmethod
    def _request(path: str, query: dict, payload: dict | None = None) -> dict:
        request = Request(
            f"https://qyapi.weixin.qq.com/cgi-bin/{path}?{urlencode(query)}",
            data=json.dumps(payload, ensure_ascii=False).encode() if payload is not None else None,
            headers={"Content-Type": "application/json"},
        )
        try:
            with urlopen(request, timeout=4) as response:
                result = json.loads(response.read(2_000_000))
        except (OSError, ValueError):
            raise TimeoutError("WeChat API request could not be confirmed") from None
        if not isinstance(result, dict) or type(result.get("errcode")) is not int:
            raise TimeoutError("WeChat API response could not be confirmed")
        if result["errcode"] != 0:
            raise WeChatApiError(result["errcode"])
        return result

    def _access_token(self, stale: str | None = None) -> str:
        with self._token_lock:
            if self._token and self._token != stale and self._token_expires > monotonic():
                return self._token
            result = self._request("gettoken", {"corpid": self.config.account.corp_id, "corpsecret": self.config.secret})
            token, lifetime = result.get("access_token"), result.get("expires_in")
            if not isinstance(token, str) or not token or type(lifetime) is not int or lifetime <= 0:
                raise TimeoutError("WeChat API token response could not be confirmed")
            self._token = token
            self._token_expires = monotonic() + max(1, lifetime - 60)
            return token

    def _call(self, path: str, payload: dict) -> dict:
        token = self._access_token()
        try:
            return self._request(path, {"access_token": token}, payload)
        except WeChatApiError as error:
            if error.code not in (40014, 42001):
                raise
        return self._request(path, {"access_token": self._access_token(stale=token)}, payload)

    def sync_page(self, cursor: str | None, callback_token: str | None) -> tuple[str, bool, list[dict]]:
        payload: dict = {"open_kfid": self.config.account.open_kfid, "limit": 20}
        if cursor is not None:
            payload["cursor"] = cursor
        if callback_token is not None:
            payload["token"] = callback_token
        result = self._call("kf/sync_msg", payload)
        next_cursor, more, messages = result.get("next_cursor"), result.get("has_more"), result.get("msg_list", [])
        if (
            not isinstance(next_cursor, str) or len(next_cursor) > 128 or more not in (0, 1)
            or not isinstance(messages, list) or any(not isinstance(message, dict) for message in messages)
            or (more and (not next_cursor or next_cursor == cursor))
        ):
            raise ValueError("Invalid WeChat sync page")
        return next_cursor, bool(more), messages

    def send_text(self, target: WeChatTarget, text: str, message_id: str) -> DeliveryReceipt:
        if target.account != self.config.account:
            return DeliveryReceipt(False, "failed", error="wechat_account_unavailable")
        if not 1 <= len(text.encode("utf-8")) <= 2048:
            return DeliveryReceipt(False, "failed", error="wechat_text_size")
        try:
            result = self._call("kf/send_msg", {
                "open_kfid": target.account.open_kfid, "touser": target.external_userid,
                "msgid": message_id, "msgtype": "text", "text": {"content": text},
            })
        except WeChatApiError as error:
            return DeliveryReceipt(False, "failed", channel_message_id=message_id, error=f"wechat_api_{error.code}")
        if result.get("msgid") != message_id:
            raise TimeoutError("WeChat returned an unexpected message identifier")
        return DeliveryReceipt(True, "sent", channel_message_id=message_id)


class WeChatSyncWorker:
    def __init__(self, client: WeChatKfClient, repository: "ConversationRepository", service: "ConversationService"):
        self.client = client
        self.repository = repository
        self.service = service

    def process_next(self) -> bool:
        account = self.client.config.account
        sync = self.repository.claim_wechat_sync(account)
        if sync is None:
            return False
        try:
            next_cursor, more, messages = self.client.sync_page(sync.cursor, sync.callback_token)
            self._apply_messages(messages, int(sync.activation_time.timestamp()))
        except Exception as error:
            logger.warning("WeChat customer service sync deferred: %s", type(error).__name__)
            self.repository.finish_wechat_sync(account, sync, sync.cursor, more=False, retry=True)
        else:
            self.repository.finish_wechat_sync(account, sync, next_cursor or sync.cursor, more=more, retry=False)
        return True

    def _apply_messages(self, messages: list[dict], activated_at: int) -> None:
        account = self.client.config.account
        for message in messages:
            event = message.get("event") if message.get("msgtype") == "event" else None
            payload = event if isinstance(event, dict) else message
            external_id = payload.get("external_userid")
            sent_at = message.get("send_time")
            if (
                payload.get("open_kfid") != account.open_kfid or not isinstance(external_id, str)
                or not _IDENTIFIER.fullmatch(external_id) or type(sent_at) is not int or sent_at < activated_at
            ):
                continue
            target = WeChatTarget(account, external_id)
            if message.get("origin") == 3 and message.get("msgtype") == "text":
                text = message.get("text")
                text = text.get("content") if isinstance(text, dict) else None
                msgid = message.get("msgid")
                if isinstance(text, str) and text.strip() and len(text) <= 2000 and "\x00" not in text and (
                    isinstance(msgid, str) and 1 <= len(msgid) <= 128 and "\x00" not in msgid
                ):
                    self.service.record_wechat_text(target, msgid, text.strip())
            elif message.get("origin") == 5 or payload.get("event_type") == "session_status_change":
                self.repository.pause_wechat_conversation(target)
            elif payload.get("event_type") == "msg_send_fail":
                failed_id = payload.get("fail_msgid")
                if isinstance(failed_id, str) and re.fullmatch(r"[a-f0-9]{32}", failed_id):
                    self.repository.record_wechat_failure(target, failed_id)
