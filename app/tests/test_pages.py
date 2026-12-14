"""Tests for cache busting: asset links get a version that changes when the files change."""
from api.pages import add_versions, compute_asset_version, render


def test_asset_links_get_a_version():
    html = '<link href="/static/style.css"><script src="/static/app.js"></script><a href="/static/">x</a>'
    result = add_versions(html, "abc123")
    assert '/static/style.css?v=abc123"' in result and '/static/app.js?v=abc123"' in result
    assert 'href="/static/"' in result  # links that are not JS/CSS files stay untouched


def test_version_changes_when_a_file_changes(tmp_path):
    (tmp_path / "app.js").write_text("one")
    before = compute_asset_version(tmp_path)
    (tmp_path / "app.js").write_text("two")
    assert compute_asset_version(tmp_path) != before


def test_real_pages_have_versioned_assets():
    for name in ["dashboard.html", "login.html", "status.html"]:
        html = render(name)
        assert '/static/style.css?v=' in html and '.js"' not in html
