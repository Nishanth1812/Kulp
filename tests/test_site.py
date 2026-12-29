from pathlib import Path
import re


ROOT = Path(__file__).resolve().parents[1]


def test_site_and_brand_assets_exist():
    html = (ROOT / "site" / "index.html").read_text(encoding="utf-8")
    refs = re.findall(r'(?:src|href)="([^"#:]+\.\w+)"', html)
    assert len(refs) >= 2
    for rel in refs:
        assert (ROOT / "site" / rel).is_file(), f"Missing site asset: {rel}"

    for expected in [
        "site/social-preview.png",
        "docs/brand/mark.svg",
        "docs/brand/social-preview.png",
        "docs/brand/README.md",
        "docs/images/banner.svg",
    ]:
        assert (ROOT / expected).is_file(), f"Missing brand asset: {expected}"
