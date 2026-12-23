"""Minute-cadence process-associated HELLA settings, independent of page views."""
import json
from pathlib import Path
import shlex
import sys
from casm_io.site import SiteValueMissing, site_path, site_value

from .. import hella_runtime_probe
from ..util import run
from .base import Collector


class HellaRuntimeCollector(Collector):
    default_cadence_s = 60.0
    timeout_s = 25.0

    def __init__(self, settings, node=None, cadence_s=None):
        self.node = site_value('primary_label', override=node)
        self.name = f'hella_runtime_{self.node}'
        super().__init__(settings, cadence_s)

    def collect(self, ctx):
        script = Path(hella_runtime_probe.__file__)
        try:
            executable = str(site_path("hella_executable"))
            config_dir = str(site_path("hella_config_dir"))
            command = [sys.executable, str(script), executable, config_dir] if self.node == site_value('primary_label') else [
                'ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=5',
                self.settings.secondary_ssh, shlex.join(['python3', '-c', script.read_text(), executable, config_dir])]
            rc, out, _err = run(command, timeout=20.0)
            if rc:
                raise RuntimeError(f'Read failed (exit {rc})')
            payload = json.loads(out)
            if not isinstance(payload.get('streams'), list):
                raise ValueError('Invalid probe response')
        except SiteValueMissing as exc:
            # The first sentence names the key; the rest names the site file, which the
            # web API should not show.
            payload = {'streams': [], 'error': str(exc).split('. ')[0]}
        except (OSError, RuntimeError, ValueError) as exc:
            payload = {'streams': [], 'error': str(exc)}
        # Use the collector's receive time, avoiding correlator clock offsets.
        ctx.scalar(f'hella.runtime.{self.node}', json.dumps(payload, allow_nan=False))
