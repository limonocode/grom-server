"""One worker per SQLite store. No upstream calls in check or demo mode."""

import argparse
import json
import os
from dataclasses import replace
from pathlib import Path
from urllib.parse import urlsplit

import uvicorn

from .accounts import Store
from .app import create_app
from .config import LOCAL, Config


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--demo", action="store_true", help="Disposable, loopback-only demo")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", default=8080, type=int)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--invite-owner", action="store_true")
    mode.add_argument("--backup", type=Path)
    mode.add_argument(
        "--sync-voices",
        type=int,
        metavar="MAX_SAMPLES",
        help="Refresh catalog and generate up to this many missing previews (paid)",
    )
    args = parser.parse_args()
    os.umask(0o077)
    config = Config.from_env(demo=args.demo)
    if args.demo:
        if args.host != "127.0.0.1":
            parser.error("Demo must stay on 127.0.0.1")
        config = replace(config, public_url=f"http://127.0.0.1:{args.port}")
    if args.sync_voices is not None:
        from .voices import refresh

        print(json.dumps(refresh(config, args.sync_voices)))
        return
    if args.check:
        from .gateway.opus import Encoder

        with Encoder(16000) as enc:
            enc.encode(bytes(1920))
        print(
            json.dumps(
                {
                    "backend": config.backend,
                    "persistent": config.db_path != ":memory:",
                    "opus": True,
                    "idle_seconds": config.idle_timeout_s,
                    "voice": config.voice,
                }
            )
        )
        return
    if args.invite_owner or args.backup:
        if config.db_path == ":memory:":
            parser.error("Set GROKBOARD_DB and GB_MASTER_KEY first")
        if args.backup and not Path(config.db_path).is_file():
            parser.error("Database missing")
        store = Store(config.db_path, master_key=config.master_key, key_dir=config.key_dir)
        try:
            if args.invite_owner:
                if store.user_ids():
                    parser.error("Already provisioned")
                with store.db:
                    store.db.execute("DELETE FROM invitations WHERE role='owner'")
                print(store.invite("owner", ttl=900))
            else:
                store.backup(args.backup)
                print("Verified SQLite backup. Protect the independent key vault separately.")
        finally:
            store.close()
        return
    if args.host not in LOCAL and (
        config.db_path == ":memory:" or urlsplit(config.public_url).scheme != "https"
    ):
        parser.error("Require persistent storage and an HTTPS public origin behind a proxy")
    uvicorn.run(
        create_app(config),
        host=args.host,
        port=args.port,
        access_log=False,
        ws="websockets-sansio",
        ws_max_size=65536,
        timeout_graceful_shutdown=5,
    )


if __name__ == "__main__":
    main()
