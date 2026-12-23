"""Overview reference pair while the provisional map has no positions."""
from types import SimpleNamespace

import pytest

from tests.rebuild import maps
from casm_monitor.config import load_settings
from casm_monitor.web import science



def _config(tmp_path, pair_line):
    text = maps.synced_config.read_text()
    old = '    reference_pair: [2, 8]\n'
    assert old in text
    path = tmp_path / 'monitor.yaml'
    path.write_text(text.replace(old, pair_line))
    # Relative map paths resolve against the config's own directory.
    (tmp_path / 'provisional').symlink_to(maps.synced_config.parent / 'provisional')
    return path


def test_repo_config_sets_plank_end_pair():
    assert load_settings(maps.synced_config).snap_provisional_reference_pair == (2, 8)


def test_pair_is_optional(tmp_path):
    assert load_settings(_config(tmp_path, '')).snap_provisional_reference_pair is None


@pytest.mark.parametrize('line', ['    reference_pair: [2]\n', '    reference_pair: [8, 8]\n',
                                  '    reference_pair: [2, -1]\n', '    reference_pair: ["2", "8"]\n',
                                  '    reference_pair: [true, 8]\n'])
def test_bad_pairs_refused(tmp_path, line):
    with pytest.raises(ValueError, match='reference_pair'):
        load_settings(_config(tmp_path, line))


def test_catalog_pair_only_when_both_inputs_present():
    settings = SimpleNamespace(snap_provisional_reference_pair=(2, 8))
    inputs = [{'packet_idx': p} for p in (0, 2, 8, 70)]
    assert science.overview_reference_pair(settings, inputs) == [2, 8]
    assert science.overview_reference_pair(settings, inputs[:2]) is None
    assert science.overview_reference_pair(SimpleNamespace(), inputs) is None
