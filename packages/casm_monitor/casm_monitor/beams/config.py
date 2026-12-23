"""One hot-reloaded switch for the Beams API and its separate worker."""
from dataclasses import dataclass, field
from casm_io.site import site_path, site_value
from pathlib import Path
import os
import sys
import yaml

CONFIG = Path.home() / '.config' / 'casm' / 'beams.yaml'


@dataclass(frozen=True)
class BeamSettings:
    enabled: bool = False
    root: Path = field(default_factory=lambda: site_path('beams_root'))
    hosts: tuple[str, ...] = field(default_factory=lambda: ('local', site_value('secondary_host')))
    python: str = sys.executable
    campaign_root: Path = field(default_factory=lambda: site_path('campaign_root'))
    registry_root: Path = field(default_factory=lambda: site_path('weights_registry'))
    read_mbps: float = 200
    retention_days: float = 30
    max_cache_gb: float = 150
    backfill_hours: float = 24
    interval: float = 30


def load() -> BeamSettings:
    path = Path(os.environ.get('CASM_MONITOR_BEAMS_CONFIG', CONFIG))
    raw = yaml.safe_load(path.read_text()) if path.exists() else {}
    raw = raw or {}
    if 'CASM_MONITOR_BEAMS_ENABLED' in os.environ:
        raw['enabled'] = os.environ['CASM_MONITOR_BEAMS_ENABLED'].lower() in ('1', 'true')
    if not isinstance(raw.get('enabled', False), bool):
        raise ValueError('Beams enabled must be a YAML boolean')
    for key in ('root', 'campaign_root', 'registry_root'):
        if key in raw:
            raw[key] = Path(raw[key])
    if 'hosts' in raw:
        raw['hosts'] = tuple(raw['hosts'])
    cfg = BeamSettings(**raw)
    if not (1 <= cfg.read_mbps <= 500 and 1 <= cfg.retention_days <= 90
            and 1 <= cfg.max_cache_gb <= 500 and 0 <= cfg.backfill_hours <= 48 and cfg.interval >= 10):
        raise ValueError('Invalid Beams resource bounds')
    return cfg
