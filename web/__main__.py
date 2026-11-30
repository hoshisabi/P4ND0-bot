"""Run the wishlist admin page on this machine only: ``uv run --group web python -m web``."""

import argparse

import uvicorn


def main() -> None:
    parser = argparse.ArgumentParser(description="Local wishlist admin page (binds to 127.0.0.1 only).")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--reload", action="store_true", help="Restart on code changes")
    args = parser.parse_args()
    uvicorn.run("web.app:app", host="127.0.0.1", port=args.port, reload=args.reload)


if __name__ == "__main__":
    main()
