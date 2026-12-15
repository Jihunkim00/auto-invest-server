from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db.database import get_db
from app.db.models import User
from app.services import strategy_preview_service as previews
from app.services import strategy_version_service as versions
from app.services.auth_dependencies import get_current_user, require_regular_user
from app.strategies.gpt import RESPONSE_VERSION, ResearchJudgment, configured_models
from app.strategies.presets import PRESETS
from app.strategies.registry import BLOCKS
from app.strategies.schema import (
    ArchiveWrite, BoundedID, CloneWrite, PinWrite, PreviewWrite, RestoreWrite, StrategyConfiguration, VersionWrite,
)


class StrategyRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def handle(request: Request):
            try:
                return await handler(request)
            except versions.StrategyError as exc:
                return JSONResponse(status_code=exc.status, content={"detail": exc.detail})
            except RequestValidationError as exc:
                # Keep exact parameter paths without echoing prompts or non-finite input.
                errors = [{key: error[key] for key in ("loc", "msg", "type")} for error in exc.errors()]
                return JSONResponse(status_code=422, content={"detail": errors})

        return handle


router = APIRouter(prefix="/strategies", tags=["versioned-strategies"], route_class=StrategyRoute)
Database = Annotated[Session, Depends(get_db)]
Owner = Annotated[User, Depends(require_regular_user)]
SignedIn = Annotated[User, Depends(get_current_user)]
PageSize = Annotated[int, Query(ge=1, le=100)]


@router.get("/blocks")
def list_blocks(user: SignedIn):
    models = configured_models(get_settings())
    return {
        "schema_version": 1, "blocks": [block.catalog_entry() for block in BLOCKS.values()],
        "constraints": {"max_filter_groups": 3, "max_filters_per_group": 4, "max_scoring_blocks": 8,
                        "max_top_n": 5, "minimum_final_score": 65},
        "gpt_analysis": {
            "analysis_configs": ["research_score_v1"], "models": models, "max_custom_prompt_length": 600,
            "response_version": RESPONSE_VERSION, "response_schema": ResearchJudgment.model_json_schema(),
            "provider_calls_enabled": False,
        },
    }


@router.get("/presets")
def list_presets(user: SignedIn):
    return [preset.describe(get_settings()) for preset in PRESETS.values()]


@router.post("/presets/{preset_id}/clone", status_code=201)
def clone_preset(preset_id: str, payload: CloneWrite, db: Database, user: Owner):
    return versions.clone_preset(db, user.id, preset_id, payload.name)


@router.post("/validate")
def validate_strategy(payload: StrategyConfiguration, user: Owner):
    configuration, metadata = versions.validate_configuration(payload)
    return {"configuration": configuration, "version_metadata": metadata, "execution_authority": "none"}


@router.get("/profiles/{profile_id}/research-pin")
def get_research_pin(profile_id: str, db: Database, user: Owner):
    return versions.get_pin(db, user.id, profile_id)


@router.put("/profiles/{profile_id}/research-pin")
def set_research_pin(profile_id: str, payload: PinWrite, db: Database, user: Owner):
    return versions.set_pin(db, user.id, profile_id, payload)


@router.get("")
def list_strategies(db: Database, user: Owner, limit: PageSize = 50, offset: Annotated[int, Query(ge=0)] = 0):
    return versions.list_strategies(db, user.id, limit=limit, offset=offset)


@router.post("", status_code=201)
def create_strategy(payload: StrategyConfiguration, db: Database, user: Owner):
    return versions.create_strategy(db, user.id, payload)


@router.get("/{strategy_id}")
def get_strategy(strategy_id: str, db: Database, user: Owner):
    strategy = versions.get_strategy(db, user.id, strategy_id)
    return versions.describe_strategy(strategy, versions.get_version(db, user.id, strategy.id, strategy.head_version))


@router.post("/{strategy_id}/versions", status_code=201)
def save_version(strategy_id: str, payload: VersionWrite, db: Database, user: Owner):
    return versions.save_version(db, user.id, strategy_id, payload.expected_version, payload.configuration)


@router.get("/{strategy_id}/versions")
def list_versions(strategy_id: str, db: Database, user: Owner, limit: PageSize = 50,
                  before_version: BoundedID | None = None):
    return versions.list_versions(db, user.id, strategy_id, limit=limit, before_version=before_version)


@router.get("/{strategy_id}/versions/{version}")
def get_version(strategy_id: str, version: BoundedID, db: Database, user: Owner):
    return versions.describe_version(versions.get_version(db, user.id, strategy_id, version))


@router.post("/{strategy_id}/restore", status_code=201)
def restore_version(strategy_id: str, payload: RestoreWrite, db: Database, user: Owner):
    return versions.restore_version(db, user.id, strategy_id, payload.expected_version, payload.source_version)


@router.post("/{strategy_id}/archive")
def archive_strategy(strategy_id: str, payload: ArchiveWrite, db: Database, user: Owner):
    return versions.archive_strategy(db, user.id, strategy_id, payload.expected_version)


@router.post("/{strategy_id}/preview", status_code=201)
def preview_strategy(strategy_id: str, payload: PreviewWrite, db: Database, user: Owner):
    return previews.preview(db, user.id, strategy_id, payload)


@router.get("/{strategy_id}/previews/{preview_id}")
def get_preview(strategy_id: str, preview_id: str, db: Database, user: Owner):
    return previews.get_preview(db, user.id, strategy_id, preview_id)
