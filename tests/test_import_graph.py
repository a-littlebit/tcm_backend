import os
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(
    not os.getenv("TCM_NEO4J_PASSWORD"), reason="需要 Neo4j（TCM_NEO4J_PASSWORD）"
)

META_KEYS = {"bundle_version"}


def test_import_and_counts():
    from etl.import_graph import import_bundle
    from tcm_inference.bundle import load_bundle
    from tcm_inference.config import Settings

    settings = Settings()
    bundle = load_bundle(Path(settings.bundle_dir))
    got = import_bundle(bundle, settings)

    assert got["atoms"] == bundle.counts["atoms"]
    assert got["syndromes"] == bundle.counts["syndromes"]
    assert got["metas"] == len(META_KEYS)  # Meta 只剩 bundle_version
