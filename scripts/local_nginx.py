"""конфигурация локального nginx из production маршрутов медиа"""

import argparse
import re
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--media-root", required=True, type=Path)
    parser.add_argument("--port", type=int, default=8081)
    parser.add_argument("--api-port", type=int, default=8000)
    args = parser.parse_args()
    media = str(args.media_root.resolve())
    if not re.fullmatch(r"/[a-zA-Z0-9_./-]+", media):
        parser.error("путь медиа содержит недопустимые для nginx символы")
    if any(not 1 <= port <= 65535 for port in (args.port, args.api_port)):
        parser.error("неверный порт")

    template = (Path(__file__).resolve().parents[1] / "deploy/nginx.conf.example").read_text()
    # используем все location второго server, включая WebSocket и общий прокси
    start = template.index("    # подставь абсолютный production путь MEDIA_STORAGE_ROOT")
    routes = template[start:template.rindex("}")].replace("/srv/imageboard-media", media)
    routes = routes.replace("http://127.0.0.1:8000", f"http://127.0.0.1:{args.api_port}")
    routes = routes.replace("Host $host;", "Host $http_host;")
    print(f"""worker_processes 1;
pid nginx.pid;
error_log nginx-error.log;
events {{ worker_connections 128; }}
http {{
    access_log off;
    server {{
        listen 127.0.0.1:{args.port};
        client_max_body_size 21m;
{routes}
    }}
}}""")


if __name__ == "__main__":
    main()
