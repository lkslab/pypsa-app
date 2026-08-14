"""Agent service FastAPI app."""

from fastapi import FastAPI

app = FastAPI(title="pypsa-app agent service")


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}
