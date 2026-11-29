"""协议面：新方法必须存在，旧方法最终要被移除。"""

from tcm_inference.graph.repository import KnowledgeRepository

NEW = {"atom_groups", "red_flags", "herb_records", "incompatible_pairs", "taboo_rules"}


def test_protocol_declares_new_methods():
    for name in NEW:
        assert hasattr(KnowledgeRepository, name), name


def test_protocol_no_longer_declares_legacy_methods():
    for name in ("meta", "l1", "herbs", "safety", "modifier_atoms"):
        assert not hasattr(KnowledgeRepository, name), name
