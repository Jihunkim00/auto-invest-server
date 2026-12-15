"""Additive PR150 storage. Legacy profile settings remain the operational authority."""

from sqlalchemy import (
    CheckConstraint, Column, DateTime, DDL, ForeignKey, ForeignKeyConstraint, Integer, String, Text,
    UniqueConstraint, event,
)

from app.db.database import Base


class AnalysisStrategy(Base):
    __tablename__ = "analysis_strategies"
    __table_args__ = (
        UniqueConstraint("id", "owner_user_id"),
        CheckConstraint("head_version > 0"),
    )

    id = Column(String(32), primary_key=True)
    owner_user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    head_version = Column(Integer, nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False)
    archived_at = Column(DateTime(timezone=True), nullable=True)


class AnalysisStrategyVersion(Base):
    __tablename__ = "analysis_strategy_versions"
    __table_args__ = (
        ForeignKeyConstraint(["strategy_id", "owner_user_id"], ["analysis_strategies.id", "analysis_strategies.owner_user_id"]),
        UniqueConstraint("strategy_id", "version", "owner_user_id"),
        CheckConstraint("version > 0"),
    )

    strategy_id = Column(String(32), primary_key=True)
    version = Column(Integer, primary_key=True)
    owner_user_id = Column(Integer, nullable=False)
    schema_version = Column(Integer, nullable=False)
    configuration_json = Column(Text, nullable=False)
    configuration_hash = Column(String(64), nullable=False)
    version_metadata_json = Column(Text, nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False)


def owned_version_fk():
    return ForeignKeyConstraint(
        ["strategy_id", "strategy_version", "owner_user_id"],
        ["analysis_strategy_versions.strategy_id", "analysis_strategy_versions.version",
         "analysis_strategy_versions.owner_user_id"],
    )


class ProfileResearchStrategy(Base):
    __tablename__ = "profile_research_strategies"
    __table_args__ = (owned_version_fk(), CheckConstraint("revision > 0"))

    profile_id = Column(Integer, ForeignKey("strategy_profiles.id"), primary_key=True)
    owner_user_id = Column(Integer, nullable=False)
    strategy_id = Column(String(32), nullable=False)
    strategy_version = Column(Integer, nullable=False)
    revision = Column(Integer, nullable=False)
    updated_at = Column(DateTime(timezone=True), nullable=False)


class AnalysisStrategyPreview(Base):
    __tablename__ = "analysis_strategy_previews"
    __table_args__ = (owned_version_fk(),)

    id = Column(String(32), primary_key=True)
    strategy_id = Column(String(32), nullable=False)
    strategy_version = Column(Integer, nullable=False)
    owner_user_id = Column(Integer, nullable=False, index=True)
    profile_id = Column(Integer, ForeignKey("strategy_profiles.id"), nullable=False)
    input_hash = Column(String(64), nullable=False, index=True)
    input_json = Column(Text, nullable=False)
    result_json = Column(Text, nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False)


# Legacy SQLite connections do not enable foreign keys globally. Enforce new
# owner boundaries locally without changing the semantics of unrelated tables.
def sqlite_trigger(model, suffix, operation, when, message):
    table = model.__tablename__
    ddl = DDL(f"""
        CREATE TRIGGER IF NOT EXISTS {table}_{suffix}
        BEFORE {operation} ON {table}
        WHEN {when}
        BEGIN
            SELECT RAISE(ABORT, '{message}');
        END
    """)
    event.listen(model.__table__, "after_create", ddl.execute_if(dialect="sqlite"))


sqlite_trigger(AnalysisStrategyVersion, "owner_insert", "INSERT", """
    NOT EXISTS (SELECT 1 FROM analysis_strategies
        WHERE id = NEW.strategy_id AND owner_user_id = NEW.owner_user_id)
""", "strategy_owner_mismatch")
sqlite_trigger(AnalysisStrategyVersion, "immutable", "UPDATE", "1", "strategy_version_is_immutable")
sqlite_trigger(AnalysisStrategyPreview, "immutable", "UPDATE", "1", "strategy_preview_is_immutable")

_OWNED_REFERENCES = """
    NOT EXISTS (SELECT 1 FROM strategy_profiles
        WHERE id = NEW.profile_id AND owner_user_id = NEW.owner_user_id AND profile_key IS NOT NULL)
    OR NOT EXISTS (SELECT 1 FROM analysis_strategy_versions
        WHERE strategy_id = NEW.strategy_id AND version = NEW.strategy_version AND owner_user_id = NEW.owner_user_id)
"""
sqlite_trigger(ProfileResearchStrategy, "owner_insert", "INSERT", _OWNED_REFERENCES, "research_owner_mismatch")
sqlite_trigger(ProfileResearchStrategy, "owner_update", "UPDATE", _OWNED_REFERENCES, "research_owner_mismatch")
sqlite_trigger(AnalysisStrategyPreview, "owner_insert", "INSERT", _OWNED_REFERENCES, "research_owner_mismatch")
