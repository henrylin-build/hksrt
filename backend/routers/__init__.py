"""FastAPI route modules for HKSRT."""

from .hardsubs import router as hardsubs_router
from .projects import router as projects_router
from .subtitles import router as subtitles_router
from .system import router as system_router

__all__ = [
    "hardsubs_router",
    "projects_router",
    "subtitles_router",
    "system_router",
]
