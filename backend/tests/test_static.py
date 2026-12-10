from kioku import app as app_module


def test_static_files_served_through_a_symlink(client, tmp_path, monkeypatch):
    # When the package is installed under a symlinked folder, its static
    # files must still be served as themselves, not as index.html.
    real = tmp_path / "release" / "static"
    real.mkdir(parents=True)
    (real / "index.html").write_text("<!doctype html><title>index</title>")
    (real / "manifest.webmanifest").write_text('{"name": "Kioku"}')
    link = tmp_path / "current"
    link.symlink_to(tmp_path / "release")
    monkeypatch.setattr(app_module, "STATIC", link / "static")

    r = client.get("/manifest.webmanifest")
    assert r.status_code == 200
    assert r.json() == {"name": "Kioku"}
    assert "index" in client.get("/browse").text
