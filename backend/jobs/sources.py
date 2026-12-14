"""Licensed normalized-JSON source adapter. No portal scraping or guessed APIs.

Providers/partner gateways publish the bounded Feed contract used by /jobs/feeds.
The adapter polls only explicitly configured HTTPS endpoints with redirects off.
"""

import argparse
import hashlib
import json
import logging
import os
import time
from typing import Protocol
from urllib.parse import urlsplit
from uuid import NAMESPACE_URL, uuid5
import httpx
from backend.app.core import get_session_factory
from backend.jobs.contracts import Feed
from backend.jobs.service import ingest, license_reference

logger = logging.getLogger(__name__)


class JobSource(Protocol):
    def fetch(self) -> Feed: ...


class LicensedJSONSource:
    def __init__(self, source, url, token=None, client=None):
        parsed = urlsplit(url)
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.fragment
        ):
            raise ValueError(
                "Source must use a configured HTTPS endpoint without embedded credentials"
            )
        self.source, self.url, self.token, self.client = source, url, token, client

    def fetch(self):
        license_reference(self.source)
        headers = {"Accept": "application/json"}
        if self.token:
            headers["Authorization"] = "Bearer " + self.token

        def read(client):
            with client.stream(
                "GET", self.url, headers=headers, follow_redirects=False
            ) as response:
                response.raise_for_status()
                raw = bytearray()
                for chunk in response.iter_bytes():
                    if len(raw) + len(chunk) > 262144:
                        raise ValueError("Licensed source batch exceeds size limit")
                    raw.extend(chunk)
            feed = Feed.model_validate_json(bytes(raw))
            if feed.source != self.source:
                raise ValueError("Licensed source identity mismatch")
            return feed

        if self.client:
            return read(self.client)
        with httpx.Client(timeout=15, trust_env=False) as client:
            return read(client)


def configured_sources():
    configs = json.loads(os.getenv("JOB_SOURCES_JSON") or "[]")
    tokens = json.loads(os.getenv("JOB_SOURCE_TOKENS_JSON") or "{}")
    if (
        not isinstance(configs, list)
        or len(configs) > 20
        or not isinstance(tokens, dict)
    ):
        raise ValueError("Invalid licensed source configuration")
    result = []
    for cfg in configs:
        if not isinstance(cfg, dict) or set(cfg) != {"source", "url"}:
            raise ValueError("Each source requires source and url")
        result.append(
            LicensedJSONSource(cfg["source"], cfg["url"], tokens.get(cfg["source"]))
        )
    return result


def poll(factory=None, sources=None):
    factory = factory or get_session_factory()
    sources = configured_sources() if sources is None else sources
    completed = 0
    for source in sources:
        try:
            feed = source.fetch()
            raw = feed.model_dump_json()
            digest = hashlib.sha256(raw.encode()).hexdigest()
            request_id = str(
                uuid5(NAMESPACE_URL, f"licensed-feed:{feed.source}:{digest}")
            )
            with factory() as db:
                ingest(db, feed, request_id, digest, license_reference(feed.source))
            completed += 1
        except Exception:
            # Provider exceptions may contain URLs, headers or credentials.
            logger.error(
                "Licensed job source poll failed; review provider configuration and health"
            )
    return completed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--interval", type=int, default=3600)
    args = parser.parse_args()
    if args.interval < 60:
        parser.error("Poll interval must be at least 60 seconds")
    logging.basicConfig(level=logging.INFO)
    while True:
        try:
            poll()
        except Exception:
            logger.error("Licensed source configuration is invalid")
        if args.once:
            return
        time.sleep(args.interval)


if __name__ == "__main__":
    main()
