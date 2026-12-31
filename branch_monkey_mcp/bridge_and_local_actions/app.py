"""
FastAPI application setup for the local server.

This module creates the FastAPI app, configures middleware, and sets up routes.
"""

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from .local_access import LocalAccessMiddleware, allowed_origins
from .routes import main_router

# Create the FastAPI app
app = FastAPI(
    title="Kompany Local Agent Server",
    description="Local server for running Claude Code agents",
    version="0.2.0"
)

# No other site may read from or call this server (see local_access.py)
app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins(),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.add_middleware(LocalAccessMiddleware)  # added last, so it runs first

# Include main router (all routes)
app.include_router(main_router)

# Include project discovery router
from ..project_discovery import router as project_discovery_router
app.include_router(project_discovery_router)


def run_server(port: int = 18081, host: str = "127.0.0.1"):
    """Run the FastAPI server."""
    import uvicorn
    from ..computer_runtime import guest_fence
    guest_fence.RELAY_PORT = port
    print(f"\n[Server] Starting local agent server on http://{host}:{port}")
    uvicorn.run(app, host=host, port=port, log_level="warning")
