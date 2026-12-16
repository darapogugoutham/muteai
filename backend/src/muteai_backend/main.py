"""FastAPI entry point."""

from fastapi import FastAPI

app = FastAPI(title="MuteAI")


@app.get("/health")
def health() -> dict[str, str]:
    """Report whether the API process is accepting requests."""
    return {"status": "ok"}
