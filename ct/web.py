"""Start the web application with python -m ct.web."""

from ct.ui.routes import app


def main():
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8790, log_level="warning")


if __name__ == "__main__":
    main()
