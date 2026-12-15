"""Pages must work behind a reverse-proxy path prefix (e.g. /journey/)."""
import re
from pathlib import Path

FRONTEND = Path(__file__).resolve().parents[1] / "frontend"


def test_pages_use_relative_urls_and_load_base_first():
    for page in ("journey.html", "admin.html"):
        html = (FRONTEND / page).read_text()
        assert not re.search(r'(?:href|src)="/', html), page
        scripts = re.findall(r'<script src="([^"]+)"', html)
        assert scripts[0] == "assets/base.js", page
        assert 'src="assets/base.js" defer' not in html  # must run before deferred scripts


def test_base_script_derives_mount_point_from_its_own_url():
    js = (FRONTEND / "base.js").read_text()
    assert 'new URL("..", document.currentScript.src)' in js
    assert '!input.startsWith("//")' in js  # protocol-relative URLs are left alone


def test_psychometric_page_credits_onet():
    js = (FRONTEND / "journey.js").read_text()
    assert "O*NET Career Exploration Tools" in js and "by-nd/4.0" in js
