from PIL import Image

from episode_library import catalog, read_image


def test_library_lists_bounded_local_images_and_rejects_changed_tokens(tmp_path):
    existing = tmp_path / "角色.png"
    Image.new("RGB", (4, 6), "pink").save(existing)
    (tmp_path / "nested").mkdir()
    Image.new("RGB", (4, 6), "pink").save(tmp_path / "nested" / "hidden.png")
    (tmp_path / "outside.txt").write_text("test", encoding="utf-8")
    token, = catalog(tmp_path)
    assert read_image(tmp_path, token).content == existing.read_bytes()
    assert read_image(tmp_path, "../outside.txt") is None
    Image.new("RGB", (19, 10), "navy").save(existing)
    assert read_image(tmp_path, token) is None
    replacement, = catalog(tmp_path)
    assert read_image(tmp_path, replacement).width == 19
