#!/usr/bin/env python3
"""Offline smoke test for DSL helpers (no network / browser)."""

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from core.dsl import PerchanceDSL

SAMPLE = """
// smoke test generator
title
Smoke Test

output
Hello [animal] in the [place]!

animal
cat
dog^0.5
bird * 2
phoenix

place
forest
city
{import:common-noun}

emptyList
"""


def main() -> None:
    dsl = PerchanceDSL()
    outline = dsl.outline(SAMPLE)
    assert outline["ok"]
    assert outline["list_count"] >= 3
    print("outline OK:", outline["list_count"], "lists")

    analysis = dsl.analyze_lists(SAMPLE)
    assert analysis["ok"]
    print("analyze OK: empty=", analysis["empty_lists"])

    found = dsl.find_list(SAMPLE, "animal")
    assert found["ok"]
    assert found["item_count"] >= 3
    print("find_list OK:", found["item_count"], "items")

    patched = dsl.patch_list_item(SAMPLE, "animal", add_item="dragon", weight=0.25)
    assert patched["ok"]
    assert "dragon^0.25" in patched["new_source"]
    print("edit_list add OK")

    grepped = dsl.grep(SAMPLE, r"phoenix")
    assert grepped["match_count"] >= 1
    print("grep OK")

    print("\nAll DSL smoke tests passed.")


if __name__ == "__main__":
    main()
