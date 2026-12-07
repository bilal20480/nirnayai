"""Create backend/.env with fresh random keys (run once for local development).

Usage:  python scripts/init_env.py          (refuses to overwrite an existing .env)
        python scripts/init_env.py --force  (rotates keys: existing encrypted data becomes unreadable)
"""

import base64
import secrets
import sys
from pathlib import Path

ENV_PATH = Path(__file__).resolve().parents[1] / ".env"


def new_key() -> str:
    return base64.urlsafe_b64encode(secrets.token_bytes(32)).decode()


def main() -> None:
    if ENV_PATH.exists() and "--force" not in sys.argv:
        print(f"{ENV_PATH} already exists; use --force to replace it.")
        return
    ENV_PATH.write_text(
        "NIRNAY_ENV=dev\n"
        f"NIRNAY_DATA_KEY={new_key()}\n"
        f"NIRNAY_HMAC_KEY={new_key()}\n"
        f"NIRNAY_VAULT_KEY={new_key()}\n"
        f"NIRNAY_BLOB_KEY={new_key()}\n",
        encoding="utf-8",
    )
    print(f"Wrote {ENV_PATH}")


if __name__ == "__main__":
    main()
