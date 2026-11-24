"""API 包骨架：能被导入、版本号可读。"""

import tcm_api


def test_package_importable() -> None:
    assert tcm_api.__version__ == "0.1.0"
