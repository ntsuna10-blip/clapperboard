import pytest

from development.plan_pika_h3_production import conform_indices, native_length


def test_conformance_keeps_both_anchors_and_exact_grid():
    assert native_length(144) == 158
    assert native_length(192) == 192
    for wanted in (144, 168, 192, 216, 288):
        native = native_length(wanted)
        indices = conform_indices(native, wanted)
        assert len(indices) == len(set(indices)) == wanted
        assert indices[0] == 0 and indices[-1] == native - 1
        assert indices == sorted(indices)
    with pytest.raises(ValueError):
        conform_indices(124, 192)
