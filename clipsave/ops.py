"""Operator CLI for incident response, DMCA/abuse blocklists, DLQ, and disk cleanup."""

from __future__ import annotations

import json

import click
from redis import Redis

from clipsave.api.rate_limit import (
    block_ip,
    block_url,
    get_directory_size_bytes,
    unblock_ip,
    unblock_url,
)
from clipsave.config import Settings
from clipsave.logging_utils import redact_url
from clipsave.worker.jobs import JobStore


@click.group(help="ClipSave server incident-response and maintenance CLI.")
def ops() -> None:
    """Operational commands executed on the trusted host/API container."""


@ops.command("block-ip")
@click.argument("ip_address")
@click.option("--ttl-seconds", default=30 * 24 * 3600, show_default=True, type=int)
def cmd_block_ip(ip_address: str, ttl_seconds: int) -> None:
    """Block an abusive client IP in Redis."""
    cfg = Settings.from_env()
    conn = Redis.from_url(cfg.redis_url)
    key = block_ip(conn, client_ip=ip_address, secret=cfg.signing_secret, ttl_seconds=ttl_seconds)
    click.echo(json.dumps({"action": "block-ip", "key": key, "ttl_seconds": ttl_seconds}))


@ops.command("unblock-ip")
@click.argument("ip_address")
def cmd_unblock_ip(ip_address: str) -> None:
    """Remove an IP block entry from Redis."""
    cfg = Settings.from_env()
    conn = Redis.from_url(cfg.redis_url)
    removed = unblock_ip(conn, client_ip=ip_address, secret=cfg.signing_secret)
    click.echo(json.dumps({"action": "unblock-ip", "removed": removed}))


@ops.command("block-url")
@click.argument("url")
@click.option("--reason", default="dmca-takedown", show_default=True)
@click.option("--ttl-seconds", default=30 * 24 * 3600, show_default=True, type=int)
def cmd_block_url(url: str, reason: str, ttl_seconds: int) -> None:
    """Block a URL for DMCA takedown or abuse."""
    cfg = Settings.from_env()
    conn = Redis.from_url(cfg.redis_url)
    key = block_url(conn, url=url, reason=reason, ttl_seconds=ttl_seconds)
    click.echo(
        json.dumps(
            {
                "action": "block-url",
                "key": key,
                "url": redact_url(url),
                "reason": reason,
                "ttl_seconds": ttl_seconds,
            }
        )
    )


@ops.command("unblock-url")
@click.argument("url")
def cmd_unblock_url(url: str) -> None:
    """Remove a URL block entry from Redis."""
    cfg = Settings.from_env()
    conn = Redis.from_url(cfg.redis_url)
    removed = unblock_url(conn, url=url)
    click.echo(json.dumps({"action": "unblock-url", "removed": removed, "url": redact_url(url)}))


@ops.command("cleanup")
def cmd_cleanup() -> None:
    """Run an immediate expired-artifact and disk-cap cleanup sweep."""
    cfg = Settings.from_env()
    conn = Redis.from_url(cfg.redis_url)
    store = JobStore(conn, cfg)
    removed = store.cleanup_expired_directories()
    used = get_directory_size_bytes(cfg.job_storage_dir)
    click.echo(
        json.dumps(
            {
                "action": "cleanup",
                "removed_dirs": removed,
                "disk_used_bytes": used,
                "disk_cap_bytes": cfg.disk_cap_bytes,
            }
        )
    )


@ops.command("dlq-list")
def cmd_dlq_list() -> None:
    """List redacted dead-letter job records from Redis."""
    cfg = Settings.from_env()
    conn = Redis.from_url(cfg.redis_url)
    entries = []
    for key in conn.scan_iter(match="clipsave:dlq:*", count=100):
        raw = conn.get(key)
        if not raw:
            continue
        text = raw.decode("utf-8") if isinstance(raw, bytes) else str(raw)
        entries.append(json.loads(text))
    click.echo(json.dumps({"dlq_count": len(entries), "entries": entries}, indent=2))


if __name__ == "__main__":
    ops()
