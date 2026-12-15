import json
import re
from datetime import UTC, datetime, time, timedelta
from threading import BoundedSemaphore
from uuid import uuid4

from pydantic import ValidationError
from sqlalchemy import select

from app.config import get_settings
from app.db.models import (
    AutomationProfileWatchlistItem, AutomationProfileWatchlistSnapshot, UserBrokerCredential, WatchlistSnapshotRun,
)
from app.db.strategy_models import AnalysisStrategyPreview
from app.services.automation_profile_service import AutomationProfileService
from app.services.kis_reversal_history_cache import SOURCE, KisReversalHistoryCache, history_cache_path
from app.services.kis_stop_loss_aware_feature_service import timestamp
from app.services.market_session_service import MarketSessionService
from app.services.strategy_version_service import (
    StrategyError, describe_version, get_version, owned_profile, preview_configuration,
)
from app.strategies.engine import MAX_HISTORY_BARS, causal_bars, evaluate
from app.strategies.observation import FrozenBar, FrozenCandidate, FrozenInput, Gate
from app.strategies.registry import TIMEFRAMES
from app.strategies.serialization import canonical_json, content_hash, utc


MAX_PREVIEW_SYMBOLS = 50
_CAPACITY = BoundedSemaphore(2)


def _history_bars(cache, symbol, decision):
    sessions = cache.get(symbol, decision) or []
    result = {}
    for timeframe in TIMEFRAMES:
        minutes = int(timeframe[:-1])
        frames = [bar for session in sessions for bar in session.get(minutes, ())]
        bars = []
        for raw in frames[-MAX_HISTORY_BARS:]:
            opened = timestamp(raw.get("timestamp"))
            if opened is None:
                return {}
            try:
                bars.append(FrozenBar(
                    timestamp=utc(opened), completed_at=utc(opened) + timedelta(minutes=minutes),
                    # The cache verified acquisition no later than the decision.
                    available_at=decision, **{key: raw[key] for key in ("open", "high", "low", "close", "volume")},
                ))
            except (KeyError, ValidationError):
                return {}
        result[timeframe] = causal_bars(bars, timeframe, decision)
    return result


def _capture(db, profile, owner, requested_snapshot, account, load_bars):
    query = select(AutomationProfileWatchlistSnapshot).filter_by(
        profile_id=profile.id, owner_user_id=owner, provider=profile.provider, market=profile.market,
    )
    if requested_snapshot is not None:
        query = query.filter_by(id=requested_snapshot)
    snapshot = db.scalar(query.order_by(
        AutomationProfileWatchlistSnapshot.generated_at.desc(), AutomationProfileWatchlistSnapshot.id.desc(),
    ).limit(1))
    if snapshot is None:
        raise StrategyError(404, "profile_snapshot_not_found")
    decision = utc(snapshot.generated_at)
    source_run = db.get(WatchlistSnapshotRun, snapshot.source_run_id) if snapshot.source_run_id is not None else None
    if (snapshot.status != "success" or source_run is None or source_run.status != "success"
            or source_run.market != profile.market or not source_run.completed_at
            or not utc(source_run.completed_at) <= decision <= datetime.now(UTC)):
        raise StrategyError(409, "completed_profile_snapshot_unavailable")

    policy = AutomationProfileService().serialize(profile)["effective_settings"]
    session = MarketSessionService().get_session_status(profile.market, decision)
    cutoff = time.fromisoformat(policy["entry"]["no_new_entry_after"])
    local = datetime.fromisoformat(session["local_time"])
    session_allows_entry = session["is_entry_allowed_now"] and local.time() < cutoff
    rows = db.scalars(select(AutomationProfileWatchlistItem).filter_by(snapshot_id=snapshot.id).order_by(
        AutomationProfileWatchlistItem.rank, AutomationProfileWatchlistItem.symbol,
    ).limit(MAX_PREVIEW_SYMBOLS)).all()
    bounds = (
        policy["universe"].get("include_kospi", True), policy["universe"].get("include_kosdaq", True),
    )
    boards = {board for board, allowed in zip(("KOSPI", "KOSDAQ"), bounds) if allowed}
    candidates = []
    for row in rows:
        reason = None
        if not row.eligible or row.exclusion_reason:
            reason = "excluded_in_profile_snapshot"
        elif row.market not in boards or not re.fullmatch(r"[0-9]{6}", row.symbol):
            reason = "market_or_symbol_excluded"
        frames = load_bars(row.symbol, decision) if reason is None else {}
        candidates.append(FrozenCandidate(
            symbol=row.symbol, board=row.market, exclusion_reason=reason,
            bars={frame: causal_bars(frames.get(frame, ()), frame, decision) for frame in TIMEFRAMES},
        ))
    return FrozenInput(
        profile_id=profile.id, account_scope=f"user:{owner}:kis:KR", account_binding_hash=_account_binding(account),
        environment=account.environment, provider=profile.provider, market=profile.market,
        source=SOURCE, source_snapshot_id=snapshot.id, source_run_id=source_run.id,
        scheduler_slot=snapshot.scheduler_slot, decision_at=decision, price_adjustment="unadjusted",
        effective_entry_policy_ref=content_hash({"entry": policy["entry"], "session": session}),
        effective_exit_policy_ref=content_hash(policy["exit"]),
        effective_entry_minimum=policy["entry"]["min_final_score"],
        mandatory_gates=[
            Gate(id="account_scope", state="passed"),
            Gate(id="market_session_and_profile_cutoff", state="passed" if session_allows_entry else "failed",
                 reason=None if session_allows_entry else "outside_entry_window"),
        ],
        source_candidate_count=snapshot.selected_count, candidates=candidates,
    )


def _account_binding(account):
    return content_hash({
        "id": account.id, "environment": account.environment, "connection": content_hash(account.encrypted_payload),
    })


def _owned_preview(db, owner, preview_id):
    row = db.scalar(select(AnalysisStrategyPreview).filter_by(id=preview_id, owner_user_id=owner))
    if row is None:
        raise StrategyError(404, "strategy_preview_not_found")
    return row


def _describe_preview(row):
    return {
        "preview_id": row.id, "strategy_id": row.strategy_id, "strategy_version": row.strategy_version,
        "profile_id": row.profile_id, "input_snapshot_hash": row.input_hash, "created_at": utc(row.created_at).isoformat(),
        **json.loads(row.result_json),
    }


def get_preview(db, owner, strategy_id, preview_id):
    row = _owned_preview(db, owner, preview_id)
    if row.strategy_id != strategy_id:
        raise StrategyError(404, "strategy_preview_not_found")
    return _describe_preview(row)


def preview(db, owner, strategy_id, payload, *, transport=None, load_bars=None):
    if not _CAPACITY.acquire(blocking=False):
        raise StrategyError(429, "strategy_preview_capacity")
    try:
        return _preview(db, owner, strategy_id, payload, transport, load_bars)
    finally:
        _CAPACITY.release()


def _preview(db, owner, strategy_id, payload, transport, load_bars):
    version = describe_version(get_version(db, owner, strategy_id, payload.strategy_version))
    configuration = preview_configuration(version)
    profile = owned_profile(db, owner, payload.profile_id)
    account = db.scalar(select(UserBrokerCredential).filter_by(user_id=owner, provider=profile.provider))
    if account is None or account.environment not in {"paper", "live"}:
        raise StrategyError(409, "broker_account_scope_unavailable")
    if payload.reuse_preview_id:
        previous = _owned_preview(db, owner, payload.reuse_preview_id)
        if previous.profile_id != profile.id:
            raise StrategyError(404, "strategy_preview_not_found")
        source = FrozenInput.model_validate_json(previous.input_json)
        input_data = source.model_dump(mode="json")
        if (source.account_binding_hash != _account_binding(account)
                or source.account_scope != f"user:{owner}:kis:KR"
                or content_hash(input_data) != previous.input_hash):
            raise StrategyError(409, "frozen_input_scope_or_integrity_mismatch")
    else:
        if load_bars is None:
            cache = KisReversalHistoryCache(history_cache_path(get_settings()))

            def load_bars(symbol, decision):
                return _history_bars(cache, symbol, decision)

        source = _capture(db, profile, owner, payload.snapshot_id, account, load_bars)
        input_data = source.model_dump(mode="json")

    input_hash = content_hash(input_data)
    preview_id = uuid4().hex
    results = evaluate(version, configuration, source, input_hash, preview_id=preview_id, transport=transport)
    selected = next((item.symbol for item in results if item.final_rank == 1), None)
    unavailable = not results or all(item.decision == "unavailable" for item in results)
    result = {
        "configuration_hash": version["configuration_hash"], "execution_authority": "none",
        "result_type": "hypothetical", "decision_at": source.decision_at.isoformat(),
        "source_snapshot_id": source.source_snapshot_id, "source_run_id": source.source_run_id,
        "source": source.source, "source_candidate_count": source.source_candidate_count,
        "evaluated_candidate_count": len(results), "candidate_limit": MAX_PREVIEW_SYMBOLS,
        "observations": [item.model_dump(mode="json") for item in results],
        "selected_symbol": selected,
        "decision": "research_candidate" if selected else "unavailable" if unavailable else "hold",
        "reason": "empty_authorized_universe" if not results else None,
    }
    row = AnalysisStrategyPreview(
        id=preview_id, owner_user_id=owner, profile_id=profile.id, strategy_id=strategy_id,
        strategy_version=payload.strategy_version, input_hash=input_hash, input_json=canonical_json(input_data),
        result_json=canonical_json(result), created_at=datetime.now(UTC),
    )
    db.add(row)
    db.commit()
    return _describe_preview(row)
