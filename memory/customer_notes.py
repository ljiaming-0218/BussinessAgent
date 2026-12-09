import argparse
import json
from datetime import timedelta
from getpass import getuser
from os import getenv
from pathlib import Path
from uuid import UUID

from dotenv import load_dotenv
from psycopg import Error

from database.repository import (
    DEMO_PRODUCT_SPECS,
    ConversationNotFoundError,
    ConversationRepository,
    CustomerNoteSourceError,
    ProductNotFoundError,
)


def main() -> None:
    parser = argparse.ArgumentParser(description="记录本地操作员已经核实的演示顾客商品记忆。")
    parser.add_argument("--conversation-id", type=UUID, required=True)
    parser.add_argument("--source-message-id", type=UUID, required=True, help="顾客确认商品的入站消息 UUID")
    parser.add_argument("--product-id", choices=[spec[0] for spec in DEMO_PRODUCT_SPECS], required=True)
    parser.add_argument("--valid-days", type=int, default=30)
    args = parser.parse_args()
    if args.valid_days <= 0:
        parser.error("--valid-days 必须大于 0")

    load_dotenv(Path.cwd() / ".env")
    database_url = getenv("BUSSINESS_AGENT_DATABASE_URL")
    if not database_url:
        parser.error("请配置 BUSSINESS_AGENT_DATABASE_URL")
    repository = ConversationRepository(database_url)
    try:
        note = repository.confirm_customer_product(
            args.conversation_id,
            args.source_message_id,
            args.product_id,
            getuser(),
            validity=timedelta(days=args.valid_days),
        )
    except ConversationNotFoundError:
        parser.exit(1, "找不到该演示会话。\n")
    except CustomerNoteSourceError:
        parser.exit(1, "请选择同一个演示会话中的顾客入站消息。\n")
    except ProductNotFoundError:
        parser.exit(1, "找不到该演示商品。\n")
    except (ValueError, OverflowError):
        parser.exit(1, "请检查操作员身份和有效期。\n")
    except Error:
        parser.exit(1, "保存失败。请确认 PostgreSQL 正常运行，并已重启更新后的 FastAPI。\n")

    print(json.dumps({
        "note_id": note.note_id,
        "product_id": note.product_id,
        "expires_at": note.expires_at.isoformat(),
        "supersedes_note_id": note.supersedes_note_id,
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
