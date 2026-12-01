"""Aggregate v1 API router."""

from fastapi import APIRouter

from app.api.v1 import admin_storage, analyses, applications, auth, documents, health, settings

api_router = APIRouter()
api_router.include_router(health.router)
api_router.include_router(auth.router)
api_router.include_router(applications.router)
api_router.include_router(documents.router)
api_router.include_router(analyses.router)
api_router.include_router(settings.router)
api_router.include_router(admin_storage.router)
