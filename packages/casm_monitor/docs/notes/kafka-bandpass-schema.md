# Kafka antenna-stat message schema

The Kafka collector reads antenna-stat messages and groups bandpass chunks by
frame time. See `casm_monitor/collectors/kafka_bp.py` for the decoder, assembler
and persistence code and `tests/test_kafka_bp.py` for fixtures.

The collector uses the configured broker and topic list. It saves full and
subband-resolution frames with separate cadences and TTLs. Missing producer
chunks remain missing in a timed-out frame. Product metadata records coverage
so readers can distinguish incomplete frames and unmapped rows.

The row map relates Kafka output rows to correlator input indices. Its
comparison against visibility autocorrelations can yield verified, mismatch
or unverified mappings. A layout change invalidates evidence from the previous
layout. [Visibility input API](../api-vis.md)
