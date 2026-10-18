"""Agent service. Runs the assistant loop for pypsa-app.

Lives in the same repo and image but is its own FastAPI app, started with
`uvicorn pypsa_app.backend.agent.main:app`. It talks to exactly two things,
the pypsa-app API and the LLM provider.
"""
