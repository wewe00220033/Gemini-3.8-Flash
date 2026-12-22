# -*- coding: utf-8 -*-
"""السيرفر بايثون 3.12 بيقرا أنواع الدوال وقت التحميل، وبايثون 3.14+ بيأجلها. فاسم ناقص يعدّي هنا ويوقّع البوت هناك."""
import glob
import importlib
import inspect
import os

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SKIP = {"main", "test_360_exhaustive", "smoke_failover", "transcribe_tool"}      # بيشتغلوا أول ما يتحمّلوا
MODULES = sorted(n for n in (os.path.basename(p)[:-3] for p in glob.glob(os.path.join(ROOT, "*.py"))) if n not in SKIP)


@pytest.mark.parametrize("name", MODULES)
def test_every_annotation_name_exists(name):
    mod = importlib.import_module(name)
    for obj in vars(mod).values():
        if getattr(obj, "__module__", None) != name:
            continue
        for f in [obj, *vars(obj).values()] if inspect.isclass(obj) else [obj]:
            if inspect.isclass(f) or inspect.isfunction(f):
                f.__annotations__          # بيرمي NameError لو فيه اسم مش متعرّف
