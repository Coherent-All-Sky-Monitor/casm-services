"""Read GCN Kafka through the configured HTTP proxy.

Partitions are assigned by hand and the read positions live in our own database
(see db.py), so there is no consumer group. GCN keeps about a month of history.
"""
from __future__ import annotations

import logging
import os
import ssl
import time
from pathlib import Path

import requests
from kafka import KafkaConsumer, TopicPartition
from kafka.net.sasl.oauth import AbstractTokenProvider

logger = logging.getLogger(__name__)
BROKER = "kafka.gcn.nasa.gov:9092"
TOKEN_URL = "https://auth.gcn.nasa.gov/oauth2/token"
SCOPE = "gcn.nasa.gov/kafka-public-consumer"
HEARTBEAT = "gcn.heartbeat"              # one message per second
FIRST_READ = 200                         # messages of history taken from a topic never read before
REFRESH_S = 600                          # look for new partitions, and for topics that did not exist


class TokenProvider(AbstractTokenProvider):
    """Client-credentials token, reused until it expires. GCN blocks a client for about
    10 minutes after too many requests, so a failure is followed by a growing pause."""

    def __init__(self, cfg: dict, **_):
        self.cfg, self._token, self._expires, self._fails, self._not_before = cfg, None, 0.0, 0, 0.0

    def token(self) -> str:
        if self._token and time.time() < self._expires - 120:
            return self._token
        if time.time() < self._not_before:
            raise RuntimeError("GCN token request is in its back-off pause")
        try:
            text = Path(os.path.expanduser(self.cfg["credentials"])).read_text()
            cred = dict(ln.strip().split("=", 1) for ln in text.splitlines() if "=" in ln)
            r = requests.post(TOKEN_URL, auth=(cred["client_id"], cred["client_secret"]), timeout=20,
                              data={"grant_type": "client_credentials", "scope": SCOPE},
                              proxies={"https": self.cfg["proxy"]})
            if r.status_code != 200:
                raise RuntimeError(f"HTTP {r.status_code}: {r.text[:200]}")
            d = r.json()
            self._token, self._expires, self._fails = d["access_token"], time.time() + float(d["expires_in"]), 0
            return self._token
        except Exception as exc:
            self._fails += 1
            self._not_before = time.time() + min(60 * 2 ** (self._fails - 1), 900)
            logger.error("GCN token request failed (%d in a row): %s", self._fails, exc)
            raise


class Feed:
    def __init__(self, cfg: dict, con):
        self.cfg, self.con = cfg, con
        self.tokens = TokenProvider(cfg)
        self.consumer, self._parts, self._refreshed = None, set(), 0.0
        self.last_beat = time.time()     # wall time at which a heartbeat last arrived

    def connect(self) -> None:
        self.close()
        self.tokens.token()              # fail here, with a clear message, not inside the client
        self.consumer = KafkaConsumer(
            bootstrap_servers=BROKER, security_protocol="SASL_SSL", sasl_mechanism="OAUTHBEARER",
            sasl_oauth_token_provider=self.tokens, ssl_context=ssl.create_default_context(),
            proxy_url=self.cfg["proxy"], group_id=None, enable_auto_commit=False,
            auto_offset_reset="earliest", max_partition_fetch_bytes=8 << 20)
        self._parts = set()
        self._assign()

    def _assign(self) -> None:
        self._refreshed = time.time()
        known = self.consumer.topics()
        missing = [t for t in self.cfg["topics"] if t not in known]
        parts = {TopicPartition(t, p) for t in [*self.cfg["topics"], HEARTBEAT] if t in known
                 for p in self.consumer.partitions_for_topic(t) or ()}
        if not parts or parts == self._parts:
            return
        if missing:
            logger.warning("topics not on the broker now (checked again every %d s): %s", REFRESH_S, missing)
        self.consumer.assign(list(parts))
        begin, end = self.consumer.beginning_offsets(list(parts)), self.consumer.end_offsets(list(parts))
        for p in parts:
            r = self.con.execute("SELECT next_offset FROM offsets WHERE topic=? AND partition=?",
                                 (p.topic, p.partition)).fetchone()
            at = end[p] if p.topic == HEARTBEAT else r[0] if r else max(begin[p], end[p] - FIRST_READ)
            self.consumer.seek(p, at)
            if p.topic != HEARTBEAT:
                logger.info("reading %s[%d] from %d (end %d)", p.topic, p.partition, at, end[p])
        self._parts = parts

    def poll(self, timeout_ms: int = 1000):
        """Notices that arrived, in order; heartbeats only update ``last_beat``."""
        if time.time() - self._refreshed > REFRESH_S:
            self._assign()
        out = []
        for tp, recs in self.consumer.poll(timeout_ms=timeout_ms, max_records=50).items():
            if tp.topic == HEARTBEAT:
                self.last_beat = time.time()
            else:
                out += [r for r in recs if r.value is not None]
        return sorted(out, key=lambda r: r.timestamp)

    def close(self) -> None:
        if self.consumer is not None:
            try:
                self.consumer.close()
            except Exception:  # noqa: BLE001
                pass
            self.consumer = None
