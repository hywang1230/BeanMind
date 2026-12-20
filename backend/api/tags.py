"""v5 tags & projects endpoints (ASCII slug <-> Chinese display name mapping)."""

from typing import Literal

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from backend.ledger.coordinator import LedgerTransactionCoordinator
from backend.services.v5_summary import ProjectionDirty
from backend.services.v5_tags import create_tag_label, list_tags, tag_timeline, update_tag_label


class TagCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["tag", "link"] = "tag"
    display_name: str = Field(min_length=1, max_length=40)
    slug: str | None = Field(default=None, max_length=60)
    color: str | None = Field(default=None, max_length=24)


class TagPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    display_name: str = Field(min_length=1, max_length=40)
    color: str | None = Field(default=None, max_length=24)


def register_tags(app: FastAPI, writer: LedgerTransactionCoordinator):
    @app.get("/api/v1/tags")
    def get_tags(kind: Literal["tag", "link"] | None = None):
        try:
            return list_tags(writer.projection, kind=kind)
        except ProjectionDirty:
            return JSONResponse({"code": "PROJECTION_DIRTY"}, status_code=503)

    @app.post("/api/v1/tags")
    def post_tag(payload: TagCreate):
        try:
            return create_tag_label(
                writer.projection,
                kind=payload.kind,
                display_name=payload.display_name,
                custom_slug=payload.slug,
                color=payload.color,
            )
        except ValueError:
            return JSONResponse({"code": "INVALID_TAG"}, status_code=422)

    @app.patch("/api/v1/tags/{kind}/{slug_val}")
    def patch_tag(kind: Literal["tag", "link"], slug_val: str, payload: TagPatch):
        try:
            return update_tag_label(
                writer.projection,
                kind,
                slug_val,
                display_name=payload.display_name,
                color=payload.color,
            )
        except ValueError:
            return JSONResponse({"code": "INVALID_TAG"}, status_code=422)

    @app.get("/api/v1/tags/{kind}/{slug_val}/summary")
    def get_tag_summary(kind: Literal["tag", "link"], slug_val: str):
        try:
            return tag_timeline(writer.projection, kind, slug_val)
        except ProjectionDirty:
            return JSONResponse({"code": "PROJECTION_DIRTY"}, status_code=503)
        except ValueError:
            return JSONResponse({"code": "INVALID_TAG"}, status_code=422)
