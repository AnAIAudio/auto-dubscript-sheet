"""python -m ct.web으로 웹 애플리케이션을 시작한다."""

from ct.ui.routes import app


def main():
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8790, log_level="warning")


if __name__ == "__main__":
    main()
