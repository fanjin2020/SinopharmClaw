"""在不运行任何图片表达式的情况下检查业务代码的依赖边界。"""

from pathlib import Path

import pytest

from scripts.check_image_imports import check_source, violations


@pytest.mark.parametrize(
    "code",
    [
        "from PIL import ImageMath as operations",
        "import PIL.ImageMath as operations",
        "from PIL._imagingmath import op",
        "import PIL as images; a=images.ImageMath",
        "from PIL import *",
        "module=importlib.import_module('PIL.ImageMath')",
        "module=__import__('PIL._imagingmath')",
    ],
)
def test_disallowed_import(code):
    assert check_source(code) == [1]


def test_normal_rendering_dependencies_stay_available():
    assert not check_source("from PIL import Image, ImageDraw, ImageFont")
    assert not check_source("from unrelated import ImageMath")
    assert not list(violations(Path(__file__).resolve().parents[2]))
