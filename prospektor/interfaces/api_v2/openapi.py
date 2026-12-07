"""The OpenAPI document of API v2, built without Postgres or Redis.

`python -m prospektor.interfaces.api_v2.openapi` rewrites `docs/api/openapi.json`, the snapshot the
web client's types are generated from; `--check` fails when it is stale.
"""

import argparse
import base64
import json
import sys
from pathlib import Path
from typing import Any

from prospektor.core.crypto import generate_key
from prospektor.interfaces.api_v2.app import create_app
from prospektor.interfaces.api_v2.resources import Resources
from prospektor.interfaces.api_v2.settings import ApiSettings

SNAPSHOT = Path("docs/api/openapi.json")


def _settings() -> ApiSettings:
    """Fixed values: the document must not depend on the environment it is generated in."""
    return ApiSettings(
        _env_file=None,
        env="dev",
        database_url="postgresql://unused",
        redis_url="redis://unused",
        secret_key=base64.b64encode(bytes(32)).decode(),
        credentials_keys=f"k1:{generate_key()}",
    )  # type: ignore[call-arg]


def document() -> dict[str, Any]:
    return create_app(resources=Resources(settings=_settings())).openapi()


def render() -> str:
    return json.dumps(document(), indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Write the OpenAPI document of API v2.")
    parser.add_argument("path", nargs="?", type=Path, default=SNAPSHOT)
    parser.add_argument("--check", action="store_true", help="fail when the file differs from the running API")
    args = parser.parse_args(argv)
    rendered = render()
    if args.check:
        if not args.path.exists() or args.path.read_text(encoding="utf-8") != rendered:
            print(f"{args.path} is stale: run `python -m prospektor.interfaces.api_v2.openapi`", file=sys.stderr)
            return 1
        return 0
    args.path.write_text(rendered, encoding="utf-8")
    print(f"Wrote {args.path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
