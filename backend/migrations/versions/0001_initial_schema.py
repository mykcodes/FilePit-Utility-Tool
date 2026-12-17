"""Initial schema for anonymous sessions, stored files, processing jobs, and worker heartbeats.

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-12-15
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0001_initial_schema"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "anonymous_sessions",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("owner_type", sa.String(length=20), nullable=False),
        sa.Column("user_id", sa.String(length=64), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_anonymous_sessions")),
    )
    op.create_index(op.f("ix_anonymous_sessions_expires_at"), "anonymous_sessions", ["expires_at"])
    op.create_index(op.f("ix_anonymous_sessions_token_hash"), "anonymous_sessions", ["token_hash"], unique=True)
    op.create_index(op.f("ix_anonymous_sessions_user_id"), "anonymous_sessions", ["user_id"])

    op.create_table(
        "stored_files",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("session_id", sa.String(length=36), nullable=False),
        sa.Column("user_id", sa.String(length=64), nullable=True),
        sa.Column("role", sa.String(length=20), nullable=False),
        sa.Column("storage_key", sa.String(length=255), nullable=False),
        sa.Column("original_filename", sa.String(length=255), nullable=False),
        sa.Column("declared_mime", sa.String(length=128), nullable=True),
        sa.Column("detected_mime", sa.String(length=128), nullable=False),
        sa.Column("detected_format", sa.String(length=32), nullable=False),
        sa.Column("detected_extension", sa.String(length=16), nullable=False),
        sa.Column("file_signature", sa.String(length=128), nullable=True),
        sa.Column("category", sa.String(length=32), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("sha256_hash", sa.String(length=64), nullable=False),
        sa.Column("metadata_json", sa.JSON(), nullable=False),
        sa.Column("is_supported", sa.Boolean(), nullable=False),
        sa.Column("support_note", sa.String(length=500), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("storage_purged", sa.Boolean(), nullable=False),
        sa.ForeignKeyConstraint(["session_id"], ["anonymous_sessions.id"], name=op.f("fk_stored_files_session_id_anonymous_sessions"), ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_stored_files")),
        sa.UniqueConstraint("storage_key", name=op.f("uq_stored_files_storage_key")),
    )
    op.create_index(op.f("ix_stored_files_category"), "stored_files", ["category"])
    op.create_index(op.f("ix_stored_files_deleted_at"), "stored_files", ["deleted_at"])
    op.create_index(op.f("ix_stored_files_detected_format"), "stored_files", ["detected_format"])
    op.create_index(op.f("ix_stored_files_expires_at"), "stored_files", ["expires_at"])
    op.create_index(op.f("ix_stored_files_role"), "stored_files", ["role"])
    op.create_index(op.f("ix_stored_files_session_id"), "stored_files", ["session_id"])
    op.create_index(op.f("ix_stored_files_sha256_hash"), "stored_files", ["sha256_hash"])
    op.create_index(op.f("ix_stored_files_storage_purged"), "stored_files", ["storage_purged"])
    op.create_index(op.f("ix_stored_files_user_id"), "stored_files", ["user_id"])

    op.create_table(
        "processing_jobs",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("session_id", sa.String(length=36), nullable=False),
        sa.Column("user_id", sa.String(length=64), nullable=True),
        sa.Column("input_file_id", sa.String(length=36), nullable=False),
        sa.Column("additional_file_ids_json", sa.JSON(), nullable=False),
        sa.Column("output_file_id", sa.String(length=36), nullable=True),
        sa.Column("engine_name", sa.String(length=64), nullable=False),
        sa.Column("operation", sa.String(length=64), nullable=False),
        sa.Column("output_format", sa.String(length=32), nullable=False),
        sa.Column("parameters_json", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("progress_percent", sa.Integer(), nullable=False),
        sa.Column("progress_message", sa.String(length=255), nullable=True),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("error_details_json", sa.JSON(), nullable=True),
        sa.Column("output_metadata_json", sa.JSON(), nullable=True),
        sa.Column("attempt_count", sa.Integer(), nullable=False),
        sa.Column("max_attempts", sa.Integer(), nullable=False),
        sa.Column("worker_id", sa.String(length=128), nullable=True),
        sa.Column("cancel_requested", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["input_file_id"], ["stored_files.id"], name=op.f("fk_processing_jobs_input_file_id_stored_files"), ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["output_file_id"], ["stored_files.id"], name=op.f("fk_processing_jobs_output_file_id_stored_files"), ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["session_id"], ["anonymous_sessions.id"], name=op.f("fk_processing_jobs_session_id_anonymous_sessions"), ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_processing_jobs")),
    )
    op.create_index(op.f("ix_processing_jobs_created_at"), "processing_jobs", ["created_at"])
    op.create_index(op.f("ix_processing_jobs_expires_at"), "processing_jobs", ["expires_at"])
    op.create_index(op.f("ix_processing_jobs_input_file_id"), "processing_jobs", ["input_file_id"])
    op.create_index(op.f("ix_processing_jobs_operation"), "processing_jobs", ["operation"])
    op.create_index(op.f("ix_processing_jobs_output_file_id"), "processing_jobs", ["output_file_id"])
    op.create_index(op.f("ix_processing_jobs_session_id"), "processing_jobs", ["session_id"])
    op.create_index(op.f("ix_processing_jobs_status"), "processing_jobs", ["status"])
    op.create_index(op.f("ix_processing_jobs_user_id"), "processing_jobs", ["user_id"])
    op.create_index(op.f("ix_processing_jobs_worker_id"), "processing_jobs", ["worker_id"])

    op.create_table(
        "worker_heartbeats",
        sa.Column("worker_id", sa.String(length=128), nullable=False),
        sa.Column("hostname", sa.String(length=128), nullable=False),
        sa.Column("pid", sa.Integer(), nullable=False),
        sa.Column("concurrency", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_heartbeat_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("worker_id", name=op.f("pk_worker_heartbeats")),
    )
    op.create_index(op.f("ix_worker_heartbeats_last_heartbeat_at"), "worker_heartbeats", ["last_heartbeat_at"])


def downgrade() -> None:
    op.drop_index(op.f("ix_worker_heartbeats_last_heartbeat_at"), table_name="worker_heartbeats")
    op.drop_table("worker_heartbeats")

    op.drop_index(op.f("ix_processing_jobs_worker_id"), table_name="processing_jobs")
    op.drop_index(op.f("ix_processing_jobs_user_id"), table_name="processing_jobs")
    op.drop_index(op.f("ix_processing_jobs_status"), table_name="processing_jobs")
    op.drop_index(op.f("ix_processing_jobs_session_id"), table_name="processing_jobs")
    op.drop_index(op.f("ix_processing_jobs_output_file_id"), table_name="processing_jobs")
    op.drop_index(op.f("ix_processing_jobs_operation"), table_name="processing_jobs")
    op.drop_index(op.f("ix_processing_jobs_input_file_id"), table_name="processing_jobs")
    op.drop_index(op.f("ix_processing_jobs_expires_at"), table_name="processing_jobs")
    op.drop_index(op.f("ix_processing_jobs_created_at"), table_name="processing_jobs")
    op.drop_table("processing_jobs")

    op.drop_index(op.f("ix_stored_files_user_id"), table_name="stored_files")
    op.drop_index(op.f("ix_stored_files_storage_purged"), table_name="stored_files")
    op.drop_index(op.f("ix_stored_files_sha256_hash"), table_name="stored_files")
    op.drop_index(op.f("ix_stored_files_session_id"), table_name="stored_files")
    op.drop_index(op.f("ix_stored_files_role"), table_name="stored_files")
    op.drop_index(op.f("ix_stored_files_expires_at"), table_name="stored_files")
    op.drop_index(op.f("ix_stored_files_detected_format"), table_name="stored_files")
    op.drop_index(op.f("ix_stored_files_deleted_at"), table_name="stored_files")
    op.drop_index(op.f("ix_stored_files_category"), table_name="stored_files")
    op.drop_table("stored_files")

    op.drop_index(op.f("ix_anonymous_sessions_user_id"), table_name="anonymous_sessions")
    op.drop_index(op.f("ix_anonymous_sessions_token_hash"), table_name="anonymous_sessions")
    op.drop_index(op.f("ix_anonymous_sessions_expires_at"), table_name="anonymous_sessions")
    op.drop_table("anonymous_sessions")
