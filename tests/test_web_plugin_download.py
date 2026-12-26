"""Settings → Browser plugin's download: the plugin's own files as one zip, behind the login. Fake folders only."""

import io
import json
import os
import re
import shutil
import zipfile

import pytest
from helpers import log_in
from test_web_phone import laptop, phone, phone_login, serve  # noqa: F401 (laptop, phone and serve are fixtures)

from app.web import plugin_settings

DOWNLOAD = "/settings/plugin/download"
REAL = plugin_settings.PLUGIN_DIR
VERSION = json.loads((REAL / "manifest.json").read_text(encoding="utf-8"))["version"]


@pytest.fixture
def owner(client):
    log_in(client)
    return client


def names(data):
    return zipfile.ZipFile(io.BytesIO(data)).namelist()


def fake_plugin(folder, version="9.8.7"):
    """A made-up plugin folder with every listed file, the manifest naming `version`."""
    (folder / "boards").mkdir(parents=True)
    for name in plugin_settings.PLUGIN_FILES:
        (folder / name).write_text(f"// fake {name}", encoding="utf-8")
    (folder / "manifest.json").write_text(json.dumps({"version": version}), encoding="utf-8")
    return folder


def test_the_download_is_the_plugin_as_one_zip(owner):
    answer = owner.get(DOWNLOAD)
    assert answer.status_code == 200 and answer.headers["content-type"] == "application/zip"
    assert answer.headers["content-disposition"] == f'attachment; filename="auto-apply-plugin-{VERSION}.zip"'
    assert answer.headers["cache-control"] == "no-store" and answer.headers["x-content-type-options"] == "nosniff"
    archive = zipfile.ZipFile(io.BytesIO(answer.content))
    assert archive.namelist() == [f"auto-apply-plugin/{name}" for name in plugin_settings.PLUGIN_FILES]
    for name in plugin_settings.PLUGIN_FILES:  # each one as the project holds it
        assert archive.read(f"auto-apply-plugin/{name}") == (REAL / name).read_bytes()


def test_two_downloads_are_the_same_bytes(owner):
    assert owner.get(DOWNLOAD).content == owner.get(DOWNLOAD).content


def test_the_list_is_the_manifest_s_files_and_what_its_pages_load():
    manifest = json.loads((REAL / "manifest.json").read_text(encoding="utf-8"))
    named = {
        manifest["background"]["service_worker"],
        manifest["action"]["default_popup"],
        manifest["options_ui"]["page"],
    }
    named |= {script for block in manifest["content_scripts"] for script in block["js"]}
    for page in (manifest["action"]["default_popup"], manifest["options_ui"]["page"]):
        named |= set(re.findall(r'(?:src|href)="([^"]+)"', (REAL / page).read_text(encoding="utf-8")))
    assert set(plugin_settings.PLUGIN_FILES) == named | {"manifest.json"}
    assert len(set(plugin_settings.PLUGIN_FILES)) == len(plugin_settings.PLUGIN_FILES)
    # and every file in the folder: a new icon, locale or imported script must be listed on purpose, never left out
    on_disk = {path.relative_to(REAL).as_posix() for path in REAL.rglob("*") if path.is_file()}
    assert on_disk == set(plugin_settings.PLUGIN_FILES)
    assert not [name for name in plugin_settings.PLUGIN_FILES if "/." in f"/{name}" or ".." in name]


def test_the_download_needs_a_login(client):
    answer = client.get(DOWNLOAD, follow_redirects=False)
    assert (answer.status_code, answer.headers["location"]) == (303, "/login")


def test_the_download_comes_through_the_phone_address_too(phone):  # noqa: F811
    cookie, _ = phone_login(phone)
    answer = phone.get(DOWNLOAD, headers=cookie)
    assert answer.status_code == 200 and names(answer.content)[0] == "auto-apply-plugin/manifest.json"


def test_the_page_offers_it_and_says_what_it_holds(owner):
    page = owner.get(plugin_settings.PAGE).text
    # a plain link: the answer itself says "download", so a login page or the plain message shows as a page
    assert f'<a class="button" href="{DOWNLOAD}">Download the plugin</a>' in page
    assert "it holds no key, none of your answers and none of your data" in page


def test_the_version_comes_from_the_manifest_alone(owner, tmp_path, monkeypatch):
    monkeypatch.setattr(plugin_settings, "PLUGIN_DIR", fake_plugin(tmp_path / "plugin"))
    answer = owner.get(DOWNLOAD + "?version=../../x", headers={"X-Version": "1"})
    assert answer.headers["content-disposition"] == 'attachment; filename="auto-apply-plugin-9.8.7.zip"'
    assert names(answer.content) == [f"auto-apply-plugin/{name}" for name in plugin_settings.PLUGIN_FILES]


def refused(owner, tmp_path):
    answer = owner.get(DOWNLOAD)
    assert answer.status_code == 404 and plugin_settings.NO_PLUGIN in answer.text
    assert str(tmp_path) not in answer.text and "content-disposition" not in answer.headers
    return True


def test_no_plugin_folder_is_a_plain_message(owner, tmp_path, monkeypatch):
    monkeypatch.setattr(plugin_settings, "PLUGIN_DIR", tmp_path / "plugin")
    assert refused(owner, tmp_path)
    assert 'aria-current="step">1. ' in owner.get(DOWNLOAD).text  # the message shows on the step with the button


@pytest.mark.parametrize(
    "version",
    ["", "1.2.3.4.5", "../1", "1.2\n", 3, None, '1"x', "1\r\nSet-Cookie: a=b", "\u0661.\u0662"]
    + ["9" * 6, "65536", "1.65536", "01", "1.02", "0", ".".join(["0"] * 4)],  # past Chrome's rule
)
def test_a_manifest_without_a_usable_version_is_a_plain_message(owner, tmp_path, monkeypatch, version):
    monkeypatch.setattr(plugin_settings, "PLUGIN_DIR", fake_plugin(tmp_path / "plugin", version))
    assert refused(owner, tmp_path)


@pytest.mark.parametrize("version", ["65535", "0.1", "1.0.0.0", "10.20.30.40"])
def test_every_version_chrome_takes_is_taken(owner, tmp_path, monkeypatch, version):
    monkeypatch.setattr(plugin_settings, "PLUGIN_DIR", fake_plugin(tmp_path / "plugin", version))
    saved_as = owner.get(DOWNLOAD).headers["content-disposition"]
    assert saved_as == f'attachment; filename="auto-apply-plugin-{version}.zip"'


def test_a_manifest_nested_too_deep_is_a_plain_message(owner, tmp_path, monkeypatch):
    folder = fake_plugin(tmp_path / "plugin")
    (folder / "manifest.json").write_text("[" * 100_000, encoding="utf-8")
    monkeypatch.setattr(plugin_settings, "PLUGIN_DIR", folder)
    assert refused(owner, tmp_path)


@pytest.mark.parametrize("where", ["page.js", "boards", "plugin"])
def test_a_link_is_never_followed(owner, tmp_path, monkeypatch, where):
    folder = fake_plugin(tmp_path / "plugin")
    elsewhere = fake_plugin(tmp_path / "elsewhere")
    if where == "plugin":
        os.symlink(elsewhere, tmp_path / "linked")
        folder = tmp_path / "linked"
    else:
        target = folder / where
        shutil.rmtree(target) if target.is_dir() else target.unlink()
        os.symlink(elsewhere / where, target)  # the same files, through a link
    monkeypatch.setattr(plugin_settings, "PLUGIN_DIR", folder)
    assert refused(owner, tmp_path)


@pytest.mark.parametrize("kind", ["pipe", "folder"])
def test_only_plain_files_go(owner, tmp_path, monkeypatch, kind):
    folder = fake_plugin(tmp_path / "plugin")
    (folder / "watch.js").unlink()
    if kind == "pipe":
        os.mkfifo(folder / "watch.js")  # refused at once, never waited on
    else:
        (folder / "watch.js").mkdir()
    monkeypatch.setattr(plugin_settings, "PLUGIN_DIR", folder)
    opened = len(os.listdir("/dev/fd"))
    assert refused(owner, tmp_path) and refused(owner, tmp_path)
    assert len(os.listdir("/dev/fd")) == opened  # nothing is left open, whatever was in the file's place


def test_the_size_cap_counts_all_the_files_together(owner, tmp_path, monkeypatch):
    folder = fake_plugin(tmp_path / "plugin")
    (folder / "page.js").write_bytes(b"x" * 100)  # the last file read: the cap counts every file before it too
    total = sum((folder / name).stat().st_size for name in plugin_settings.PLUGIN_FILES)
    monkeypatch.setattr(plugin_settings, "PLUGIN_DIR", folder)
    monkeypatch.setattr(plugin_settings, "MAX_PLUGIN", total)
    assert owner.get(DOWNLOAD).status_code == 200  # exactly at the cap: served
    monkeypatch.setattr(plugin_settings, "MAX_PLUGIN", total - 1)
    assert refused(owner, tmp_path)  # one byte over, though page.js alone is far under it
