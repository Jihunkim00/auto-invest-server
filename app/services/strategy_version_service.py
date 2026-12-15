import json
from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import and_, literal, select, update
from sqlalchemy.dialects.sqlite import insert

from app.config import get_settings
from app.db.strategy_models import AnalysisStrategy, AnalysisStrategyVersion, ProfileResearchStrategy
from app.services.automation_profile_service import AutomationProfileNotFound, AutomationProfileService
from app.services.kis_gpt_usage import ShadowRequestError
from app.strategies.gpt import PROMPT_VERSION, RESPONSE_VERSION, gpt_metadata
from app.strategies.presets import PRESETS
from app.strategies.registry import BLOCKS, ENGINE_VERSION, LEGACY_ENGINE_VERSION
from app.strategies.schema import StrategyConfiguration
from app.strategies.serialization import canonical_json, content_hash, utc


class StrategyError(Exception):
    def __init__(self, status, code, *, field=None):
        self.status = status
        self.detail = {"code": code, **({"field": field} if field else {})}
        super().__init__(code)


def owned_profile(db, owner, profile_id):
    value = str(profile_id).strip()
    if len(value) > 80 or (value.isdigit() and (not value.isascii() or len(value) > 10)):
        raise StrategyError(404, "profile_not_found")
    try:
        profile = AutomationProfileService().get_owned(db, value, owner)
    except AutomationProfileNotFound as exc:
        raise StrategyError(404, "profile_not_found") from exc
    if (profile.provider, profile.market) != ("kis", "KR"):
        raise StrategyError(422, "unsupported_research_profile")
    return profile


def _strategy_query(owner, strategy_id):
    return select(AnalysisStrategy).filter_by(owner_user_id=owner, id=strategy_id)


def get_strategy(db, owner, strategy_id):
    strategy = db.scalar(_strategy_query(owner, strategy_id))
    if strategy is None:
        raise StrategyError(404, "strategy_not_found")
    return strategy


def get_version(db, owner, strategy_id, version):
    row = db.scalar(select(AnalysisStrategyVersion).filter_by(
        owner_user_id=owner, strategy_id=strategy_id, version=version,
    ))
    if row is None:
        raise StrategyError(404, "strategy_version_not_found")
    return row


def describe_version(row):
    try:
        configuration = json.loads(row.configuration_json)
        metadata = json.loads(row.version_metadata_json)
        definition_hash = content_hash({"configuration": configuration, "version_metadata": metadata})
    except (TypeError, ValueError) as exc:
        raise StrategyError(409, "strategy_version_integrity_mismatch") from exc
    if definition_hash != row.configuration_hash:
        raise StrategyError(409, "strategy_version_integrity_mismatch")
    return {
        "strategy_id": row.strategy_id, "strategy_version": row.version, "schema_version": row.schema_version,
        "configuration": configuration, "configuration_hash": row.configuration_hash,
        "version_metadata": metadata, "created_at": utc(row.created_at).isoformat(),
        "execution_authority": "none",
    }


def describe_strategy(strategy, head):
    return {
        **describe_version(head), "archived_at": utc(strategy.archived_at).isoformat() if strategy.archived_at else None,
    }


def list_strategies(db, owner, *, limit, offset):
    rows = db.execute(
        select(AnalysisStrategy, AnalysisStrategyVersion)
        .join(AnalysisStrategyVersion, and_(
            AnalysisStrategy.id == AnalysisStrategyVersion.strategy_id,
            AnalysisStrategy.owner_user_id == AnalysisStrategyVersion.owner_user_id,
            AnalysisStrategy.head_version == AnalysisStrategyVersion.version,
        ))
        .where(AnalysisStrategy.owner_user_id == owner)
        .order_by(AnalysisStrategy.created_at.desc(), AnalysisStrategy.id.desc()).limit(limit).offset(offset)
    )
    return [describe_strategy(strategy, head) for strategy, head in rows]


def list_versions(db, owner, strategy_id, *, limit, before_version):
    get_strategy(db, owner, strategy_id)
    query = select(AnalysisStrategyVersion).filter_by(owner_user_id=owner, strategy_id=strategy_id)
    if before_version is not None:
        query = query.where(AnalysisStrategyVersion.version < before_version)
    return [describe_version(row) for row in db.scalars(
        query.order_by(AnalysisStrategyVersion.version.desc()).limit(limit)
    )]


def _block_versions(config):
    return {block.indicator: BLOCKS[block.indicator].version for block in config.block_selections()}


def validate_configuration(config):
    gpt = None
    if config.gpt_analysis.enabled:
        try:
            gpt = gpt_metadata(config.gpt_analysis, get_settings())
        except ShadowRequestError as exc:
            raise StrategyError(422, str(exc), field="gpt_analysis.model_key") from exc
    return config.model_dump(mode="json"), {
        "engine_version": ENGINE_VERSION,
        "block_versions": _block_versions(config),
        "gpt": gpt,
    }


def preview_configuration(version):
    metadata = version["version_metadata"]
    if metadata.get("engine_version") == LEGACY_ENGINE_VERSION:
        return None
    if metadata.get("engine_version") != ENGINE_VERSION:
        raise StrategyError(409, "strategy_engine_version_unavailable")
    config = StrategyConfiguration.model_validate(version["configuration"])
    if metadata.get("block_versions") != _block_versions(config):
        raise StrategyError(409, "strategy_block_version_unavailable")
    gpt = metadata.get("gpt")
    if config.gpt_analysis.enabled and (
        not gpt or (gpt["prompt_version"], gpt["response_version"]) != (PROMPT_VERSION, RESPONSE_VERSION)
    ):
        raise StrategyError(409, "strategy_prompt_version_unavailable")
    return config


def _add_version(db, owner, strategy_id, version, configuration, metadata, now):
    row = AnalysisStrategyVersion(
        strategy_id=strategy_id, version=version, owner_user_id=owner, schema_version=configuration["schema_version"],
        configuration_json=canonical_json(configuration), version_metadata_json=canonical_json(metadata),
        configuration_hash=content_hash({"configuration": configuration, "version_metadata": metadata}), created_at=now,
    )
    db.add(row)
    db.commit()
    return describe_version(row)


def _create(db, owner, configuration, metadata):
    now, strategy_id = datetime.now(UTC), uuid4().hex
    db.add(AnalysisStrategy(id=strategy_id, owner_user_id=owner, head_version=1, created_at=now))
    db.flush()
    return _add_version(db, owner, strategy_id, 1, configuration, metadata, now)


def create_strategy(db, owner, config):
    return _create(db, owner, *validate_configuration(config))


def clone_preset(db, owner, preset_id, name):
    preset = PRESETS.get(preset_id)
    if preset is None:
        raise StrategyError(404, "preset_not_found")
    definition = preset.describe(get_settings())
    definition["execution_authority"] = "none"
    return _create(db, owner, {"schema_version": 1, "name": name, "legacy_preset": preset_id}, {
        "engine_version": LEGACY_ENGINE_VERSION, "legacy_definition": definition,
        "block_versions": {
            "pattern_a": definition["pattern_a"]["formula_version"], "pattern_c": preset.c_version,
        },
        "gpt": definition["gpt_analysis"],
    })


def _update_head(db, owner, strategy_id, expected_version, **values):
    changed = db.execute(
        update(AnalysisStrategy).filter_by(
            id=strategy_id, owner_user_id=owner, head_version=expected_version, archived_at=None,
        ).values(**values)
    ).rowcount
    if changed != 1:
        db.rollback()
        strategy = get_strategy(db, owner, strategy_id)
        code = "strategy_archived" if strategy.archived_at else "strategy_version_conflict"
        raise StrategyError(409, code)


def save_version(db, owner, strategy_id, expected_version, config):
    configuration, metadata = validate_configuration(config)
    _update_head(db, owner, strategy_id, expected_version, head_version=expected_version + 1)
    return _add_version(db, owner, strategy_id, expected_version + 1, configuration, metadata, datetime.now(UTC))


def restore_version(db, owner, strategy_id, expected_version, source_version):
    original = describe_version(get_version(db, owner, strategy_id, source_version))
    _update_head(db, owner, strategy_id, expected_version, head_version=expected_version + 1)
    return _add_version(db, owner, strategy_id, expected_version + 1,
                        original["configuration"], original["version_metadata"], datetime.now(UTC))


def archive_strategy(db, owner, strategy_id, expected_version):
    _update_head(db, owner, strategy_id, expected_version, archived_at=datetime.now(UTC))
    db.commit()
    strategy = get_strategy(db, owner, strategy_id)
    return describe_strategy(strategy, get_version(db, owner, strategy_id, expected_version))


def get_pin(db, owner, profile_id):
    profile = owned_profile(db, owner, profile_id)
    row = db.scalar(select(ProfileResearchStrategy).filter_by(profile_id=profile.id, owner_user_id=owner))
    if row is None:
        return {"profile_id": profile.id, "research_pin": None}
    return {"profile_id": row.profile_id, "research_pin": {
        "strategy_id": row.strategy_id, "strategy_version": row.strategy_version,
        "revision": row.revision, "updated_at": utc(row.updated_at).isoformat(), "execution_authority": "none",
    }}


def set_pin(db, owner, profile_id, payload):
    profile = owned_profile(db, owner, profile_id)
    get_version(db, owner, payload.strategy_id, payload.strategy_version)
    active_strategy = _strategy_query(owner, payload.strategy_id).filter_by(archived_at=None).exists()
    values = {
        "strategy_id": payload.strategy_id, "strategy_version": payload.strategy_version,
        "revision": payload.expected_revision + 1, "updated_at": datetime.now(UTC),
    }
    if payload.expected_revision == 0:
        statement = insert(ProfileResearchStrategy).from_select(
            ["profile_id", "owner_user_id", *values],
            select(*(literal(value) for value in (profile.id, owner, *values.values()))).where(active_strategy),
        ).on_conflict_do_nothing(index_elements=["profile_id"])
    else:
        statement = update(ProfileResearchStrategy).filter_by(
            profile_id=profile.id, owner_user_id=owner, revision=payload.expected_revision,
        ).where(active_strategy).values(**values)
    if db.execute(statement).rowcount != 1:
        db.rollback()
        strategy = get_strategy(db, owner, payload.strategy_id)
        raise StrategyError(409, "strategy_archived" if strategy.archived_at else "research_pin_conflict")
    db.commit()
    return get_pin(db, owner, profile_id)
