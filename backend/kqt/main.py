"""Entry point: `python -m kqt.main` (or uvicorn kqt.api.app:app)."""
import uvicorn


def main():
    uvicorn.run("kqt.api.app:app", host="127.0.0.1", port=8000, log_level="info")


if __name__ == "__main__":
    main()
