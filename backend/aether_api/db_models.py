"""SQLAlchemy models for reproducible benchmark experiments (PostgreSQL).

Mirrors the engine's ``aether.cpu_profile.v2`` report:

    environments     1 ─< benchmark_runs   host + engine build snapshot, shared by runs
    benchmark_runs   1 ─< experiments      one engine invocation; status lives here
    experiments      1 ─< timing_samples   one result record (workload, config, statistics)
    timing_samples                         every measured sample, in run order

Integrity is enforced by the database, not only by this code: CHECK
constraints reject impossible values (including NaN/Infinity, which
PostgreSQL's float8 accepts and orders above every number), and a deferred
constraint trigger (created in the initial migration) guarantees that each
experiment has exactly ``measured_runs`` samples numbered 0..n-1 at commit.

Timing values use ``double precision``: the engine measures and emits IEEE 754
doubles in shortest round-trip form, so float8 stores them bit-for-bit.
"""

from __future__ import annotations

import enum
import uuid
from datetime import datetime
from typing import Any, Optional

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Double,
    Enum,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    MetaData,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
from sqlalchemy.types import DateTime

# Deterministic constraint names: migrations can refer to (and drop) them reliably.
NAMING_CONVENTION = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


def _finite(column: str) -> str:
    # NaN compares greater than every number in PostgreSQL, so range checks
    # alone do not reject it; -Infinity is excluded by the >= 0 bounds.
    return f"{column} <> 'NaN'::float8 AND {column} <> 'Infinity'::float8"


def _finite_non_negative(column: str) -> str:
    return f"{column} >= 0 AND {_finite(column)}"


class RunStatus(enum.StrEnum):
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    TIMED_OUT = "timed_out"


class Environment(Base):
    """A distinct (host, engine build) combination. Rows are deduplicated by a
    NULLS NOT DISTINCT unique constraint over every descriptive column, so a
    metadata value that is unknown (NULL) still identifies the same machine."""

    __tablename__ = "environments"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    # ---- host (environment.system) ----
    os_family: Mapped[str] = mapped_column(Text)
    os_version: Mapped[Optional[str]] = mapped_column(Text)
    os_build: Mapped[Optional[str]] = mapped_column(Text)
    kernel_release: Mapped[Optional[str]] = mapped_column(Text)
    architecture: Mapped[str] = mapped_column(Text)
    process_translated: Mapped[Optional[bool]]
    cpu_model: Mapped[Optional[str]] = mapped_column(Text)
    logical_cpus: Mapped[Optional[int]] = mapped_column(Integer)
    physical_cpus: Mapped[Optional[int]] = mapped_column(Integer)
    # [{"name": "Super", "physical_cpus": 4}, ...]: a small descriptive list
    # that is never queried on its own, so it does not justify a table.
    core_types: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, server_default=text("'[]'::jsonb"))
    cache_line_bytes: Mapped[Optional[int]] = mapped_column(Integer)
    memory_bytes: Mapped[Optional[int]] = mapped_column(BigInteger)
    # ---- engine build (environment.build) ----
    compiler_id: Mapped[str] = mapped_column(Text)
    compiler_version: Mapped[str] = mapped_column(Text)
    cxx_standard: Mapped[str] = mapped_column(Text)
    build_type: Mapped[str] = mapped_column(Text)
    cmake_cxx_flags: Mapped[Optional[str]] = mapped_column(Text)
    assertions_enabled: Mapped[bool]

    first_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now())

    runs: Mapped[list[BenchmarkRun]] = relationship(back_populates="environment")

    __table_args__ = (
        UniqueConstraint(
            "os_family", "os_version", "os_build", "kernel_release", "architecture",
            "process_translated", "cpu_model", "logical_cpus", "physical_cpus", "core_types",
            "cache_line_bytes", "memory_bytes", "compiler_id", "compiler_version",
            "cxx_standard", "build_type", "cmake_cxx_flags", "assertions_enabled",
            name="uq_environments_identity", postgresql_nulls_not_distinct=True),
        CheckConstraint("os_family <> '' AND architecture <> '' AND compiler_id <> '' "
                        "AND compiler_version <> '' AND cxx_standard <> '' AND build_type <> ''",
                        name="required_text_not_empty"),
        CheckConstraint("logical_cpus > 0 AND physical_cpus > 0 AND cache_line_bytes > 0 "
                        "AND memory_bytes > 0", name="hardware_counts_positive"),
        CheckConstraint("jsonb_typeof(core_types) = 'array'", name="core_types_is_array"),
    )


class BenchmarkRun(Base):
    """One engine invocation, from request to outcome.

    A run exists before the engine reports anything (status ``running``), so
    engine-provided fields are nullable and become mandatory on success.
    """

    __tablename__ = "benchmark_runs"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())
    status: Mapped[RunStatus] = mapped_column(
        Enum(RunStatus, name="status", native_enum=False, create_constraint=True, length=16,
             values_callable=lambda members: [m.value for m in members]),
        server_default=RunStatus.RUNNING.value)
    # The validated request as submitted, e.g. {"workload": ..., "size": ...};
    # kept even when the run fails, which is when it matters most.
    request: Mapped[dict[str, Any]] = mapped_column(JSONB)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    wall_time_s: Mapped[Optional[float]] = mapped_column(Double)
    # ---- from the engine report (required once succeeded) ----
    engine_run_id: Mapped[Optional[uuid.UUID]] = mapped_column(UUID(as_uuid=True), unique=True)
    report_schema: Mapped[Optional[str]] = mapped_column(Text)
    report_generated_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    time_unit: Mapped[str] = mapped_column(String(8), server_default="ms")
    environment_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("environments.id", ondelete="RESTRICT"))
    # ---- failure details (client-safe code, e.g. engine_timeout) ----
    error_code: Mapped[Optional[str]] = mapped_column(Text)
    error_message: Mapped[Optional[str]] = mapped_column(Text)

    environment: Mapped[Optional[Environment]] = relationship(back_populates="runs")
    experiments: Mapped[list[Experiment]] = relationship(
        back_populates="run", cascade="all, delete-orphan", passive_deletes=True,
        order_by="Experiment.measured_at")

    __table_args__ = (
        CheckConstraint("jsonb_typeof(request) = 'object'", name="request_is_object"),
        CheckConstraint("time_unit = 'ms'", name="time_unit_supported"),
        CheckConstraint(f"wall_time_s IS NULL OR ({_finite_non_negative('wall_time_s')})",
                        name="wall_time_finite_non_negative"),
        CheckConstraint("finished_at IS NULL OR finished_at >= started_at",
                        name="finished_after_started"),
        CheckConstraint("(status = 'running') = (finished_at IS NULL)",
                        name="finished_iff_not_running"),
        CheckConstraint(
            "status <> 'succeeded' OR (engine_run_id IS NOT NULL AND report_schema IS NOT NULL "
            "AND report_generated_at IS NOT NULL AND environment_id IS NOT NULL "
            "AND wall_time_s IS NOT NULL)",
            name="succeeded_has_report"),
        CheckConstraint("(status IN ('failed', 'timed_out')) = (error_code IS NOT NULL)",
                        name="error_code_iff_failed"),
        Index(None, "status", "started_at"),
        Index(None, "environment_id"),
    )


class Experiment(Base):
    """One engine result record: the configuration actually used, the engine's
    summary statistics (validated against the samples on ingestion) and,
    through ``samples``, every measurement."""

    __tablename__ = "experiments"

    # The engine's experiment_id (UUID v4): globally unique, so it is the key.
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("benchmark_runs.id", ondelete="CASCADE"))
    workload: Mapped[str] = mapped_column(Text)
    input_size: Mapped[int] = mapped_column(BigInteger)
    thread_count: Mapped[int] = mapped_column(Integer)
    measured_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # ---- configuration ----
    warmup_runs: Mapped[int] = mapped_column(Integer)
    measured_runs: Mapped[int] = mapped_column(Integer)
    min_warmup_ms: Mapped[float] = mapped_column(Double)
    min_sample_ms: Mapped[float] = mapped_column(Double)
    warmup_runs_executed: Mapped[int] = mapped_column(Integer)
    iterations_per_sample: Mapped[int] = mapped_column(Integer)
    # ---- engine-reported statistics over the samples (ms) ----
    min_ms: Mapped[float] = mapped_column(Double)
    max_ms: Mapped[float] = mapped_column(Double)
    mean_ms: Mapped[float] = mapped_column(Double)
    median_ms: Mapped[float] = mapped_column(Double)
    stddev_ms: Mapped[Optional[float]] = mapped_column(Double)  # NULL for a single sample
    p95_ms: Mapped[float] = mapped_column(Double)

    run: Mapped[BenchmarkRun] = relationship(back_populates="experiments")
    samples: Mapped[list[TimingSample]] = relationship(
        back_populates="experiment", cascade="all, delete-orphan", passive_deletes=True,
        order_by="TimingSample.sample_index")

    __table_args__ = (
        CheckConstraint("workload ~ '^[a-z][a-z0-9_]{0,63}$'", name="workload_format"),
        CheckConstraint("input_size >= 0", name="input_size_non_negative"),
        CheckConstraint("thread_count > 0", name="thread_count_positive"),
        CheckConstraint("warmup_runs >= 0 AND warmup_runs_executed >= warmup_runs",
                        name="warmup_runs_valid"),
        CheckConstraint("measured_runs > 0", name="measured_runs_positive"),
        CheckConstraint("iterations_per_sample > 0", name="iterations_per_sample_positive"),
        CheckConstraint(f"{_finite_non_negative('min_warmup_ms')} "
                        f"AND {_finite_non_negative('min_sample_ms')}",
                        name="config_durations_finite"),
        # min and max finite plus the ordering below also rules out NaN/Infinity
        # in mean, median and p95 (NaN would compare greater than max_ms).
        CheckConstraint(f"{_finite_non_negative('min_ms')} AND {_finite('max_ms')} "
                        "AND min_ms <= median_ms AND median_ms <= max_ms "
                        "AND min_ms <= mean_ms AND mean_ms <= max_ms "
                        "AND min_ms <= p95_ms AND p95_ms <= max_ms",
                        name="statistics_ordered"),
        CheckConstraint(f"(stddev_ms IS NULL) = (measured_runs = 1) "
                        f"AND (stddev_ms IS NULL OR ({_finite_non_negative('stddev_ms')}))",
                        name="stddev_valid"),
        Index(None, "run_id"),
        # Compare like-for-like configurations over time.
        Index(None, "workload", "input_size", "thread_count", "measured_at"),
    )


class TimingSample(Base):
    """One measured sample: mean per-call time over ``iterations_per_sample``
    calls, in milliseconds, at position ``sample_index`` in run order."""

    __tablename__ = "timing_samples"

    experiment_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("experiments.id", ondelete="CASCADE"), primary_key=True)
    sample_index: Mapped[int] = mapped_column(Integer, primary_key=True)
    duration_ms: Mapped[float] = mapped_column(Double)

    experiment: Mapped[Experiment] = relationship(back_populates="samples")

    __table_args__ = (
        CheckConstraint("sample_index >= 0", name="sample_index_non_negative"),
        CheckConstraint(_finite_non_negative("duration_ms"), name="duration_finite_non_negative"),
    )


# ---------- live hardware telemetry ----------

# Metric name (as in aether_telemetry and the API) -> column holding its value.
# The unit is fixed per column and named by its suffix.
TELEMETRY_METRIC_COLUMNS: dict[str, str] = {
    "cpu_utilization": "cpu_utilization_percent",
    "cpu_logical_count": "cpu_logical_count",
    "memory_total": "memory_total_bytes",
    "memory_available": "memory_available_bytes",
    "memory_utilization": "memory_utilization_percent",
    "uptime": "uptime_s",
}


def _percent_or_null(column: str) -> str:
    # NaN and Infinity compare greater than 100 in PostgreSQL, so the upper bound rejects them too.
    return f"{column} IS NULL OR ({column} >= 0 AND {column} <= 100)"


class TelemetrySample(Base):
    """One live CPU and memory reading of a device (aether_telemetry snapshot).

    NULL in a measurement column means the reading was unavailable, never
    zero: its reason is stored in ``unavailable_reasons`` under the metric's
    name, and a CHECK keeps the two in step, so a measured 0.0 % and a
    missing reading can always be told apart.
    """

    __tablename__ = "telemetry_samples"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    # The collector's HMAC pseudonym, never the raw hardware identifier.
    device_id: Mapped[str] = mapped_column(Text)
    collected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    cpu_sample_s: Mapped[float] = mapped_column(Double)
    # ---- measurements; NULL = unavailable ----
    cpu_utilization_percent: Mapped[Optional[float]] = mapped_column(Double)
    cpu_logical_count: Mapped[Optional[int]] = mapped_column(Integer)
    memory_total_bytes: Mapped[Optional[int]] = mapped_column(BigInteger)
    memory_available_bytes: Mapped[Optional[int]] = mapped_column(BigInteger)
    memory_utilization_percent: Mapped[Optional[float]] = mapped_column(Double)
    uptime_s: Mapped[Optional[float]] = mapped_column(Double)
    # {"cpu_utilization": "not supported ...", ...}: one entry per NULL measurement.
    unavailable_reasons: Mapped[dict[str, str]] = mapped_column(
        JSONB, server_default=text("'{}'::jsonb"))

    __table_args__ = (
        # One reading per device and instant: re-saving a sample fails instead of duplicating it.
        # The unique index also serves device + time-range queries in either order.
        UniqueConstraint("device_id", "collected_at", name="uq_telemetry_samples_device_id_collected_at"),
        Index(None, "collected_at"),  # history across all devices, newest first
        CheckConstraint("device_id ~ '^[0-9a-f]{32}$'", name="device_id_format"),
        # The collector's allowed CPU window (aether_telemetry MIN/MAX_CPU_SAMPLE_S).
        CheckConstraint("cpu_sample_s >= 0.1 AND cpu_sample_s <= 5", name="cpu_sample_s_range"),
        CheckConstraint(_percent_or_null("cpu_utilization_percent"), name="cpu_utilization_range"),
        CheckConstraint(_percent_or_null("memory_utilization_percent"), name="memory_utilization_range"),
        CheckConstraint("cpu_logical_count IS NULL OR cpu_logical_count > 0",
                        name="cpu_logical_count_positive"),
        CheckConstraint("memory_total_bytes IS NULL OR memory_total_bytes > 0",
                        name="memory_total_positive"),
        CheckConstraint("memory_available_bytes IS NULL OR (memory_available_bytes >= 0 AND "
                        "(memory_total_bytes IS NULL OR memory_available_bytes <= memory_total_bytes))",
                        name="memory_available_valid"),
        CheckConstraint(f"uptime_s IS NULL OR ({_finite_non_negative('uptime_s')})",
                        name="uptime_finite_non_negative"),
        CheckConstraint("jsonb_typeof(unavailable_reasons) = 'object'",
                        name="unavailable_reasons_is_object"),
        # A measurement is NULL exactly when a reason is recorded for it.
        CheckConstraint(" AND ".join(f"(({column} IS NULL) = (unavailable_reasons ? '{metric}'))"
                                     for metric, column in TELEMETRY_METRIC_COLUMNS.items()),
                        name="unavailable_iff_reason"),
    )


# =====================================================================
# Accounts, devices and actions (Section 5). Secrets are never stored:
# only SHA-256 digests of random tokens and an Argon2id password hash.
# =====================================================================


def _one_of(column: str, values: Any) -> str:
    return f"{column} IN ({', '.join(repr(str(v)) for v in values)})"


def _digest_or_null(column: str) -> str:
    return f"{column} IS NULL OR octet_length({column}) = 32"


class OwnerAccount(Base):
    """The single owner of this installation. Created only by the explicit
    ``python -m aether_api.manage create-owner`` command; never by default."""

    __tablename__ = "owner_account"

    # Always 1: the CHECK makes a second owner row impossible.
    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True, server_default=text("1"))
    username: Mapped[str] = mapped_column(Text, unique=True)
    password_hash: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    password_changed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        CheckConstraint("id = 1", name="single_owner"),
        CheckConstraint("username ~ '^[a-z][a-z0-9_.-]{2,31}$'", name="username_format"),
        CheckConstraint("left(password_hash, 10) = '$argon2id$'", name="password_hash_is_argon2id"),
    )


class AuthSession(Base):
    """A browser session of the owner. The cookie holds a random token; this
    row holds its SHA-256 digest, so a database leak reveals no usable session.
    The CSRF token is derived from the session token (see aether_api.auth), so
    it needs no column of its own."""

    __tablename__ = "auth_sessions"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())
    owner_id: Mapped[int] = mapped_column(ForeignKey("owner_account.id", ondelete="CASCADE"))
    token_digest: Mapped[bytes] = mapped_column(LargeBinary, unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))  # absolute limit
    revoked_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    revoked_reason: Mapped[Optional[str]] = mapped_column(Text)

    __table_args__ = (
        CheckConstraint("octet_length(token_digest) = 32", name="token_digest_length"),
        CheckConstraint("expires_at > created_at", name="expires_after_created"),
        CheckConstraint("last_seen_at >= created_at", name="seen_after_created"),
        CheckConstraint("(revoked_at IS NULL) = (revoked_reason IS NULL)", name="revoked_has_reason"),
        Index(None, "owner_id", "expires_at"),
    )


class DeviceState(enum.StrEnum):
    """Registration state, stored. Connectivity (online/offline) is derived
    from ``last_seen_at`` and is never stored or used to infer power state."""

    PENDING = "pending"     # claimed a pairing code; waiting for the owner's approval
    PAIRED = "paired"       # approved; its credential is accepted
    REVOKED = "revoked"     # credential destroyed; kept for the audit trail


DEVICE_PLATFORMS = ("macos", "windows", "linux")


class Device(Base):
    """A device the owner approved (or is about to). ``id`` is random and is
    the only identifier exposed; no hardware identifier is stored."""

    __tablename__ = "devices"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())
    name: Mapped[str] = mapped_column(Text)
    platform: Mapped[str] = mapped_column(Text)
    state: Mapped[str] = mapped_column(Text, server_default=DeviceState.PENDING.value)
    # SHA-256 of the device's bearer secret; destroyed (NULL) on revocation.
    credential_digest: Mapped[Optional[bytes]] = mapped_column(LargeBinary, unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    paired_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    revoked_reason: Mapped[Optional[str]] = mapped_column(Text)
    # Last contact authenticated with the device credential (server clock).
    last_seen_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    # What the device last said about itself: reported, not verified.
    last_report: Mapped[Optional[dict[str, Any]]] = mapped_column(JSONB)
    last_report_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    # Highest heartbeat sequence number accepted: anything not above it is a replay.
    last_heartbeat_seq: Mapped[Optional[int]] = mapped_column(BigInteger)
    # When the agent last said it was stopping (cleared by its next heartbeat).
    agent_stopped_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint(_one_of("state", DeviceState), name="state_valid"),
        CheckConstraint("last_heartbeat_seq IS NULL OR last_heartbeat_seq > 0", name="heartbeat_seq_positive"),
        CheckConstraint(_one_of("platform", DEVICE_PLATFORMS), name="platform_valid"),
        CheckConstraint("char_length(name) BETWEEN 1 AND 64", name="name_length"),
        CheckConstraint(_digest_or_null("credential_digest"), name="credential_digest_length"),
        CheckConstraint(
            "(state = 'pending' AND credential_digest IS NOT NULL AND paired_at IS NULL AND revoked_at IS NULL)"
            " OR (state = 'paired' AND credential_digest IS NOT NULL AND paired_at IS NOT NULL"
            "     AND revoked_at IS NULL)"
            " OR (state = 'revoked' AND credential_digest IS NULL AND revoked_at IS NOT NULL"
            "     AND revoked_reason IS NOT NULL)",
            name="state_consistent"),
        CheckConstraint("last_report IS NULL OR jsonb_typeof(last_report) = 'object'",
                        name="last_report_is_object"),
        CheckConstraint("(last_report IS NULL) = (last_report_at IS NULL)", name="report_has_time"),
        Index(None, "state", "created_at"),
    )


class PairingState(enum.StrEnum):
    AWAITING_DEVICE = "awaiting_device"       # code issued, not used yet
    AWAITING_APPROVAL = "awaiting_approval"   # a device used the code; owner must confirm
    APPROVED = "approved"
    REJECTED = "rejected"
    EXPIRED = "expired"
    CANCELLED = "cancelled"


class DevicePairing(Base):
    """One single-use pairing code and its outcome."""

    __tablename__ = "device_pairings"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())
    code_digest: Mapped[bytes] = mapped_column(LargeBinary, unique=True)
    name: Mapped[str] = mapped_column(Text)
    platform: Mapped[str] = mapped_column(Text)
    state: Mapped[str] = mapped_column(Text, server_default=PairingState.AWAITING_DEVICE.value)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    code_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    claimed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    device_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        ForeignKey("devices.id", ondelete="RESTRICT"), unique=True)
    # The code the device shows; the owner types it to approve.
    confirmation_digest: Mapped[Optional[bytes]] = mapped_column(LargeBinary)
    approval_expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    failed_confirmations: Mapped[int] = mapped_column(SmallInteger, server_default=text("0"))
    decided_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint(_one_of("state", PairingState), name="state_valid"),
        CheckConstraint(_one_of("platform", DEVICE_PLATFORMS), name="platform_valid"),
        CheckConstraint("char_length(name) BETWEEN 1 AND 64", name="name_length"),
        CheckConstraint("octet_length(code_digest) = 32", name="code_digest_length"),
        CheckConstraint(_digest_or_null("confirmation_digest"), name="confirmation_digest_length"),
        CheckConstraint("code_expires_at > created_at", name="code_expires_after_created"),
        CheckConstraint("failed_confirmations BETWEEN 0 AND 5", name="failed_confirmations_range"),
        # Claimed exactly when a device, a confirmation code and an approval deadline exist.
        CheckConstraint(
            "(claimed_at IS NULL) = (device_id IS NULL) AND (claimed_at IS NULL) = (confirmation_digest IS NULL)"
            " AND (claimed_at IS NULL) = (approval_expires_at IS NULL)",
            name="claim_fields_together"),
        CheckConstraint("state NOT IN ('awaiting_approval', 'approved') OR claimed_at IS NOT NULL",
                        name="approval_needs_claim"),
        CheckConstraint("state <> 'awaiting_device' OR claimed_at IS NULL", name="unclaimed_has_no_claim"),
        CheckConstraint("(state IN ('awaiting_device', 'awaiting_approval')) = (decided_at IS NULL)",
                        name="decided_iff_final"),
        Index(None, "state", "created_at"),
    )


class ActionState(enum.StrEnum):
    REQUESTED = "requested"
    AWAITING_APPROVAL = "awaiting_approval"
    APPROVED = "approved"              # queued for the device
    REJECTED = "rejected"
    RUNNING = "running"                # the device took it
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    EXPIRED = "expired"


# Every action type the database accepts. aether_api.actions defines each
# one's payload, sensitivity and scope, and checks it matches this list.
IMPLEMENTED_ACTION_TYPES = ("device.ping", "telemetry.report", "monitoring.pause")


class DeviceAction(Base):
    """One requested operation on one device, from request to outcome."""

    __tablename__ = "device_actions"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())
    device_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("devices.id", ondelete="RESTRICT"))
    action_type: Mapped[str] = mapped_column(Text)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
    sensitive: Mapped[bool] = mapped_column(Boolean)
    state: Mapped[str] = mapped_column(Text, server_default=ActionState.REQUESTED.value)
    requested_by: Mapped[str] = mapped_column(Text)          # "owner:<username>"
    idempotency_key: Mapped[str] = mapped_column(Text)
    request_digest: Mapped[bytes] = mapped_column(LargeBinary)  # type + device + payload
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))  # must start before this
    decided_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    decided_by: Mapped[Optional[str]] = mapped_column(Text)
    started_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    run_deadline_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    result: Mapped[Optional[dict[str, Any]]] = mapped_column(JSONB)
    error_code: Mapped[Optional[str]] = mapped_column(Text)

    __table_args__ = (
        UniqueConstraint("requested_by", "idempotency_key", name="uq_device_actions_idempotency"),
        CheckConstraint(_one_of("state", ActionState), name="state_valid"),
        CheckConstraint(_one_of("action_type", IMPLEMENTED_ACTION_TYPES), name="action_type_allowed"),
        CheckConstraint("jsonb_typeof(payload) = 'object'", name="payload_is_object"),
        CheckConstraint("octet_length(payload::text) <= 4096", name="payload_bounded"),
        CheckConstraint("idempotency_key ~ '^[A-Za-z0-9_-]{16,64}$'", name="idempotency_key_format"),
        CheckConstraint("octet_length(request_digest) = 32", name="request_digest_length"),
        CheckConstraint("expires_at > created_at", name="expires_after_created"),
        CheckConstraint("(started_at IS NOT NULL) = (state IN ('running', 'succeeded', 'failed'))",
                        name="started_iff_taken"),
        CheckConstraint("(started_at IS NULL) = (run_deadline_at IS NULL)", name="deadline_with_start"),
        CheckConstraint("(finished_at IS NOT NULL) = "
                        "(state IN ('succeeded', 'failed', 'rejected', 'cancelled', 'expired'))",
                        name="finished_iff_terminal"),
        CheckConstraint("finished_at IS NULL OR started_at IS NULL OR finished_at >= started_at",
                        name="finished_after_started"),
        CheckConstraint("(decided_at IS NULL) = (decided_by IS NULL)", name="decided_by_with_time"),
        CheckConstraint("(state = 'failed') = (error_code IS NOT NULL)", name="error_code_iff_failed"),
        CheckConstraint("state <> 'succeeded' OR result IS NOT NULL", name="succeeded_has_result"),
        CheckConstraint("result IS NULL OR (jsonb_typeof(result) = 'object' "
                        "AND octet_length(result::text) <= 16384)", name="result_bounded"),
        CheckConstraint("sensitive OR state <> 'awaiting_approval'", name="only_sensitive_await_approval"),
        Index(None, "device_id", "state", "created_at"),
        Index(None, "created_at"),
    )


AUDIT_ACTOR_TYPES = ("owner", "device", "system", "anonymous")


class AuditEvent(Base):
    """Append-only record of security-relevant events. A trigger created by
    the migration rejects UPDATE and DELETE. Details never hold secrets."""

    __tablename__ = "audit_events"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    actor_type: Mapped[str] = mapped_column(Text)
    actor_id: Mapped[Optional[str]] = mapped_column(Text)
    event: Mapped[str] = mapped_column(Text)
    outcome: Mapped[str] = mapped_column(Text)
    device_id: Mapped[Optional[uuid.UUID]] = mapped_column(ForeignKey("devices.id", ondelete="RESTRICT"))
    action_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        ForeignKey("device_actions.id", ondelete="RESTRICT"))
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))

    __table_args__ = (
        CheckConstraint(_one_of("actor_type", AUDIT_ACTOR_TYPES), name="actor_type_valid"),
        CheckConstraint(_one_of("outcome", ("success", "denied", "failure")), name="outcome_valid"),
        CheckConstraint("event ~ '^[a-z_]+(\\.[a-z_]+)+$'", name="event_format"),
        CheckConstraint("jsonb_typeof(details) = 'object' AND octet_length(details::text) <= 4096",
                        name="details_bounded"),
        Index(None, "occurred_at"),
        Index(None, "action_id"),
        Index(None, "device_id", "occurred_at"),
    )


class RateLimitAttempt(Base):
    """One reserved guess (sign-in password or pairing code) for the
    persistent rate limiter. Rows of successful attempts are deleted; the
    rest age out and are pruned after a day. ``key`` is "global" or
    "client:<loopback address>"; no usernames, passwords or codes."""

    __tablename__ = "rate_limit_attempts"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    scope: Mapped[str] = mapped_column(Text)
    key: Mapped[str] = mapped_column(Text)
    attempted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint(_one_of("scope", ("login", "pairing_claim")), name="scope_valid"),
        CheckConstraint("char_length(key) BETWEEN 1 AND 80", name="key_length"),
        Index(None, "scope", "key", "attempted_at"),
        Index(None, "attempted_at"),
    )
