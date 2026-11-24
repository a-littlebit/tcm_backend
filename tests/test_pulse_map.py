"""设备脉象名 → L1-P 原子。只有整体脉象参与判定，分部结果不在此处理。"""

from tcm_inference.domain.pulse_map import map_labels


def test_single_char_maps_to_atom() -> None:
    result = map_labels(["弦"])
    assert result.atoms == ["L1-P001"]
    assert result.normal is False
    assert result.unmapped == []


def test_chinese_full_word_strips_pulse_suffix() -> None:
    assert map_labels(["脉弦"]).atoms == ["L1-P001"]


def test_normal_pulse_maps_to_nothing_but_is_marked() -> None:
    result = map_labels(["平"])
    assert result.atoms == []
    assert result.normal is True


def test_compound_pulse_splits_into_two_atoms() -> None:
    assert map_labels(["沉细"]).atoms == ["L1-P005", "L1-P002"]


def test_compound_word_special_case() -> None:
    assert map_labels(["弦滑"]).atoms == ["L1-P001", "L1-P003"]


def test_comma_separated_labels_are_split() -> None:
    assert map_labels("弦、滑").atoms == ["L1-P001", "L1-P003"]


def test_ru_maps_to_soft_and_xu_maps_to_weak() -> None:
    assert map_labels(["濡"]).atoms == ["L1-P010"]
    assert map_labels(["虚"]).atoms == ["L1-P004"]


def test_unknown_label_is_collected_not_raised() -> None:
    result = map_labels(["结代"])
    assert result.atoms == []
    assert result.unmapped == ["结代"]


def test_duplicates_are_removed() -> None:
    assert map_labels(["弦", "脉弦", "弦滑"]).atoms == ["L1-P001", "L1-P003"]


def test_used_records_source_label() -> None:
    result = map_labels(["沉细"])
    assert result.used == {"沉细": ["L1-P005", "L1-P002"]}
