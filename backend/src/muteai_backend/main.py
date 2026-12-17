"""FastAPI entry point."""

from fastapi import FastAPI

from muteai_backend.jobs import router as jobs_router

app = FastAPI(title="MuteAI")
app.include_router(jobs_router)


@app.get("/health")
def health() -> dict[str, str]:
    """Report whether the API process is accepting requests."""
    return {"status": "ok"}
