"""Start Order Desk: python -m orderdesk (reads ../settings.toml or $ORDERDESK_SETTINGS)."""

import uvicorn

from .main import create_app
from .settings import load


def main() -> None:
    settings = load()
    print(f"Order Desk: http://{settings.host}:{settings.port}  data: {settings.data_dir}")
    uvicorn.run(create_app(settings), host=settings.host, port=settings.port, log_level="info")


if __name__ == "__main__":
    main()
