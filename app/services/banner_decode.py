"""ограниченный дочерний процесс нормализации шапки"""

import os
import resource
import sys


def main() -> int:
    if sys.platform != "linux" and not (
        sys.platform == "darwin" and os.environ.get("APP_ENV") == "development"
    ):
        return 3
    from app.services.branding import BANNER_LIMIT, normalize_banner

    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_CPU, (5, 5))
    if sys.platform == "linux":
        resource.setrlimit(resource.RLIMIT_AS, (512 * 1024**2, 512 * 1024**2))
    data = sys.stdin.buffer.read(BANNER_LIMIT + 1)
    try:
        result = normalize_banner(data)
    except ValueError:
        return 2
    sys.stdout.buffer.write(result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
