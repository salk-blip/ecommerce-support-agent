"""Deliver durable after-sales jobs to the provider and reconcile uncertain responses."""

import logging

import httpx
from pydantic import TypeAdapter, ValidationError

from .automation import EventConflict, ProviderEvent
from .telemetry import traced


log = logging.getLogger("enterprise_support.automation")
EVENTS = TypeAdapter(list[ProviderEvent])


@traced("worker_poll")
def poll_once(repo, http, *, interval=2):
    job = repo.next_job()
    if job is None:
        return False
    operation, attempts = job
    try:
        target = f"/operations/{operation.id}"
        response = http.get(target)
        if response.status_code == 404:
            if not repo.automation.enabled:
                repo.defer_job(operation, interval)
                return True
            response = http.put(target, json=operation.model_dump())
        response.raise_for_status()
        for event in EVENTS.validate_json(response.content):
            repo.provider_event(event)
        repo.defer_job(operation, interval)
    except (httpx.HTTPError, ValidationError, EventConflict) as exc:
        log.warning("provider_reconciliation operation=%s exception=%s", operation.id, type(exc).__name__)
        repo.defer_job(operation, min(60, interval * attempts), uncertain=attempts >= 5)
    return True


def run(repo, url, key, stop):
    with httpx.Client(base_url=url, headers={"X-Simulator-Key": key}, timeout=4, trust_env=False) as client:
        while not stop.is_set():
            try:
                if poll_once(repo, client):
                    continue
            except Exception:
                log.exception("automation_worker_iteration_failed")
            stop.wait(0.25)
