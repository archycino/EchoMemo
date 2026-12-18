from pathlib import Path
import re


def test_readme_images_are_in_source_distribution():
    root = Path(__file__).resolve().parents[1]
    readme = (root / "README.md").read_text(encoding="utf-8")
    manifest = (root / "MANIFEST.in").read_text(encoding="utf-8").splitlines()
    images = set(re.findall(r'(?:<img\b[^>]*\bsrc="|!\[[^\]]*\]\()(docs/images/[^")]+)', readme))
    included = {line.removeprefix("include ") for line in manifest if line.startswith("include docs/images/")}
    assert images == included
    for name in images:
        assert (root / name).is_file(), name
